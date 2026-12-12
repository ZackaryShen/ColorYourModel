import { beforeEach, expect, it, vi } from "vitest";
import { invoke } from "@tauri-apps/api/core";
import { captureAssemblyReference, captureReference } from "./referenceBinding";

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

it("keeps registration transforms bound to the editable face ranges and revision", async () => {
  const authoredAssembly = [
    { objectId: 12, firstFace: 0, endFace: 1, toAssembly: [1, 0, 0, 0, 1, 0, 0, 0, 1, -36, -1, 0] },
    { objectId: 14, firstFace: 1, endFace: 2, toAssembly: [1, 0, 0, 0, 1, 0, 0, 0, 1, 6, -1, 0] },
  ];
  const mesh = { tabId: 7, faceCount: 2, details: { revision: 32, hiddenLabels: [], authoredAssembly } };
  vi.mocked(invoke).mockResolvedValue(mesh);
  await expect(captureReference(7)).resolves.toEqual({ mesh, revision: 32, hidden: [], authoredAssembly });
});

it("requires the native reply to confirm the requested object space and exact editable face count", async () => {
  const mesh = { tabId: 7, faceCount: 2, details: { revision: 31, editableFaces: 2 } };
  vi.mocked(invoke).mockResolvedValueOnce(mesh)
    .mockResolvedValueOnce({ ...mesh, faceCount: 3, details: { ...mesh.details, originalObjects: true } })
    .mockResolvedValueOnce({ ...mesh, details: { ...mesh.details, originalObjects: true } });
  await expect(captureAssemblyReference(7, 31, 2, true)).rejects.toThrow();
  await expect(captureAssemblyReference(7, 31, 2, true)).rejects.toThrow();
  await expect(captureAssemblyReference(7, 31, 2, true)).resolves.toMatchObject({ faceCount: 2 });
  expect(invoke).toHaveBeenCalledWith("reference_assembly", { tabId: 7, revision: 31, originalObjects: true });
});
