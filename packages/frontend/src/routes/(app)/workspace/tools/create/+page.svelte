<script>
	import { goto } from '$app/navigation';
	import { createNewTool, getTools } from '$lib/apis/tools';
	import ToolkitEditor from '$lib/components/workspace/Tools/ToolkitEditor.svelte';
	import { COMMUNITY_ORIGINS, WEAI_VERSION } from '$lib/constants';
	import { tools } from '$lib/stores';
	import { compareVersion } from '$lib/utils/version';
	import { extractFrontmatter } from '$lib/utils/promptVariables';
	import { onMount, getContext } from 'svelte';
	import { toast } from 'svelte-sonner';

	const i18n = getContext('i18n');

	let mounted = false;
	let clone = false;
	let tool = null;

	const saveHandler = async (data) => {
		console.log(data);

		const manifest = extractFrontmatter(data.content);
		if (compareVersion(manifest?.required_weai_version ?? '0.0.0', WEAI_VERSION)) {
			console.log('Version is lower than required');
			toast.error(
				$i18n.t(
					'WeAI version (v{{WEAI_VERSION}}) is lower than required version (v{{REQUIRED_VERSION}})',
					{
						WEAI_VERSION: WEAI_VERSION,
						REQUIRED_VERSION: manifest?.required_weai_version ?? '0.0.0'
					}
				)
			);
			return;
		}

		const res = await createNewTool(localStorage.token, {
			id: data.id,
			name: data.name,
			meta: data.meta,
			content: data.content,
			commit_message: data.commit_message,
			access_grants: data.access_grants
		}).catch((error) => {
			toast.error(`${error}`);
			return null;
		});

		if (res) {
			toast.success($i18n.t('Tool created successfully'));
			tools.set(await getTools(localStorage.token));

			await goto('/workspace/tools');
		}
	};

	onMount(() => {
		window.addEventListener('message', async (event) => {
			if (!COMMUNITY_ORIGINS.includes(event.origin)) return;

			tool = JSON.parse(event.data);
			console.log(tool);
		});

		if (window.opener ?? false) {
			window.opener.postMessage('loaded', '*');
		}

		if (sessionStorage.tool) {
			tool = JSON.parse(sessionStorage.tool);
			sessionStorage.removeItem('tool');

			console.log(tool);
			clone = true;
		}

		mounted = true;
	});
</script>

{#if mounted}
	{#key tool?.content}
		<div class="h-full min-w-0 overflow-x-hidden">
			<ToolkitEditor
				id={tool?.id ?? ''}
				name={tool?.name ?? ''}
				meta={tool?.meta ?? { description: '' }}
				content={tool?.content ?? ''}
				accessGrants={tool?.access_grants !== undefined ? tool.access_grants : []}
				{clone}
				onSave={saveHandler}
			/>
		</div>
	{/key}
{/if}
