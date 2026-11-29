<script lang="ts">
	import { getMaterialIconPath } from './materialFileIcon';

	export let filename: string | null | undefined = '';
	export let mimeType: string | null | undefined = undefined;
	export let className = 'size-6';

	$: src = getMaterialIconPath(filename, mimeType);
</script>

<img
	{src}
	alt=""
	aria-hidden="true"
	draggable="false"
	class="inline-block select-none object-contain {className}"
/>
