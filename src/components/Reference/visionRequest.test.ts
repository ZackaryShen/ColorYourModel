import { expect, it, vi } from "vitest";
import { invoke } from "@tauri-apps/api/core";
import { VisionRequest } from "./visionRequest";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn(async () => {}) }));

it("scopes stops to an action and ignores another window or a late completion", () => {
  const config = { endpoint: "", model: "model", apiKey: "" };
  const first = new VisionRequest(), peer = new VisionRequest();
  const a = first.start(config), b = peer.start(config);
  const retry = first.start(config);
  expect(config).not.toHaveProperty("requestId");
  expect(new Set([a.requestId, retry.requestId, b.requestId]).size).toBe(3);
  first.finish(a);
  expect(first.running).toBe(true);
  first.stop();
  first.stop();
  expect(peer.running).toBe(true);
  peer.finish(b);
  peer.stop();
  expect(vi.mocked(invoke).mock.calls).toEqual([
    ["cancel_reference_vision", { requestId: a.requestId }],
    ["cancel_reference_vision", { requestId: retry.requestId }],
  ]);
});

it("never persists a verification that finished after the user stopped the probe", async () => {
  const { probeVision, wasVisionVerified } = await import("./vision");
  const { saveProvider } = await import("./visionProviders");
  const cfg = {endpoint:"https://test.example/v1",model:"delayed",apiKey:"example"};
  const scope = new VisionRequest();
  let complete!: (yes:boolean) => void;
  vi.mocked(invoke).mockImplementationOnce(() => new Promise<boolean>((resolve) => {complete=resolve;}));
  const pending = probeVision(scope.start(cfg));
  scope.stop();
  complete(true);
  await pending;
  expect(wasVisionVerified(cfg)).toBe(false);
  await saveProvider("custom", cfg);
  expect(invoke).toHaveBeenLastCalledWith("save_vision_credential", expect.objectContaining({
    credential: { apiKey: "example", verifiedModel: null },
  }));
});
