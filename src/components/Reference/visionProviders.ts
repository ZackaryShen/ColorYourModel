import { invoke } from "@tauri-apps/api/core";
import {
  canStoreEndpoint, sameVisionEndpoint, isAstraConfig, loadVisionConfig, restoreVisionVerification,
  wasVisionVerified, type VisionProviderType,
  type VisionConfig,
} from "./vision";

export interface VisionProviderPreset {
  id: string;
  name: string;
  group: "astra" | "global" | "china" | "custom";
  providerType: VisionProviderType;
  endpoint: string;
  model: string;
  command?: string;
  removable?: boolean;
}

export const visionPresets: VisionProviderPreset[] = [
  { id: "astra", name: "Astra · Codex CLI", group: "astra", providerType: "astra", endpoint: "", model: "gpt-6.3-astra", command: "codex" },
  { id: "openai", name: "OpenAI · GPT-4.1 mini", group: "global", providerType: "openai-compatible", endpoint: "https://api.openai.com/v1", model: "gpt-4.1-mini" },
  { id: "anthropic", name: "Anthropic · Claude Sonnet 5.6", group: "global", providerType: "anthropic", endpoint: "https://api.anthropic.com/v1", model: "claude-sonnet-5-6" },
  { id: "google", name: "Google · Gemini 3.1 Flash-Lite", group: "global", providerType: "openai-compatible", endpoint: "https://generativelanguage.googleapis.com/v1beta/openai", model: "gemini-3.1-flash-lite" },
  { id: "qwen", name: "Alibaba · Qwen3-VL Plus", group: "china", providerType: "openai-compatible", endpoint: "https://dashscope.aliyuncs.com/compatible-mode/v1", model: "qwen3-vl-plus" },
  { id: "glm", name: "Zhipu · GLM-4.6V", group: "china", providerType: "openai-compatible", endpoint: "https://open.bigmodel.cn/api/paas/v4", model: "glm-4.6v" },
  { id: "kimi", name: "Moonshot · Kimi K3", group: "china", providerType: "openai-compatible", endpoint: "https://api.moonshot.cn/v1", model: "kimi-k3" },
  { id: "lmstudio", name: "LM Studio", group: "custom", providerType: "openai-compatible", endpoint: "http://localhost:1234/v1", model: "" },
  { id: "ollama", name: "Ollama", group: "custom", providerType: "openai-compatible", endpoint: "http://localhost:11434/v1", model: "" },
  { id: "custom", name: "Custom · OpenAI compatible", group: "custom", providerType: "openai-compatible", endpoint: "", model: "" },
];

const activeKey = "cym-reference-active-provider";
const customKey = "cym-reference-provider-profiles";
const session = new Map<string, VisionConfig>();

const pendingNames = new Map<string, string>();
const storageError = "Could not persist the vision profile on this device.";

function customProviders(strict = false): VisionProviderPreset[] {
  let raw: unknown[];
  try {
    raw = JSON.parse(localStorage.getItem(customKey) || "[]");
    if (!Array.isArray(raw)) throw Error(storageError);
  } catch {
    if (strict) throw Error(storageError);
    raw = [];
  }
  const entries = raw.flatMap((item): VisionProviderPreset[] => {
    if (!item || typeof item !== "object") return [];
    const value = item as Record<string, unknown>;
    if (typeof value.id !== "string" || !/^custom-[a-z0-9-]+$/.test(value.id)) return [];
    return [{
      id: value.id,
      name: typeof value.name === "string" && value.name.trim() ? value.name : "Custom provider",
      group: "custom",
      providerType: "openai-compatible",
      endpoint: typeof value.endpoint === "string" ? value.endpoint : "",
      model: typeof value.model === "string" ? value.model : "",
      removable: true,
    }];
  });
  for (const [id, name] of pendingNames) {
    const existing = entries.find(item => item.id === id);
    if (existing) existing.name = name;
    else entries.push({ id, name, group: "custom", providerType: "openai-compatible",
      endpoint: "", model: "", removable: true });
  }
  return entries;
}

function persistNames(removeId?: string) {
  const profiles = customProviders(true).filter(item => item.id !== removeId);
  localStorage.setItem(customKey, JSON.stringify(profiles.map(({ id, name }) => ({ id, name }))));
  pendingNames.clear();
}

export function availableVisionProviders(): VisionProviderPreset[] {
  return [...visionPresets, ...customProviders()];
}

export function createCustomProvider(name = "Custom provider"): string {
  const values = customProviders();
  const base = `custom-${Date.now().toString(36)}`;
  let id = base;
  let suffix = 1;
  while (values.some((provider) => provider.id === id)) id = `${base}-${suffix++}`;
  updateCustomProvider(id, name);
  return id;
}

export function updateCustomProvider(id: string, name: string) {
  if (!id.startsWith("custom-")) return;
  pendingNames.set(id, name);
  try {
    persistNames();
  } catch {
    // Keep the profile selectable. Explicit save retries registration and reports failure.
  }
}

export function removeCustomProvider(id: string) {
  if (!id.startsWith("custom-")) return;
  try {
    // Remove the registry entry last so a failed deletion can be retried.
    localStorage.removeItem(activeKey + "." + id);
    persistNames(id);
  } catch {
    throw Error("未能完整删除档案，请重试。Profile removal incomplete. Retry deletion.");
  }
  session.delete(id);
}

export function loadProviderId(): string {
  try {
    const id = localStorage.getItem(activeKey);
    if (id && availableVisionProviders().some((preset) => preset.id === id)) return id;
  } catch {
    // Storage may be unavailable in private sessions.
  }
  return "custom";
}

export function loadProvider(id: string): VisionConfig {
  const active = session.get(id);
  if (active) return { ...active };
  const preset = availableVisionProviders().find((item) => item.id === id);
  try {
    const raw = localStorage.getItem(activeKey + "." + id);
    if (raw) {
      const { endpoint, model, allowPlainHttp, command } = JSON.parse(raw);
      const providerType = preset?.providerType ?? "openai-compatible";
      if (typeof endpoint === "string" && typeof model === "string" &&
        (providerType === "astra" || canStoreEndpoint(endpoint)))
        return {
          providerType,
          endpoint,
          model,
          apiKey: "",
          allowPlainHttp: allowPlainHttp === true,
          ...(providerType === "astra" && typeof command === "string" ? { command } : {}),
        };
    }
    if (id === "custom" && !localStorage.getItem(activeKey)) {
      const legacy = loadVisionConfig();
      if (!isAstraConfig(legacy)) return legacy;
    }
  } catch {
    // Fall back to preset defaults.
  }
  return {
    providerType: preset?.providerType ?? "openai-compatible",
    endpoint: preset?.endpoint ?? "",
    model: preset?.model ?? "",
    apiKey: "",
    ...(preset?.command ? { command: preset.command } : {}),
  };
}

export function editProvider(id: string, config: VisionConfig) {
  session.set(id, { ...config });
}

export function rememberProvider(id: string, config: VisionConfig, saveHttp = false) {
  editProvider(id, config);
  persistProfile(id, config, saveHttp);
}

function profileJson(config: VisionConfig, saveHttp: boolean, retire: string[] = []) {
  return JSON.stringify({
    ...(config.providerType && config.providerType !== "openai-compatible"
      ? { providerType: config.providerType } : {}),
    endpoint: config.endpoint,
    model: config.model,
    ...(isAstraConfig(config) && config.command ? { command: config.command } : {}),
    ...(saveHttp ? { allowPlainHttp: !!config.allowPlainHttp } : {}),
    ...(retire.length ? { retire } : {}),
  });
}

function persistProfile(id: string, config: VisionConfig, saveHttp: boolean, retire: string[] = []) {
  try {
    if (pendingNames.has(id)) persistNames();
    const slot = activeKey + "." + id;
    const previous = localStorage.getItem(slot);
    const active = localStorage.getItem(activeKey);
    const restore = (key: string, value: string | null) =>
      value == null ? localStorage.removeItem(key) : localStorage.setItem(key, value);
    if (isAstraConfig(config) || canStoreEndpoint(config.endpoint))
      localStorage.setItem(slot, profileJson(config, saveHttp, retire));
    else localStorage.removeItem(slot);
    try {
      localStorage.setItem(activeKey, id);
    } catch {
      restore(slot, previous);
      throw Error(storageError);
    }
    return () => {
      restore(slot, previous);
      if (localStorage.getItem(activeKey) === id) restore(activeKey, active);
    };
  } catch {
    if (saveHttp) throw Error(storageError);
    return () => {};
  }
}

interface SavedCredential {
  apiKey: string;
  verifiedModel: string | null;
}

function storedEndpoints(id: string): string[] {
  const stored = localStorage.getItem(activeKey + "." + id);
  if (!stored) return [];
  let raw;
  try {
    raw = JSON.parse(stored);
  } catch {
    // A corrupt profile can still be replaced. No endpoint can be recovered from it.
    return [];
  }
  const endpoints = [raw?.endpoint, ...(Array.isArray(raw?.retire) ? raw.retire : [])];
  return [...new Set(endpoints.filter((v): v is string => typeof v === "string" && canStoreEndpoint(v)))];
}

async function deleteProviderCredential(id: string, endpoint: string) {
  if (!canStoreEndpoint(endpoint)) return;
  await invoke("save_vision_credential", {
    providerId: id,
    endpoint,
    credential: { apiKey: "", verifiedModel: null },
  });
}

const writing = new Set<string>();
const reading = new Map<string, { endpoint: string; result: Promise<SavedCredential | null> }>();
const unread = new Set<string>();

export async function restoreSavedProvider(id: string, config: VisionConfig): Promise<VisionConfig> {
  if (isAstraConfig(config) || !canStoreEndpoint(config.endpoint) || config.apiKey) return config;
  let pending = reading.get(id);
  if (writing.has(id) || (pending && pending.endpoint !== config.endpoint))
    throw Error("A provider change is in progress. Please retry.");
  if (!pending) {
    pending = {
      endpoint: config.endpoint,
      result: invoke<SavedCredential | null>("load_vision_credential", {
        providerId: id, endpoint: config.endpoint,
      }),
    };
    reading.set(id, pending);
  }
  try {
    const saved = await pending.result;
    unread.delete(id);
    if (!saved) return config;
    const restored = { ...config, apiKey: saved.apiKey };
    restoreVisionVerification(restored, saved.verifiedModel === config.model);
    return restored;
  } catch (error) {
    unread.add(id);
    throw error;
  } finally {
    if (reading.get(id) === pending) reading.delete(id);
  }
}

async function writeProfile(id: string, action: () => Promise<void>) {
  if (writing.has(id) || reading.has(id)) throw Error("A provider change is in progress. Please retry.");
  writing.add(id);
  try {
    await action();
  } finally {
    writing.delete(id);
  }
}

export function saveProvider(id: string, config: VisionConfig) {
  return writeProfile(id, () => saveProfile(id, config));
}

async function saveProfile(id: string, config: VisionConfig) {
  const draft = session.get(id);
  if (!isAstraConfig(config)) {
    if (!canStoreEndpoint(config.endpoint)) throw Error("Invalid vision endpoint.");
    if (unread.has(id) && !config.apiKey)
      throw Error("Could not read the saved key. Retry loading before clearing it.");
  }
  const retire = isAstraConfig(config) ? [] : storedEndpoints(id).filter(endpoint =>
    !sameVisionEndpoint(endpoint, config.endpoint, id === "anthropic"));
  // Finish all required storage writes before changing even a same-endpoint key.
  const rollback = persistProfile(id, config, true, retire);
  if (!isAstraConfig(config)) {
    try {
      await invoke("save_vision_credential", {
        providerId: id,
        endpoint: config.endpoint,
        credential: {
          apiKey: config.apiKey,
          verifiedModel: wasVisionVerified(config) ? config.model : null,
        },
      });
    } catch (error) {
      rollback();
      throw error;
    }
  }
  // The panel can close and reopen while the credential store is busy.
  if (session.get(id) === draft) editProvider(id, config);
  unread.delete(id);
  if (retire.length) {
    try {
      for (const endpoint of retire) await deleteProviderCredential(id, endpoint);
      localStorage.setItem(activeKey + "." + id, profileJson(config, true));
    } catch {
      // Deletion is idempotent. A retry can resume from the persisted endpoint list.
      throw Error("Profile saved. Retry saving to finish removing the previous credential.");
    }
  }
}

export function removeProviderCredential(id: string, config: VisionConfig) {
  return writeProfile(id, async () => {
    if (!isAstraConfig(config)) {
      const endpoints = new Set([config.endpoint, ...storedEndpoints(id)]);
      for (const endpoint of endpoints) await deleteProviderCredential(id, endpoint);
    }
    removeCustomProvider(id);
    unread.delete(id);
  });
}
