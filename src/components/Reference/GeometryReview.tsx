import { mergedSelection, namedGroups, type WhiteName, type WhiteReview } from "./whiteReview";
import type { BodyFit } from "./motorcycleSurfaces";
import { Fragment, useMemo, useState } from "react";
import { geometryPreview, type GeometryPreview, type GeometryPreviewGroup } from "./geometryPreview";
import { classifiedSelection, memberName, validClasses, type GeometryClass } from "./geometryClasses";
import type { ReferenceImage } from "./ReferenceImages";
import { semanticHighlight, type SemanticCandidate } from "./semanticReference";
import type { PoseDecision, PoseReason } from "./whitePoseVote";
import type { ArticulationPosture } from "./whiteArticulationPolicy";

// Bound the initial list and write set when a mesh has thousands of tiny shells.
const PAGE = 100;
const SEGMENT_NAME_LIMIT = 64;
type Range = { firstFace: number; endFace: number };
type Review = ReturnType<typeof useGeometryReview>;
type Classification = { classes: GeometryClass[]; conflicts: GeometryClass[]; guide: string };

function manualRegionName(value: string) {
  const name=value.trim();
  return name && [...name].length<=SEGMENT_NAME_LIMIT && !/[\p{Cc}\u2028\u2029]/u.test(value) ? name : undefined;
}

export function useGeometryReview(items: SemanticCandidate[], ranges: Range[] | undefined, zh: boolean) {
  const [local, setLocal] = useState<GeometryPreview>();
  const [white, setWhite] = useState<WhiteReview>();
  const [joins,setJoins] = useState(new Set<string>());
  const [cuts, setCuts] = useState(new Set<string>());
  const [names, setNames] = useState(new Map<string,string>());
  const [manualNames, setManualNames] = useState(new Map<string,string>());
  const manuallyNameable = useMemo(() => {
    const ids=new Set<string>();
    if (!white) return ids;
    for (const [id,info] of white.names) {
      if (info.mixedWrist || info.categoryOnly || info.scopeConflict || info.poseConflict || info.poseEvidence || info.reverseEvidence || info.articulationEvidence || info.mixedEnd) ids.add(id);
    }
    for (const c of white.cuts) {
      if ((c.anchor || c.shoe || c.wrist) && cuts.has(c.parent)) for (const child of c.children) ids.add(child.id);
      if (!c.limb) continue;
      const [isolated,remainder]=c.children;
      if (cuts.has(c.parent)) ids.add(isolated.id);
      else ids.delete(isolated.id);
      ids.delete(remainder.id);
    }
    return ids;
  }, [cuts,white]);
  function setManualName(id: string, value?: string) {
    const name=value===undefined ? undefined : manualRegionName(value);
    if (!manuallyNameable.has(id) || (value!==undefined && !name)) return;
    setManualNames(previous => {
      const next=new Map(previous);
      if (name) next.set(id,name);
      else next.delete(id);
      return next;
    });
  }
  const [limit, setLimit] = useState(PAGE);
  function showLocal(result: GeometryPreview) {
    reset();
    const groups = [...result.groups].sort((a, b) => b.faceIndices.length - a.faceIndices.length);
    setLocal({ ...result, groups });
    setOverrides(new Map(groups.slice(0, PAGE).map(g => [g.id, true])));
    return Math.min(PAGE, groups.length);
  }
  const [{ labels, bodyFit }, setFit] = useState<{labels?: number[]; bodyFit?: BodyFit}>({});
  function setLabels(labels?: number[], bodyFit?: BodyFit) { setFit({labels, bodyFit}); }
  const [enabled, setEnabled] = useState(true);
  const [includePending, setIncludePending] = useState(false);
  const [overrides, setOverrides] = useState<Map<string, boolean>>(new Map());
  const [picking, setPicking] = useState(false);
  const [classification, setClassification] = useState<Classification>();
  const [choices, setChoices] = useState(new Map<GeometryClass, string>());
  const [approved, setApproved] = useState(new Set<GeometryClass>());
  const [useNames, setUseNames] = useState(true);
  const computed = useMemo(() => labels && ranges ? geometryPreview(items, labels, ranges, zh, bodyFit) : null,
    [items, labels, ranges, zh, bodyFit]);
  const preview = useMemo(() => local && white ?
    {...local, groups:namedGroups(local.groups,white,cuts,
      manualNames.size ? new Map([...names,...manualNames]) : names)} : local ?? computed,
    [local,computed,white,cuts,names,manualNames]);
  const eligible = useMemo(() => preview?.groups.filter(g =>
    g.source === null || g.id !== items[g.source].id) ?? [], [preview, items]);
  const matches = useMemo(() => classification ? validClasses(classification.classes, eligible) : [],
    [classification, eligible]);
  const conflicts = useMemo(() => classification ? validClasses(classification.conflicts, eligible) : [],
    [classification, eligible]);
  const classes = useMemo<GeometryClass[]>(() => [...matches, ...conflicts.flatMap(c => {
    const choice = choices.get(c);
    if (!choice || !c.other) return [];
    const evidence = choice === "current" ? c.evidence : c.other;
    return [{ name: choice === "current" ? c.name : c.other.name,
      members: c.members, numbers: c.numbers, evidence }];
  })], [matches, conflicts, choices]);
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
  const remaining = groups.filter(g => g.source === null && !g.fitted && !membership.has(g.id));
  const result = useMemo(() => enabled && preview ?
    classifiedSelection(groups, useNames ? classes : [], includePending, overrides, approved) : null,
    [enabled, preview, groups, useNames, classes, includePending, overrides, approved]);
  const chosen = result?.chosen ?? new Set<string>();
  const canJoin = (members:string[]) => members.every(id=>{
    const row = white?.names.get(id);
    return !row?.poseSuggestion && !row?.reverseEvidence && !row?.articulationSuggestion && !row?.mixedEnd &&
      !manualNames.has(id) && chosen.has(id) &&
      names.has(id) && names.get(id)===row?.suggested;
  });
  const selected = useMemo(() => {
    if (!result || !white || !joins.size) return result?.selected;
    return mergedSelection(result.selected,white.merges.filter(m=>joins.has(m.members[0]) && canJoin(m.members)));
  },[white,result,joins,names,manualNames]);
  function toggle(group: GeometryPreviewGroup) {
    setOverrides(old => {
      const next = new Map(old);
      next.set(group.id, !chosen.has(group.id));
      return next;
    });
  }
  const named = white ? groups.filter(g => names.has(g.id) || manualNames.has(g.id)) : [];
  const missing = new Set(named.filter(g => !chosen.has(g.id)).map(g => g.id));
  function selectNamed() {
    if (!white || !missing.size) return;
    // Restoring an excluded member must not reactivate a disabled merge.
    setJoins(previous => {
      const next = new Set(previous);
      for (const {members} of white.merges) {
        if (members.some(id => missing.has(id))) next.delete(members[0]);
      }
      return next;
    });
    setOverrides(previous => {
      const next = new Map(previous);
      for (const id of missing) next.set(id,true);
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
    clearWhite();
    setLocal(undefined);
    setLimit(PAGE);
    setLabels(undefined);
    setEnabled(true);
    setOverrides(new Map());
    setIncludePending(false);
    setPicking(false);
    setChoices(new Map());
    setClassification(undefined);
    setApproved(new Set());
    setUseNames(true);
  }
  function pick(face: number) {
    const group = groups.find(g => g.faceIndices.includes(face));
    if (group) toggle(group);
  }
  function clearWhite() {
    setJoins(new Set());
    if (white) setOverrides(previous => {
      const next = new Map(previous);
      for (const cut of white.cuts) for (const child of cut.children) next.delete(child.id);
      return next;
    });
    setWhite(undefined);
    setNames(new Map());
    setManualNames(new Map());
    setCuts(new Set());
  }
  function showWhite(result: WhiteReview) {
    setJoins(new Set());
    setCuts(new Set());
    setWhite(result);
    setNames(new Map([...result.names].flatMap(([key,row]) =>
      row.suggested && !row.poseSuggestion && !row.reverseEvidence && !row.articulationSuggestion && !row.mixedEnd
        ? [[key,row.suggested]] : [])));
    setManualNames(new Map());
  }
  function toggleCut(parent: string, checked: boolean) {
    const cut = white?.cuts.find(c => c.parent === parent);
    if (!cut) return;
    const next = new Set(cuts);
    if (checked) next.add(parent);
    else next.delete(parent);
    setCuts(next);
    // Splitting an unchecked region must never select it for the user.
    setOverrides(previous => {
      const copy = new Map(previous);
      for (const child of cut.children) {
        if (checked) copy.set(child.id,chosen.has(parent));
        else copy.delete(child.id);
      }
      return copy;
    });
  }
  return { local, showLocal, white, showWhite, clearWhite, names, setNames, cuts, toggleCut, limit, more: () => setLimit(n => n+PAGE), pristine: enabled && !overrides.size && !classification && !includePending, groups, selected, joins, setJoins, canJoin, chosen, toggle, preview, enabled, setEnabled, setLabels, reset,
    manualNames, manuallyNameable, setManualName,
    namedCount: named.length, chosenNamedCount: named.length - missing.size, selectNamed,
    remaining, setPending, picking, setPicking, pick, eligible, classes, conflicts, classification, approved, setApproved,
    choices, setChoices,
    setClassification(next: Classification) {
      setChoices(new Map());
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
  if (!preview || !(preview.split || preview.pending || preview.groups.some(g => g.fitted))) return null;
  const named = r.classes.reduce((n, c) => n + c.members.length, 0);
  const confirmed = r.classes.reduce((n, c) => n + Number(!!c.other) + Number(!!c.partnerOther), 0);
  function marker(evidence: (GeometryClass["evidence"] & { previous?: boolean }) | undefined) {
    const photo = evidence && references[evidence.image - 1];
    return photo && evidence && <figure className="reference-semantic-evidence"><div>
      <img src={photo.url} alt={photo.name} />
      <span aria-hidden style={{ left: evidence.point[0] * 100 + "%", top: evidence.point[1] * 100 + "%" }} />
    </div><figcaption style={{ overflowWrap: "anywhere" }}>{photo.name}{evidence.previous && (zh ? " · 上次识别" : " · Earlier result")}</figcaption></figure>;
  }
  const corrected = r.classes.filter(c => c.originalName).length;
  const manual = r.conflicts.filter(c => r.choices.get(c)).length;
  const pending = r.remaining.length;
  const count = r.remaining.filter(g => r.chosen.has(g.id)).length;
  return <fieldset className="reference-geometry-review" disabled={disabled}>
    <legend>{zh ? "CYM 几何分区" : "CYM geometry"}</legend>
    {!r.local && <label><input type="checkbox" checked={r.enabled} onChange={e => {
      r.setEnabled(e.target.checked); r.setPicking(false);
    }} />{zh ? "保留棱线分区" : "Keep crease boundaries"}</label>}
    {r.enabled && <>
      {preview.split > 0 && <small>{zh
        ? `${preview.split} 个整件已按几何细分。未核实的合并默认保留边界。`
        : `${preview.split} components split. Unverified merges keep their boundaries.`}</small>}
      {r.groups.filter(g => g.fitted).map(g => <label key={g.id}>
        <input type="checkbox" checked={r.chosen.has(g.id)} onChange={() => r.toggle(g)} />
        <span className="reference-semantic-swatch" style={{background:g.color}} />
        {g.name} · {zh ? "几何估计" : "Geometry estimate"}
      </label>)}
      {r.white && <WhitePanel r={r} zh={zh} />}
      {!r.local && <>
      <button className="cym-btn" type="button" onClick={onClassify}>
        {zh ? "AI 命名与合并建议" : "Suggest names and merges"}
      </button>
      <small>{zh ? "将参考图和当前视角的分区编号图发送给视觉服务。"
        : "Sends references and a numbered map of the current view to the vision provider."}</small>
      </>}
      {r.classification && !!(named || r.conflicts.length) && <>
        {!!r.conflicts.length && <details>
          <summary>{zh ? `图间命名冲突（已选 ${manual} / ${r.conflicts.length}）`
            : `Conflicting names (${manual} / ${r.conflicts.length} chosen)`}</summary>
          <div className="reference-geometry-list">{r.conflicts.map(c =>
            <div key={c.members[0].id}>
              <label>#{c.numbers[0]}
                <select disabled={!r.useNames} value={r.choices.get(c) ?? ""}
                  aria-label={zh ? `选择 #${c.numbers[0]} 的名称` : `Choose name for #${c.numbers[0]}`}
                  onChange={e => r.setChoices(new Map(r.choices).set(c, e.target.value))}>
                  <option value="">{zh ? "保留原名" : "Keep original"}</option>
                  <option value="current">{c.name}</option>
                  <option value="other">{c.other?.name}</option>
                </select>
              </label>
              <details>
                <summary>{c.name} / {c.other?.name}</summary>
                {marker(c.evidence)}{marker(c.other)}
              </details>
            </div>)}</div>
        </details>}
        {!!named && references.length > 1 && <small>{zh
          ? `多视角同名 ${confirmed} 区 · 单视角 ${named - confirmed - manual - corrected} 区 · 几何修正 ${corrected} 区 · 手选 ${manual} 区`
          : `Matching across views: ${confirmed} · Single view: ${named - confirmed - manual - corrected} · Geometry: ${corrected} · Manual: ${manual}`}</small>}
        {!!named && <>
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
              {c.originalName && <small>{zh ? `几何修正 · AI 原名「${c.originalName}」`
                : `Geometry correction · AI label “${c.originalName}”`}</small>}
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
                  const other = i === 0 ? c.other : c.partnerOther;
                  return <div key={m.id}>
                    <label><input type="checkbox" checked={r.chosen.has(m.id)} onChange={() => r.toggle(m)} />
                      #{c.numbers[i]} · {m.name}
                    </label>
                    {marker(evidence)}{marker(other)}
                  </div>;
                })}
              </details>
            </div>;
          })}
        </div>}
        </>}
        <details><summary>{zh ? "查看分区编号图" : "Show numbered map"}</summary>
          <img style={{ width: "100%" }} src={r.classification.guide} alt={zh ? "分区编号图" : "Region map"} />
        </details>
      </>}
      {pending > 0 && <label><input type="checkbox" checked={count === pending}
        ref={el => { if (el) el.indeterminate = count > 0 && count < pending; }}
        onChange={e => r.setPending(e.target.checked)} />
        {r.local ? (zh ? `选择全部几何区（${pending}）` : `Select all geometry regions (${pending})`) : zh ? `补选未命名区（${pending}）` : `Include unnamed regions (${pending})`}</label>}
      <button className="cym-btn" type="button" aria-pressed={r.picking} onClick={() => {
        if (!r.picking) onPickStart();
        r.setPicking(!r.picking);
      }}>{r.picking ? (zh ? "结束点选" : "Finish picking") : (zh ? "在模型上点选分区" : "Pick regions on model")}</button>
      {r.picking && <small>{zh ? "单击切换选区，拖动旋转。" : "Click to toggle a region. Drag to orbit."}</small>}
      <details><summary>{zh ? `已选 ${r.chosen.size} / ${r.groups.length} 区` : `${r.chosen.size} / ${r.groups.length} selected`}</summary>
        <div className="reference-geometry-list">{r.groups.slice(0, r.limit).map(g =>
          <label key={g.id} title={g.source === null ? undefined : items[g.source].name}>
            <input type="checkbox" checked={r.chosen.has(g.id)} onChange={() => r.toggle(g)} />
            <span className="reference-semantic-swatch" style={{background:g.color}} />
            {g.name} · {g.faceIndices.length}
          </label>)}
          {r.limit < r.groups.length && <button type="button" className="cym-btn" onClick={r.more}>
            {zh ? "显示更多分区" : "Show more regions"}
          </button>}
        </div>
      </details>
    </>}
  </fieldset>;
}

function CustomRegionName({number, saved, commit, zh}: {
  number: number; saved?: string; commit: (name?: string)=>void; zh: boolean;
}) {
  const [draft,setDraft]=useState<string>();
  const value=draft ?? saved ?? "";
  const name=manualRegionName(value);
  const invalid=!!value && !name;
  const changed=!!name && name!==saved;
  function apply() {
    if (!changed) return;
    commit(name);
    setDraft(undefined);
  }
  return <div className="reference-custom-name">
    <input type="text" value={value} maxLength={2*SEGMENT_NAME_LIMIT}
      aria-label={(zh ? "自填分区名称 " : "Custom region name ")+number}
      aria-invalid={invalid || undefined}
      placeholder={zh ? "自填名称" : "Custom name"}
      onChange={e=>setDraft(e.target.value)}
      onKeyDown={e=>{
        if (e.nativeEvent.isComposing || e.keyCode===229) return;
        if (e.key==="Enter") {
          e.preventDefault();
          apply();
        } else if (e.key==="Escape" && draft!==undefined) {
          e.stopPropagation();
          setDraft(undefined);
        }
      }} />
    <button className="cym-btn" type="button" disabled={!changed} onClick={apply}>
      {zh ? "应用自填名称" : "Apply custom name"}
    </button>
    {saved && <button className="cym-btn" type="button" onClick={()=>{
      commit();
      setDraft(undefined);
    }}>{zh ? "清除自填名称" : "Clear custom name"}</button>}
    {invalid && <small role="alert">{zh ? "请输入 1–64 个可见字符，可在词语之间留空格。"
      : "Enter 1–64 visible characters. Spaces between words are allowed."}</small>}
  </div>;
}

function poseReason({code,role,members}: PoseReason, decision: PoseDecision, names: WhiteReview["names"], zh: boolean) {
  const descriptions: Record<PoseReason["code"], [string, string]> = {
    "joint-chain": ["连续关节截面","Continuous joint sections"],
    "root-route": ["沿网格到头胸或腰胯的路径","Surface routes to upper body or pelvis"],
    "local-view": ["近景","Close-up"],
    "overview-view": ["全景","Overview"],
    "paired-support": ["两处独立腿部支撑","Two independent leg supports"],
    "paired-root": ["躯干两侧的独立路径","Independent paths on opposite sides of the torso"],
    "extra-support": ["另有双脚支撑","Two separate foot supports"],
    "uncertain-root": ["躯干锚点不确定","Uncertain torso landmarks"],
    insufficient: ["证据不足","Insufficient evidence"],
    ambiguous: ["竞争解释接近","Competing explanations are close"],
  };
  const label = descriptions[code][zh ? 0 : 1];
  if (code==="paired-support" || code==="extra-support") {
    const ids = members.filter(id=>code!=="extra-support" || !decision.members.includes(id))
      .flatMap(id => {
        const number = names.get(id)?.number;
        return number ? ["#"+number] : [];
      });
    return ids.length ? label+" "+ids.join("/") : label;
  }
  const side = role==="arm" ? (zh ? "偏手臂" : "favors arm") :
    role==="leg" ? (zh ? "偏腿部" : "favors leg") : "";
  return side ? label+(zh ? "" : " ")+side : label;
}

function poseOutcome(role: PoseDecision["role"], zh: boolean) {
  if (role === "arm") return zh ? "更支持手臂" : "Arm better supported";
  if (role === "leg") return zh ? "更支持腿部" : "Leg better supported";
  return zh ? "归属待人工核对" : "Limb needs manual review";
}

function measuredName(suggestion: WhiteName["articulationSuggestion"], zh: boolean) {
  if (!suggestion) return;
  const labels: Record<NonNullable<WhiteName["articulationSuggestion"]>["part"], [string,string]> = {
    forearm:["前臂","Forearm"],hand:["手部","Hand"],thigh:["大腿","Thigh"],knee:["膝部","Knee"],
    shin:["小腿","Shin"],foot:["脚部","Foot"],"held-object":["手持物","Held object"],
  };
  return suggestion.name ?? labels[suggestion.part][zh ? 0 : 1];
}

function postureText(kind: ArticulationPosture["kind"], zh: boolean) {
  const labels: Record<ArticulationPosture["kind"], [string, string]> = {
    "single-support":["单足接触","One foot in contact"],
    kneeling:["膝部接触","Knee in contact"],
    raised:["该侧足部离地","Raised foot on this side"],
    airborne:["双足离地","Both feet clear of the support plane"],
    "held-object":["手持长物","Elongated object held in hand"],
    "mixed-end":["肢端分区延伸至相邻肢段，请检查边界","The limb end includes an adjacent segment. Check the boundary."],
    unknown:["姿态待核对","Pose needs review"],
  };
  return labels[kind][zh ? 0 : 1];
}

function WhitePanel({r,zh}: {r: Review; zh: boolean}) {
  const review = r.white!;
  const manualCuts = new Set(review.cuts.filter(c => c.reviewOnly && r.cuts.has(c.parent))
    .flatMap(c => c.children.map(g => g.id)));
  const rows = r.groups.flatMap(g => {
    const info = review.names.get(g.id);
    return info ? [{g,info}] : [];
  }).sort((a,b) => Number(manualCuts.has(b.g.id))-Number(manualCuts.has(a.g.id)) ||
    Number(!!b.info.reverseEvidence)-Number(!!a.info.reverseEvidence) ||
    Number(!!(b.info.articulationEvidence || b.info.mixedEnd))-Number(!!(a.info.articulationEvidence || a.info.mixedEnd)) ||
    Number(!!(b.info.poseEvidence || b.info.poseConflict || b.info.skeletalConflict)) -
    Number(!!(a.info.poseEvidence || a.info.poseConflict || a.info.skeletalConflict)) ||
    Number(!!b.info.suggested)-Number(!!a.info.suggested) || a.info.number-b.info.number);
  const connections = new Map(review.branches?.flatMap(({joint}) => {
    if (!joint || !review.names.has(joint.proximal) || !review.names.has(joint.distal)) return [];
    return [[joint.distal,joint] as const];
  }));
  const confirmed = rows.filter(({info}) =>
    info.suggested && !info.categoryOnly && !info.poseSuggestion && !info.reverseEvidence && !info.articulationSuggestion && !info.mixedEnd).length;
  const categories = rows.filter(({info})=>info.categoryOnly && !info.contactEvidence && info.suggested).length;
  const contacts = rows.filter(({info})=>info.contactEvidence && info.suggested).length;
  const comparisons = new Set(rows.flatMap(({info}) => info.poseEvidence && !info.reverseEvidence ? [info.poseEvidence] : []));
  const corrections = new Set(rows.flatMap(({info})=>info.reverseEvidence ? [info.reverseEvidence] : []));
  const numbers = (ids: string[]) => ids.flatMap(id=>{
    const number = review.names.get(id)?.number;
    return number ? ["#"+number] : [];
  }).join("+");
  return <>
    <strong>{zh ? "白模多视角识别" : "Multi-view mesh review"}</strong>
    <small>{zh ? `已分析 ${review.calls} 轮，拆分默认关闭。名称一致仍需核对边界。` :
      `Analysis rounds completed · ${review.calls}. Splits are off by default. Check boundaries even when names agree.`}</small>
    <small>{zh ? `多轮同名 ${confirmed} 区，${categories ? `仅类别一致 ${categories} 区，` : ""}${contacts ? `网格佐证 ${contacts} 区，` : ""}其余 ${rows.length-confirmed-categories-contacts} 区待核对。未选名称的区域保留编号。`
      : `${confirmed} names agree, ${categories ? `${categories} categories agree, ` : ""}${contacts ? `${contacts} supported by geometry, ` : ""}${rows.length-confirmed-categories-contacts} need review. Unnamed regions keep their IDs.`}</small>
    <small aria-live="polite">{zh ? `有名称的分区已选 ${r.chosenNamedCount} / ${r.namedCount}`
      : `${r.chosenNamedCount} / ${r.namedCount} named regions selected`}</small>
    {r.chosenNamedCount < r.namedCount && <button type="button" className="cym-btn" onClick={r.selectNamed}>
      {zh ? "补选有名称的分区" : "Select remaining named regions"}
    </button>}
    {!!review.articulationPostures?.length && <details>
      <summary>{zh ? "姿态与接触实测" : "Measured pose and contacts"}</summary>
      {review.articulationPostures.map(({kind,members})=>{
        const ids = numbers(members);
        return <div key={kind+":"+members.join(",")}><small>
          {postureText(kind,zh)}{ids && " · "+ids}
        </small></div>;
      })}
    </details>}
    {corrections.size>0 && <details>
      <summary>{zh ? "骨架反向校验依据" : "Geometry checks on limb names"}</summary>
      {[...corrections].map(chain=>{
        const sides = chain.hips.flatMap(({limb})=>{
          const label = numbers([limb]);
          return label ? [(r.cuts.has(limb) ? (zh ? "原 " : "original ") : "")+label] : [];
        }).join(" / ");
        const contact = numbers([chain.extraContact.member]);
        return <div key={chain.proximal+"|"+chain.distal}><small>
          {numbers([chain.proximal,chain.distal])} · {zh ? "双髋各连一处足部支撑" : "Each hip connects to a separate foot support"}
          {sides && " "+sides} · {zh ? "该链另有独立触地" : "This chain has a separate ground contact"}{contact && " "+contact}
          {chain.upperWitness
            ? (zh ? " · 袖口连续截面和紧实末端支持上肢" : " · Continuous cuff sections and a compact tip support an upper limb")
            : (zh ? " · 末端归属待核对" : " · The limb remains uncertain")}
        </small></div>;
      })}
    </details>}
    {comparisons.size>0 && <details>
      <summary>{zh ? "全身骨架竞争依据" : "Competing whole-body pose evidence"}</summary>
      {[...comparisons].map(decision => {
        const {role,members,reasons}=decision;
        const ids = members.map(id=>review.names.get(id)?.number).filter(Boolean);
        const evidence = [...new Set(reasons.map(reason => poseReason(reason,decision,review.names,zh)))];
        return <div key={members.join(",")}><small>
          {ids.map(id=>"#"+id).join(" / ")} · {poseOutcome(role,zh)}
          {evidence.length>0 && " · "+evidence.join(zh ? "、" : ", ")}
        </small></div>;
      })}
    </details>}
    {!!review.branches?.length && <details>
      <summary>{zh ? "人物网格连接证据" : "Limb connection evidence"}</summary>
      <small>{zh ? "路径沿网格连接到多视角支持的头胸或腰胯候选，模型最长边计为 100。" :
        "Surface paths lead to possible upper-body or pelvis landmarks supported across views. The longest model span is 100."}</small>
      {[...connections.values()].map(({proximal,distal,bendDegrees,root}) =>
        <div key={distal}><small>
          #{review.names.get(proximal)!.number} → #{review.names.get(distal)!.number} · {zh ? "截面折角" : "Bend at section"} {Math.round(bendDegrees)}°
          {root === "upper" ? (zh ? " · 偏向头胸" : " · toward upper body") :
            root === "lower" ? (zh ? " · 偏向腰胯" : " · toward pelvis") : (zh ? " · 归属待核对" : " · attachment unclear")}
        </small></div>)}
      {review.branches.map(({target,upper,lower})=>{
        const path=(route:typeof upper, label:string)=> {
          if (!route) return null;
          const ids=[target,...route.via,route.root].map(key=>review.names.get(key)?.number);
          if (ids.some(id=>!id)) return null;
          return <div><small>{ids.map(id=>"#"+id).join(" → ")} · {label} {route.distance}</small></div>;
        };
        return <div key={target}>
          {path(upper,zh ? "到头胸" : "to upper body")}
          {path(lower,zh ? "到腰胯" : "to pelvis")}
        </div>;
      })}
    </details>}
    {review.merges.length>0 && <>
      <small>{zh ? "共边合并建议 · 所有成员均选中且保留建议名称时可用" :
        "Shared-edge merges require all members and their suggested names."}</small>
      {review.merges.map(({members,name})=>{
        const key=members[0], available=r.canJoin(members);
        return <label key={key}>
          <input type="checkbox" disabled={!available} checked={available && r.joins.has(key)}
            onChange={e=>{
              const next=new Set(r.joins);
              if (e.target.checked) next.add(key);
              else next.delete(key);
              r.setJoins(next);
            }} />
          {zh ? "合并" : "Merge"} {name} · {members.map(id=>"#"+review.names.get(id)!.number).join(" + ")}
        </label>;
      })}
      <small>{zh ? `确认后写入 ${r.selected?.length} 区` : `Will save ${r.selected?.length} regions`}</small>
    </>}
    {review.cuts.map(c => <Fragment key={c.parent}>
      <label>
        <input type="checkbox" checked={r.cuts.has(c.parent)} onChange={e=>r.toggleCut(c.parent,e.target.checked)} />
        {c.wrist ? (zh ? "预览并采用手腕拆分" : "Preview and use wrist split") :
          c.shoe ? (zh ? "预览并采用鞋侧拆分" : "Preview and use shoe-side split") :
          c.anchor?.kind === "hip" ? (zh ? "预览并采用髋部引导拆分" : "Preview and use hip-guided split") :
          c.anchor?.kind === "shoulder" ? (zh ? "预览并采用肩部引导拆分" : "Preview and use shoulder-guided split") :
          c.limb ? (zh ? "预览并采用肢段拆分" : "Preview and use limb split") :
          (zh ? "预览并采用 OpenSCAD 拆分" : "Preview and use OpenSCAD split")} · {c.children.map(g=>{
          const n=review.names.get(g.id)!;
          const pending = c.wrist ? (g===c.children[0] ? (zh ? "手部候选" : "Hand candidate") :
            (zh ? "袖口侧待核对" : "Check sleeve side")) : c.shoe ? (g===c.children[0] ? (zh ? "鞋侧候选" : "Shoe-side candidate") :
            (zh ? "相邻肢段待核对" : "Adjacent segment needs review")) : (zh ? "待核对" : "Check");
          return "#"+n.number+" "+(n.suggested ?? pending);
        }).join(" / ")}
      </label>
      {c.wrist && <small>{zh ? "沿腕部闭合折线拆分。袖口侧可能带有衣袖碎片，请核对后分别命名。" :
        "Split along a closed wrist crease. Check for sleeve fragments on the cuff side before naming."}</small>}
      {c.shoe && <small>{zh ? "相邻分区参与定位切口。请核对边界，可分别命名。" :
        "Neighboring regions help locate the cut. Check the boundary and name each region independently."}</small>}
      {c.limb && <small>{zh ? "沿已测截面提取的肢段候选。请核对边界，剩余区域保留编号。" :
        "Candidate from measured limb sections. Check its boundary. The remainder keeps its ID."}</small>}
      {c.anchor && <small>{zh ? "沿实测连接定位截面。请核对边界，可为两个区域分别命名。" :
        "The measured connection locates the cut. Check its boundary and name the two regions individually."}</small>}
      {c.reviewOnly && !c.limb && !c.anchor && !c.shoe && !c.wrist && <small>{zh ? "背面与局部识别的拆分判断有分歧。可预览两块并手选名称。" :
        "The reverse and detail views disagree on the split. Preview both regions to choose names manually."}</small>}
      {c.children.some(g=>review.names.get(g.id)?.poseConflict) && <small>
        {zh ? "手臂与腿部的判断有冲突，请核对拆分后的名称。" :
          "Arm and leg predictions conflict. Enable the split to check both names."}
      </small>}
      {c.children.some(g=>review.names.get(g.id)?.skeletalConflict) && <small>
        {zh ? "网格连接与部分命名有冲突。展开拆分后可手选名称。" :
          "Mesh connections conflict with some names. Preview the split to choose names manually."}
      </small>}
    </Fragment>)}
    <div className="reference-geometry-list">{rows.map(({g,info}) => {
      const manual=r.manualNames.get(g.id);
      const correctedName = measuredName(info.reverseSuggestion,zh);
      const articulatedName = measuredName(info.articulationSuggestion,zh);
      const measured = correctedName ?? articulatedName;
      const evidence = info.reverseEvidence || info.articulationEvidence || info.mixedEnd;
      return <Fragment key={g.id}>
        <label className="reference-white-region-row">
          <input type="checkbox" checked={r.chosen.has(g.id)} onChange={()=>r.toggle(g)} />
          <span className="reference-semantic-swatch" style={{background:g.color}} />
          <span className="reference-white-region-number">#{info.number}</span>
          <select aria-label={(zh ? "分区名称 " : "Region name ")+info.number}
            title={r.names.get(g.id)}
            disabled={!!manual}
            value={r.names.get(g.id) ?? ""} onChange={e=>{
              const next = new Map(r.names);
              if (e.target.value) next.set(g.id,e.target.value);
              else next.delete(g.id);
              r.setNames(next);
            }}>
            <option value="">{zh ? "保留编号" : "Keep ID"}</option>
            {measured && !info.choices.includes(measured) &&
              <optgroup label={correctedName ? (zh ? "骨架反向建议" : "Geometry suggestion") :
                (zh ? "姿态实测建议" : "Measured pose suggestion")}>
                <option value={measured}>{measured}</option>
              </optgroup>}
            {evidence && info.choices.length
              ? <optgroup label={zh ? "AI 原始候选" : "Original AI names"}>
                {info.choices.map(name => <option key={name} value={name}>{name}</option>)}
              </optgroup>
              : info.choices.map(name => <option key={name} value={name}>{name}</option>)}
          </select>
          {manual ? <small>{zh ? "已自填" : "Custom name"}</small>
            : (evidence || info.poseEvidence || info.poseConflict) && r.names.has(g.id)
              ? <small>{zh ? "已手选" : "Manually selected"}</small>
            : correctedName ? <small>{zh ? `骨架反向建议 ${correctedName} · 待确认`
              : `Geometry suggests ${correctedName} · Confirm manually`}</small>
            : info.reverseEvidence ? <small>{zh ? "腿部候选与网格支撑冲突 · 待核对"
              : "Leg name conflicts with mesh supports · Check"}</small>
            : articulatedName ? <small>{zh ? `姿态实测建议 ${articulatedName} · 待确认`
              : `Measured pose suggests ${articulatedName} · Confirm manually`}</small>
            : info.articulationEvidence ? <small>{zh ? "姿态证据与候选名称有分歧 · 待核对"
              : "Pose evidence conflicts with candidate names · Check"}</small>
            : info.mixedWrist ? <small>{zh ? "手与衣袖相连，请预览手腕拆分" : "Hand and sleeve touch. Preview the wrist split."}</small>
            : info.mixedEnd ? <small>{postureText("mixed-end",zh)}</small>
            : info.poseSuggestion ? <small>{zh ? `骨架建议 ${info.poseSuggestion} · 待确认`
              : `Pose suggestion ${info.poseSuggestion} · Confirm manually`}</small>
            : info.poseEvidence ? <small>{poseOutcome(info.poseEvidence.role,zh)}</small>
            : info.skeletalConflict ? <small>{info.skeletalConflict.root === "upper"
              ? (zh ? "多轮命名与通向头胸的连接冲突" : "Repeated name conflicts with upper-body connection")
              : (zh ? "多轮命名与通向腰胯的连接冲突" : "Repeated name conflicts with pelvis connection")}</small>
            : info.poseConflict ? <small>{zh ? "手臂和腿部候选有分歧，待核对"
              : "Arm and leg candidates disagree · Check"}</small>
            : info.scopeConflict ? <small>{zh ? "局部与全景指向不同部位，请核对边界" : "Detail and overview disagree. Check boundaries."}</small>
            : info.contactEvidence && r.names.get(g.id)===info.suggested ? <small>{zh ? "网格佐证 · 待核对" : "Mesh support · Check"}</small>
            : info.categoryOnly && r.names.get(g.id)===info.suggested ? <small>{zh ? "仅类别一致" : "Category match"}</small>
            : !info.suggested && <small>{zh ? "待核对" : "Check"}</small>}
        </label>
        {r.manuallyNameable.has(g.id) && <CustomRegionName number={info.number} saved={manual}
          commit={name=>r.setManualName(g.id,name)} zh={zh} />}
      </Fragment>;
    })}</div>
    <details><summary>{zh ? "查看 AI 收到的白模视图" : "Inspect the views sent to AI"}</summary>
      {review.guides.map((url,i) => {
        const id = review.detailIds[i-review.guides.length+review.detailIds.length];
        return <div key={i}>{id && "#"+id.join(" / #")}<img loading="lazy" style={{width:"100%"}} src={url}
          alt={(zh?"白模视图 ":"Mesh view ")+(i+1)} /></div>;
      })}
    </details>
    <button className="cym-btn" type="button" onClick={r.clearWhite}>
      {zh ? "放弃 AI 建议，返回几何分区" : "Discard AI suggestions"}
    </button>
  </>;
}
