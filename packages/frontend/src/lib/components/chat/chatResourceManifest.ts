export type ChatResourceManifestFile = {
  id?: string;
  type?: string;
  content_type?: string;
  [key: string]: any;
};

export type ChatResourceManifestDependencies = {
  chatFiles: ChatResourceManifestFile[];
  messages: Array<{ files?: ChatResourceManifestFile[] | null }>;
  userFiles: ChatResourceManifestFile[];
  cloneTrackedFiles: (
    files: ChatResourceManifestFile[],
  ) => ChatResourceManifestFile[];
  isRasterImageContentType: (contentType?: string) => boolean;
  equal: (
    left: ChatResourceManifestFile,
    right: ChatResourceManifestFile,
  ) => boolean;
};

/** Builds model-visible file references from retained chat scope and the current user turn. */
export const buildChatRequestFiles = ({
  chatFiles,
  messages,
  userFiles,
  cloneTrackedFiles,
  isRasterImageContentType,
  equal,
}: ChatResourceManifestDependencies) => {
  const referencedMessageFiles = messages
    .filter((message) => message.files)
    .flatMap((message) => message.files ?? []);
  const retainedChatFiles = chatFiles.filter((item) =>
    referencedMessageFiles.some((messageFile) => messageFile.id === item.id),
  );
  const files = cloneTrackedFiles(retainedChatFiles);
  files.push(
    ...userFiles.filter(
      (item) =>
        ["doc", "text", "note", "chat", "collection", "folder", "drive_file"].includes(
          item.type ?? "",
        ) ||
        (item.type === "file" && !isRasterImageContentType(item.content_type)),
    ),
  );

  return {
    chatFiles: retainedChatFiles,
    files: files.filter(
      (item, index, allFiles) =>
        allFiles.findIndex((candidate) =>
          (item.type === "file" && candidate.type === "file" && item.id && candidate.id === item.id) ||
          (item.type === "drive_file" &&
            candidate.type === "drive_file" &&
            (item.drive_file_id || item.id) &&
            (candidate.drive_file_id || candidate.id) === (item.drive_file_id || item.id)) ||
          equal(candidate, item),
        ) === index,
    ),
  };
};

/** Returns true when a loaded chat or any of its messages contains a Google Drive file reference. */
export const hasDriveFileAttachment = (
  chatFiles: ChatResourceManifestFile[] = [],
  messages: Record<string, { files?: ChatResourceManifestFile[] | null }> | null | undefined = {},
): boolean => {
  if ((chatFiles ?? []).some((item) => item?.type === "drive_file")) {
    return true;
  }
  for (const message of Object.values(messages ?? {})) {
    if ((message?.files ?? []).some((item) => item?.type === "drive_file")) {
      return true;
    }
  }
  return false;
};

/** Finds authenticated Google Drive MCP tool IDs from the loaded tool catalog. */
export const resolveGoogleDriveMcpToolIds = (
  availableTools: Array<{ id?: string; name?: string; authenticated?: boolean }> = [],
): string[] => {
  return (availableTools ?? [])
    .filter((tool) => {
      const id = String(tool?.id ?? "");
      if (!id.startsWith("server:mcp:") || tool?.authenticated === false) {
        return false;
      }
      return id === "server:mcp:google-drive" && tool.authenticated === true;
    })
    .map((tool) => String(tool.id));
};
