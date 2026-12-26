import { pendingEdits } from "../utils/pendingEdits";
import { useEffect, useId, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { ShortcutReference } from "./ShortcutReference";
import { invoke } from "@tauri-apps/api/core";
import { openUrl } from "@tauri-apps/plugin-opener";
import { getCurrentWindow } from "@tauri-apps/api/window";
import { useAppStore } from "../store/appStore";
import { useUpdateStore } from "../store/updateStore";
import { useProjectSave } from "../hooks/useProjectSave";
import { useT } from "../i18n";
import { log } from "../utils/logger";
import { useTauriCommand } from "../hooks/useTauriCommand";
import { useUndoRedo } from "../hooks/useHistory";
import { commandForKey, shortcutLabel, type CommandShortcut } from "../utils/shortcuts";
import { listenViewportKeydown } from "../utils/viewportKeyboard";
import { WorkspaceIcon } from "./WorkspaceIcon";
import { navigationLabel } from "./Toolbar/navigationLabels";
import "./Toolbar/toolbar.css";
import { ExportDialog } from "./ExportDialog/ExportDialog";

/** GitHub Pages site (docs/ tree, deployed by deploy-docs.yml). The site root
 *  redirects to docs/README.html; the manuals and example gallery are the
 *  pages users actually need from the Help menu. */
const SITE_URL = "https://zackaryshen.github.io/ColorYourModel";
const MANUAL_URL: Record<"zh" | "en", string> = {
  zh: `${SITE_URL}/docs/user-guide/manual.html`,
  en: `${SITE_URL}/docs/user-guide/manual.en.html`,
};
const EXAMPLES_URL = `${SITE_URL}/docs/cases/examples.html`;
const REPO_URL = "https://github.com/ZackaryShen/ColorYourModel";
const DISCUSSIONS_URL = `${REPO_URL}/discussions`;
const NEW_ISSUE_URL = `${REPO_URL}/issues/new/choose`;
const FEEDBACK_URL = "https://coloryourmodel-feedback.zackaryshen.workers.dev";

function feedbackFormUrl(language: "zh" | "en", theme: "light" | "dark") {
  const endpoint = (import.meta.env.VITE_FEEDBACK_URL ?? FEEDBACK_URL).trim();
  if (!endpoint) return;
  let url: URL;
  try {
    url = new URL(endpoint);
  } catch {
    return;
  }
  const local = import.meta.env.DEV && url.protocol === "http:" &&
    (url.hostname === "localhost" || url.hostname === "127.0.0.1");
  if ((!local && url.protocol !== "https:") || url.username || url.password) return;
  url.searchParams.set("lang", language);
  url.searchParams.set("version", __APP_VERSION__);
  url.searchParams.set("theme", theme);
  return url.href;
}

const menuOrder = ["file", "view", "help"] as const;
type MenuId = typeof menuOrder[number];

/**
 * Classic top menu bar (File / View / Help) — the conventional entry points
 * (import/export, language & theme, docs, about, quit) that desktop apps are
 * expected to have, in addition to the left tool Toolbar. Quit goes through
 * getCurrentWindow().close() so the paint-dirty exit confirmation (issue #7)
 * applies to menu-triggered exits too.
 */
export function MenuBar({
  onOpenPreferences,
  onImport,
  documents,
}: {
  documents?: React.ReactNode;
  onOpenPreferences?: () => void;
  onImport: () => Promise<void>;
}) {
  const t = useT();
  const [openMenu, setOpenMenu] = useState<MenuId | null>(null);
  const [exportDialogOpen, setExportDialogOpen] = useState(false);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const menuPrefix = useId();
  const shortcutOrigin = useRef<HTMLElement | null>(null);
  const [aboutOpen, setAboutOpen] = useState(false);
  const { saveProject, saveProjectAs } = useProjectSave();

  const language = useAppStore((s) => s.language);
  const tips = useAppStore(s => s.tooltipsEnabled);
  const notice = useUpdateStore(s => s.phase === "notice" ? s.info?.latest : null);
  const cancelling = useUpdateStore(s => s.phase === "cancelling");
  const updateLabel = notice ? t("update.availableTitle", "v" + notice) : undefined;
  const setLanguage = useAppStore((s) => s.setLanguage);
  const theme = useAppStore((s) => s.theme);
  const setTheme = useAppStore((s) => s.setTheme);
  const debugLogOpen = useAppStore((s) => s.debugLogOpen);
  const historyPanelOpen = useAppStore((s) => s.historyPanelOpen);
  const setHistoryPanelOpen = useAppStore((s) => s.setHistoryPanelOpen);
  const setDebugLogOpen = useAppStore((s) => s.setDebugLogOpen);
  const hasMesh = useAppStore(s => s.meshData !== null);
  const busy = useAppStore(s => s.isLoading || s.importBusy || s.saveBusy || !!s.pendingImportPath || s.pendingCloseTabId != null);
  const openExport = async () => {
    const pending = pendingEdits();
    if (pending) await pending;
    const state = useAppStore.getState();
    if (state.meshData && !state.isLoading && !state.importBusy && !state.saveBusy &&
        !state.pendingImportPath && state.pendingCloseTabId == null) setExportDialogOpen(true);
  };
  const busyReason = busy ? t("toolbar.operationInProgress") : undefined;
  const modelReason = busyReason ?? (!hasMesh ? t("toolbar.modelRequired") : undefined);
  const { undo, redo, canUndo, canRedo, hasLassoDraft } = useUndoRedo(useTauriCommand());

  const barRef = useRef<HTMLElement>(null);
  const feedbackOpening = useRef(false);

  const trigger = (id: MenuId) => barRef.current?.querySelector<HTMLButtonElement>(`[data-menu-trigger="${id}"]`);
  function showShortcuts() {
    shortcutOrigin.current = openMenu ? trigger(openMenu) ?? null : document.activeElement as HTMLElement | null;
    setShortcutsOpen(true);
  }

  function onMenuKey(e: React.KeyboardEvent, id: MenuId) {
    if (e.nativeEvent.isComposing || e.altKey || e.metaKey || e.ctrlKey) return;
    const items = () => Array.from(barRef.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]') ?? []);
    const openAt = (next: MenuId, last = false) => {
      flushSync(() => setOpenMenu(next));
      const list = items();
      list[last ? list.length - 1 : 0]?.focus();
    };
    switch (e.key) {
      case "ArrowLeft": case "ArrowRight": {
        const next = menuOrder[(menuOrder.indexOf(id) + (e.key === "ArrowRight" ? 1 : 2)) % menuOrder.length];
        if (openMenu) openAt(next);
        else trigger(next)?.focus();
        break;
      }
      case "ArrowUp": case "ArrowDown": {
        const list = items();
        const index = list.indexOf(document.activeElement as HTMLButtonElement);
        if (index < 0) openAt(id, e.key === "ArrowUp");
        else list[(index + (e.key === "ArrowDown" ? 1 : list.length - 1)) % list.length].focus();
        break;
      }
      case "Home": case "End":
        if (!openMenu) return;
        openAt(id, e.key === "End"); break;
      case "Enter": case " ":
        if (e.target !== trigger(id)) return;
        openAt(id); break;
      case "Escape":
        if (!openMenu) return;
        setOpenMenu(null); trigger(id)?.focus(); break;
      case "Tab":
        if (openMenu) { trigger(id)?.focus(); setOpenMenu(null); }
        return;
      default: return;
    }
    e.preventDefault();
    e.stopPropagation();
  }

  useEffect(() => {
    if (!openMenu) return;
    const closeOutside = (e: Event) => {
      if (e.target instanceof Element && !e.target.closest("[data-workspace-menu]")) setOpenMenu(null);
    };
    document.addEventListener("pointerdown", closeOutside);
    document.addEventListener("focusin", closeOutside);
    return () => {
      document.removeEventListener("pointerdown", closeOutside);
      document.removeEventListener("focusin", closeOutside);
    };
  }, [openMenu]);

  useEffect(() => listenViewportKeydown(event => {
    if (event.key !== "?" || event.altKey || event.metaKey || event.ctrlKey) return;
    event.preventDefault();
    shortcutOrigin.current = document.activeElement as HTMLElement | null;
    setShortcutsOpen(true);
  }), []);

  useEffect(() => listenViewportKeydown(event => {
    const command = commandForKey(event);
    if (!command || command === "undo" || command === "redo" || command === "debugLog") return;
    event.preventDefault();
    if (command === "import") { void onImport(); return; }
    if (modelReason) return;
    if (command === "save") void saveProject();
    if (command === "saveAs") void saveProjectAs();
    if (command === "export") void openExport();
  }), [onImport, modelReason, saveProject, saveProjectAs]);

  const act = (fn: () => void) => () => {
    if (openMenu) trigger(openMenu)?.focus();
    setOpenMenu(null);
    fn();
  };
  const openExternal = (url: string, failureMessage?: string) => {
    openUrl(url).catch((e) => {
      log.error("MenuBar", "openUrl failed", { url, error: String(e) });
      if (failureMessage) useAppStore.getState().setStatusMessage(failureMessage);
    });
  };
  const feedbackUrl = feedbackFormUrl(language, theme);
  const openFeedback = async () => {
    if (!feedbackUrl) {
      openExternal(NEW_ISSUE_URL, t("menu.feedbackFallbackFailed"));
      return;
    }
    if (feedbackOpening.current) return;
    feedbackOpening.current = true;
    try {
      await invoke("open_feedback_window", { url: feedbackUrl, title: t("menu.feedbackWindow") });
    } catch (error) {
      log.error("MenuBar", "open feedback window failed", { error: String(error) });
      useAppStore.getState().setStatusMessage(t("menu.feedbackOpenFailed"));
    } finally {
      feedbackOpening.current = false;
    }
  };

  const menus: {
    id: MenuId;
    label: string;
    items: (
      | { kind: "item"; label: string; shortcut?: CommandShortcut | "?"; disabled?: boolean; hint?: string; danger?: boolean; onClick: () => void }
      | { kind: "sep" }
    )[];
  }[] = [
    {
      id: "file",
      label: t("menu.file"),
      items: [
        { kind: "item", label: t("menu.import"), shortcut: "import", disabled: busy, hint: busyReason ?? t("toolbar.importTip"), onClick: () => onImport() },
        {
          kind: "item",
          label: t("menu.save"), shortcut: "save",
          disabled: !!modelReason,
          hint: modelReason ?? t("toolbar.saveProjectTip"),
          onClick: () => void saveProject(),
        },
        {
          kind: "item",
          label: t("menu.saveAs"), shortcut: "saveAs",
          disabled: !!modelReason,
          hint: modelReason,
          onClick: () => void saveProjectAs(),
        },
        { kind: "sep" },
        {
          kind: "item",
          label: t("menu.export"), shortcut: "export",
          disabled: !!modelReason,
          hint: modelReason,
          onClick: () => void openExport(),
        },
        { kind: "sep" },
        // close() re-enters the onCloseRequested handler, so unexported work
        // still gets the exit confirmation; a clean state just closes.
        {
          kind: "item",
          label: t("menu.quit"),
          danger: true,
          onClick: () => {
            getCurrentWindow()
              .close()
              .catch((e) => {
                // Denied permission or a closed window must not fail silently —
                // GUI audit 2026-10-02 (B2): without this catch a missing
                // capability made the Quit item a dead button in release.
                log.error("MenuBar", "window.close failed", { error: String(e) });
                useAppStore.getState().setStatusMessage(t("menu.quitFailed"));
              });
          },
        },
      ],
    },
    {
      id: "view",
      label: t("menu.view"),
      items: [
        // GUI audit round 3 (B18): the View menu previously held no camera
        // command at all — every 3D app puts a view reset here.
        { kind: "item", label: t("menu.resetView"), onClick: () => useAppStore.getState().bumpViewReset() },
        { kind: "sep" },
        { kind: "item", label: t("menu.language"), onClick: () => setLanguage(language === "zh" ? "en" : "zh") },
        { kind: "item", label: theme === "dark" ? t("menu.themeToLight") : t("menu.themeToDark"), onClick: () => setTheme(theme === "dark" ? "light" : "dark") },
        { kind: "sep" },
        { kind: "item", label: t("menu.historyPanel"), onClick: () => setHistoryPanelOpen(!historyPanelOpen) },
        { kind: "item", label: t("menu.debugLog"), shortcut: "debugLog", onClick: () => setDebugLogOpen(!debugLogOpen) },
      ],
    },
    {
      id: "help",
      label: t("menu.help"),
      items: [
        { kind: "item", label: language === "zh" ? "键盘快捷键" : "Keyboard shortcuts", shortcut: "?", onClick: showShortcuts },
        // Developer-mode entry: per-feature experimental switches live in the
        // Preferences dialog (also reachable via the StatusBar ⚙ button).
        ...(onOpenPreferences
          ? [
              { kind: "item" as const, label: t("menu.preferences"), onClick: onOpenPreferences },
              { kind: "sep" as const },
            ]
          : []),
        // Language-aware manual: the zh UI links the Chinese manual, the en
        // UI the English one (both exist in the deployed docs tree).
        { kind: "item", label: t("menu.userGuide"), onClick: () => openExternal(MANUAL_URL[language]) },
        { kind: "item", label: t("menu.examples"), onClick: () => openExternal(EXAMPLES_URL) },
        { kind: "item", label: t("menu.wiki"), onClick: () => openExternal(SITE_URL) },
        { kind: "sep" },
        // Manual update check — always available, ignores the auto-check
        // preference and version skips (asking is consent to see the answer).
        // The updater's own busy-mutex ignores clicks while a download runs.
        { kind: "item", label: cancelling ? t("update.cancelling") : (updateLabel ?? t("menu.checkUpdates")),
          disabled: cancelling, onClick: () => useUpdateStore.getState().startManualCheck() },
        { kind: "sep" },
        {
          kind: "item",
          label: t(feedbackUrl ? "menu.feedback" : "menu.feedbackGitHub"),
          onClick: openFeedback,
        },
        { kind: "item", label: t("menu.discussions"), onClick: () => openExternal(DISCUSSIONS_URL) },
        { kind: "sep" },
        { kind: "item", label: t("menu.about"), onClick: () => setAboutOpen(true) },
      ],
    },
  ];

  return (
    <header ref={barRef} className="workspace-header">
      <span className="workspace-brand" aria-label="ColorYourModel" title="ColorYourModel"><WorkspaceIcon name="display" size={23} /></span>
      {menus.map((m) => (
        <div key={m.id} style={styles.menuWrap} data-workspace-menu onKeyDown={e => onMenuKey(e, m.id)}>
          <button
            className="cym-btn"
            style={{
              ...styles.top,
              ...(openMenu === m.id ? styles.topActive : {}),
            }}
            onClick={event => {
              event.currentTarget.focus({ preventScroll: true });
              setOpenMenu(openMenu === m.id ? null : m.id);
            }}
            data-menu-trigger={m.id}
            aria-description={m.id === "help" ? updateLabel : undefined}
            title={m.id === "help" && tips ? updateLabel : undefined}
            id={menuPrefix + "-trigger-" + m.id}
            aria-controls={openMenu === m.id ? menuPrefix + "-" + m.id : undefined}
            aria-haspopup="menu"
            aria-expanded={openMenu === m.id}
          >
            {m.label}
            {m.id === "help" && notice && <span aria-hidden="true" className="workspace-update-dot" />}
          </button>
          {openMenu === m.id && (
            <div style={styles.dropdown} role="menu" id={menuPrefix + "-" + m.id} aria-labelledby={menuPrefix + "-trigger-" + m.id}>
              {m.items.map((item, i) =>
                item.kind === "sep" ? (
                  <div key={i} style={styles.sep} />
                ) : (
                  <button
                    key={i}
                    className="cym-btn"
                    style={{
                      ...styles.item,
                      ...(item.danger ? styles.itemDanger : {}),
                      ...(item.disabled ? styles.itemDisabled : {}),
                    }}
                    tabIndex={-1}
                    role="menuitem"
                    aria-disabled={item.disabled || undefined}
                    aria-description={item.hint}
                    title={item.hint}
                    onClick={item.disabled ? undefined : act(item.onClick)}
                  >
                    {item.label}
                    {item.shortcut && <kbd aria-hidden="true">{item.shortcut === "?" ? "?" : shortcutLabel(item.shortcut)}</kbd>}
                    {item.disabled && <span aria-hidden="true" className="workspace-menu-reason">{item.hint}</span>}
                  </button>
                )
              )}
            </div>
          )}
        </div>
      ))}
      <div className="workspace-documents">{documents}</div>
      <div className="workspace-history-actions">
        <HeaderCommand name="undo" label={navigationLabel("undo", language)}
          hint={hasLassoDraft ? navigationLabel("undoLasso", language) + " · " + shortcutLabel("undo") : t("toolbar.undo")}
          unavailable={busyReason ?? (!canUndo ? navigationLabel("noUndo", language) : undefined)}
          onClick={act(undo)} />
        <HeaderCommand name="redo" label={navigationLabel("redo", language)} hint={t("toolbar.redo")}
          unavailable={busyReason ?? (!canRedo ? navigationLabel(hasLassoDraft ? "redoLasso" : "noRedo", language) : undefined)}
          onClick={act(redo)} />
      </div>
      <button
        type="button"
        className="workspace-feedback"
        onClick={act(openFeedback)}
        aria-label={t(feedbackUrl ? "menu.feedbackButton" : "menu.feedbackGitHubButton")}
        title={t(feedbackUrl ? "menu.feedbackWindow" : "menu.feedbackGitHub")}
      >
        <WorkspaceIcon name="feedback" size={14} />
      </button>

      <HeaderCommand name="export" label={navigationLabel("export", language)} hint={t("menu.export") + " · " + shortcutLabel("export")}
        unavailable={modelReason} onClick={act(() => void openExport())} />

      {shortcutsOpen && <ShortcutReference onClose={() => {
        flushSync(() => setShortcutsOpen(false));
        shortcutOrigin.current?.focus();
      }} />}
      {exportDialogOpen && <ExportDialog onClose={() => setExportDialogOpen(false)} />}
      {aboutOpen && <AboutDialog onClose={() => setAboutOpen(false)} />}
    </header>
  );
}

function HeaderCommand({ name, label, hint, unavailable, onClick }: {
  name: "undo" | "redo" | "export";
  label: string;
  hint: string;
  unavailable?: string;
  onClick: () => void;
}) {
  const id = useId();
  return <span className="workspace-command" tabIndex={unavailable ? 0 : undefined}
    role={unavailable ? "group" : undefined} aria-label={unavailable ? label : undefined}
    aria-describedby={unavailable ? id : undefined}>
    <button type="button" disabled={!!unavailable} aria-label={label} aria-describedby={id} onClick={onClick}
      className={name === "export" ? "workspace-export" : undefined}>
      <WorkspaceIcon name={name} size={16} /><span className={name === "export" ? undefined : "visually-hidden"}>{label}</span>
    </button>
    <span id={id} role="tooltip" className="workspace-command-hint">{unavailable ?? hint}</span>
  </span>;
}

/// Conventional About box: name/version/stack/licence/repo, same overlay
/// language as the other dialogs. Esc and overlay-click both close. Carries
/// the auto-check toggle so "不再提醒" from the update dialog is always
/// reversible from a discoverable place (update-module plan, config symmetry).
function AboutDialog({ onClose }: { onClose: () => void }) {
  const t = useT();
  const autoCheckEnabled = useUpdateStore((s) => s.autoCheckEnabled);
  const setAutoCheckEnabled = useUpdateStore((s) => s.setAutoCheckEnabled);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const row = (k: string, v: string) => (
    <div style={styles.aboutRow}>
      <span style={styles.aboutKey}>{k}</span>
      <span style={styles.aboutVal}>{v}</span>
    </div>
  );

  return (
    <div style={styles.overlay} onClick={onClose}>
      <div style={styles.dialog} onClick={(e) => e.stopPropagation()} role="dialog" aria-modal="true">
        <div style={styles.aboutTitleRow}>
          <WorkspaceIcon name="display" size={22} />
          <span style={styles.aboutTitle}>ColorYourModel</span>
        </div>
        <div style={styles.aboutDesc}>{t("about.desc")}</div>
        <div style={{ marginTop: 10 }}>
          {row(t("about.version"), `v${__APP_VERSION__}`)}
          {row(t("about.tech"), "Tauri 2 · React 18 · Rust")}
          {row(t("about.license"), "AGPL-3.0")}
          {row(t("about.repo"), REPO_URL)}
        </div>
        <label style={styles.toggleRow}>
          <input
            type="checkbox"
            checked={autoCheckEnabled}
            onChange={(e) => setAutoCheckEnabled(e.target.checked)}
          />
          <span>{t("update.autoCheckToggle")}</span>
        </label>
        <div style={styles.btnRow}>
          <button className="cym-btn" style={styles.btnPrimary} onClick={onClose}>
            {t("about.close")}
          </button>
        </div>
      </div>
    </div>
  );
}

const styles: Record<string, React.CSSProperties> = {
  menuWrap: {
    position: "relative",
  },
  top: {
    padding: "3px 10px",
    border: "none",
    background: "transparent",
    color: "var(--text-2, #aaaaaa)",
    borderRadius: 4,
    cursor: "pointer",
    fontSize: 12,
  },
  topActive: {
    background: "var(--bg-active, #3a5a7a)",
    color: "var(--text-1, #eeeeee)",
  },
  dropdown: {
    position: "absolute",
    top: "100%",
    left: 0,
    minWidth: 200,
    marginTop: 2,
    padding: 4,
    background: "var(--bg-panel, #2d2d2d)",
    border: "1px solid var(--border, #555)",
    borderRadius: 8,
    boxShadow: "0 8px 32px rgba(0,0,0,0.45)",
    display: "flex",
    flexDirection: "column",
    zIndex: 1000,
  },
  item: {
    display: "flex",
    alignItems: "center",
    gap: 12,
    width: "100%",
    textAlign: "left",
    padding: "6px 10px",
    border: "none",
    color: "var(--text-1, #eeeeee)",
    borderRadius: 4,
    cursor: "pointer",
    fontSize: 12.5,
    whiteSpace: "nowrap",
  },
  itemDanger: {
    color: "var(--danger, #e5484d)",
  },
  itemDisabled: {
    color: "var(--text-3, #777)",
    cursor: "not-allowed",
    opacity: 0.6,
  },
  sep: {
    height: 1,
    margin: "4px 8px",
    background: "var(--border, #555)",
  },
  overlay: {
    position: "fixed",
    inset: 0,
    background: "rgba(0,0,0,0.55)",
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
    zIndex: 1100,
  },
  dialog: {
    width: 400,
    background: "var(--bg-panel, #2d2d2d)",
    border: "1px solid var(--border, #555)",
    borderRadius: 10,
    padding: 18,
    color: "var(--text-1, #eee)",
    fontFamily: "inherit",
    boxShadow: "0 8px 32px rgba(0,0,0,0.45)",
  },
  aboutTitleRow: {
    display: "flex",
    alignItems: "center",
    gap: 8,
  },
  aboutTitle: {
    fontSize: 16,
    fontWeight: 700,
  },
  aboutDesc: {
    marginTop: 8,
    fontSize: 12.5,
    color: "var(--text-2, #aaa)",
    lineHeight: 1.6,
  },
  aboutRow: {
    display: "flex",
    gap: 8,
    fontSize: 12,
    lineHeight: 1.8,
  },
  aboutKey: {
    width: 110,
    flexShrink: 0,
    color: "var(--text-3, #888)",
  },
  aboutVal: {
    color: "var(--text-1, #eee)",
    wordBreak: "break-all",
  },
  toggleRow: {
    display: "flex",
    alignItems: "center",
    gap: 6,
    marginTop: 10,
    fontSize: 12,
    color: "var(--text-2, #aaa)",
    cursor: "pointer",
    userSelect: "none",
  },
  btnRow: {
    display: "flex",
    justifyContent: "flex-end",
    gap: 8,
    marginTop: 14,
  },
  btnPrimary: {
    padding: "6px 14px",
    border: "1px solid var(--accent-border, #2b6cb0)",
    background: "var(--accent, #3a5a7a)",
    color: "var(--on-accent)",
    borderRadius: 6,
    cursor: "pointer",
    fontSize: 13,
    fontWeight: 600,
  },
};
