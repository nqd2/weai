<script lang="ts">
	import { getContext } from 'svelte';
	import Switch from '$lib/components/common/Switch.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import { config } from '$lib/stores';
	import type { PermissionItemSpec, PermissionSectionSpec } from './permissionSections';

	interface Props {
		section: PermissionSectionSpec;
		permissions: Record<string, any>;
		defaultPermissions: Record<string, any>;
	}

	let { section, permissions = $bindable(), defaultPermissions }: Props = $props();

	const i18n: any = getContext('i18n');

	const features = $derived<Record<string, any>>($config?.features ?? {});

	function isItemVisible(item: PermissionItemSpec): boolean {
		if (item.requiresFeatures) {
			for (const flag of item.requiresFeatures) {
				if (!features?.[flag]) return false;
			}
		}
		if (item.visibleWhen) {
			return item.visibleWhen({ permissions, defaultPermissions, features });
		}
		return true;
	}

	const visibleItems = $derived(section.items.filter(isItemVisible));
</script>

<div>
	<div class="mb-2 text-sm font-normal">{$i18n.t(section.title)}</div>

	{#each visibleItems as item (item.key)}
		{@const defaultGroupObj = defaultPermissions?.[section.groupKey]}
		<div class={item.indented ? 'ml-2 flex flex-col' : 'flex w-full flex-col'}>
			{#if item.rowTooltip}
				<Tooltip
					className="my-1 flex w-full justify-between"
					content={$i18n.t(item.rowTooltip)}
					placement="top-start"
				>
					<div class="self-center text-xs font-normal">
						{$i18n.t(item.label)}
					</div>
					<Switch
						bind:state={permissions[section.groupKey][item.key]}
						ariaLabel={$i18n.t(item.label)}
					/>
				</Tooltip>
			{:else}
				<div class="my-1 flex w-full justify-between">
					<div class="self-center text-xs font-normal">
						{$i18n.t(item.label)}
					</div>
					<Switch
						bind:state={permissions[section.groupKey][item.key]}
						ariaLabel={$i18n.t(item.label)}
					/>
				</div>
			{/if}

			{#if item.children && permissions[section.groupKey][item.key]}
				<div class="ml-2 flex flex-col gap-2 pt-0.5 pb-1">
					{#each item.children as child (child.key)}
						<div class="flex w-full justify-between">
							{#if child.labelTooltip}
								<Tooltip content={$i18n.t(child.labelTooltip)}>
									<div class="self-center text-xs">
										{$i18n.t(child.label)}
									</div>
								</Tooltip>
							{:else}
								<div class="self-center text-xs">
									{$i18n.t(child.label)}
								</div>
							{/if}
							<Switch
								bind:state={permissions[section.groupKey][child.key]}
								ariaLabel={$i18n.t(child.label)}
							/>
						</div>
					{/each}
				</div>
			{:else if defaultGroupObj?.[item.key] && !permissions[section.groupKey][item.key]}
				<div class={item.children ? 'pb-0.5' : ''}>
					<div class="text-xs text-gray-500 dark:text-gray-400">
						{$i18n.t('This is a default user permission and will remain enabled.')}
					</div>
				</div>
			{/if}
		</div>
	{/each}
</div>
