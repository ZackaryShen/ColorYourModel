import { invoke } from "@tauri-apps/api/core";
import { inside, isSimple } from "./referenceGeometry";
export { extractLocalPatches } from "./localPatches";

export type VisionProviderType = "openai-compatible" | "anthropic" | "astra";

export interface VisionConfig {
  providerType?: VisionProviderType;
  endpoint: string;
  model: string;
  apiKey: string;
  allowPlainHttp?: boolean;
  command?: string;
  requestId?: string;
}

export const MAX_VISION_ENDPOINT_LENGTH = 2000;

const storageKey = "cym-reference-provider";
let sessionConfig: VisionConfig | null = null;
const checks = new Map<string, { apiKey: string; valid: boolean; requestId?: string }>();
const providerId = (config: VisionConfig) =>
  JSON.stringify([
    config.providerType ?? "openai-compatible",
    config.endpoint,
    config.model,
    config.command ?? "codex",
    !!config.allowPlainHttp,
  ]);

export function isAstraConfig(config: VisionConfig): boolean {
  return config.providerType === "astra";
}

export function isVisionConfigReady(config: VisionConfig): boolean {
  if (config.providerType === "anthropic" && !config.apiKey.trim()) return false;
  return isVisionProfileValid(config);
}

export function isVisionProfileValid(config: VisionConfig): boolean {
  if (!config.model.trim() || config.model.length > 256) return false;
  if (isAstraConfig(config)) {
    const command = (config.command ?? "codex").trim();
    return !!command && command.length <= 512;
  }
  return canStoreEndpoint(config.endpoint) &&
    (!needsHttpOptIn(config.endpoint) || !!config.allowPlainHttp);
}

export function needsHttpOptIn(endpoint: string): boolean {
  try {
    const url = new URL(endpoint);
    return url.protocol === "http:" &&
      url.hostname !== "localhost" &&
      url.hostname !== "[::1]" &&
      !/^127(?:\.\d{1,3}){3}$/.test(url.hostname);
  } catch {
    return false;
  }
}

export function canStoreEndpoint(endpoint: string): boolean {
  try {
    const url = new URL(endpoint);
    return (
      ["http:", "https:"].includes(url.protocol) &&
      new TextEncoder().encode(endpoint.trim()).length <= MAX_VISION_ENDPOINT_LENGTH &&
      !endpoint.includes("?") && !endpoint.includes("#") &&
      !url.username &&
      !url.password &&
      !url.search &&
      !url.hash
    );
  } catch {
    return false;
  }
}

// Use the same credential identity as Rust when editing trailing slashes or API suffixes.
export function sameVisionEndpoint(first: string, second: string, anthropic: boolean): boolean {
  if (first.trim() === second.trim()) return true;
  if (!canStoreEndpoint(first) || !canStoreEndpoint(second)) return false;
  const canonical = (endpoint: string) => {
    const url = new URL(endpoint);
    const suffix = anthropic ? "/messages" : "/chat/completions";
    const path = url.pathname.replace(/\/+$/, "");
    url.pathname = path.endsWith(suffix) ? path : path + suffix;
    return url.href;
  };
  return canonical(first) === canonical(second);
}

export function loadVisionConfig(): VisionConfig {
  if (sessionConfig) return { ...sessionConfig };
  try {
    const stored = JSON.parse(localStorage.getItem(storageKey) || "null");
    if (
      stored &&
      typeof stored.endpoint === "string" &&
      typeof stored.model === "string" &&
      (stored.providerType === "astra"
        ? true
        : canStoreEndpoint(stored.endpoint))
    ) {
      return {
        providerType: stored.providerType === "astra" ? "astra" : "openai-compatible",
        endpoint: stored.endpoint,
        model: stored.model,
        apiKey: "",
        ...(typeof stored.command === "string" ? { command: stored.command } : {}),
      };
    }
  } catch {
    /* Private browser sessions can disable local storage. */
  }
  return { providerType: "openai-compatible", endpoint: "", model: "", apiKey: "" };
}

export function rememberVisionConfig(config: VisionConfig) {
  sessionConfig = { ...config };
  try {
    if (isAstraConfig(config) || canStoreEndpoint(config.endpoint)) {
      localStorage.setItem(
        storageKey,
        JSON.stringify({
          ...(config.providerType && config.providerType !== "openai-compatible"
            ? { providerType: config.providerType }
            : {}),
          endpoint: config.endpoint,
          model: config.model,
          ...(config.command ? { command: config.command } : {}),
        }),
      );
    } else {
      localStorage.removeItem(storageKey);
    }
  } catch {
    /* The in-memory configuration still works. */
  }
}

export function wasVisionVerified(config: VisionConfig): boolean {
  const check = checks.get(providerId(config));
  return !!check && check.valid && check.apiKey === config.apiKey;
}

export function restoreVisionVerification(config: VisionConfig, valid: boolean) {
  checks.set(providerId(config), { apiKey: config.apiKey, valid });
}

export type VisionPoint = [number, number];
export interface VisionPatch {
  side: "left" | "right";
  contour: VisionPoint[];
  innerContour?: VisionPoint[];
  referenceAnchor: VisionPoint | null;
  targetAnchor: VisionPoint | null;
  reason: string;
}

export interface VisionAnalysis {
  patches: VisionPatch[];
  message: string;
}

function object(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value))
    throw Error("Invalid vision response / 视觉响应格式错误");
  return value as Record<string, unknown>;
}

function point(value: unknown): VisionPoint {
  if (
    !Array.isArray(value) ||
    value.length !== 2 ||
    !value.every(
      (n) => typeof n === "number" && Number.isFinite(n) && n >= 0 && n <= 1,
    )
  ) {
    throw Error("Invalid image coordinates / 图像坐标无效");
  }
  return [value[0], value[1]];
}

function caption(value: unknown): string {
  if (typeof value !== "string" || value.length > 1200)
    throw Error("Invalid vision description / 视觉识别说明无效");
  return value;
}

function parsePatch(
  raw: Record<string, unknown>,
  side: VisionPatch["side"],
): VisionPatch {
  const { contour, referenceAnchor, targetAnchor, reason } = raw;
  if (
    !Array.isArray(contour) ||
    contour.length > 128 ||
    (contour.length > 0 && contour.length < 3)
  ) {
    throw Error("Invalid patch contour / 眼圈轮廓无效");
  }
  const vertices = contour.map(point);
  if (vertices.length && !isSimple(vertices))
    throw Error("Degenerate contour / 轮廓面积为零");
  const center = referenceAnchor === null ? null : point(referenceAnchor);
  if (vertices.length && center && !inside(center, vertices))
    throw Error("Eye centre outside its marking / 眼位在对应眼圈之外");
  let inner: VisionPoint[] = [];
  if (raw.innerContour != null) {
    if (!Array.isArray(raw.innerContour) || raw.innerContour.length > 128)
      throw Error("Invalid eye opening / 眼球轮廓无效");
    inner = raw.innerContour.map(point);
    if (
      inner.length &&
      (!isSimple(inner) || !inner.every((p) => inside(p, vertices)))
    ) {
      throw Error("Invalid eye opening / 眼球轮廓无效");
    }
  }
  return {
    side,
    contour: vertices,
    ...(inner.length ? { innerContour: inner } : {}),
    reason: caption(reason),
    referenceAnchor: center,
    targetAnchor: targetAnchor === null ? null : point(targetAnchor),
  };
}

export function parseVisionAnalysis(value: unknown): VisionAnalysis {
  const { patches, message } = object(value);
  if (!Array.isArray(patches) || patches.length > 2)
    throw Error("Invalid number of eye patches / 眼圈数量无效");
  const seen = new Set<string>();
  const result: VisionPatch[] = [];
  const issues = [caption(message)];
  for (const entry of patches) {
    const raw = object(entry),
      side = raw.side;
    if ((side !== "left" && side !== "right") || seen.has(side))
      throw Error("Invalid eye side / 左右侧信息无效");
    seen.add(side);
    try {
      result.push(parsePatch(raw, side));
    } catch (error) {
      issues.push(
        side +
          " · " +
          (error instanceof Error ? error.message : "Invalid contour"),
      );
    }
  }
  if (patches.length > 0 && result.length === 0)
    throw Error(issues.slice(1).join(" · "));
  return { patches: result, message: issues.filter(Boolean).join(" · ") };
}

export function forgetStoppedProbe(requestId: string) {
  for (const [key, check] of checks) {
    if (check.requestId === requestId) checks.delete(key);
  }
}

export async function probeVision(config: VisionConfig): Promise<boolean> {
  const check = { apiKey: config.apiKey, valid: false, requestId: config.requestId };
  checks.set(providerId(config), check);
  const ok = await invoke<boolean>("probe_reference_vision", { config });
  check.valid = ok;
  return ok;
}

export const MAX_REFERENCE_IMAGES = 5;

export const referenceViews = ["unknown", "front", "oblique", "side", "back"] as const;
export type ReferenceView = (typeof referenceViews)[number];
export type VisionReference = { dataUrl: string; view: ReferenceView };

export async function analyzeVision(
  config: VisionConfig,
  references: VisionReference[],
  targetDataUrl: string,
): Promise<VisionAnalysis> {
  return parseVisionAnalysis(
    await invoke("analyze_reference_vision", {
      config,
      references,
      targetDataUrl,
    }),
  );
}
