import { useEffect, useRef, useState } from "react";
import { subscribeLog, type LogEntry } from "../utils/logger";
import { useAppStore } from "../store/appStore";
import { commandForKey } from "../utils/shortcuts";
import { listenViewportKeydown } from "../utils/viewportKeyboard";
import { useT } from "../i18n";

/// In-app debug log viewer (iteration 59). Tauri release builds disable the
/// webview devtools, so the existing console.* diagnostics are invisible to the
/// user. This panel renders the same log ring directly in the app so the
/// seed-click / segmentation diagnostics can be read without devtools.
///
/// Toggled with Ctrl+Shift+L or the 🐞 button in the status bar (the panel
/// used to own a floating bottom-right button, but it covered the status
/// bar's language switch). Auto-scrolls to the newest entry.
export function DebugLogViewer() {
  const t = useT();
  const open = useAppStore((s) => s.debugLogOpen);
  const setOpen = useAppStore((s) => s.setDebugLogOpen);
  const [entries, setEntries] = useState<LogEntry[]>([]);
  const scrollRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    // Hotkey: Ctrl+Shift+L toggles the panel.
    const onKey = (e: KeyboardEvent) => {
      if (commandForKey(e) === "debugLog") {
        e.preventDefault();
        setOpen(!open);
      }
    };
    return listenViewportKeydown(onKey);
  }, [open, setOpen]);

  useEffect(() => {
    if (!open) return;
    const unsub = subscribeLog(setEntries);
    return unsub;
  }, [open]);

  useEffect(() => {
    if (open && scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [entries, open]);

  return (
    <>
      {open && (
        <div
          style={{
            position: "fixed",
            bottom: 56,
            right: 12,
            zIndex: 900,
            width: 460,
            maxWidth: "92vw",
            height: 320,
            maxHeight: "70vh",
            display: "flex",
            flexDirection: "column",
            background: "var(--debug-bg)",
            border: "1px solid var(--accent, #4a9eff)",
            borderRadius: 8,
            boxShadow: "0 8px 32px rgba(0,0,0,0.6)",
            overflow: "hidden",
          }}
        >
          <div
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              padding: "6px 10px",
              borderBottom: "1px solid var(--border, #333)",
              color: "var(--text-1)",
              fontSize: 12,
            }}
          >
            <span>{t("debugLog.title", entries.length)}</span>
            <button
              onClick={() => setEntries([])}
              style={{
                background: "transparent",
                border: "1px solid var(--border, #555)",
                color: "var(--text-2)",
                borderRadius: 4,
                padding: "2px 8px",
                cursor: "pointer",
                fontSize: 11,
              }}
            >
              {t("debugLog.clear")}
            </button>
          </div>
          <div
            ref={scrollRef}
            style={{
              flex: 1,
              overflowY: "auto",
              padding: 8,
              fontFamily: "ui-monospace, Menlo, Consolas, monospace",
              fontSize: 11,
              lineHeight: 1.45,
            }}
          >
            {entries.length === 0 && (
              <div style={{ color: "var(--text-3)" }}>{t("debugLog.empty")}</div>
            )}
            {entries.map((e, i) => (
              <div
                key={i}
                style={{
                  color:
                    e.level === "error"
                      ? "var(--danger-border)"
                      : e.level === "warn"
                      ? "var(--accent-text)"
                      : e.level === "info"
                      ? "var(--text-1)"
                      : "var(--text-2)",
                  whiteSpace: "pre-wrap",
                  wordBreak: "break-all",
                }}
              >
                <span style={{ opacity: 0.6 }}>{e.ts}</span>{" "}
                <span style={{ fontWeight: 700 }}>[{e.tag}]</span> {e.msg}
                {e.data !== undefined && (
                  <div style={{ opacity: 0.7, paddingLeft: 8 }}>
                    {JSON.stringify(e.data)}
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>
      )}
    </>
  );
}
