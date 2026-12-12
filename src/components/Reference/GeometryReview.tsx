import { useMemo, useState } from "react";
import { geometryPreview, type GeometryPreviewGroup } from "./geometryPreview";
import { semanticHighlight, type SemanticCandidate } from "./semanticReference";

type Range = { firstFace: number; endFace: number };
type Review = ReturnType<typeof useGeometryReview>;

export function useGeometryReview(items: SemanticCandidate[], ranges: Range[] | undefined, zh: boolean) {
  const [labels, setLabels] = useState<number[]>();
  const [enabled, setEnabled] = useState(true);
  const [includePending, setIncludePending] = useState(false);
  const [exceptions, setExceptions] = useState<Set<string>>(new Set());
  const [picking, setPicking] = useState(false);
  const preview = useMemo(() => labels && ranges ? geometryPreview(items, labels, ranges, zh) : null,
    [items, labels, ranges, zh]);
  const groups = useMemo(() => {
    if (!preview) return [];
    // Colors must match both the viewport and list after any row is deselected.
    return preview.groups.map((group, i) => ({
      ...group,
      color: group.source !== null && group.id === items[group.source].id
        ? semanticHighlight(group.source)
        : `hsl(${(137 * i + 27) % 360}, 58%, 59%)`,
    }));
  }, [preview, items]);
  const active = enabled && !!preview;
  const selected = useMemo(() => active ? groups.filter(g =>
    (g.source !== null || includePending) !== exceptions.has(g.id)) : null,
    [active, groups, exceptions, includePending]);
  const chosen = useMemo(() => new Set(selected?.map(g => g.id)), [selected]);
  function toggle(group: GeometryPreviewGroup) {
    setExceptions(old => {
      const next = new Set(old);
      if (next.has(group.id)) next.delete(group.id);
      else next.add(group.id);
      return next;
    });
  }
  function setPending(value: boolean) {
    setIncludePending(value);
    setExceptions(new Set(groups.filter(g => g.source !== null && exceptions.has(g.id)).map(g => g.id)));
  }
  function reset() {
    setLabels(undefined);
    setEnabled(true);
    setExceptions(new Set());
    setIncludePending(false);
    setPicking(false);
  }
  function pick(face: number) {
    const group = groups.find(g => g.faceIndices.includes(face));
    if (group) toggle(group);
  }
  return { groups, selected, chosen, toggle, preview, enabled, setEnabled, setLabels, reset,
    includePending, setPending, picking, setPicking, pick };
}

export function GeometryReview({ review: r, zh, disabled, onPickStart, items }: {
  review: Review; zh: boolean; disabled: boolean; onPickStart: () => void; items: SemanticCandidate[];
}) {
  const preview = r.preview;
  if (!preview || !(preview.split || preview.pending)) return null;
  return <fieldset className="reference-geometry-review" disabled={disabled}>
    <legend>{zh ? "CYM 几何分区" : "CYM geometry"}</legend>
    <label><input type="checkbox" checked={r.enabled} onChange={e => {
      r.setEnabled(e.target.checked); r.setPicking(false);
    }} />{zh ? "保留棱线分区" : "Keep crease boundaries"}</label>
    {r.enabled && <>
      {preview.split > 0 && <small>{zh
        ? `${preview.split} 个整件已按几何细分。AI 名称仅作分组提示。`
        : `${preview.split} components split. AI names describe groups only.`}</small>}
      {preview.pending > 0 && <label><input type="checkbox" checked={r.includePending}
        ref={el => { if (el) {
          const count = r.selected?.filter(g => g.source === null).length ?? 0;
          el.indeterminate = count > 0 && count < preview.pending;
          el.checked = count === preview.pending;
        } }}
        onChange={e => r.setPending(e.target.checked)} />
        {zh ? `补选未命名区（${preview.pending}）` : `Include unnamed regions (${preview.pending})`}</label>}
      <button className="cym-btn" type="button" aria-pressed={r.picking} onClick={() => {
        if (!r.picking) onPickStart();
        r.setPicking(!r.picking);
      }}>{r.picking ? (zh ? "结束点选" : "Finish picking") : (zh ? "在模型上点选分区" : "Pick regions on model")}</button>
      {r.picking && <small>{zh ? "单击切换选区，拖动旋转。" : "Click to toggle a region. Drag to orbit."}</small>}
      <details><summary>{zh ? `已选 ${r.chosen.size} / ${r.groups.length} 区` : `${r.chosen.size} / ${r.groups.length} selected`}</summary>
        <div className="reference-geometry-list">{r.groups.map(g =>
          <label key={g.id} title={g.source === null ? undefined : items[g.source].name}>
            <input type="checkbox" checked={r.chosen.has(g.id)} onChange={() => r.toggle(g)} />
            <span className="reference-semantic-swatch" style={{background:g.color}} />
            {g.name} · {g.faceIndices.length}
          </label>)}</div>
      </details>
    </>}
  </fieldset>;
}
