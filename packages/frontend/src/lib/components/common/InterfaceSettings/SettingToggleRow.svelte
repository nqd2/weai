<script lang="ts">
	import Switch from '$lib/components/common/Switch.svelte';
	import {
		settingLabelClass,
		settingRowClass,
		settingControlClass,
		settingDescriptionClass
	} from './interfaceSettingsState';
	let {
		id,
		label,
		description,
		state = $bindable(),
		inherited = false,
		tooltip = false,
		onChange
	}: {
		id: string;
		label: string;
		description: string;
		state: boolean;
		inherited?: boolean;
		tooltip?: boolean;
		onChange: () => void;
	} = $props();
</script>

<div>
	<div class={settingRowClass}>
		<label {id} class={settingLabelClass} for={id + '-control'}>{label}</label>
		<div class={settingControlClass}>
			<Switch ariaLabelledbyId={id} bind:state {inherited} {tooltip} {onChange} />
		</div>
	</div>
	<p class={settingDescriptionClass}>{description}</p>
</div>
