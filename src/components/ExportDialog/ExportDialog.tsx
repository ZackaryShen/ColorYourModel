import { useEffect, useMemo, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { save } from "@tauri-apps/plugin-dialog";
import { useT } from "../../i18n";
import { useAppStore } from "../../store/appStore";
import { useTauriCommand } from "../../hooks/useTauriCommand";
import {
  ExportSelection,
  FilamentSummary,
  MachineSummary,
} from "../../types/export";
import { log } from "../../utils/logger";

const targetLabels: Record<string, string> = {
  snapmaker_orca: "export.targetSnapmaker",
  orcaslicer: "export.targetOrca",
  anycubic_slicer_next: "export.targetAnycubic",
};

/**
 * Modal "pick the machine / nozzle / process / filament" dialog shown before
 * the 3MF save dialog. Lets the user tell the slicer what hardware the file
 * was painted for, instead of re-picking it by hand after every export.
 *
 * Data comes from the backend preset library (`list_export_presets`) and the
 * actual quantised palette of the loaded mesh (`export_palette_preview`), so
 * the dialog never drifts from what the writer will produce.
 */
export function ExportDialog({ onClose }: { onClose: () => void }) {
  const t = useT();
  const { export3mf, exportObj } = useTauriCommand();
  const setStatusMessage = useAppStore((s) => s.setStatusMessage);
  const lastSelection = useAppStore((s) => s.lastExportSelection);
  const setLastExportSelection = useAppStore((s) => s.setLastExportSelection);

  // 3MF carries colours through a slicer profile; OBJ writes RGB directly and
  // needs none of the machine / process / filament pickers.
  const [format, setFormat] = useState<"3mf" | "obj">("3mf");
  const [progress, setProgress] = useState(0);

  const [machines, setMachines] = useState<MachineSummary[]>([]);
  const [paletteResult, setPaletteResult] = useState<{ target: string; colors: string[] }>();
  const [machineId, setMachineId] = useState("");
  const [nozzle, setNozzle] = useState("");
  const [selectedProcess, setSelectedProcess] = useState("");
  const [selectedFilaments, setSelectedFilaments] = useState<string[]>([]);
  const [selectedTarget, setSelectedTarget] = useState("");
  const [exporting, setExporting] = useState(false);

  // Multi-select for batch filament assignment: tick the slots you want to
  // repaint, then apply one filament to all of them at once.
  const [selectedSlots, setSelectedSlots] = useState<Set<number>>(new Set());
  const [bulkFilament, setBulkFilament] = useState("");

  const toggleSlot = (i: number) => {
    setSelectedSlots((prev) => {
      const next = new Set(prev);
      if (next.has(i)) next.delete(i);
      else next.add(i);
      return next;
    });
  };

  // Live progress from the backend's `export-progress` events. Mounted once so
  // the listener survives the whole export; the command runs off the webview
  // thread, so these arrive in real time instead of being batched at the end.
  useEffect(() => {
    const unlisten = listen<{ progress: number; stage: string }>(
      "export-progress",
      (e) => {
        setProgress(e.payload.progress);
      }
    );
    return () => {
      unlisten.then((fn) => fn());
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const ms = await invoke<MachineSummary[]>("list_export_presets");
        if (cancelled) return;
        setMachines(ms);
        const known = ms.find((m) => m.id === lastSelection?.machineId);
        const initialMachine = known ?? ms[0];
        if (initialMachine) setMachineId(initialMachine.id);
        const saved = known ? lastSelection : null;
        setNozzle(saved && known?.nozzles.includes(saved.nozzleDiameter)
          ? saved.nozzleDiameter
          : initialMachine?.nozzles[0] ?? "");
        setSelectedProcess(saved?.processName ?? "");
        setSelectedFilaments(saved?.filamentNames ?? []);
        setSelectedTarget(saved?.targetSlicer ?? "");
      } catch (e) {
        log.error("ExportDialog", "failed to load presets", { error: String(e) });
        setStatusMessage(t("export.presetLoadFailed", String(e)));
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [setStatusMessage]); // eslint-disable-line react-hooks/exhaustive-deps

  const machine = useMemo(
    () => machines.find((m) => m.id === machineId) ?? null,
    [machines, machineId]
  );

  const nozzles = machine?.nozzles ?? [];
  const targets = machine?.targetSlicers ?? [];
  const defaultTarget = targets.includes("snapmaker_orca") ? "snapmaker_orca" : targets[0] ?? "";
  const targetSlicer = targets.includes(selectedTarget) ? selectedTarget : defaultTarget;
  const paletteTarget = targetSlicer === "anycubic_slicer_next" ? targetSlicer : "";
  const hasTarget = targetSlicer !== "";
  useEffect(() => {
    if (!hasTarget) return;
    let cancelled = false;
    invoke<string[]>("export_palette_preview", { targetSlicer: paletteTarget || null })
      .then((colors) => {
        if (!cancelled) setPaletteResult({ target: paletteTarget, colors });
      })
      .catch((e) => {
        if (!cancelled) setStatusMessage(t("export.presetLoadFailed", String(e)));
      });
    return () => { cancelled = true; };
  }, [paletteTarget, hasTarget, setStatusMessage]); // eslint-disable-line react-hooks/exhaustive-deps
  const palette = paletteResult?.target === paletteTarget ? paletteResult.colors : [];
  const maxColorSlots = machine?.maxColorSlots;
  const exceedsSlotLimit = maxColorSlots !== undefined && palette.length > maxColorSlots;

  const changeMachine = (id: string) => {
    const next = machines.find((m) => m.id === id);
    setMachineId(id);
    setNozzle(next?.nozzles[0] ?? "");
    setSelectedProcess("");
    setSelectedFilaments([]);
    setSelectedTarget("");
    setSelectedSlots(new Set());
    setBulkFilament("");
  };

  const processes = useMemo(
    () => (machine?.processes ?? []).filter((p) => p.nozzles.includes(nozzle)),
    [machine, nozzle]
  );

  const filaments = useMemo(
    () =>
      (machine?.filaments ?? []).filter((f) => f.nozzles.includes(nozzle)),
    [machine, nozzle]
  );
  const processName = processes.some((p) => p.name === selectedProcess)
    ? selectedProcess
    : processes[0]?.name ?? "";
  const filamentNames = palette.map((_, i) => {
    const selected = selectedFilaments[i];
    return filaments.some((f) => f.name === selected) ? selected : filaments[0]?.name ?? "";
  });
  const canExport3mf = Boolean(
    machine && processName && targetSlicer && filaments.length && palette.length && !exceedsSlotLimit
  );

  // The filament the bulk control will apply; falls back to the first available
  // one so "one-click switch" always has a target.
  const bulkTarget = filaments.some((f) => f.name === bulkFilament)
    ? bulkFilament
    : filaments[0]?.name ?? "";
  const applyBulk = () => {
    if (!bulkTarget) return;
    setSelectedFilaments(filamentNames.map((name, slot) =>
      selectedSlots.size === 0 || selectedSlots.has(slot) ? bulkTarget : name
    ));
  };

  const doExport = async () => {
    if (format === "3mf" && !canExport3mf) return;
    const selection: ExportSelection = {
      machineId,
      nozzleDiameter: nozzle,
      processName,
      filamentNames,
      targetSlicer,
    };
    setExporting(true);
    setProgress(0);
    try {
      const ext = format === "obj" ? "obj" : "3mf";
      const path = await save({
        filters: [{ name: format === "obj" ? "OBJ" : "3MF", extensions: [ext] }],
        defaultPath: `model.${ext}`,
      });
      if (!path) return; // user cancelled the save dialog

      // Windows "Save As" appends the filter extension even when the user
      // already typed it (e.g. "mymodel.3mf" -> "mymodel.3mf.3mf"), which would
      // otherwise write an invisible "model.3mf.3mf". Strip every trailing copy
      // of the target extension, then add exactly one, so the file can be named
      // anything.
      const normExt = `.${ext}`;
      let base = path;
      while (base.toLowerCase().endsWith(normExt)) {
        base = base.slice(0, base.length - normExt.length);
      }
      const outPath = `${base}${normExt}`;

      if (format === "obj") {
        await exportObj(outPath);
      } else {
        await export3mf(outPath, selection);
        setLastExportSelection(selection);
      }
      onClose();
    } catch (e) {
      log.error("ExportDialog", "export failed", { error: String(e) });
      setStatusMessage(t("export.failure", String(e)));
    } finally {
      setExporting(false);
    }
  };

  // No model loaded: nothing to export. The Toolbar button and File menu both
  // disable their export entries, but this guard makes the empty state
  // explicit for any path that still opens the dialog (e.g. a model unloaded
  // while the dialog was already queued) instead of showing empty pickers.
  const meshData = useAppStore((s) => s.meshData);
  if (!meshData) {
    return (
      <div style={styles.overlay} onClick={onClose}>
        <div
          style={styles.dialog}
          onClick={(e) => e.stopPropagation()}
          role="dialog"
          aria-modal="true"
        >
          <div style={styles.header}>{t("export.noModel")}</div>
          <div style={styles.body}>
            <div style={styles.note}>{t("export.noModelHint")}</div>
          </div>
          <div style={styles.footer}>
            <button className="cym-btn" style={styles.btn} onClick={onClose}>
              {t("export.cancel")}
            </button>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div style={styles.overlay} onClick={onClose}>
      <div
        style={styles.dialog}
        onClick={(e) => e.stopPropagation()}
        role="dialog"
        aria-modal="true"
      >
        <div style={styles.header}>{t("export.title")}</div>

        {/* Scrollable body: the 16-slot list alone overshoots the 85vh dialog
            on the default window, which buried the footer's Export button
            below the fold (GUI audit 2026-10-02, B6). Header, progress and
            footer stay pinned outside this wrapper. */}
        <div style={styles.body}>
        {/* Format toggle — 3MF needs a slicer profile; OBJ writes colour
            directly and hides the machine / process / filament pickers. */}
        <label style={styles.label}>{t("export.format")}</label>
        <div style={styles.row}>
          <button
            className="cym-btn"
            style={{
              ...styles.fmtBtn,
              ...(format === "3mf" ? styles.fmtActive : {}),
            }}
            onClick={() => setFormat("3mf")}
          >
            {t("export.format3mf")}
          </button>
          <button
            className="cym-btn"
            style={{
              ...styles.fmtBtn,
              ...(format === "obj" ? styles.fmtActive : {}),
            }}
            onClick={() => setFormat("obj")}
          >
            {t("export.formatObj")}
          </button>
        </div>

        {format === "3mf" ? (
          <>
            {/* Machine */}
            <label style={styles.label}>{t("export.machine")}</label>
            <select
              style={styles.select}
              value={machineId}
              onChange={(e) => changeMachine(e.target.value)}
            >
              {machines.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.vendor} — {m.name}
                </option>
              ))}
            </select>

            {/* Nozzle */}
            {nozzles.length > 1 && (
              <>
                <label style={styles.label}>{t("export.nozzle")}</label>
                <div style={styles.row}>
                  {nozzles.map((n) => (
                    <button
                      key={n}
                      className="cym-btn"
                      style={{
                        ...styles.nozzleBtn,
                        ...(n === nozzle ? styles.nozzleActive : {}),
                      }}
                      onClick={() => setNozzle(n)}
                    >
                      {n}mm
                    </button>
                  ))}
                </div>
              </>
            )}

            {/* Process */}
            <label style={styles.label}>{t("export.process")}</label>
            <select
              style={styles.select}
              value={processName}
              onChange={(e) => setSelectedProcess(e.target.value)}
              disabled={processes.length === 0}
            >
              {processes.map((p) => (
                <option key={p.name} value={p.name}>
                  {p.name}
                  {p.layerHeight ? ` (${p.layerHeight}mm)` : ""}
                </option>
              ))}
            </select>

            {/* Filament per slot */}
            <label style={styles.label}>
              {t("export.filament")} ({palette.length}{t("export.slots")})
            </label>

            {/* Batch: pick one filament, apply it to every ticked slot at once
                (or to all slots when none is ticked = one-click switch). */}
            <div style={styles.bulkRow}>
              <button
                className="cym-btn"
                style={styles.bulkBtn}
                onClick={() =>
                  setSelectedSlots(
                    selectedSlots.size === palette.length
                      ? new Set()
                      : new Set(palette.map((_c, i) => i))
                  )
                }
              >
                {selectedSlots.size === palette.length
                  ? t("export.deselectAll")
                  : t("export.selectAll")}
              </button>
              <select
                style={{ ...styles.select, flex: 1 }}
                value={bulkTarget}
                onChange={(e) => setBulkFilament(e.target.value)}
              >
                {filaments.map((f) => (
                  <option key={f.name} value={f.name}>
                    {f.name}
                  </option>
                ))}
              </select>
              <button
                className="cym-btn"
                style={{ ...styles.bulkBtn, ...styles.bulkApply }}
                onClick={applyBulk}
              >
                    {selectedSlots.size > 0
                  ? t("export.applyToSelected", selectedSlots.size)
                  : t("export.applyToAll")}
              </button>
            </div>

            {exceedsSlotLimit && (
              <div role="alert" style={styles.note}>
                {t("export.aceSlotLimit", palette.length, maxColorSlots)}
              </div>
            )}
            {palette.map((colour, i) => {
              const checked = selectedSlots.has(i);
              return (
                <div key={i} style={styles.slotRow}>
                  <input
                    type="checkbox"
                    style={styles.slotCheck}
                    checked={checked}
                    onChange={() => toggleSlot(i)}
                    aria-label={t("export.slotSelect", i + 1)}
                  />
                  <span
                    style={{ ...styles.swatch, background: colour }}
                    title={colour}
                  />
                  <select
                    style={styles.select}
                    value={filamentNames[i]}
                    onChange={(e) => {
                      const next = [...filamentNames];
                      next[i] = e.target.value;
                      setSelectedFilaments(next);
                    }}
                  >
                    {filaments.map((f) => (
                      <option key={f.name} value={f.name}>
                        {f.name}
                      </option>
                    ))}
                  </select>
                </div>
              );
            })}

            {/* Target slicer */}
            <label style={styles.label}>{t("export.target")}</label>
            <select
              style={styles.select}
              value={targetSlicer}
              onChange={(e) => setSelectedTarget(e.target.value)}
            >
              {targets.map((target) => (
                <option key={target} value={target}>{t(targetLabels[target] ?? target)}</option>
              ))}
            </select>
          </>
        ) : (
          <div style={styles.note}>{t("export.objNote")}</div>
        )}
        </div>

        {/* Progress + footer are pinned: visible at every scroll position. */}
        {exporting && (
          <div style={styles.progressWrap}>
            <div style={{ ...styles.progressBar, width: `${Math.round(progress * 100)}%` }} />
            <span style={styles.progressText}>{Math.round(progress * 100)}%</span>
          </div>
        )}

        <div style={styles.footer}>
          <button className="cym-btn" style={styles.btn} onClick={onClose} disabled={exporting}>
            {t("export.cancel")}
          </button>
          <button
            className="cym-btn"
            style={{ ...styles.btn, ...styles.btnPrimary }}
            onClick={doExport}
            disabled={exporting || (format === "3mf" && !canExport3mf)}
          >
            {exporting ? t("export.exporting") : t("export.confirm")}
          </button>
        </div>
      </div>
    </div>
  );
}

const styles: Record<string, React.CSSProperties> = {
  overlay: {
    position: "fixed",
    inset: 0,
    background: "rgba(0,0,0,0.55)",
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
    zIndex: 1000,
  },
  dialog: {
    width: 460,
    maxHeight: "85vh",
    // Flex column + scrollable body (styles.body): header/progress/footer stay
    // pinned while only the settings list scrolls. The dialog itself no longer
    // scrolls as a whole — that buried the Export button below the fold.
    display: "flex",
    flexDirection: "column",
    background: "var(--bg-panel, #2d2d2d)",
    border: "1px solid var(--border, #555)",
    borderRadius: 10,
    padding: 16,
    color: "var(--text-1, #eee)",
    fontFamily: 'inherit',
  },
  body: {
    overflowY: "auto",
    minHeight: 0,
  },
  header: {
    fontSize: 15,
    fontWeight: 600,
    marginBottom: 12,
  },
  label: {
    display: "block",
    fontSize: 12,
    color: "var(--text-2, #aaa)",
    margin: "10px 0 4px",
  },
  select: {
    width: "100%",
    padding: "6px 8px",
    background: "var(--bg-elevated, #3a3a3a)",
    color: "var(--text-1, #eee)",
    border: "1px solid var(--border, #555)",
    borderRadius: 6,
    fontSize: 13,
  },
  row: {
    display: "flex",
    gap: 6,
    flexWrap: "wrap" as const,
  },
  nozzleBtn: {
    padding: "4px 10px",
    border: "1px solid var(--border, #555)",
    background: "var(--bg-elevated, #3a3a3a)",
    color: "var(--text-1, #eee)",
    borderRadius: 6,
    cursor: "pointer",
    fontSize: 12,
  },
  nozzleActive: {
    borderColor: "var(--accent, #4a9eff)",
    background: "var(--bg-active, #3a5a7a)",
  },
  fmtBtn: {
    flex: 1,
    padding: "6px 8px",
    border: "1px solid var(--border, #555)",
    background: "var(--bg-elevated, #3a3a3a)",
    color: "var(--text-1, #eee)",
    borderRadius: 6,
    cursor: "pointer",
    fontSize: 13,
  },
  fmtActive: {
    borderColor: "var(--accent, #4a9eff)",
    background: "var(--bg-active, #3a5a7a)",
  },
  note: {
    fontSize: 12,
    lineHeight: 1.5,
    color: "var(--text-2, #aaa)",
    background: "var(--bg-elevated, #3a3a3a)",
    border: "1px solid var(--border, #555)",
    borderRadius: 6,
    padding: "8px 10px",
    margin: "8px 0",
  },
  progressWrap: {
    position: "relative",
    height: 18,
    background: "var(--bg-elevated, #3a3a3a)",
    border: "1px solid var(--border, #555)",
    borderRadius: 6,
    overflow: "hidden",
    margin: "12px 0 4px",
  },
  progressBar: {
    height: "100%",
    background: "var(--accent, #4a9eff)",
    transition: "width 0.15s linear",
  },
  progressText: {
    position: "absolute",
    inset: 0,
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
    fontSize: 11,
    color: "var(--text-1, #eee)",
  },
  slotRow: {
    display: "flex",
    alignItems: "center",
    gap: 8,
    marginBottom: 4,
  },
  bulkRow: {
    display: "flex",
    alignItems: "center",
    gap: 6,
    marginBottom: 8,
    flexWrap: "wrap" as const,
  },
  bulkBtn: {
    padding: "5px 9px",
    border: "1px solid var(--border, #555)",
    background: "var(--bg-elevated, #3a3a3a)",
    color: "var(--text-1, #eee)",
    borderRadius: 6,
    cursor: "pointer",
    fontSize: 12,
    whiteSpace: "nowrap" as const,
  },
  bulkApply: {
    borderColor: "var(--accent, #4a9eff)",
    background: "var(--bg-active, #3a5a7a)",
  },
  slotCheck: {
    width: 15,
    height: 15,
    accentColor: "var(--accent, #4a9eff)",
    cursor: "pointer",
    flexShrink: 0,
  },
  swatch: {
    width: 18,
    height: 18,
    borderRadius: 4,
    border: "1px solid rgba(255,255,255,0.3)",
    flexShrink: 0,
  },
  footer: {
    display: "flex",
    justifyContent: "flex-end",
    gap: 8,
    marginTop: 16,
  },
  btn: {
    padding: "6px 14px",
    border: "none",
    borderRadius: 6,
    background: "var(--bg-hover, #444)",
    color: "var(--text-1, #eee)",
    cursor: "pointer",
    fontSize: 13,
  },
  btnPrimary: {
    background: "var(--accent, #4a9eff)",
    color: "#fff",
  },
};
