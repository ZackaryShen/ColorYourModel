import { useEffect, useRef, useState } from "react";
import { useAppStore } from "../../store/appStore";
import { canStoreEndpoint, isAstraConfig, isVisionConfigReady, isVisionProfileValid, sameVisionEndpoint, MAX_VISION_ENDPOINT_LENGTH, needsHttpOptIn, probeVision, type VisionConfig } from "./vision";
import {
  availableVisionProviders, createCustomProvider, removeProviderCredential,
  updateCustomProvider,
} from "./visionProviders";
import { VisionRequest } from "./visionRequest";
import { ReferenceProgress } from "./ReferenceProgress";

interface Props {
  config: VisionConfig;
  onChange: (config: VisionConfig) => void;
  verified: boolean;
  onVerify: (verified: boolean) => void;
  disabled?: boolean;
  providerId?: string;
  onProvider?: (id: string) => void;
  onSave?: () => Promise<void>;
}

export function VisionSettings({
  config,
  onChange,
  verified,
  onVerify,
  disabled,
  providerId,
  onProvider,
  onSave,
}: Props) {
  const zh = useAppStore((state) => state.language === "zh");
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<{ text: string; kind: "error" | "saved" | "name" }>();
  const feedbackRef = useRef<HTMLDivElement>(null);
  const stopRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    // Scrolling on profile-name blur would move the user's next click target.
    if (feedback && feedback.kind !== "name")
      feedbackRef.current?.scrollIntoView?.({ block: "nearest" });
  }, [feedback]);
  useEffect(() => {
    if (busy) stopRef.current?.scrollIntoView?.({ block: "nearest" });
  }, [busy]);
  const [saving, setSaving] = useState(false);
  const epoch = useRef(0);
  const [probe] = useState(() => new VisionRequest());
  const anthropic = config.providerType === "anthropic";
  const needsOptIn = !isAstraConfig(config) && needsHttpOptIn(config.endpoint);
  const canVerify = isVisionConfigReady(config);
  const endpointInvalid = !isAstraConfig(config) && (
    !config.endpoint.trim() ||
    !canStoreEndpoint(config.endpoint) ||
    (needsOptIn && !config.allowPlainHttp)
  );
  const invalidMessage = !config.model.trim()
    ? (zh ? "请输入模型 ID。" : "Enter a model ID.")
    : config.model.length > 256
      ? (zh ? "模型 ID 最多 256 个字符。" : "Model IDs are limited to 256 characters.")
      : isAstraConfig(config) && !(config.command ?? "codex").trim()
        ? (zh ? "请输入 Codex 命令路径，或保留 codex 使用默认路径。" : "Enter a Codex command path, or keep codex to use the default path.")
      : isAstraConfig(config) && (config.command ?? "codex").trim().length > 512
        ? (zh ? "Codex 命令路径最多 512 个字符。" : "Codex command paths are limited to 512 characters.")
        : !isAstraConfig(config) && !config.endpoint.trim()
          ? (zh ? "请输入视觉服务端点。" : "Enter a vision endpoint.")
          : anthropic && !config.apiKey.trim() && !endpointInvalid
            ? (zh ? "请输入 Anthropic API 密钥。清空后保存可移除密钥。" : "Enter an Anthropic API key. Save with this field empty to remove the key.")
          : !isAstraConfig(config) && !canVerify
            ? (zh ? "请输入有效的 HTTPS 端点，或明确允许 HTTP。" : "Enter a valid HTTPS endpoint, or explicitly allow HTTP.")
            : "";
  const providers = availableVisionProviders();
  const selected = providers.find((preset) => preset.id === providerId);
  useEffect(
    () => () => {
      epoch.current++;
      probe.stop();
    },
    [probe],
  );
  function cancelProbe() {
    epoch.current++;
    probe.stop();
    setBusy(false);
    setFeedback(undefined);
    onVerify(false);
  }
  function update(next: VisionConfig) {
    cancelProbe();
    if (!sameVisionEndpoint(next.endpoint, config.endpoint, anthropic)) {
      next = { ...next, apiKey: "", allowPlainHttp: false };
    }
    onChange(next);
  }
  async function check() {
    if (!canVerify || probe.running) return;
    const id = ++epoch.current;
    setBusy(true);
    setFeedback(undefined);
    const scoped = probe.start(config);
    try {
      const ok = await probeVision(scoped);
      if (id !== epoch.current) return;
      onVerify(ok);
      if (!ok)
        setFeedback({
          kind: "error", text: zh
            ? "模型未正确识别测试图，请检查模型或重试。"
            : "The model could not identify the test image. Check the model ID or retry.",
        });
    } catch (error) {
      if (id !== epoch.current) return;
      onVerify(false);
      setFeedback({ kind: "error", text: error instanceof Error ? error.message : String(error) });
    } finally {
      probe.finish(scoped);
      if (id === epoch.current) setBusy(false);
    }
  }
  async function save() {
    if (!onSave || saving) return;
    const id = ++epoch.current;
    setSaving(true);
    setFeedback(undefined);
    try {
      await onSave();
      if (id === epoch.current) setFeedback({ kind: "saved", text: zh ? "已保存视觉服务" : "Vision provider saved" });
    } catch (error) {
      if (id === epoch.current) setFeedback({ kind: "error", text: error instanceof Error ? error.message : String(error) });
    } finally {
      if (id === epoch.current) setSaving(false);
    }
  }
  async function removeProfile() {
    if (!providerId?.startsWith("custom-") || saving || !onProvider) return;
    cancelProbe();
    const id = ++epoch.current;
    setSaving(true);
    setFeedback(undefined);
    try {
      await removeProviderCredential(providerId, config);
      if (id === epoch.current) onProvider("custom");
    } catch (error) {
      if (id === epoch.current)
        setFeedback({ kind: "error", text: error instanceof Error ? error.message : String(error) });
    } finally {
      if (id === epoch.current) setSaving(false);
    }
  }
  return (
    <fieldset
      className="ref-provider"
      disabled={disabled || saving}
    >
      <legend id="reference-provider-heading">{zh ? "Provider 管理器" : "Provider manager"}</legend>
      {onProvider && (
        <label>
          {zh ? "配置档案" : "Provider profile"}
          <select value={providerId} onChange={(event) => onProvider(event.target.value)}>
            {([
              ["astra", zh ? "Astra" : "Astra"],
              ["global", zh ? "海外服务" : "International"],
              ["china", zh ? "国内服务" : "Chinese providers"],
              ["custom", zh ? "本地与自定义" : "Local and custom"],
            ] as const).map(([group, label]) => (
              <optgroup key={group} label={label}>
                {providers.filter((preset) => preset.group === group).map((preset) => (
                  <option key={preset.id} value={preset.id}>
                    {zh
                      ? preset.name.replace("Custom · OpenAI compatible", "自定义 · OpenAI 兼容")
                        .replace("Custom provider", "自定义服务")
                      : preset.name}
                  </option>
                ))}
              </optgroup>
            ))}
          </select>
        </label>
      )}
      {providerId?.startsWith("custom-") && (
        <label>
          {zh ? "配置名称" : "Profile name"}
          <input
            autoComplete="off"
            spellCheck={false}
            defaultValue={selected?.name ?? ""}
            onChange={(event) => updateCustomProvider(providerId, event.target.value)}
            onBlur={() => setFeedback({ kind: "name", text: zh ? "名称已更新" : "Name updated" })}
          />
        </label>
      )}
      {isAstraConfig(config) ? (
        <>
          <label>
            {zh ? "Astra 模型 ID" : "Astra model ID"}
            <input
              autoComplete="off"
              spellCheck={false}
              value={config.model}
              maxLength={256}
              required
              aria-invalid={!config.model.trim() || config.model.length > 256}
              onChange={(event) => update({ ...config, model: event.target.value })}
            />
          </label>
          <label>
            {zh ? "Codex 命令路径" : "Codex command path"}
            <input
              autoComplete="off"
              spellCheck={false}
              placeholder="codex"
              value={config.command ?? "codex"}
              maxLength={512}
              required
              aria-invalid={!(config.command ?? "codex").trim() || (config.command ?? "codex").trim().length > 512}
              onChange={(event) => update({ ...config, command: event.target.value })}
            />
          </label>
          <small>{zh
            ? "Astra 使用本机 Codex CLI 登录态，图片会发送给模型。请使用可信的 CLI 和图片。"
            : "Astra uses your local Codex CLI login and sends images to the model. Use trusted CLI installations and images."
          }</small>
        </>
      ) : (
        <label>
          {anthropic
            ? (zh ? "Anthropic Messages 端点（含 API 前缀）" : "Anthropic Messages endpoint with API prefix")
            : (zh ? "OpenAI 兼容端点（含 API 前缀）" : "Endpoint with API prefix (OpenAI-compatible)")}
          <input
            type="url"
            autoComplete="off"
            spellCheck={false}
            placeholder={anthropic ? "https://api.anthropic.com/v1" : "http://localhost:1234/v1"}
            value={config.endpoint}
            maxLength={MAX_VISION_ENDPOINT_LENGTH}
            required
            aria-invalid={endpointInvalid}
            onChange={(event) => update({ ...config, endpoint: event.target.value })}
          />
        </label>
      )}
      {!isAstraConfig(config) && <label>
        {zh ? "模型 ID" : "Model ID"}
        <input
          autoComplete="off"
          spellCheck={false}
          value={config.model}
          maxLength={256}
          required
          aria-invalid={!config.model.trim() || config.model.length > 256}
          onChange={(event) => update({ ...config, model: event.target.value })}
        />
      </label>}
      {!isAstraConfig(config) && <label>
        {zh ? "API 密钥" : "API key"}
        <input
          type="password"
          autoComplete="off"
          spellCheck={false}
          aria-invalid={anthropic && !config.apiKey.trim()}
          value={config.apiKey}
          onChange={(event) => update({ ...config, apiKey: event.target.value })}
        />
      </label>}
      {needsOptIn && (
        <div className="reference-http-opt-in">
          <label>
            <input
              type="checkbox"
              checked={!!config.allowPlainHttp}
              onChange={(event) => update({ ...config, allowPlainHttp: event.target.checked })}
            />
            {zh ? "允许此端点使用 HTTP" : "Allow HTTP for this endpoint"}
          </label>
          <small>{zh
            ? "仅用于受信任的网络。API 密钥和图片将以明文传输。"
            : "Use only on a trusted network. The API key and images will be sent unencrypted."}</small>
        </div>
      )}
      {!isAstraConfig(config) && <small>{anthropic
        ? (zh ? "使用原生 Messages 接口，模型需支持图片输入。" : "Uses the native Messages API. Choose a model that accepts images.")
        : (zh ? "模型 ID 可编辑。OpenAI 兼容端点需支持 Chat Completions 图片输入。"
          : "Model IDs are editable. OpenAI-compatible endpoints must accept images in Chat Completions.")
      }</small>}
      <button
        type="button"
        className="cym-btn"
        disabled={
          busy || !canVerify
        }
        onClick={check}
      >
        {busy
          ? zh
            ? "检测中…"
            : "Checking…"
          : verified
            ? zh
              ? "视觉已验证 · 重新检测"
              : "Vision verified · Check again"
            : zh
              ? "发送色块测试图，验证视觉"
              : "Verify vision with a colour test image"}
      </button>
      {busy && <ReferenceProgress label={zh ? "等待模型识别色块…" : "Waiting for the model to read the colour tiles…"} />}
      {busy && <button type="button" ref={stopRef} className="cym-btn" onClick={cancelProbe}>
        {zh ? "停止检测" : "Stop check"}
      </button>}
      {saving && <ReferenceProgress label={zh ? "正在保存视觉服务…" : "Saving vision provider…"} />}
      {onSave && (
        <>
          <button type="button" className="cym-btn" disabled={busy || saving || !isVisionProfileValid(config)} onClick={() => void save()}>
            {zh ? "保存配置" : "Save configuration"}
          </button>
          <small>{zh
            ? isAstraConfig(config)
              ? "Astra 使用本机 Codex 登录态，配置保存在本机。"
              : "密钥存入 macOS 钥匙串或 Windows 凭据管理器。清空后保存可移除。"
            : isAstraConfig(config)
              ? "Astra uses the local Codex login. The profile is saved on this device."
              : "The key is saved in macOS Keychain or Windows Credential Manager. Clear the key and save again to remove it."}
          </small>
        </>
      )}
      {!canVerify && invalidMessage && <small role="alert">{invalidMessage}</small>}
      {onProvider && (
        <div className="reference-provider-actions">
          <button
            type="button"
            className="cym-btn"
            disabled={disabled || saving}
            onClick={() => {
              const id = createCustomProvider(zh ? "自定义服务" : "Custom provider");
              onProvider(id);
            }}
          >{zh ? "新建 OpenAI 兼容配置" : "New OpenAI-compatible profile"}</button>
          {providerId?.startsWith("custom-") && (
            <button
              type="button"
              className="cym-btn"
              disabled={disabled || saving}
              onClick={() => {
                void removeProfile();
              }}
            >{zh ? "删除当前配置" : "Remove profile"}</button>
          )}
        </div>
      )}
      {feedback && (
        <div ref={feedbackRef} className="reference-provider-feedback"
          role={feedback.kind === "error" ? "alert" : "status"}>
          {feedback.text}
        </div>
      )}
    </fieldset>
  );
}
