import { describe, expect, it, vi } from "vitest";
import type { ChatResourceManifestDependencies } from "./chatResourceManifest";
import {
  buildChatRequestFiles,
  hasDriveFileAttachment,
  resolveGoogleDriveMcpToolIds,
} from "./chatResourceManifest";

type Dependencies = ChatResourceManifestDependencies;

const createHarness = (overrides: Partial<Dependencies> = {}) => {
  const cloneTrackedFiles = vi.fn((files: Dependencies["chatFiles"]) =>
    structuredClone(files),
  );
  const dependencies: Dependencies = {
    chatFiles: [],
    messages: [],
    userFiles: [],
    cloneTrackedFiles,
    isRasterImageContentType: (contentType) =>
      contentType?.startsWith("image/") ?? false,
    equal: (left, right) => JSON.stringify(left) === JSON.stringify(right),
    ...overrides,
  };
  return { result: buildChatRequestFiles(dependencies), cloneTrackedFiles };
};

describe("chat resource manifest preparation", () => {
  it("deduplicates an uploaded file when UI metadata changes on Continue", () => {
    const tracked = { id: "upload", type: "file", name: "M.xlsx", status: "uploaded" };
    const current = { ...tracked, itemId: "ui-item", file: { id: "upload" } };
    const { result } = createHarness({
      chatFiles: [tracked], messages: [{ files: [current] }], userFiles: [current],
    });
    expect(result.files).toHaveLength(1);
    expect(result.files[0].id).toBe("upload");
  });

  it("keeps only history-referenced chat files and excludes image-only attachments", () => {
    const doc = { id: "doc-1", type: "doc", name: "project brief" };
    const note = { id: "note-1", type: "note", name: "meeting notes" };
    const stale = { id: "stale-1", type: "doc", name: "removed file" };
    const currentUserDoc = { id: "doc-1", type: "doc", name: "project brief" };
    const text = { id: "text-1", type: "text", name: "readme.txt" };
    const pdf = { id: "pdf-1", type: "file", content_type: "application/pdf" };
    const image = { id: "image-1", type: "image", content_type: "image/png" };
    const rasterFile = {
      id: "image-2",
      type: "file",
      content_type: "image/jpeg",
    };
    const cloneTrackedFiles = vi.fn((files: Dependencies["chatFiles"]) =>
      structuredClone(files),
    );
    const dependencies: Dependencies = {
      chatFiles: [doc, note, stale],
      messages: [{ files: [{ id: "doc-1" }] }, { files: [{ id: "note-1" }] }],
      userFiles: [currentUserDoc, text, pdf, image, rasterFile],
      cloneTrackedFiles,
      isRasterImageContentType: (contentType) =>
        contentType?.startsWith("image/") ?? false,
      equal: (left, right) => JSON.stringify(left) === JSON.stringify(right),
    };

    const result = buildChatRequestFiles(dependencies);

    expect(result.chatFiles).toEqual([doc, note]);
    expect(result.files).toEqual([doc, note, text, pdf]);
    expect(result.files[0]).not.toBe(doc);
    expect(cloneTrackedFiles).toHaveBeenCalledWith([doc, note]);
  });

  it("preserves distinct references while deduplicating equal file entries", () => {
    const trackedFile = { id: "same-id", type: "doc", name: "file" };
    const userFile = { id: "same-id", type: "doc", name: "file" };
    const { result } = createHarness({
      chatFiles: [trackedFile],
      messages: [{ files: [{ id: "same-id" }] }],
      userFiles: [userFile],
    });

    expect(result.files).toEqual([trackedFile]);
  });

  it("retains and deduplicates Google Drive file references without downloading them", () => {
    const driveRef = {
      id: "1p4lRFTeMT90761irTTmfWJRaHBI1tpoMZ1Yyp525ALY",
      drive_file_id: "1p4lRFTeMT90761irTTmfWJRaHBI1tpoMZ1Yyp525ALY",
      type: "drive_file",
      name: "[BK Fintech] Nhân sự 2026",
      mime_type: "application/vnd.google-apps.spreadsheet",
    };
    const duplicate = { ...driveRef, url: "https://docs.google.com/spreadsheets/d/1p4lRFTeMT90761irTTmfWJRaHBI1tpoMZ1Yyp525ALY/edit" };
    const { result } = createHarness({
      chatFiles: [driveRef],
      messages: [{ files: [driveRef] }],
      userFiles: [duplicate],
    });

    expect(result.files).toHaveLength(1);
    expect(result.files[0].drive_file_id).toBe("1p4lRFTeMT90761irTTmfWJRaHBI1tpoMZ1Yyp525ALY");
  });

  it("detects drive_file attachments in chat history and resolves authenticated Google Drive MCP tools", () => {
    expect(hasDriveFileAttachment([], {})).toBe(false);
    expect(
      hasDriveFileAttachment([], {
        m1: { files: [{ type: "drive_file", id: "1VQE5Bbwqdw8xyYBXDbkUBuaaq5CiyYmhT9tfSY_x6P0" }] },
      }),
    ).toBe(true);
    expect(
      hasDriveFileAttachment([{ type: "drive_file", id: "1VQE5Bbwqdw8xyYBXDbkUBuaaq5CiyYmhT9tfSY_x6P0" }], {}),
    ).toBe(true);

    expect(
      resolveGoogleDriveMcpToolIds([
        { id: "server:mcp:google-drive", name: "Google Drive", authenticated: true },
        { id: "server:mcp:drive-unauth", name: "Drive Unauth", authenticated: false },
        { id: "server:mcp:github", name: "GitHub", authenticated: true },
        { id: "builtin:drive", name: "Drive Local", authenticated: true },
      ]),
    ).toEqual(["server:mcp:google-drive"]);
  });
});
