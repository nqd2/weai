import { describe, expect, it } from 'vitest';
import { buildChatRequestToolRouting } from './chatRequestToolRouting';

const createInput = (overrides: Record<string, any> = {}) => ({
  selectedToolIds: [
    'browser',
    'server:internal',
    'direct_server:2',
    'direct_server:internal',
  ],
  selectedSkillIds: ['skill-a'],
  enableToolServers: true,
  enableTools: true,
  toolServers: [
    { id: 'internal' },
    { id: 'other' },
    { id: 'third' },
  ],
  ...overrides,
});

describe('buildChatRequestToolRouting', () => {
  it('partitions direct server selections and builds enabled routes', () => {
    const input = createInput();
    const routing = buildChatRequestToolRouting(input);

    expect(routing).toEqual({
      toolIds: ['browser', 'server:internal'],
      skillIds: ['skill-a'],
      toolServers: [
        { id: 'internal' },
        { id: 'third' },
      ],
    });
    expect(routing.skillIds).not.toBe(input.selectedSkillIds);
  });

  it('filters tools according to feature flags', () => {
    const routing = buildChatRequestToolRouting(
      createInput({ enableToolServers: false }),
    );

    expect(routing.toolIds).toEqual(['browser']);
    expect(routing.skillIds).toEqual(['skill-a']);
    expect(routing.toolServers).toEqual([]);
  });
});
