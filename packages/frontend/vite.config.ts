import { sveltekit } from '@sveltejs/kit/vite';
import { defineConfig, loadEnv } from 'vite';
import { resolveBuildInfo } from './scripts/build-info.js';
import pkg from './package.json' with { type: 'json' };

const buildInfo = resolveBuildInfo();

export default defineConfig(({ mode }) => {
	const backendTarget =
		process.env.WEAI_BACKEND_URL ||
		loadEnv(mode, process.cwd(), 'WEAI_').WEAI_BACKEND_URL ||
		'http://127.0.0.1:8080';

	return {
	plugins: [sveltekit()],
	define: {
		APP_VERSION: JSON.stringify(process.env.npm_package_version || pkg.version),
		APP_BUILD_HASH: JSON.stringify(buildInfo.hash),
		APP_BUILD_CHANNEL: JSON.stringify(buildInfo.channel)
	},
	build: {
		target: 'es2022',
		sourcemap: true
	},
	optimizeDeps: {
		esbuildOptions: { target: 'es2022' }
	},
	server: {
		proxy: {
			'/api': {
				target: backendTarget,
				changeOrigin: true,
				ws: true
			},
			'/ollama': {
				target: backendTarget,
				changeOrigin: true
			},
			'/openai': {
				target: backendTarget,
				changeOrigin: true
			},
			'/oauth': {
				target: backendTarget,
				changeOrigin: true
			},
			'/ws': {
				target: backendTarget,
				changeOrigin: true,
				ws: true
			}
		}
	},
	worker: {
		format: 'es'
	},
	esbuild: {
		pure: process.env.ENV === 'dev' ? [] : ['console.log', 'console.debug', 'console.error']
	}
	};
});
