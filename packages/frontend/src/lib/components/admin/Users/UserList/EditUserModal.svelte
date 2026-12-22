<script lang="ts">
	import { toast } from 'svelte-sonner';
	import dayjs from 'dayjs';
	import { createEventDispatcher } from 'svelte';
	import { onMount, getContext } from 'svelte';

	import { goto } from '$app/navigation';

	import {
		updateUserById,
		getUserGroupsById,
		revokeUserSessions,
		rotateUserAPIKeyById,
		deleteUserAPIKeyById
	} from '$lib/apis/users';
	import { getUserPlan, saveUserPlan, type Plan, type Tier } from '$lib/apis/model-routing/tiers';
	import { copyToClipboard } from '$lib/utils/clipboard';

	import Modal from '$lib/components/common/Modal.svelte';
	import ConfirmDialog from '$lib/components/common/ConfirmDialog.svelte';
	let showRevokeConfirmation = false;
	let showDeleteAPIKeyConfirmation = false;
	let showRotateAPIKeyConfirmation = false;
	let rotatedAPIKey = '';
	import localizedFormat from 'dayjs/plugin/localizedFormat';
	import XMark from '$lib/components/icons/XMark.svelte';
	import SensitiveInput from '$lib/components/common/SensitiveInput.svelte';
	import UserProfileImage from '$lib/components/chat/Settings/Account/UserProfileImage.svelte';
	import Select from '$lib/components/common/Select.svelte';

	const i18n = getContext<typeof import('$lib/i18n').default>('i18n');
	const dispatch = createEventDispatcher();
	dayjs.extend(localizedFormat);

	export let show = false;
	export let selectedUser;
	export let sessionUser;

	$: if (show && selectedUser) {
		init();
	} else {
		rotatedAPIKey = '';
	}

	const init = () => {
		rotatedAPIKey = '';
		if (selectedUser) {
			_user = {
				...selectedUser,
				password: '',
				admin_system_prompt: selectedUser.admin_system_prompt ?? ''
			};
			loadUserGroups();
			void loadPlan(selectedUser.id);
		}
	};

	let _user = {
		profile_image_url: '',
		role: 'pending',
		name: '',
		email: '',
		password: '',
		admin_system_prompt: ''
	};

	let userGroups: any[] | null = null;

	let tier: Tier = 'free';
	let monthlyLimit: number | undefined;
	let savedPlan: Plan | null = null;
	let planError = '';
	let savingPlan = false;

	$: if (tier === 'plus' && (monthlyLimit === undefined || monthlyLimit === null)) {
		monthlyLimit = 1000;
	}

	async function loadPlan(userId: string) {
		savedPlan = null;
		planError = '';
		try {
			const plan = await getUserPlan(localStorage.token, userId);
			if (!show || selectedUser.id !== userId) return;
			savedPlan = plan;
			tier = plan.tier;
			monthlyLimit = plan.monthly_request_limit ?? undefined;
		} catch {
			if (show && selectedUser.id === userId) planError = $i18n.t('Could not load the user plan');
		}
	}

	async function savePlan(notify = true): Promise<boolean> {
		if (!savedPlan || savingPlan) return true;
		const parsedLimit = Number(monthlyLimit);
		if (
			tier === 'plus' &&
			(!monthlyLimit ||
				!Number.isInteger(parsedLimit) ||
				parsedLimit > 2_147_483_647 ||
				parsedLimit < 1)
		) {
			planError = $i18n.t('Enter a positive whole-number monthly request limit');
			return false;
		}
		const userId = selectedUser.id;
		savingPlan = true;
		planError = '';
		try {
			const plan = await saveUserPlan(localStorage.token, userId, {
				tier,
				monthly_request_limit: tier === 'plus' ? parsedLimit : null
			});
			if (show && selectedUser.id === userId) savedPlan = plan;
			if (notify) {
				dispatch('save');
				toast.success($i18n.t('User plan saved'));
			}
			return true;
		} catch {
			if (show && selectedUser.id === userId) planError = $i18n.t('Could not save the user plan');
			return false;
		} finally {
			savingPlan = false;
		}
	}

	const submitHandler = async () => {
		if (
			savedPlan &&
			(tier !== savedPlan.tier ||
				(tier === 'plus' && Number(monthlyLimit) !== savedPlan.monthly_request_limit))
		) {
			const planSaved = await savePlan(false);
			if (!planSaved) return;
		}

		const res = await updateUserById(localStorage.token, selectedUser.id, _user).catch((error) => {
			toast.error(`${error}`);
		});

		if (res) {
			dispatch('save');
			show = false;
		}
	};

	const loadUserGroups = async () => {
		if (!selectedUser?.id) return;
		userGroups = null;

		userGroups = await getUserGroupsById(localStorage.token, selectedUser.id).catch((error) => {
			toast.error(`${error}`);
			return null;
		});
	};
</script>

<ConfirmDialog
	bind:show={showRotateAPIKeyConfirmation}
	title={$i18n.t('Rotate API Key?')}
	message={$i18n.t(
		'This will replace the current API key. Integrations using the old key will stop working.'
	)}
	confirmLabel={$i18n.t('Rotate')}
	on:confirm={async () => {
		const target = _user;
		try {
			const key = await rotateUserAPIKeyById(localStorage.token, selectedUser.id);
			if (show && target === _user) rotatedAPIKey = key;
			toast.success($i18n.t('API Key created.'));
		} catch (error) {
			toast.error(error instanceof Error ? error.message : String(error));
		}
	}}
/>

<ConfirmDialog
	bind:show={showDeleteAPIKeyConfirmation}
	title={$i18n.t('Delete API Key?')}
	message={$i18n.t('This will revoke the current API key.')}
	confirmLabel={$i18n.t('Delete')}
	on:confirm={async () => {
		const target = _user;
		try {
			await deleteUserAPIKeyById(localStorage.token, selectedUser.id);
			if (target === _user) rotatedAPIKey = '';
			toast.success($i18n.t('API Key deleted.'));
		} catch (error) {
			toast.error(error instanceof Error ? error.message : String(error));
		}
	}}
/>

<ConfirmDialog
	bind:show={showRevokeConfirmation}
	title={$i18n.t('Sign out all devices?')}
	message={$i18n.t('This user will need to sign in again on every device. API keys remain active.')}
	on:confirm={async () => {
		try {
			await revokeUserSessions(localStorage.token, selectedUser.id);
			toast.success($i18n.t('All sessions revoked'));
		} catch (error) {
			toast.error(error instanceof Error ? error.message : String(error));
		}
	}}
/>

<Modal ariaLabel={$i18n.t('Edit User')} size="sm" bind:show>
	<div>
		<div class=" flex justify-between dark:text-gray-300 px-4 pt-3 pb-1">
			<div class=" text-sm font-medium self-center">{$i18n.t('Edit User')}</div>
			<button
				class="self-center rounded-lg py-1 text-gray-500 transition hover:text-gray-700 dark:text-gray-400 dark:hover:text-gray-200 px-0"
				aria-label={$i18n.t('Close')}
				on:click={() => {
					show = false;
				}}
			>
				<XMark className={'size-4'} />
			</button>
		</div>

		<div class="flex flex-col md:flex-row w-full md:space-x-4 dark:text-gray-200">
			<div class=" flex flex-col w-full sm:flex-row sm:justify-center sm:space-x-6">
				<form
					class="flex flex-col w-full"
					on:submit|preventDefault={() => {
						submitHandler();
					}}
				>
					<div class=" px-5 pt-3 pb-5 w-full">
						<div class="flex self-center w-full">
							<div class=" self-start h-full mr-6">
								<UserProfileImage
									imageClassName="size-14"
									bind:profileImageUrl={_user.profile_image_url}
									user={_user}
								/>
							</div>

							<div class=" flex-1 min-w-0">
								<div class="overflow-hidden w-ful mb-2">
									<div class=" self-center capitalize font-normal truncate">
										{selectedUser.name}
									</div>

									<div class="text-xs text-gray-500">
										{$i18n.t('Created at')}
										{dayjs(selectedUser.created_at * 1000)
											.locale($i18n.language)
											.format('LL')}
									</div>
								</div>

								<div class="flex flex-col space-y-2.5">
									{#if (userGroups ?? []).length > 0}
										<div class="flex flex-col w-full text-sm">
											<div class="mb-1 text-xs font-medium text-gray-600 dark:text-gray-400">{$i18n.t('User Groups')}</div>

											<div class="flex flex-wrap gap-1 my-0.5 -mx-1">
												{#each userGroups as userGroup}
													<span
														class="px-2 py-0.5 rounded-xl bg-gray-100 dark:bg-gray-850 text-xs"
													>
														<a
															href={'/admin/users/groups?id=' + userGroup.id}
															on:click|preventDefault={() =>
																goto('/admin/users/groups?id=' + userGroup.id)}
														>
															{userGroup.name}
														</a>
													</span>
												{/each}
											</div>
										</div>
									{/if}

									<div class="flex flex-col w-full">
										<div class="mb-1 text-xs font-medium text-gray-600 dark:text-gray-400">{$i18n.t('Role')}</div>

										<div class="flex-1">
											<Select
												bind:value={_user.role}
												ariaLabel={$i18n.t('Role')}
												disabled={_user.id == sessionUser.id}
												required
												items={[
													{ value: 'admin', label: $i18n.t('Admin') },
													{ value: 'user', label: $i18n.t('User') },
													{ value: 'pending', label: $i18n.t('Pending') }
												]}
												triggerClass="flex w-full items-center justify-between gap-2 rounded-xl border border-gray-200 bg-gray-50/70 px-3 py-1.5 text-sm text-gray-900 outline-hidden transition hover:bg-gray-100/70 focus:border-gray-400 disabled:cursor-not-allowed disabled:opacity-60 dark:border-gray-800 dark:bg-gray-850 dark:text-gray-100 dark:hover:bg-gray-800/70 dark:focus:border-gray-600"
											/>
										</div>
									</div>

									{#if savedPlan}
										<div class="flex flex-col w-full">
											<div class="mb-1 text-xs font-medium text-gray-600 dark:text-gray-400">{$i18n.t('Tier')}</div>

											<div class="flex-1">
												<Select
													ariaLabel={$i18n.t('WeAI plan')}
													bind:value={tier}
													disabled={savingPlan}
													items={[
														{ value: 'free', label: $i18n.t('Free') },
														{ value: 'plus', label: $i18n.t('Plus') }
													]}
													triggerClass="flex w-full items-center justify-between gap-2 rounded-xl border border-gray-200 bg-gray-50/70 px-3 py-1.5 text-sm text-gray-900 outline-hidden transition hover:bg-gray-100/70 focus:border-gray-400 disabled:cursor-not-allowed disabled:opacity-60 dark:border-gray-800 dark:bg-gray-850 dark:text-gray-100 dark:hover:bg-gray-800/70 dark:focus:border-gray-600"
												/>
											</div>
										</div>

										{#if tier === 'plus'}
											<div class="flex flex-col w-full">
												<div class="mb-1 text-xs font-medium text-gray-600 dark:text-gray-400">
													{$i18n.t('Monthly LLM request limit')}
												</div>
												<div class="flex-1">
													<input
														class="w-full rounded-xl border border-gray-200 bg-gray-50/70 px-3 py-1.5 text-sm text-gray-900 outline-hidden transition focus:border-gray-400 disabled:opacity-60 dark:border-gray-800 dark:bg-gray-850 dark:text-gray-100 dark:focus:border-gray-600"
														aria-label={$i18n.t('Monthly LLM request limit')}
														type="number"
														min="1"
														max="2147483647"
														bind:value={monthlyLimit}
														disabled={savingPlan}
													/>
												</div>
											</div>
										{/if}
									{/if}
									{#if planError}
										<p class="text-xs text-red-600 dark:text-red-400" role="alert">{planError}</p>
									{/if}

									<div class="flex flex-col w-full">
										<div class="mb-1 text-xs font-medium text-gray-600 dark:text-gray-400">{$i18n.t('Name')}</div>

										<div class="flex-1">
											<input
												class="w-full rounded-xl border border-gray-200 bg-gray-50/70 px-3 py-1.5 text-sm text-gray-900 outline-hidden transition focus:border-gray-400 dark:border-gray-800 dark:bg-gray-850 dark:text-gray-100 dark:focus:border-gray-600"
												type="text"
												bind:value={_user.name}
												aria-label={$i18n.t('Name')}
												placeholder={$i18n.t('Enter Your Name')}
												autocomplete="off"
												required
											/>
										</div>
									</div>

									<div class="flex flex-col w-full">
										<div class="mb-1 text-xs font-medium text-gray-600 dark:text-gray-400">{$i18n.t('Email')}</div>

										<div class="flex-1">
											<input
												class="w-full rounded-xl border border-gray-200 bg-gray-50/70 px-3 py-1.5 text-sm text-gray-900 outline-hidden transition focus:border-gray-400 disabled:text-gray-500 dark:border-gray-800 dark:bg-gray-850 dark:text-gray-100 dark:focus:border-gray-600 dark:disabled:text-gray-500"
												type="email"
												bind:value={_user.email}
												aria-label={$i18n.t('Email')}
												placeholder={$i18n.t('Enter Your Email')}
												autocomplete="off"
												required
											/>
										</div>
									</div>

									{#if _user?.oauth}
										<div class="flex flex-col w-full">
											<div class="mb-1 text-xs font-medium text-gray-600 dark:text-gray-400">{$i18n.t('OAuth ID')}</div>

											<div class="flex-1 text-sm break-all mb-1 flex flex-col space-y-1">
												{#each Object.keys(_user.oauth) as key}
													<div>
														<span class="text-gray-500">{key}</span>
														<span class="">{_user.oauth[key]?.sub}</span>
													</div>
												{/each}
											</div>
										</div>
									{/if}

									<div class="flex flex-col w-full">
										<label
											for="edit-user-admin-system-prompt"
											class="mb-1 text-xs font-medium text-gray-600 dark:text-gray-400"
										>
											{$i18n.t('Admin System Prompt (Hidden from user)')}
										</label>

										<div class="flex-1">
											<textarea
												id="edit-user-admin-system-prompt"
												class="w-full rounded-xl border border-gray-200 bg-white px-3 py-2 text-sm text-gray-900 outline-hidden transition focus:border-blue-500 resize-y dark:border-white/[0.08] dark:bg-white/[0.03] dark:text-gray-100 dark:focus:border-blue-400"
												rows="4"
												bind:value={_user.admin_system_prompt}
												aria-label={$i18n.t('Admin System Prompt (Hidden from user)')}
												placeholder={$i18n.t('Optional mandatory instructions for this user...')}
											></textarea>
											<p class="mt-1 text-[11px] text-gray-500 dark:text-gray-400">
												{$i18n.t(
													'Applied after platform rules and hidden from this user. Cannot be overridden by user messages or custom prompts.'
												)}
											</p>
										</div>
									</div>

									<div class="flex flex-col w-full">
										<div class="mb-1 text-xs font-medium text-gray-600 dark:text-gray-400">{$i18n.t('New Password')}</div>

										<div class="flex-1 rounded-xl border border-gray-200 bg-gray-50/70 px-3 py-1.5 transition focus-within:border-gray-400 dark:border-gray-800 dark:bg-gray-850 dark:focus-within:border-gray-600">
											<SensitiveInput
												class="w-full text-sm bg-transparent outline-hidden"
												type="password"
												aria-label={$i18n.t('New Password')}
												placeholder={$i18n.t('Enter New Password')}
												bind:value={_user.password}
												autocomplete="new-password"
												required={false}
											/>
										</div>
									</div>
									<div class="flex items-center justify-between w-full">
										<div class="text-xs text-gray-500">{$i18n.t('API Key')}</div>
										<div class="flex items-center gap-3">
											<button
												type="button"
												class="text-xs text-gray-500 transition-colors hover:text-gray-700 disabled:opacity-50 dark:text-gray-400 dark:hover:text-gray-200"
												on:click={() => {
													showRotateAPIKeyConfirmation = true;
												}}>{$i18n.t('Rotate')}</button
											>
											<button
												type="button"
												class="text-xs text-gray-500 transition-colors hover:text-gray-700 disabled:opacity-50 dark:text-gray-400 dark:hover:text-gray-200"
												on:click={() => {
													showDeleteAPIKeyConfirmation = true;
												}}>{$i18n.t('Delete')}</button
											>
										</div>
									</div>
									{#if rotatedAPIKey}
										<div class="space-y-1.5">
											<div class="flex items-center gap-2">
												<SensitiveInput
													variant="settings"
													placeholder={$i18n.t('API Key')}
													value={rotatedAPIKey}
													readOnly={true}
												/>
												<button
													type="button"
													class="shrink-0 text-xs text-gray-500 hover:text-gray-700 dark:hover:text-gray-200"
													aria-label={$i18n.t('Copy API Key')}
													on:click={async () => {
														if (await copyToClipboard(rotatedAPIKey))
															toast.success($i18n.t('Copied to clipboard'));
													}}>{$i18n.t('Copy')}</button
												>
											</div>
											<p class="text-xs text-gray-500">
												{$i18n.t(
													'Copy this key now. It will not be shown here again after you close this dialog.'
												)}
											</p>
										</div>
									{/if}
								</div>
							</div>
						</div>

						<div class="flex justify-between pt-3 text-sm font-normal">
							<button
								type="button"
								class="text-sm text-gray-500 transition-colors hover:text-gray-700 dark:text-gray-400 dark:hover:text-gray-200"
								on:click={() => {
									showRevokeConfirmation = true;
								}}>{$i18n.t('Sign out all devices')}</button
							>
							<button
								class="flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg bg-gray-900 px-2.5 text-xs font-normal text-white transition hover:bg-black disabled:opacity-60 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white"
								type="submit"
							>
								{$i18n.t('Save')}
							</button>
						</div>
					</div>
				</form>
			</div>
		</div>
	</div>
</Modal>

<style>
	input::-webkit-outer-spin-button,
	input::-webkit-inner-spin-button {
		/* display: none; <- Crashes Chrome on hover */
		-webkit-appearance: none;
		margin: 0; /* <-- Apparently some margin are still there even though it's hidden */
	}
</style>
