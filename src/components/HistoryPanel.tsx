import { captureTabOwnership, invokeTab, isCurrentTabOwnership, isCurrentTabResult } from "../utils/tabCommand";
import { useCallback, useEffect, useState } from "react";
import { useAppStore } from "../store/appStore";
import { useT } from "../i18n";
import { applyHistoryResult, queueHistoryAction } from "../hooks/useHistory";
import { useTauriCommand } from "../hooks/useTauriCommand";
import { buildHistoryRows, formatHeaderBytes } from "../utils/historyPanel";
import type { HistoryEntriesResult } from "../types/mesh";
import { log } from "../utils/logger";

/**
 * Photoshop-style history panel (issue #22): one row per applied operation
 * (plus the pristine state), a marker on the live state, the redo branch
 * greyed below it. Clicking any row jumps there in ONE backend call
 * (`history_jump`); the result rides the same applyHistoryResult bridge as
 * undo/redo, whose flag update bumps `historyVersion` — which refetches this
 * panel. New operations truncate the redo branch on the backend already
 * (`drop_redo`); the next fetch simply shows fewer rows.
 */
export function HistoryPanel() {
  const t = useT();
  const meshData = useAppStore((s) => s.meshData);
  const historyVersion = useAppStore((s) => s.historyVersion);
  const economy = useAppStore(s => s.renderQuality === "economy");
  const zh = useAppStore(s => s.language === "zh");
  const setStatusMessage = useAppStore((s) => s.setStatusMessage);
  const { historyEntries, historyJump } = useTauriCommand();
  const [snapshot, setSnapshot] = useState<{ data: HistoryEntriesResult; owner: ReturnType<typeof captureTabOwnership> } | null>(null);
  const data = snapshot && isCurrentTabOwnership(snapshot.owner) ? snapshot.data : null;
  const [jumping, setJumping] = useState(false);
  const [hover, setHover] = useState<{ depth: number; left: number; top: number } | null>(null);
  const [preview, setPreview] = useState<{ depth: number; url: string | null } | null>(null);

  useEffect(() => {
    setHover(null);
  }, [historyVersion, snapshot, economy, meshData, jumping]);

  useEffect(() => {
    setPreview(null);
    if (!hover || !data || !snapshot || economy || jumping) return;
    let active = true;
    const { owner } = snapshot;
    const timer = window.setTimeout(async () => {
      if (!active || !isCurrentTabOwnership(owner)) return;
      const url = await invokeTab<string | null>("history_preview", {
        current: data.current, target: hover.depth,
      }, owner.tabId).catch(() => null);
      if (active && isCurrentTabOwnership(owner))
        setPreview({ depth: hover.depth, url: typeof url === "string" ? url : null });
    }, 240);
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [hover, data, snapshot, economy, jumping]);

  // Refetch whenever the timeline may have moved (version bump) or a model
  // (re)loaded (panel state is per model, resetting on import like the
  // timeline itself). Identified deps only: the wrappers change identity
  // every render by design.
  const fetchEntries = useCallback(async () => {
    const owner = captureTabOwnership();
    const res = await historyEntries();
    if (res && isCurrentTabOwnership(owner) && isCurrentTabResult(res)) setSnapshot({ data: res, owner });
  }, [historyEntries]);

  useEffect(() => {
    void fetchEntries();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [historyVersion, meshData]);

  const onJump = async (depth: number) => {
    if (!data || !snapshot || jumping || depth === data.current) return;
    const owner = snapshot.owner;
    setJumping(true);
    try {
      await queueHistoryAction(async () => {
        if (!isCurrentTabOwnership(owner)) return;
        const result = await historyJump(depth);
        if (result && isCurrentTabOwnership(owner) && isCurrentTabResult(result)) {
          applyHistoryResult(result);
          setStatusMessage(t("history.jumped", depth));
        }
      });
    } catch (e) {
      log.error("HistoryPanel", "jump failed", { depth, error: String(e) });
      if (isCurrentTabOwnership(owner)) setStatusMessage(`${t("history.jumpFailed")}: ${e}`);
    } finally {
      setJumping(false);
    }
  };

  const rows = buildHistoryRows(data?.entries ?? [], data?.current ?? 0);

  return (
    <div style={styles.panel} role="listbox" aria-label={t("history.title")}
      onMouseLeave={() => setHover(null)} onWheel={() => setHover(null)}>
      {data && <div style={styles.header}>
          <span style={styles.headerMeta}>
            {t("history.header", data.current, data.maxDepth, formatHeaderBytes(data.bytes))}
          </span>
      </div>}
      {meshData?.historyDropped && <p role="status" style={{ margin: "6px 10px", fontSize: 12, color: "var(--text-2)" }}>{t("status.historyDropped")}</p>}
      <div style={styles.list}>
        {rows.map((row) => (
          <button
            key={row.depth}
            className="cym-btn"
            style={{
              ...styles.row,
              ...(row.isCurrent ? styles.rowCurrent : {}),
              ...(row.isRedo ? styles.rowRedo : {}),
            }}
            onClick={() => void onJump(row.depth)}
            onMouseEnter={event => {
              if (economy || row.isCurrent || jumping) return;
              const box = event.currentTarget.getBoundingClientRect();
              setHover({
                depth: row.depth,
                left: Math.max(8, box.left - 176),
                top: Math.max(8, Math.min(box.top - 64, window.innerHeight - 216)),
              });
            }}
            onMouseLeave={() => setHover(null)}
            disabled={!data || row.isCurrent || jumping}
            title={economy ? (row.isRedo ? t("history.redoHint") : t("history.undoHint")) : undefined}
            role="option"
            aria-selected={row.isCurrent}
          >
            <span style={styles.icon} aria-hidden>{row.isCurrent ? "●" : "○"}</span>
            <span style={styles.rowLabel}>
              {row.kind ? t(`history.op.${row.kind}`) : t("history.pristine")}
            </span>
            {row.faceCount !== null && (
              <span style={styles.faces}>{t("history.faces", row.faceCount.toLocaleString())}</span>
            )}
          </button>
        ))}
        {data && data.entries.length === 0 && (
          <div style={styles.empty}>{t("history.empty")}</div>
        )}
      </div>
      {data && hover && preview && hover.depth === preview.depth && !economy && !jumping &&
        <div role="tooltip" style={{ ...styles.preview, left: hover.left, top: hover.top }}>
          <strong>{zh ? "第 " + preview.depth + " 步" : "Step " + preview.depth}</strong>
          {preview.url && (
            <img src={preview.url} alt={zh ? "面片颜色预览" : "Face colour preview"}
              width={128} height={128} style={{ display: "block", margin: "auto" }} />
          )}
          <span>{preview.url
            ? (zh ? "仅预览颜色 · 点击跳转" : "Colours only · Click to jump")
            : (zh ? "无缩略图 · 点击跳转" : "No preview · Click to jump")}</span>
        </div>}
    </div>
  );
}

const styles: Record<string, React.CSSProperties> = {
  preview: {
    position: "fixed", zIndex: 8, pointerEvents: "none", width: 144, padding: 9,
    border: "1px solid var(--border)", borderRadius: 9, background: "var(--floating-panel)",
    boxShadow: "0 5px 14px var(--shadow)", color: "var(--text-2)", fontSize: 11,
    display: "grid", gap: 4, textAlign: "center",
  },
  panel: {
    minHeight: "100%",
    display: "flex",
    flexDirection: "column",
    overflow: "hidden",
    background: "var(--bg-panel)",
  },
  header: {
    padding: "8px 10px 6px",
    borderBottom: "1px solid var(--border, #444)",
    display: "flex",
    flexDirection: "column",
    gap: 2,
  },
  title: {
    fontSize: 13,
    fontWeight: 600,
    color: "var(--text-1, #eee)",
  },
  headerMeta: {
    fontSize: 11,
    color: "var(--text-2, #999)",
  },
  list: {
    flex: 1,
    overflowY: "auto",
    padding: 6,
    display: "flex",
    flexDirection: "column",
    gap: 2,
  },
  row: {
    display: "flex",
    alignItems: "center",
    gap: 6,
    width: "100%",
    padding: "5px 8px",
    border: "1px solid transparent",
    background: "transparent",
    color: "var(--text-1, #ddd)",
    borderRadius: 6,
    cursor: "pointer",
    fontSize: 12,
    textAlign: "left",
  },
  rowCurrent: {
    background: "var(--bg-elevated, #3a3a3a)",
    border: "1px solid var(--accent-border)",
    fontWeight: 600,
    cursor: "default",
  },
  rowRedo: {
    opacity: 0.45,
  },
  icon: {
    flexShrink: 0,
    width: 18,
    textAlign: "center",
  },
  rowLabel: {
    flex: 1,
    overflow: "hidden",
    textOverflow: "ellipsis",
    whiteSpace: "nowrap",
  },
  faces: {
    flexShrink: 0,
    fontSize: 10,
    color: "var(--text-2, #999)",
  },
  empty: {
    padding: 10,
    fontSize: 12,
    color: "var(--text-2, #999)",
  },
};
