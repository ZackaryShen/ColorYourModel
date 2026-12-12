import { useMemo, useState } from "react";
import { geometryPreview, type GeometryPreviewGroup } from "./geometryPreview";
import { classifiedSelection, memberName, validClasses, type GeometryClass } from "./geometryClasses";
import type { ReferenceImage } from "./ReferenceImages";
import { semanticHighlight, type SemanticCandidate } from "./semanticReference";

type Range = { firstFace: number; endFace: number };
type Review = ReturnType<typeof useGeometryReview>;
type Classification = { classes: GeometryClass[]; guide: string };

export function useGeometryReview(items: SemanticCandidate[], ranges: Range[] | undefined, zh: boolean) {
  const [labels, setLabels] = useState<number[]>();
  const [enabled, setEnabled] = useState(true);
  const [includePending, setIncludePending] = useState(false);
  const [overrides, setOverrides] = useState<Map<string, boolean>>(new Map());
  const [picking, setPicking] = useState(false);
  const [classification, setClassification] = useState<Classification>();
  const [approved, setApproved] = useState(new Set<GeometryClass>());
  const [useNames, setUseNames] = useState(true);
  const preview = useMemo(() => labels && ranges ? geometryPreview(items, labels, ranges, zh) : null,
    [items, labels, ranges, zh]);
  const eligible = useMemo(() => preview?.groups.filter(g =>
    g.source === null || g.id !== items[g.source].id) ?? [], [preview, items]);
  const classes = useMemo(() => classification ? validClasses(classification.classes, eligible) : [],
    [classification, eligible]);
  const membership = useMemo(() => {
    const map = new Map<string, number>();
    if (useNames) classes.forEach((c, i) => c.members.forEach(m => map.set(m.id, i)));
    return map;
  }, [useNames, classes]);
  const separate = useMemo(() => new Set(classes.filter(c =>
    !approved.has(c) || c.members.some(m => overrides.get(m.id) === false))), [classes, approved, overrides]);
  const groups = useMemo(() => (preview?.groups ?? []).map((g, i) => {
    const index = membership.get(g.id);
    const swatch = index === undefined || separate.has(classes[index]) ? i : (preview?.groups.length ?? 0) + index;
    const color = g.source !== null && g.id === items[g.source].id
      ? semanticHighlight(g.source) : `hsl(${(137 * swatch + 27) % 360}, 58%, 59%)`;
    return { ...g, name: index === undefined ? g.name : memberName(classes[index], g.id), color };
  }), [preview, items, membership, classes, separate]);
  const remaining = groups.filter(g => g.source === null && !membership.has(g.id));
  const result = useMemo(() => enabled && preview ?
    classifiedSelection(groups, useNames ? classes : [], includePending, overrides, approved) : null,
    [enabled, preview, groups, useNames, classes, includePending, overrides, approved]);
  const chosen = result?.chosen ?? new Set<string>();
  function toggle(group: GeometryPreviewGroup) {
    setOverrides(old => {
      const next = new Map(old);
      next.set(group.id, !chosen.has(group.id));
      return next;
    });
  }
  function setPending(value: boolean) {
    setIncludePending(value);
    const next = new Map(overrides);
    for (const g of remaining) next.delete(g.id);
    setOverrides(next);
  }
  function reset() {
    setLabels(undefined);
    setEnabled(true);
    setOverrides(new Map());
    setIncludePending(false);
    setPicking(false);
    setClassification(undefined);
    setApproved(new Set());
    setUseNames(true);
  }
  function pick(face: number) {
    const group = groups.find(g => g.faceIndices.includes(face));
    if (group) toggle(group);
  }
  return { groups, selected: result?.selected, chosen, toggle, preview, enabled, setEnabled, setLabels, reset,
    remaining, setPending, picking, setPicking, pick, eligible, classes, classification, approved, setApproved,
    setClassification(next: Classification) {
      setApproved(new Set(next.classes.filter(c => c.autoMerge)));
      setUseNames(true);
      setClassification(next);
    },
    useNames, setUseNames };
}

export function GeometryReview({ review: r, zh, disabled, onPickStart, items, onClassify, references }: {
  review: Review; zh: boolean; disabled: boolean; onPickStart: () => void; items: SemanticCandidate[];
  onClassify: () => void; references: ReferenceImage[];
}) {
  const preview = r.preview;
  if (!preview || !(preview.split || preview.pending)) return null;
  const named = r.classes.reduce((n, c) => n + c.members.length, 0);
  const pending = r.remaining.length;
  const count = r.remaining.filter(g => r.chosen.has(g.id)).length;
  return <fieldset className="reference-geometry-review" disabled={disabled}>
    <legend>{zh ? "CYM 几何分区" : "CYM geometry"}</legend>
    <label><input type="checkbox" checked={r.enabled} onChange={e => {
      r.setEnabled(e.target.checked); r.setPicking(false);
    }} />{zh ? "保留棱线分区" : "Keep crease boundaries"}</label>
    {r.enabled && <>
      {preview.split > 0 && <small>{zh
        ? `${preview.split} 个整件已按几何细分。未核实的合并默认保留边界。`
        : `${preview.split} components split. Unverified merges keep their boundaries.`}</small>}
      <button className="cym-btn" type="button" onClick={onClassify}>
        {zh ? "AI 命名与合并建议" : "Suggest names and merges"}
      </button>
      <small>{zh ? "将参考图和当前视角的分区编号图发送给视觉服务。"
        : "Sends references and a numbered map of the current view to the vision provider."}</small>
      {r.classification && !!r.classes.length && <>
        <label><input type="checkbox" checked={r.useNames} onChange={e => r.setUseNames(e.target.checked)} />
          {zh ? `使用 AI 命名（${named} 区）` : `Use AI names (${named})`}</label>
        {r.useNames && <small>{zh
          ? `确认后写入 ${r.selected?.length} 个分区。取消合并可保留名称和边界。`
          : `Will save ${r.selected?.length} regions. Uncheck a merge to keep names and boundaries.`}</small>}
        {r.useNames && <div className="reference-geometry-list">
          {r.classes.map(c => {
            const selected = c.members.filter(m => r.chosen.has(m.id)).length;

            return <div key={c.members[0].id}>
              <label><input type="checkbox" checked={selected === c.members.length}
                ref={el => { if (el) el.indeterminate = selected > 0 && selected < c.members.length; }}
                onChange={e => {
                  for (const m of c.members) if (r.chosen.has(m.id) !== e.target.checked) r.toggle(m);
                }} />
                <span className="reference-semantic-swatch" style={{ background: r.groups.find(g => g.id === c.members[0].id)?.color }} />
                {c.name} · {selected}/{c.members.length}
              </label>
              {c.members.length > 1 && <label>
                <input type="checkbox" checked={r.approved.has(c) && selected === c.members.length}
                  disabled={selected !== c.members.length}
                  onChange={e => {
                    const next = new Set(r.approved);
                    if (e.target.checked) next.add(c);
                    else next.delete(c);
                    r.setApproved(next);
                  }} />
                {zh ? "合并为一个分区" : "Merge into one region"}
                {c.autoMerge ? (zh ? "（自动建议）" : " (auto)") : (zh ? "（请核对后勾选）" : " (review)") }
              </label>}
              <details><summary>{zh ? "核对编号" : "Review IDs"} · {c.numbers.join(", ")}</summary>
                {c.members.map((m, i) => {
                  const evidence = i === 0 ? c.evidence : c.partnerEvidence;
                  const photo = evidence && references[evidence.image - 1];
                  return <div key={m.id}>
                    <label><input type="checkbox" checked={r.chosen.has(m.id)} onChange={() => r.toggle(m)} />
                      #{c.numbers[i]} · {m.name}
                    </label>
                    {photo && evidence && <figure className="reference-semantic-evidence"><div>
                      <img src={photo.url} alt={photo.name} />
                      <span aria-hidden style={{ left: evidence.point[0] * 100 + "%", top: evidence.point[1] * 100 + "%" }} />
                    </div></figure>}
                  </div>;
                })}
              </details>
            </div>;
          })}
        </div>}
        <details><summary>{zh ? "查看分区编号图" : "Show numbered map"}</summary>
          <img style={{ width: "100%" }} src={r.classification.guide} alt={zh ? "分区编号图" : "Region map"} />
        </details>
      </>}
      {pending > 0 && <label><input type="checkbox" checked={count === pending}
        ref={el => { if (el) el.indeterminate = count > 0 && count < pending; }}
        onChange={e => r.setPending(e.target.checked)} />
        {zh ? `补选未命名区（${pending}）` : `Include unnamed regions (${pending})`}</label>}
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
