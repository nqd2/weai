<script lang="ts">
	import { DEFAULT_PERMISSIONS } from '$lib/constants/permissions';
	import PermissionGroupSection from './PermissionGroupSection.svelte';
	import {
		PERMISSION_SECTIONS,
		fillMissingProperties,
		hasMissingPermissionProperties
	} from './permissionSections';

	interface Props {
		permissions?: Record<string, any>;
		defaultPermissions?: Record<string, any>;
	}

	let {
		permissions = $bindable({}),
		defaultPermissions = {}
	}: Props = $props();

	if (hasMissingPermissionProperties(permissions, DEFAULT_PERMISSIONS)) {
		permissions = fillMissingProperties(permissions, DEFAULT_PERMISSIONS);
	}

	$effect(() => {
		if (hasMissingPermissionProperties(permissions, DEFAULT_PERMISSIONS)) {
			permissions = fillMissingProperties(permissions, DEFAULT_PERMISSIONS);
		}
	});
</script>

<div class="space-y-2">
	{#each PERMISSION_SECTIONS as section, idx (section.groupKey)}
		{#if idx > 0}
			<hr class="border-gray-200/80 dark:border-white/[0.08]" />
		{/if}
		<PermissionGroupSection {section} bind:permissions {defaultPermissions} />
	{/each}
</div>
