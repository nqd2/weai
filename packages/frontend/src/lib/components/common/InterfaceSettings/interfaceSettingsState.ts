export const hasSettingPath = (source: Record<string, any>, path: string) => {
	let current: any = source;
	for (const part of path.split('.')) {
		if (
			!current ||
			typeof current !== 'object' ||
			!Object.prototype.hasOwnProperty.call(current, part)
		) {
			return false;
		}
		current = current[part];
	}
	return true;
};

export const settingPathByState: Record<string, string> = {
	titleAutoGenerate: 'title.auto'
};

export const settingRowClass = 'group/setting-row flex items-center justify-between gap-2.5';
export const settingLabelClass =
	'min-w-0 text-xs text-gray-600 group-has-[button[id$=-control]:enabled]/setting-row:cursor-pointer group-has-[button[id$=-control]:disabled]/setting-row:cursor-not-allowed transition-colors duration-150 group-hover/setting-row:text-gray-900 group-focus-within/setting-row:text-gray-900 dark:text-gray-400 dark:group-hover/setting-row:text-white dark:group-focus-within/setting-row:text-white';
export const settingControlClass = 'flex shrink-0 items-center justify-end gap-1.5';
export const sectionHeadingClass = 'mt-4 text-xs text-gray-600 dark:text-gray-500';
export const firstSectionHeadingClass = 'text-xs text-gray-600 dark:text-gray-500';
export const settingDescriptionClass = 'mt-1.5 text-[0.6875rem] text-gray-600 dark:text-gray-500';
export const actionButtonClass =
	'text-xs text-gray-600 transition-colors hover:text-gray-900 dark:text-gray-400 dark:hover:text-white';
