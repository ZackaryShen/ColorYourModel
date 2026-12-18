import type { Names, WhiteName } from "./whiteReview";
import type { WhiteCut } from "./whiteSplit";
import type { Topology } from "./whiteTopology";
import { qualifiedLimb, term } from "./whiteVocabulary";

// Require anatomy on distinct regions. A lone "arm" or "head" on a
// mechanical assembly is not enough to enable figure-specific review.
export function isFigure(passes:readonly Names[]) {
  const body=new Set<string>(), limbs=new Set<string>();
  for (const pass of passes) for (const [id,name] of pass.names) {
    if (/^(头|脸|面部|头发|躯干|胸|腰|马甲|外套|衣袖|裤腿|head|face|hair|torso|chest|waist|vest|coat|sleeve|trouser leg)$/.test(term(name))) body.add(id);
    if (qualifiedLimb(name)) limbs.add(id);
  }
  return limbs.size>=2 && [...body].some(id=>!limbs.has(id));
}

const joint=/^(?:(?:左侧?|右侧?)?(?:握拳的?|张开的?)?(?:肩部?|手臂|手腕|腕部|颈部?|胸腹部|背部|头部)的?)?(?:接头平面|连接座|连接端面?|连接榫|连接块|连接|接口(?:端面|凹面)?|插销|安装面|装配凸块|凸台)$|^(?:(?:wrist|shoulder|arm|neck|back) )?(?:joint socket|connector|socket|mounting face|peg|connection end)$/;
const families:[RegExp,string,string][]=[
  [/^(底座|岩石底座|底座岩石|底座底面|底座上缘|地台|base|rock base|base rim|base bottom|pedestal)$/,"底座","Base"],
  [/^(外套|外套下摆|外套后背|外套衣摆|coat|coat hem|coat back)$/,"外套","Coat"],
  [/^(马甲|背心|vest|waistcoat)$/,"马甲","Vest"],
  [/^(张开的手|张开的手掌|手掌|palm|open hand|open palm)$/,"手掌","Palm"],
  [/^(特效|火焰特效|火焰|烟雾特效|云雾特效|effect|flame|flame effect|smoke effect)$/,"特效","Effect"],
];

// Agreement on a parent category is weaker than agreement on a part.
// Keep it out of merge votes, anatomical anchors and split decisions.
export function applyFigureConsensus(rows:Map<string,WhiteName>, passes:Names[], graph:Topology, cuts:WhiteCut[]) {
  if (!isFigure(passes)) return;
  const blocked=new Set([...passes.flatMap(p=>[...p.split]),...cuts.flatMap(c=>[c.parent,...c.children.map(g=>g.id)])]);
  for (const [id,row] of rows) {
    if (blocked.has(id) || row.suggested || row.poseEvidence || row.poseSuggestion || row.poseConflict ||
        row.skeletalConflict || row.reverseEvidence || row.articulationEvidence || row.mixedEnd) continue;
    const labels=passes.flatMap(p=>p.names.has(id) ? [term(p.names.get(id)!)] : []);
    if (labels.length<2) continue;
    const zh=labels.some(s=>/\p{Script=Han}/u.test(s));
    const count=labels.filter(label=>joint.test(label)).length;
    let name:string|undefined;
    if (count>=2) {
      // A connector must meet an actual crease. Winding, silhouette and
      // an apparent contact in the rendered view cannot establish this.
      const seam=graph.joins.some(j=>(j.a===id || j.b===id) && j.edges>=3 && j.length>0 &&
        j.angle>=30 && j.sharp>=.25);
      if (seam) name=zh ? "装配接口" : "Assembly interface";
    } else {
      const family=families.find(([pattern])=>labels.every(s=>pattern.test(s)));
      if (family) name=family[zh ? 1 : 2];
    }
    if (name) rows.set(id,{...row,categoryOnly:true,suggested:name,
      choices:row.choices.includes(name) ? row.choices : [name,...row.choices]});
  }
}
