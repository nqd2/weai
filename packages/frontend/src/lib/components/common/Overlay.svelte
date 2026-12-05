<script>
	import { fade } from 'svelte/transition';
	import Spinner from './Spinner.svelte';

	export let show = false;
	export let content = '';

	export let opacity = 1;
</script>

<div class="relative">
	{#if show}
		<div class="absolute w-full h-full flex" transition:fade={{ duration: 150 }}>
			<div
				class="absolute rounded-sm"
				style="inset: -10px; opacity: {opacity}; backdrop-filter: blur(5px);"
			></div>

			<div class="flex w-full flex-col justify-center">
				<div class=" py-3">
					<Spinner variant="brand" />
				</div>

				{#if content !== ''}
					<div class="text-center text-gray-100 text-xs font-normal z-50">
						{content}
					</div>
				{/if}
			</div>
		</div>
	{/if}

	<slot />
</div>
