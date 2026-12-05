import { invoke } from "@tauri-apps/api/core";
import {
  canStoreEndpoint, loadVisionConfig, restoreVisionVerification, wasVisionVerified,
  type VisionConfig,
} from "./vision";

interface VisionPreset {
  id: string;
  name: string;
  group: "global" | "china" | "custom";
  endpoint: string;
  model: string;
}

export const visionPresets: VisionPreset[] = [
  { id: "openai", name: "OpenAI · GPT-4.1 mini", group: "global", endpoint: "https://api.openai.com/v1", model: "gpt-4.1-mini" },
  { id: "google", name: "Google · Gemini 3.1 Flash-Lite", group: "global", endpoint: "https://generativelanguage.googleapis.com/v1beta/openai", model: "gemini-3.1-flash-lite" },
  { id: "claude", name: "Anthropic · Claude Sonnet 4.6", group: "global", endpoint: "https://api.anthropic.com/v1", model: "claude-sonnet-4-6" },
  { id: "qwen", name: "Alibaba · Qwen3-VL Plus", group: "china", endpoint: "https://dashscope.aliyuncs.com/compatible-mode/v1", model: "qwen3-vl-plus" },
  { id: "glm", name: "Zhipu · GLM-4.6V", group: "china", endpoint: "https://open.bigmodel.cn/api/paas/v4", model: "glm-4.6v" },
  { id: "kimi", name: "Moonshot · Kimi K3", group: "china", endpoint: "https://api.moonshot.cn/v1", model: "kimi-k3" },
  { id: "lmstudio", name: "LM Studio", group: "custom", endpoint: "http://localhost:1234/v1", model: "" },
  { id: "ollama", name: "Ollama", group: "custom", endpoint: "http://localhost:11434/v1", model: "" },
  { id: "custom", name: "Custom", group: "custom", endpoint: "", model: "" },
];

const activeKey = "cym-reference-active-provider";
const session = new Map<string, VisionConfig>();

export function loadProviderId(): string {
  try {
    const id = localStorage.getItem(activeKey);
    if (id && visionPresets.some((preset) => preset.id === id)) return id;
  } catch {
    // Storage may be unavailable in private sessions.
  }
  return "custom";
}

export function loadProvider(id: string): VisionConfig {
  const active = session.get(id);
  if (active) return { ...active };
  const preset = visionPresets.find((item) => item.id === id);
  try {
    const raw = localStorage.getItem(activeKey + "." + id);
    if (raw) {
      const { endpoint, model, allowPlainHttp } = JSON.parse(raw);
      if (typeof endpoint === "string" && typeof model === "string" && canStoreEndpoint(endpoint))
        return { endpoint, model, apiKey: "", allowPlainHttp: allowPlainHttp === true };
    }
    if (id === "custom" && !localStorage.getItem(activeKey)) return loadVisionConfig();
  } catch {
    // Fall back to preset defaults.
  }
  return { endpoint: preset?.endpoint ?? "", model: preset?.model ?? "", apiKey: "" };
}

export function editProvider(id: string, config: VisionConfig) {
  session.set(id, { ...config });
}

export function rememberProvider(id: string, config: VisionConfig, saveHttp = false) {
  editProvider(id, config);
  try {
    localStorage.setItem(activeKey, id);
    const slot = activeKey + "." + id;
    if (canStoreEndpoint(config.endpoint))
      localStorage.setItem(slot, JSON.stringify({
        endpoint: config.endpoint,
        model: config.model,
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

export async function restoreSavedProvider(id: string, config: VisionConfig): Promise<VisionConfig> {
  if (!canStoreEndpoint(config.endpoint) || config.apiKey) return config;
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
  if (!canStoreEndpoint(config.endpoint)) throw Error("Invalid vision endpoint.");
  await invoke("save_vision_credential", {
    providerId: id,
    endpoint: config.endpoint,
    credential: {
      apiKey: config.apiKey,
      verifiedModel: wasVisionVerified(config) ? config.model : null,
    },
  });
  rememberProvider(id, config, true);
}
