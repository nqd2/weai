<script lang="ts">
	import { createEventDispatcher, onDestroy, onMount } from 'svelte';
	interface Props {
		onVisible?: ((event: CustomEvent<any>) => void) | undefined;
		children?: import('svelte').Snippet;
	}

	let { onVisible = undefined, children }: Props = $props();
	const dispatch = createEventDispatcher();

	let loaderElement: HTMLElement = $state();

	let observer;
	let intervalId;

	onMount(() => {
		observer = new IntersectionObserver(
			(entries, observer) => {
				entries.forEach((entry) => {
					if (entry.isIntersecting) {
						intervalId = setInterval(() => {
							notifyVisible();
						}, 100);
						// dispatch('visible');
						// observer.unobserve(loaderElement); // Stop observing until content is loaded
					} else {
						clearInterval(intervalId);
					}
				});
			},
			{
				root: null, // viewport
				rootMargin: '0px',
				threshold: 0.1 // When 10% of the loader is visible
			}
		);

		observer.observe(loaderElement);
	});

	onDestroy(() => {
		if (observer) {
			observer.disconnect();
		}

		if (intervalId) {
			clearInterval(intervalId);
		}
	});
	const notifyVisible = (detail?: any) => {
		if (onVisible) onVisible(new CustomEvent('visible', { detail }));
		else dispatch('visible', detail);
	};
</script>

<div bind:this={loaderElement}>
	{@render children?.()}
</div>
