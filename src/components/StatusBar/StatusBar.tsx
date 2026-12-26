import { WorkspaceIcon } from "../WorkspaceIcon";
import { useAppStore } from "../../store/appStore";
import { useT } from "../../i18n";
import { hintKeyForTool } from "../../utils/controlsHint";

export function StatusBar({
  onOpenPreferences,
}: {
  onOpenPreferences?: () => void;
}) {
  const t = useT();
  const statusMessage = useAppStore((s) => s.statusMessage);
  const meshData = useAppStore((s) => s.meshData);
  const activeTool = useAppStore((s) => s.activeTool);
  const gradientEnabled = useAppStore(s => s.gradientEnabled && !s.meshData?.texturePainting);
  const language = useAppStore((s) => s.language);
  const setLanguage = useAppStore((s) => s.setLanguage);
  const theme = useAppStore((s) => s.theme);
  const setTheme = useAppStore((s) => s.setTheme);
  const debugLogOpen = useAppStore((s) => s.debugLogOpen);
  const setDebugLogOpen = useAppStore((s) => s.setDebugLogOpen);

  const hint = t(hintKeyForTool(activeTool, gradientEnabled));
  return (
    <footer className="workspace-status">
      <span className="status-message" role="status" title={t(statusMessage)}>
        <span className="status-feedback" key={statusMessage}>{t(statusMessage)}</span>
      </span>
      {meshData && <>
        <span className="status-metric">{t("status.faces")} <strong>{meshData.faceCount.toLocaleString()}</strong></span>
        <span className="status-hint" title={hint}>{hint}</span>
      </>}
      <div className="status-actions">
        <button title={t("debugLog.openTitle")} aria-label={t("debugLog.openTitle")} aria-pressed={debugLogOpen}
          onClick={() => setDebugLogOpen(!debugLogOpen)}><WorkspaceIcon name="log" size={15} /></button>
        {onOpenPreferences && <button title={t("prefs.title")} aria-label={t("prefs.title")}
          onClick={event => {
            event.currentTarget.focus({ preventScroll: true });
            onOpenPreferences();
          }}><WorkspaceIcon name="settings" size={15} /></button>}
        <button title={t("theme.toggle")} aria-label={t("theme.toggle")}
          onClick={() => setTheme(theme === "dark" ? "light" : "dark")}><WorkspaceIcon name={theme === "dark" ? "sun" : "moon"} size={15} /></button>
        <button title={language === "zh" ? "Switch to English" : "切换到中文"}
          onClick={() => setLanguage(language === "zh" ? "en" : "zh")}>{t("lang.switch")}</button>
      </div>
    </footer>
  );
}
