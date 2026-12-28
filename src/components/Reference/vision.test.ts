import { describe, expect, it, vi } from "vitest";
import { refineVisionOutlines } from "./localPatches";
import { invoke } from "@tauri-apps/api/core";
import {
  analyzeVision,
  extractLocalPatches,
  isVisionConfigReady,
  isAstraConfig,
  loadVisionConfig,
  rememberVisionConfig,
  wasVisionVerified,
  parseVisionAnalysis,
  probeVision,
} from "./vision";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn() }));
const config = {
  endpoint: "http://localhost:1234/v1",
  model: "vision-model",
  apiKey: "",
};
const triangle = [
  [0.2, 0.2],
  [0.3, 0.22],
  [0.24, 0.32],
];
const patch = {
  side: "right",
  contour: triangle,
  referenceAnchor: [0.22, 0.25],
  targetAnchor: null,
  reason: "Point to the right eye.",
};
const response = { patches: [patch], message: "One side is visible." };
describe("vision adapter", () => {
  it("treats Astra as a local CLI profile and keeps endpoint validation for HTTP profiles", () => {
    expect(isAstraConfig({ providerType: "astra", endpoint: "", model: "gpt-6.3-astra", apiKey: "" })).toBe(true);
    expect(isVisionConfigReady({ providerType: "astra", endpoint: "", model: "gpt-6.3-astra", apiKey: "" })).toBe(true);
    expect(isVisionConfigReady({ providerType: "openai-compatible", endpoint: "", model: "vision", apiKey: "" })).toBe(false);
  });
  it("restores only non-secret fields from storage and rechecks changed configurations", async () => {
    const selected = {
      ...config,
      model: "remember-model",
      apiKey: "session-only-test-string",
    };
    rememberVisionConfig(selected);
    expect(loadVisionConfig()).toEqual(selected);
    const persisted = localStorage.getItem("cym-reference-provider");
    expect(persisted).toContain("remember-model");
    expect(persisted).not.toContain(selected.apiKey);
    vi.mocked(invoke).mockResolvedValueOnce(true);
    expect(await probeVision(selected)).toBe(true);
    expect(wasVisionVerified(selected)).toBe(true);
    expect(wasVisionVerified({ ...selected, model: "other" })).toBe(false);
    expect(wasVisionVerified({ ...selected, apiKey: "other" })).toBe(false);
  });
  it("retains one usable contour and allows an unresolved target anchor", () => {
    expect(parseVisionAnalysis(response)).toEqual(response);
  });
  it("never stores credentials embedded in a provider URL", () => {
    for (const endpoint of [
      "https://user:pass@example.org/v1",
      "https://example.org/v1?key=private",
      "https://example.org/v1#private",
    ]) {
      rememberVisionConfig({ ...config, endpoint });
      expect(localStorage.getItem("cym-reference-provider")).toBeNull();
    }
  });
  it("a late successful probe cannot replace a newer failed check", async () => {
    const selected = { ...config, model: "epoch-model" };
    let complete: (ok: boolean) => void = () => {};
    vi.mocked(invoke)
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            complete = resolve as (ok: boolean) => void;
          }),
      )
      .mockResolvedValueOnce(false);
    const first = probeVision(selected);
    await probeVision(selected);
    complete(true);
    await first;
    expect(wasVisionVerified(selected)).toBe(false);
  });
  it("keeps a known eye opening inside the patch when the provider distinguishes it", () => {
    const innerContour = [
      [0.23, 0.235],
      [0.245, 0.24],
      [0.235, 0.255],
    ];
    const result = parseVisionAnalysis({
      ...response,
      patches: [{ ...patch, innerContour }],
    });
    expect(result.patches[0].innerContour).toEqual(innerContour);
    expect(() =>
      parseVisionAnalysis({
        ...response,
        patches: [
          {
            ...patch,
            innerContour: [
              [0.8, 0.8],
              [0.9, 0.8],
              [0.8, 0.9],
            ],
          },
        ],
      }),
    ).toThrow();
  });
  it("rejects unbounded values, duplicate sides and degenerate contours", () => {
    for (const p of [
      {
        ...patch,
        contour: [
          [0, 0],
          [1, 0],
          [2, 1],
        ],
      },
      { ...patch, targetAnchor: [1.2, 1] },
      {
        ...patch,
        contour: [
          [0, 0],
          [0.5, 0.5],
          [1, 1],
        ],
      },
    ]) {
      expect(() =>
        parseVisionAnalysis({ ...response, patches: [p] }),
      ).toThrow();
    }
    expect(() =>
      parseVisionAnalysis({ ...response, patches: [patch, patch] }),
    ).toThrow();
  });
  it("sends all labelled views and the model to the native adapter", async () => {
    vi.mocked(invoke)
      .mockResolvedValueOnce(true)
      .mockResolvedValueOnce(response);
    expect(await probeVision(config)).toBe(true);
    const references = [{ dataUrl: "front", view: "front" }, { dataUrl: "side", view: "side" }] as const;
    expect(await analyzeVision(config, [...references], "target")).toEqual(response);
    expect(invoke).toHaveBeenLastCalledWith("analyze_reference_vision", {
      config,
      references,
      targetDataUrl: "target",
    });
  });
  it("keeps the valid side when the other side has invalid coordinates", () => {
    const result = parseVisionAnalysis({
      ...response,
      patches: [
        patch,
        {
          ...patch,
          side: "left",
          contour: [
            [-1, 0],
            [0, 1],
            [1, 1],
          ],
        },
      ],
    });
    expect(result.patches).toEqual([patch]);
    expect(result.message).toMatch(/left/i);
  });
  it("local extraction uses two distinct dark components and leaves target positions unset", () => {
    const width = 80,
      height = 60,
      data = new Uint8ClampedArray(width * height * 4).fill(255);
    for (let y = 0; y < height; y++)
      for (let x = 0; x < width; x++) {
        if (
          Math.min(((x - 23) / 8) ** 2, ((x - 56) / 8) ** 2) +
            ((y - 26) / 6) ** 2 <
          1
        )
          data.fill(
            x < 40 ? 12 : 112,
            4 * (y * width + x),
            4 * (y * width + x) + 3,
          );
      }
    const result = extractLocalPatches({ width, height, data } as ImageData);
    expect(result.patches.map((p) => p.side).sort()).toEqual(["left", "right"]);
    expect(
      result.patches.every(
        (p) => p.contour.length >= 6 && p.targetAnchor === null,
      ),
    ).toBe(true);
    data.fill(255);
    expect(
      extractLocalPatches({ width, height, data } as ImageData).patches,
    ).toHaveLength(0);
  });
});

it("keeps each preset's edits and never persists or copies its key to another preset", async () => {
  const { loadProvider, loadProviderId, rememberProvider } = await import("./visionProviders");
  const openai = { ...loadProvider("openai"), model: "edited-model", apiKey: "openai-test-key", allowPlainHttp: true };
  rememberProvider("openai", openai);
  expect(loadProviderId()).toBe("openai");
  expect(loadProvider("qwen")).toMatchObject({ model: "qwen3-vl-plus", apiKey: "" });
  rememberProvider("qwen", { ...loadProvider("qwen"), apiKey: "qwen-test-key" });
  expect(loadProviderId()).toBe("qwen");
  expect(loadProvider("openai")).toEqual(openai);
  expect(localStorage.getItem("cym-reference-active-provider.openai")).toContain("edited-model");
  expect(JSON.stringify(localStorage)).not.toContain("test-key");
  expect(localStorage.getItem("cym-reference-active-provider.openai")).not.toContain("allowPlainHttp");
});

it("restores a saved key and its matching verification only for the same model", async () => {
  const { restoreSavedProvider } = await import("./visionProviders");
  const current = { endpoint: "https://gateway.example.test/v1", model: "panda", apiKey: "" };
  vi.mocked(invoke)
    .mockResolvedValueOnce({ apiKey: "saved", verifiedModel: "panda" })
    .mockResolvedValueOnce({ apiKey: "saved", verifiedModel: "other" });
  const restored = await restoreSavedProvider("custom", current);
  expect(restored.apiKey).toBe("saved");
  expect(wasVisionVerified(restored)).toBe(true);
  expect(wasVisionVerified(await restoreSavedProvider("custom", current))).toBe(false);
  expect(invoke).toHaveBeenLastCalledWith("load_vision_credential", {
    providerId: "custom", endpoint: current.endpoint,
  });
});

it("saves transport preferences outside the system credential", async () => {
  const { saveProvider } = await import("./visionProviders");
  vi.mocked(invoke).mockResolvedValueOnce(undefined);
  const selected = {
    endpoint: "http://gateway.example.test/v1", model: "panda",
    apiKey: "temporary-test-key", allowPlainHttp: true,
  };
  await saveProvider("custom", selected);
  const preferences = localStorage.getItem("cym-reference-active-provider.custom");
  expect(JSON.parse(preferences!)).toEqual({
    endpoint: selected.endpoint, model: selected.model, allowPlainHttp: true,
  });
  expect(invoke).toHaveBeenLastCalledWith("save_vision_credential", {
    providerId: "custom",
    endpoint: selected.endpoint,
    credential: { apiKey: selected.apiKey, verifiedModel: null },
  });
});

it("keeps the frontal eye patch separate from the connected nose shadow", () => {
  const width = 120;
  const height = 100;
  const data = new Uint8ClampedArray(width * height * 4).fill(255);
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const eye = Math.min(((x - 39) / 9) ** 2, ((x - 80) / 9) ** 2) + ((y - 42) / 12) ** 2 < 1;
      const noseShadow = Math.hypot(x - 56, y - 57) < 9 || (y > 43 && y < 59 && x > 54 && x < 83);
      const value = eye ? 62 : noseShadow ? 112 : 220;
      data.fill(value, (y * width + x) * 4, (y * width + x) * 4 + 3);
    }
  }
  const patches = extractLocalPatches({ width, height, data } as ImageData).patches;
  expect(patches).toHaveLength(2);
  expect(patches.find((patch) => patch.side === "left")?.contour.every(([x]) => x >= 0.58)).toBe(true);
});

it("drops a misplaced reference anchor without losing the usable opposite eye", () => {
  const other = { ...patch, side: "left", referenceAnchor: [0.85, 0.65] };
  expect(parseVisionAnalysis({ patches: [other, patch], message: "" }).patches).toEqual([patch]);
});

it("refines a corroborated fur outline while preserving anchors and a missing side", () => {
  const data = new Uint8ClampedArray(100 * 100 * 4).fill(255);
  for (let y = 35; y < 55; y++)
    for (let x = 20; x < 36; x++)
      data.fill(30, 4 * (y * 100 + x), 4 * (y * 100 + x) + 3);
  const image = { width: 100, height: 100, data } as ImageData;
  const side = parseVisionAnalysis({ patches: [{ ...patch,
    contour: [[0.19,0.34],[0.37,0.34],[0.37,0.56],[0.19,0.56]],
    referenceAnchor: [0.28,0.45],
  }], message: "" }).patches[0];
  const [refined] = refineVisionOutlines([side], image);
  expect(refined.contour).not.toEqual(side.contour);
  expect(refined.referenceAnchor).toEqual(side.referenceAnchor);
  expect(refineVisionOutlines([], image)).toEqual([]);
  data.fill(255);
  expect(refineVisionOutlines([side], image)).toEqual([side]);
});

it("follows a recognized eye near the bottom of a photo even when a shadow reaches the frame", () => {
  const width = 120, height = 160;
  const data = new Uint8ClampedArray(width * height * 4).fill(245);
  const cx = 37, cy = 133, rx = 16, ry = 11;
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const fur = ((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2 < 1;
      if (fur || (Math.abs(x - cx) < 1.5 && y > cy))
        data.fill(30, 4 * (y * width + x), 4 * (y * width + x) + 3);
    }
  }
  const contour = Array.from({ length: 16 }, (_, i) => {
    const a = i * Math.PI / 8;
    return [(cx + 2 + 1.2 * rx * Math.cos(a)) / width,
      (cy + 1.2 * ry * Math.sin(a)) / height];
  });
  const eye = parseVisionAnalysis({ patches: [{
    ...patch, side: "right", referenceAnchor: [cx / width, cy / height], contour,
  }], message: "" }).patches[0];
  const [result] = refineVisionOutlines([eye], { width, height, data } as ImageData);
  const error = (points: readonly number[][]) => points.reduce((sum, [x, y]) =>
    sum + Math.abs(Math.hypot((x * width - cx) / rx, (y * height - cy) / ry) - 1), 0) / points.length;
  expect(error(result.contour)).toBeLessThan(error(eye.contour) / 2);
  expect(result.referenceAnchor).toEqual(eye.referenceAnchor);
  expect(result.targetAnchor).toEqual(eye.targetAnchor);
});
