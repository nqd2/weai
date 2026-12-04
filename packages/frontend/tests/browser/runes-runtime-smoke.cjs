/**
 * Actual Svelte client regressions with an already-installed Chromium browser.
 * Run from packages/frontend: node tests/browser/runes-runtime-smoke.cjs dialog
 * Also run switch and switch-legacy to cover both public change contracts.
 * No browser download or extra dependency is required. Set CHROME_PATH if needed.
 * The production dialog action and Switch execute unchanged. Focus-trap, Bits UI
 * and unrelated child rendering are boundary doubles; this is component coverage,
 * not an application/authentication or full accessibility browser test.
 */
const fs = require('fs');
const path = require('path');
const { createRequire } = require('module');
const { pathToFileURL } = require('url');
const { spawnSync } = require('child_process');
const os = require('os');
const frontend = path.resolve(__dirname, '../..');
const localRequire = createRequire(path.join(frontend, 'package.json'));
const { build } = localRequire('esbuild');
const { compile } = localRequire('svelte/compiler');
const kind = process.argv[2] || 'dialog';
if (!['dialog', 'switch', 'switch-legacy'].includes(kind)) throw new Error('Expected dialog, switch, or switch-legacy');
const work = fs.mkdtempSync(path.join(os.tmpdir(), 'weai-runes-runtime-'));
const target = path.join(frontend, 'src/lib/components/common', kind === 'dialog' ? 'ConfirmDialog.svelte' : 'Switch.svelte');
const wrapper = kind === 'dialog' ? `
<script>
 import { setContext } from 'svelte';
 import { writable } from 'svelte/store';
 import Target from ${JSON.stringify(target.replaceAll('\\', '/'))};
 setContext('i18n', writable({t: (key) => key}));
 let show = $state(false);
 window.__control = {open: () => show = true, close: () => show = false};
</script>
<Target bind:show title="Confirmation" message="Test" />
` : `
<script>
 import {setContext} from 'svelte';
 import {writable} from 'svelte/store';
 import Target from ${JSON.stringify(target.replaceAll('\\', '/'))};
 setContext('i18n',writable({t:key=>key}));
 let config = $state({});
 let changes = $state(0);
 window.__control = {value: () => config.enable, changes: () => changes};
</script>
<Target bind:state={config.enable} ${kind === 'switch-legacy' ? 'on:change={() => changes++}' : 'onChange={() => changes++}'} />
`;
const entry = `
import {mount, unmount, tick} from 'svelte';
import Probe from 'probe:wrapper';
window.__errors=[];
window.addEventListener('error',e=>window.__errors.push(e.error?.message||e.message));
window.addEventListener('unhandledrejection',e=>window.__errors.push(String(e.reason)));
window.__trapStats={created:0,activated:0,deactivated:0};
window.__activeListeners={keydown:new Set(),focusin:new Set()};
const originalAdd=window.addEventListener.bind(window), originalRemove=window.removeEventListener.bind(window);
window.addEventListener=(type,listener,options)=>{window.__activeListeners[type]?.add(listener);return originalAdd(type,listener,options);};
window.removeEventListener=(type,listener,options)=>{window.__activeListeners[type]?.delete(listener);return originalRemove(type,listener,options);};
const pause=async()=>{await tick();await new Promise(r=>setTimeout(r,40));};
const assert=(condition,message)=>{if(!condition)throw new Error(message);};
(async()=>{
 let component;
 try{
  document.body.style.overflow='auto';
  component=mount(Probe,{target:document.getElementById('app')});
  await pause();
  if(${JSON.stringify(kind)}==='dialog'){
   assert(window.__trapStats.created===0,'Hidden dialog created a trap');
   window.__control.open();await pause();
   assert(window.__trapStats.created===1,'Opening must create exactly one trap: '+JSON.stringify(window.__trapStats));
   assert(window.__trapStats.activated===1,'Opening must activate exactly one trap');
   assert(document.body.style.overflow==='hidden','Opening must lock page scrolling');
   window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));await pause();
   assert(window.__trapStats.deactivated===1,'Closing must deactivate the trap');
   assert(document.body.style.overflow==='auto','Closing must restore page scrolling');
   assert(!document.querySelector('[role=dialog]'),'Closing must remove the dialog element');
   assert(window.__activeListeners.keydown.size===0&&window.__activeListeners.focusin.size===0,'Closing must release global listeners');
   window.__control.open();await pause();
   assert(window.__trapStats.created===2,'Reopen must create exactly one new trap');
   await unmount(component);component=null;await pause();
   assert(window.__trapStats.deactivated===2,'Unmount must release the active trap');
   assert(document.body.style.overflow==='auto','Unmount must restore page scrolling');
   assert(!document.querySelector('[role=dialog]'),'Unmount must remove the dialog element');
   assert(window.__activeListeners.keydown.size===0&&window.__activeListeners.focusin.size===0,'Unmount must release global listeners');
  }else{
   const button=document.querySelector('[role="switch"]');
   assert(button,'Switch control missing');
   assert(button.getAttribute('aria-checked')==='true','Undefined bound value must display the previous true default');
   button.click();await pause();
   assert(window.__control.value()===false,'First toggle must write false to sparse config');
   assert(button.getAttribute('aria-checked')==='false','Switch must display false after first toggle');
   button.click();await pause();
   assert(window.__control.value()===true,'Second toggle must write true');
   assert(window.__control.changes()===2,'Each toggle must emit exactly one change via the selected consumer contract');
  }
  assert(window.__errors.length===0,'Runtime errors: '+window.__errors.join('; '));
  const report={ok:true,kind:${JSON.stringify(kind)},traps:window.__trapStats};
  document.getElementById('__result').textContent=JSON.stringify(report);
 }catch(error){document.getElementById('__result').textContent=JSON.stringify({ok:false,error:error.message,stack:error.stack,errors:window.__errors});}
 finally{if(component)await unmount(component);}
})();
`;

(async () => {
 await build({stdin:{contents:entry,resolveDir:frontend,sourcefile:'browser-probe.js'},bundle:true,platform:'browser',format:'iife',conditions:['browser'],outfile:path.join(work,'bundle.js'),plugins:[{
  name:'component-probe',setup(b){
   b.onResolve({filter:/^probe:/},a=>({path:a.path.slice(6),namespace:'probe'}));
   b.onLoad({filter:/.*/,namespace:'probe'},a=>({contents:compile(a.path==='wrapper'?wrapper:a.path==='switch-root'?'<script>let {checked,onCheckedChange,children}=$props();</script><button role="switch" aria-checked={checked} onclick={()=>onCheckedChange?.(!checked)}>{@render children?.()}</button>':'<script>let {children}=$props();</script>{@render children?.()}',{filename:path.join(work,a.path+'.svelte'),generate:'client',css:'injected',dev:true}).js.code,resolveDir:frontend}));
   b.onResolve({filter:/^\$lib\/stores$/},()=>({path:'stores',namespace:'stub'}));
   b.onResolve({filter:/^\$lib\/shortcuts$/},()=>({path:'shortcuts',namespace:'stub'}));
   b.onResolve({filter:/^\$lib\/utils\/transitions$/},()=>({path:'transitions',namespace:'stub'}));
   b.onResolve({filter:/^focus-trap$/},()=>({path:'focus',namespace:'stub'}));
   b.onResolve({filter:/^bits-ui$/},()=>({path:'bits',namespace:'stub'}));
   b.onLoad({filter:/.*/,namespace:'stub'},a=>({resolveDir:frontend,contents:{
    stores:"import {writable} from 'svelte/store';export const settings=writable({});",
    shortcuts:"export const matchKeybinding=()=>undefined;export const Shortcut={CLOSE_MODAL:'close'};",
    transitions:"export const flyAndScale=()=>({duration:0});",
    focus:"export function createFocusTrap(){window.__trapStats.created++;return {activate(){window.__trapStats.activated++;},deactivate(){window.__trapStats.deactivated++;}};}",
    bits:"import Root from 'probe:switch-root';import Thumb from 'probe:passthrough';export const Switch={Root,Thumb};"
   }[a.path]}));
   b.onLoad({filter:/\.svelte$/},a=>({contents:compile(a.path===target?fs.readFileSync(a.path,'utf8'):'<script>let {children}=$props();</script>{@render children?.()}',{filename:a.path,generate:'client',css:'injected',dev:true}).js.code,resolveDir:path.dirname(a.path)}));
  }
 }],logLevel:'error'});
 const html=path.join(work,'probe.html');
 fs.writeFileSync(html,'<!doctype html><div id="app"></div><pre id="__result">PENDING</pre><script src="bundle.js"></script>');
 const browser=[process.env.CHROME_PATH,'C:/Program Files/Google/Chrome/Application/chrome.exe','C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe','/usr/bin/chromium','/usr/bin/chromium-browser','/usr/bin/google-chrome','/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'].filter(Boolean).find(candidate=>fs.existsSync(candidate));
 if(!browser)throw new Error('No installed Chromium browser found; set CHROME_PATH to its executable.');
 const run=spawnSync(browser,['--headless','--disable-gpu','--disable-background-networking','--no-first-run','--no-default-browser-check','--disable-extensions','--user-data-dir='+path.join(work,'profile'),'--dump-dom','--virtual-time-budget=2000',pathToFileURL(html).href],{encoding:'utf8',timeout:20000,windowsHide:true,maxBuffer:8*1024*1024});
 const match=run.stdout?.match(/<pre id="__result">([\s\S]*?)<\/pre>/);
 if(!match)throw new Error('No probe result: '+(run.error?.message||run.stderr||run.stdout));
 const report=JSON.parse(match[1].replaceAll('&amp;','&').replaceAll('&lt;','<').replaceAll('&gt;','>'));
 fs.writeFileSync(path.join(work,'result.json'),JSON.stringify(report,null,2));
 console.log(JSON.stringify(report,null,2));
 if(!report.ok){console.error('Probe artifacts retained:',work);process.exitCode=1;}
 else if(path.dirname(work)===path.resolve(os.tmpdir())&&path.basename(work).startsWith('weai-runes-runtime-'))fs.rmSync(work,{recursive:true,force:true,maxRetries:5,retryDelay:100});
})().catch(e=>{console.error(e);process.exitCode=1;});
