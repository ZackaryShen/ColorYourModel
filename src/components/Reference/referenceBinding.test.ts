import { beforeEach, expect, it, vi } from "vitest";
import { invoke } from "@tauri-apps/api/core";
import { captureReference } from "./referenceBinding";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn() }));
beforeEach(() => vi.mocked(invoke).mockReset());

it("uses the native mesh, revision and hidden labels returned together", async () => {
  const mesh = { tabId: 7, faceCount: 2, details: { revision: 31, hiddenLabels: [4] } };
  vi.mocked(invoke).mockResolvedValue(mesh);
  await expect(captureReference(7)).resolves.toEqual({ mesh, revision: 31, hidden: [4] });
  expect(invoke).toHaveBeenCalledWith("begin_reference", { tabId: 7 });
});

it("rejects obsolete numeric bindings and responses for another plate", async () => {
  vi.mocked(invoke).mockResolvedValueOnce(31)
    .mockResolvedValueOnce({ tabId: 8, details: { revision: 31, hiddenLabels: [] } });
  await expect(captureReference(7)).rejects.toThrow();
  await expect(captureReference(7)).rejects.toThrow();
});
