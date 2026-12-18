import { whiteSupportSurfaces } from "./whiteSupportSurface";
import type { Names, WhiteName } from "./whiteReview";
import type { WhiteCut } from "./whiteSplit";
import type { Join, Topology } from "./whiteTopology";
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
  [/^(外套|外套下摆|外套后背|外套后摆|外套衣摆|coat|coat hem|coat tail|coat back)$/,"外套","Coat"],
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
    if (blocked.has(id) || row.poseEvidence || row.poseSuggestion || row.poseConflict ||
        row.skeletalConflict || row.reverseEvidence || row.articulationEvidence || row.mixedEnd) continue;
    const labels=passes.flatMap(p=>p.names.has(id) ? [term(p.names.get(id)!)] : []);
    if (labels.length<2) continue;
    // Two similar silhouettes may repeat a detail name for a larger region.
    // A close-up that sees the whole head or another clothing layer vetoes
    // automatic assignment without removing either candidate.
    const close=term(passes[2]?.names.get(id) ?? "");
    if ((/^(头|脸|head|face)$/.test(close) && labels.some(s=>/^(头发|hair)$/.test(s))) ||
        (row.suggested && /^(马甲|背心|vest|waistcoat)$/.test(close) && labels.some(s=>/^(外套|coat)$/.test(s)))) {
      rows.set(id,{...row,scopeConflict:true,suggested:undefined});
      continue;
    }
    if (row.suggested) continue;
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
  supportByContact(rows,passes,graph,blocked,whiteSupportSurfaces(graph,passes,rows,cuts));
}

const coat=/^(外套|外套下摆|外套后摆|外套后背|coat|coat hem|coat back|coat tail)$/;
const hair=/^(头发|hair)$/;
const face=/^(头|脸|面部|head|face)$/;
const pants=/^(裤腿|trouser leg|pant leg)$/;
const shoes=/^(鞋|鞋子|shoe|boot)$/;
const base=/^(底座|地台|base|pedestal)$/;
const grip=/^(拳头|握持的手|fist|clenched fist)$/;

type Contact = {other:string; edge:Join};

// Use only direct, indexed mesh contacts. A contact-supported suggestion
// cannot seed another one or authorize a merge.
function supportByContact(rows:Map<string,WhiteName>,passes:Names[],graph:Topology,blocked:Set<string>,surfaces:Set<string>) {
  const contacts=new Map<string,Contact[]>();
  for (const edge of graph.joins) {
    if (!(edge.length>0) || edge.a.split(":").slice(0,3).join(":")!==edge.b.split(":").slice(0,3).join(":")) continue;
    for (const [id,other] of [[edge.a,edge.b],[edge.b,edge.a]]) {
      if (!rows.has(id)) continue;
      if (!contacts.has(id)) contacts.set(id,[]);
      contacts.get(id)!.push({other,edge});
    }
  }
  const votes=(id:string,pattern:RegExp)=>passes.filter(p=>pattern.test(term(p.names.get(id) ?? ""))).length;
  const sharp=({edge}:Contact)=>edge.edges>=3 && edge.angle>=30 && edge.sharp>=.25;
  const smooth=({edge}:Contact)=>edge.edges>=3 && edge.angle<30 && edge.sharp<.25;
  const updates=new Map<string,WhiteName>();
  for (const [id,links] of contacts) {
    const row=rows.get(id)!;
    if (blocked.has(id) || row.suggested || row.scopeConflict || row.poseConflict || row.poseEvidence ||
        row.poseSuggestion || row.skeletalConflict || row.mixedEnd || row.articulationEvidence || row.reverseEvidence) continue;
    const labels=row.choices.map(term);
    const total=links.reduce((sum,{edge})=>sum+edge.length,0);
    const adjacent=links.filter(c=>smooth(c) && !blocked.has(c.other));
    const supports=(pattern:RegExp)=>adjacent.filter(c=>pattern.test(term(rows.get(c.other)?.suggested ?? "")));
    const major=({edge}:Contact)=>edge.length>=total/2;
    const zh=labels.some(s=>/\p{Script=Han}/u.test(s));
    let name:string|undefined;
    if (surfaces.has(id)) name=zh ? "底座底面" : "Base underside";
    else if (votes(id,joint) && links.every(sharp)) {
      // Repeated sockets on one shell, or the adjoining facets of a peg.
      // At least one other connector needs independent multi-view support.
      const related=links.some(c=>votes(c.other,joint)>=2 ||
        contacts.get(c.other)?.some(n=>n.other!==id && sharp(n) && votes(n.other,joint)>=2));
      if (related) name=zh ? "装配接口" : "Assembly interface";
    } else if (votes(id,coat) && supports(coat).length>=2) {
      name=zh ? "外套" : "Coat";
    } else if (votes(id,hair) && supports(hair).some(({edge})=>edge.length>=total/4) &&
        adjacent.some(({other})=>votes(other,face)>0) && !labels.some(s=>qualifiedLimb(s))) {
      name=zh ? "头发" : "Hair";
    } else if (labels.length && labels.every(s=>shoes.test(s)) &&
        adjacent.some(c=>major(c) && votes(c.other,pants)) &&
        links.some(c=>c.edge.length<total/4 && base.test(term(rows.get(c.other)?.suggested ?? "")))) {
      name=zh ? "鞋" : "Shoe";
    } else if (votes(id,pants) && labels.every(s=>qualifiedLimb(s)==="leg" && !shoes.test(s)) &&
        !labels.some(s=>/脚|靴|foot|ankle/.test(s)) && supports(pants).length) {
      name=zh ? "裤腿" : "Trouser leg";
    } else if (votes(id,grip) && links.length===1 && supports(grip).length) {
      name=zh ? "握拳的手" : "Clenched fist";
    }
    if (name) updates.set(id,{...row,categoryOnly:true,contactEvidence:true,suggested:name,
      choices:row.choices.includes(name) ? row.choices : [name,...row.choices]});
  }
  for (const [id,row] of updates) rows.set(id,row);
}
