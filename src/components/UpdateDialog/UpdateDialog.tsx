import { WorkspaceIcon } from "../WorkspaceIcon";
import { useEffect, useLayoutEffect, useRef } from "react";
import { listen } from "@tauri-apps/api/event";
import { openUrl } from "@tauri-apps/plugin-opener";
import { useAppStore } from "../../store/appStore";
import { hasUnsavedWork, restartBusy, useUpdateStore } from "../../store/updateStore";
import { useT } from "../../i18n";
import { log } from "../../utils/logger";
import "./updateDialog.css";

const BYTES_PER_MB = 1048576;
const mb = (bytes: number) => (bytes / BYTES_PER_MB).toFixed(1);

/** Automatic checks stay in Help. Only a user action opens this dialog. */
export function UpdateDialog() {
  const t = useT();
  const phase = useUpdateStore((s) => s.phase);
  const info = useUpdateStore((s) => s.info);
  const errorReason = useUpdateStore((s) => s.errorReason);
  const errorFrom = useUpdateStore((s) => s.errorFrom);
  const progress = useUpdateStore((s) => s.progress);
  const dirty = useAppStore(hasUnsavedWork);
  const busy = useAppStore(restartBusy);
  const dialog = useRef<HTMLDialogElement>(null);

  const store = useUpdateStore;

  useEffect(() => {
    if (phase !== "downloading") return;
    let disposed = false;
    let unlisten: (() => void) | undefined;
    listen<{ received: number; total: number }>("update:download-progress", (e) => {
      store.getState().setProgress(e.payload.received, e.payload.total);
    })
      .then((fn) => {
        if (disposed) fn();
        else unlisten = fn;
      })
      .catch((e) => log.error("update", "progress listen failed", { error: String(e) }));
    return () => {
      disposed = true;
      unlisten?.();
    };
  }, [phase, store]);

  const visible = phase !== "idle" && phase !== "background" && phase !== "notice" && phase !== "cancelling";
  useLayoutEffect(() => {
    const node = dialog.current;
    if (!visible || !node) return;
    const opener = document.activeElement;
    if (typeof node.showModal === "function") node.showModal();
    else node.open = true;
    return () => {
      node.close?.();
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus({preventScroll:true});
    };
  }, [visible]);

  // Changing phases can replace every button. Keep Enter away from downloads and restarts.
  useLayoutEffect(() => {
    const node = dialog.current;
    if (node) (node.querySelector<HTMLElement>("[data-safe-focus]") ?? node).focus();
  }, [phase]);

  if (!visible) return null;
  const dismissable = phase === "checking" || phase === "available" || phase === "upToDate" || phase === "error";

  // One line, reused: updating closes the app, unexported paint dies with it.
  const unsavedHint =
    (phase === "available" || phase === "ready") && dirty ? (
      <div style={styles.warnHint}><WorkspaceIcon name="warning" size={20} /> {t("update.unsavedWorkHint")}</div>
    ) : null;

  let body: React.ReactNode = null;

  if (phase === "checking") {
    body = (
      <>
        <div role="status" style={styles.body}>{t("update.checking")}</div>
        <div style={styles.btnRow}>
          <button className="cym-btn" data-safe-focus style={styles.btnSecondary} onClick={() => store.getState().dismiss()}>
            {t("update.cancel")}
          </button>
        </div>
      </>
    );
  } else if (phase === "upToDate") {
    body = (
      <>
        <div style={styles.titleRow}>
          <span style={{ fontSize: 20 }} aria-hidden>
            <WorkspaceIcon name="status" size={20} />
          </span>
          <span style={styles.title}>{t("update.upToDateTitle")}</span>
        </div>
        <div style={styles.body}>{t("update.upToDateBody", info?.current ?? __APP_VERSION__)}</div>
        <div style={styles.btnRow}>
          <button className="cym-btn" data-safe-focus style={styles.btnSecondary} onClick={() => store.getState().dismiss()}>
            {t("update.close")}
          </button>
        </div>
      </>
    );
  } else if (phase === "available" && info) {
    body = (
      <>
        <div style={styles.titleRow}>
          <span style={{ fontSize: 20 }} aria-hidden>
            <WorkspaceIcon name="download" size={20} />
          </span>
          <span style={styles.title}>{t("update.availableTitle", `v${info.latest}`)}</span>
        </div>
        <div style={styles.body}>
          {t("update.currentVersion", `v${info.current}`)}
          {info.assetSize > 0 ? ` · ${t("update.installerSize", mb(info.assetSize))}` : ""}
        </div>
        {info.notes ? (
          <div style={styles.notes} role="note">
            {info.notes}
          </div>
        ) : null}
        {unsavedHint}
        <div style={styles.btnRow}>
          {info.canAutoInstall ? (
            <button className="cym-btn" style={styles.btnPrimary} onClick={() => store.getState().updateNow()}>
              {t("update.updateNow")}
            </button>
          ) : (
            <button
              className="cym-btn"
              style={styles.btnPrimary}
              onClick={() => info.releaseUrl && openUrl(info.releaseUrl).catch((e) => log.error("update", "openUrl failed", { error: String(e) }))}
            >
              {t("update.goToRelease")}
            </button>
          )}
          <button className="cym-btn" data-safe-focus style={styles.btnSecondary} onClick={() => store.getState().later()}>
            {t("update.later")}
          </button>
        </div>
        <div style={styles.linkRow}>
          <button className="cym-btn" style={styles.btnLink} onClick={() => store.getState().skipVersion()}>
            {t("update.skipVersion")}
          </button>
          <button className="cym-btn" style={styles.btnLink} onClick={() => store.getState().neverRemind()}>
            {t("update.neverRemind")}
          </button>
        </div>
      </>
    );
  } else if (phase === "downloading") {
    const pct = progress.total > 0 ? Math.min(100, (progress.received / progress.total) * 100) : 0;
    body = (
      <>
        <div style={styles.titleRow}>
          <span style={{ fontSize: 20 }} aria-hidden>
            <WorkspaceIcon name="download" size={20} />
          </span>
          <span style={styles.title}>{t("update.downloading")}</span>
        </div>
        <div className="workspace-progress" aria-label={t("update.downloading")} style={styles.track} role="progressbar" aria-valuenow={progress.total > 0 ? Math.round(pct) : undefined} aria-valuemin={0} aria-valuemax={100}>
          <div style={{ ...styles.fill, width: `${pct}%` }} />
        </div>
        <div style={styles.body}>
          {progress.total > 0
            ? t("update.progressMb", mb(progress.received), mb(progress.total))
            : t("update.progressBare", mb(progress.received))}
        </div>
        <div style={styles.btnRow}>
          <button className="cym-btn" style={styles.btnSecondary} onClick={() => store.getState().cancelDownload()}>
            {t("update.cancel")}
          </button>
        </div>
      </>
    );
  } else if (phase === "ready" && info) {
    body = (
      <>
        <div style={styles.titleRow}>
          <span style={{ fontSize: 20 }} aria-hidden>
            <WorkspaceIcon name="display" size={20} />
          </span>
          <span style={styles.title}>{t("update.downloadComplete")}</span>
        </div>
        <div style={styles.body}>{t(dirty ? "update.returnHint" : "update.readyBody", `v${info.latest}`)}</div>
        {unsavedHint}
        <div style={styles.btnRow}>
          <button key={dirty ? "discard" : "install"} className="cym-btn" disabled={busy}
            style={dirty ? styles.btnDiscard : styles.btnPrimary} onClick={() => void store.getState().installNow(dirty)}>
            {t(dirty ? "update.discardAndInstall" : "update.installNow")}
          </button>
          <button className="cym-btn" data-safe-focus style={dirty ? styles.btnPrimary : styles.btnSecondary}
            onClick={() => store.getState().discardAndClose()}>
            {t(dirty ? "update.returnToSave" : "update.cancel")}
          </button>
        </div>
      </>
    );
  } else if (phase === "installing") {
    body = (
      <>
        <div style={styles.titleRow}>
          <span style={{ fontSize: 20 }} aria-hidden>
            <WorkspaceIcon name="settings" size={20} />
          </span>
          <span style={styles.title}>{t("update.installingTitle")}</span>
        </div>
        <div style={styles.body}>{t("update.installing")}</div>
      </>
    );
  } else if (phase === "error") {
    body = (
      <>
        <div style={styles.titleRow}>
          <span style={{ fontSize: 20 }} aria-hidden>
            <WorkspaceIcon name="error" size={20} />
          </span>
          <span style={styles.title}>{t("update.failedTitle")}</span>
        </div>
        <div style={styles.body}>{errorReason ?? t("update.failedGeneric")}</div>
        {unsavedHint}
        <div style={styles.btnRow}>
          {/* Retry re-runs the step that actually failed: re-check for a check
              failure, re-download for a download failure. Install failures get
              no retry (the launcher already refused) — page + close only. */}
          {errorFrom === "download" ? (
            <button className="cym-btn" style={styles.btnPrimary} onClick={() => store.getState().updateNow()}>
              {t("update.retry")}
            </button>
          ) : errorFrom === "check" ? (
            <button className="cym-btn" style={styles.btnPrimary} onClick={() => store.getState().startManualCheck()}>
              {t("update.retry")}
            </button>
          ) : null}
          {info?.releaseUrl ? (
            <button
              className="cym-btn"
              style={styles.btnSecondary}
              onClick={() => info.releaseUrl && openUrl(info.releaseUrl).catch((e) => log.error("update", "openUrl failed", { error: String(e) }))}
            >
              {t("update.goToRelease")}
            </button>
          ) : null}
          <button className="cym-btn" data-safe-focus style={styles.btnSecondary} onClick={() => store.getState().dismiss()}>
            {t("update.close")}
          </button>
        </div>
      </>
    );
  }

  return (
    <dialog ref={dialog} className="workspace-update" tabIndex={-1}
      role={phase === "installing" ? "alertdialog" : "dialog"}
      aria-modal="true" aria-label={t("menu.checkUpdates")}
      aria-live={phase === "installing" ? "assertive" : undefined}
      onKeyDown={e => {
        if (e.key !== "Escape" || e.nativeEvent.isComposing || e.keyCode === 229) return;
        e.preventDefault();
        e.stopPropagation();
        if (dismissable) store.getState().later();
      }}
      onCancel={e => { e.preventDefault(); if (dismissable) store.getState().later(); }}
      onClick={e => { if (e.target === e.currentTarget && dismissable) store.getState().later(); }}>
      <div style={{padding:18}}>{body}</div>
    </dialog>
  );
}

const styles: Record<string, React.CSSProperties> = {
  titleRow: {
    display: "flex",
    alignItems: "center",
    gap: 8,
    marginBottom: 6,
  },
  title: {
    fontSize: 15,
    fontWeight: 700,
  },
  body: {
    fontSize: 12.5,
    color: "var(--text-2, #aaa)",
    lineHeight: 1.6,
    marginTop: 4,
  },
  notes: {
    marginTop: 10,
    maxHeight: 160,
    overflowY: "auto",
    whiteSpace: "pre-wrap",
    wordBreak: "break-word",
    fontSize: 12,
    lineHeight: 1.55,
    color: "var(--text-2, #aaa)",
    background: "var(--bg-elevated, #252525)",
    border: "1px solid var(--border, #555)",
    borderRadius: 6,
    padding: "8px 10px",
  },
  warnHint: {
    display: "flex",
    alignItems: "center",
    gap: 8,
    marginTop: 10,
    fontSize: 12,
    lineHeight: 1.5,
    color: "var(--text-1)",
  },
  track: {
    marginTop: 12,
    height: 8,
    borderRadius: 4,
    background: "var(--bg-elevated, #252525)",
    border: "1px solid var(--border, #555)",
    overflow: "hidden",
  },
  fill: {
    height: "100%",
    background: "var(--accent, #3a5a7a)",
    transition: "width 120ms linear",
  },
  btnRow: {
    display: "flex",
    flexWrap: "wrap",
    justifyContent: "flex-end",
    gap: 8,
    marginTop: 14,
  },
  linkRow: {
    display: "flex",
    flexWrap: "wrap",
    justifyContent: "flex-end",
    gap: 14,
    marginTop: 10,
  },
  btnDiscard: {
    padding: "6px 12px", background: "transparent", color: "var(--danger-border)",
    border: "1px solid var(--danger-border)", borderRadius: 6, cursor: "pointer", fontSize: 12,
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
  btnSecondary: {
    padding: "6px 14px",
    border: "1px solid var(--border, #555)",
    background: "transparent",
    color: "var(--text-1, #eee)",
    borderRadius: 6,
    cursor: "pointer",
    fontSize: 13,
  },
  btnLink: {
    padding: 0,
    border: "none",
    background: "transparent",
    color: "var(--text-3, #888)",
    cursor: "pointer",
    fontSize: 12,
    textDecoration: "underline",
  },
};
