export type ChatRequestToolServer = {
  id?: string | number;
  url?: string;
  [key: string]: any;
};

export type ChatRequestToolRoutingDependencies = {
  selectedToolIds: string[];
  selectedSkillIds: string[];
  enableToolServers?: boolean;
  enableTools?: boolean;
  toolServers?: ChatRequestToolServer[] | null;
};

/** Resolves selected tools, skills and tool server routes for one chat request. */
export const buildChatRequestToolRouting = ({
  selectedToolIds,
  selectedSkillIds,
  enableToolServers,
  enableTools,
  toolServers,
}: ChatRequestToolRoutingDependencies) => {
  const toolIds: string[] = [];
  const toolServerIds: Array<string | number> = [];

  for (const toolId of selectedToolIds) {
    if (toolId.startsWith('direct_server:')) {
      const serverId = toolId.replace('direct_server:', '');
      const numericServerId = parseInt(serverId);
      toolServerIds.push(!isNaN(numericServerId) ? numericServerId : serverId);
    } else {
      toolIds.push(toolId);
    }
  }

  const resolvedToolServers = enableToolServers
    ? (toolServers ?? []).filter(
        (server, index) =>
          toolServerIds.includes(index) || toolServerIds.includes(server?.id),
      )
    : [];

  return {
    toolIds: toolIds.filter((id) =>
      id.startsWith('server:') ? enableToolServers : enableTools,
    ),
    skillIds: selectedSkillIds.length > 0 ? [...selectedSkillIds] : undefined,
    toolServers: resolvedToolServers,
  };
};
