import type { ReferenceImage } from "./ReferenceImages";
import type { SemanticAnalysis, SemanticCandidate } from "./semanticReference";
import { zoneNames, figureLayerNames, figureNames, layerOf, type FigurePart } from "./figure";
import { candidateHighlight } from "./semanticReference";

const kindLabel = {
  part: ["部件", "Part"],
  material: ["材质区", "Material region"],
  detail: ["细节", "Detail"],
};

export function SemanticCandidates({
  items, faceCounts, analysis, active, editing, references, zh, disabled, onToggle, onEdit, onOpposite, onFigureChange,
}: {
  items: SemanticCandidate[];
  faceCounts: number[];
  analysis: Pick<SemanticAnalysis, "subject" | "category"> | null;
  active: string;
  editing: boolean;
  references: ReferenceImage[];
  zh: boolean;
  disabled: boolean;
  onFigureChange?: (id: string, part: FigurePart) => void;
  onToggle: (id: string, accepted: boolean) => void;
  onEdit: (item: SemanticCandidate) => void;
  onOpposite: (id: string, include: boolean) => void;
}) {
  const l = (cn: string, en: string) => zh ? cn : en;
  return <>
    {analysis?.subject && (
      <p className="reference-semantic-subject">
        <strong>{analysis.subject}</strong>{analysis.category && <> · {analysis.category}</>}
      </p>
    )}
    {items.map((region, index) => {
      const source = references[region.evidence.image - 1];
      const chosen = active === region.id;
      return (
        <div key={region.id} className="reference-candidate">
          <label className="reference-semantic-choice">
            <input
              type="checkbox"
              checked={region.accepted}
              disabled={disabled || region.faceIndices.length === 0}
              onChange={(e) => onToggle(region.id, e.target.checked)}
            />
            <span className="reference-semantic-swatch" aria-hidden style={{ background: candidateHighlight(region, index) }} />
            {region.name}
          </label>
          {region.figurePart && onFigureChange && (
            <label className="reference-semantic-input">
              <select aria-label={l("更改分区类别", "Change category") + " · " + region.name}
                value={region.figurePart} disabled={disabled}
                onChange={e => onFigureChange(region.id, e.target.value as FigurePart)}>
                {Object.entries(figureLayerNames).map(([layer, label]) =>
                  <optgroup key={layer} label={label[zh ? 0 : 1]}>
                    {(Object.keys(figureNames) as FigurePart[]).filter(part => layerOf[part] === layer).map(part =>
                      <option key={part} value={part}>{figureNames[part][zh ? 0 : 1]}</option>)}
                  </optgroup>)}
              </select>
            </label>
          )}
          {!region.structural && <button type="button" className="cym-btn" disabled={disabled} aria-pressed={chosen && editing}
            onClick={() => onEdit(region)}
          >
            {region.contour.length ? l("修边", "Edit outline") : region.geometryRelief
              ? l("查看证据", "Show evidence") : l("调整零件", "Adjust parts")}
          </button>}
          <small>
            {region.figureReview && !region.accepted && <strong>{l("待核对", "Review")} · </strong>}
            {region.figureZone && <>{zoneNames[region.figureZone][zh ? 0 : 1]} · </>}
            {(region.figurePart ? figureLayerNames[layerOf[region.figurePart]] : kindLabel[region.kind])[zh ? 0 : 1]} · {region.faceIndices.length
              ? faceCounts[index] + " " + l("面", "faces")
              : l("没有落到可选的白模表面", "No selectable model faces")}
            {region.color && <span className="reference-source-color">
              <span className="reference-semantic-swatch" aria-hidden style={{ background: region.color }} />{region.color}
            </span>}
            {source && <> · {source.name}</>}
          </small>
          {!!region.oppositeFaces?.length && (
            <label className="reference-semantic-choice">
              <input type="checkbox" checked={!!region.includeOpposite}
                disabled={disabled || !region.accepted}
                onChange={e => onOpposite(region.id, e.target.checked)} />
              {l("按几何对称补选另一侧", "Include matching opposite surface")} · {region.oppositeFaces.length} {l("面", "faces")}
            </label>
          )}
          {chosen && source && (
            <figure className="reference-semantic-evidence">
              <div>
                <img src={source.url} alt={l("参考图证据", "Reference evidence")} />
                <span aria-hidden style={{ left: `${region.evidence.point[0] * 100}%`, top: `${region.evidence.point[1] * 100}%` }} />
              </div>
            </figure>
          )}
        </div>
      );
    })}
  </>;
}
