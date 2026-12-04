<script>
	import { goto } from '$app/navigation';
	import { page } from '$app/stores';
	import { getToolById, getTools, updateToolById } from '$lib/apis/tools';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import ToolkitEditor from '$lib/components/workspace/Tools/ToolkitEditor.svelte';
	import { WEAI_VERSION } from '$lib/constants';
	import { tools } from '$lib/stores';
	import { compareVersion } from '$lib/utils/version';
	import { extractFrontmatter } from '$lib/utils/promptVariables';
	import { onMount, getContext } from 'svelte';
	import { toast } from 'svelte-sonner';

	const i18n = getContext('i18n');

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

		const res = await updateToolById(localStorage.token, tool.id, {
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
			toast.success($i18n.t('Tool updated successfully'));
			tools.set(await getTools(localStorage.token));

			// await goto('/workspace/tools');
		}
		return res;
	};

	onMount(async () => {
		console.log('mounted');
		const id = $page.url.searchParams.get('id');

		if (id) {
			const res = await getToolById(localStorage.token, id).catch((error) => {
				toast.error(`${error}`);
				goto('/workspace/tools');
				return null;
			});

			if (res && !res.write_access) {
				toast.error($i18n.t('You do not have permission to edit this tool'));
				goto('/workspace/tools');
				return;
			}

			if (res) {
				tool = res;
				console.log(tool);
			}
		}
	});
</script>

{#if tool}
	<div class="h-full min-w-0 overflow-x-hidden">
		<ToolkitEditor
			edit={true}
			id={tool.id}
			name={tool.name}
			meta={tool.meta}
			content={tool.content}
			accessGrants={tool.access_grants ?? []}
			version_id={tool.version_id}
			onProduction={async () => {
				tools.set(await getTools(localStorage.token));
			}}
			onSave={saveHandler}
		/>
	</div>
{:else}
	<div class="flex items-center justify-center h-full">
		<div class=" pb-16">
			<Spinner variant="brand" size="page" />
		</div>
	</div>
{/if}
