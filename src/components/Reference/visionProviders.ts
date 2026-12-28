import { invoke } from "@tauri-apps/api/core";
import {
  canStoreEndpoint, isAstraConfig, loadVisionConfig, restoreVisionVerification,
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

function customProviders(): VisionProviderPreset[] {
  try {
    const raw = JSON.parse(localStorage.getItem(customKey) || "[]");
    if (!Array.isArray(raw)) return [];
    return raw.flatMap((item): VisionProviderPreset[] => {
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
  } catch {
    return [];
  }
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
  values.push({
    id,
    name,
    group: "custom",
    providerType: "openai-compatible",
    endpoint: "",
    model: "",
    removable: true,
  });
  try {
    localStorage.setItem(customKey, JSON.stringify(values.map(({ id: valueId, name }) => ({ id: valueId, name }))));
  } catch {
    // The in-memory profile is still selectable for this session.
  }
  return id;
}

export function updateCustomProvider(id: string, name: string) {
  if (!id.startsWith("custom-")) return;
  const values = customProviders().map((item) => item.id === id ? { ...item, name } : item);
  try {
    localStorage.setItem(customKey, JSON.stringify(values.map(({ id: valueId, name: valueName }) => ({ id: valueId, name: valueName }))));
  } catch {
    // Best effort only. The current configuration remains in memory.
  }
}

export function removeCustomProvider(id: string) {
  if (!id.startsWith("custom-")) return;
  try {
    localStorage.setItem(customKey, JSON.stringify(customProviders().filter((item) => item.id !== id).map(({ id: valueId, name }) => ({ id: valueId, name }))));
    localStorage.removeItem(activeKey + "." + id);
  } catch {
    // Storage may be unavailable in private sessions.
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
      const { endpoint, model, allowPlainHttp, providerType, command } = JSON.parse(raw);
      if (typeof endpoint === "string" && typeof model === "string" &&
        (providerType === "astra" || canStoreEndpoint(endpoint)))
        return {
          providerType: providerType === "astra" ? "astra" : "openai-compatible",
          endpoint,
          model,
          apiKey: "",
          allowPlainHttp: allowPlainHttp === true,
          ...(typeof command === "string" ? { command } : {}),
        };
    }
    if (id === "custom" && !localStorage.getItem(activeKey)) return loadVisionConfig();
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
  try {
    localStorage.setItem(activeKey, id);
    const slot = activeKey + "." + id;
    if (isAstraConfig(config) || canStoreEndpoint(config.endpoint))
      localStorage.setItem(slot, JSON.stringify({
        ...(config.providerType && config.providerType !== "openai-compatible"
          ? { providerType: config.providerType }
          : {}),
        endpoint: config.endpoint,
        model: config.model,
        ...(config.command ? { command: config.command } : {}),
        ...(saveHttp ? { allowPlainHttp: !!config.allowPlainHttp } : {}),
      }));
    else localStorage.removeItem(slot);
  } catch {
    // The active provider and its key still work in memory.
  }
}

interface SavedCredential {
  apiKey: string;
  verifiedModel: string | null;
}

function storedProviderEndpoint(id: string): string | undefined {
  try {
    const raw = JSON.parse(localStorage.getItem(activeKey + "." + id) || "null");
    return raw && typeof raw.endpoint === "string" ? raw.endpoint : undefined;
  } catch {
    return undefined;
  }
}

async function deleteProviderCredential(id: string, endpoint: string) {
  if (!canStoreEndpoint(endpoint)) return;
  await invoke("save_vision_credential", {
    providerId: id,
    endpoint,
    credential: { apiKey: "", verifiedModel: null },
  });
}

export async function restoreSavedProvider(id: string, config: VisionConfig): Promise<VisionConfig> {
  if (isAstraConfig(config) || !canStoreEndpoint(config.endpoint) || config.apiKey) return config;
  const saved = await invoke<SavedCredential | null>("load_vision_credential", {
    providerId: id,
    endpoint: config.endpoint,
  });
  if (!saved) return config;
  const restored = { ...config, apiKey: saved.apiKey };
  restoreVisionVerification(restored, saved.verifiedModel === config.model);
  return restored;
}

export async function saveProvider(id: string, config: VisionConfig) {
  if (!isAstraConfig(config)) {
    if (!canStoreEndpoint(config.endpoint)) throw Error("Invalid vision endpoint.");
    const previousEndpoint = storedProviderEndpoint(id);
    await invoke("save_vision_credential", {
      providerId: id,
      endpoint: config.endpoint,
      credential: {
        apiKey: config.apiKey,
        verifiedModel: wasVisionVerified(config) ? config.model : null,
      },
    });
    if (previousEndpoint && previousEndpoint !== config.endpoint) {
      // Keep the old slot in localStorage until cleanup succeeds so a transient
      // Keychain error can be retried without losing the previous credential.
      await deleteProviderCredential(id, previousEndpoint);
    }
  }
  rememberProvider(id, config, true);
}

export async function removeProviderCredential(id: string, config: VisionConfig) {
  if (!isAstraConfig(config)) {
    const endpoints = new Set([config.endpoint, storedProviderEndpoint(id)]);
    for (const endpoint of endpoints) await deleteProviderCredential(id, endpoint ?? "");
  }
  removeCustomProvider(id);
}
