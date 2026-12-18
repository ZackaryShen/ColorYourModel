import type { Topology } from "./whiteTopology";
import type { WhiteArticulationEvidence as Chain } from "./whiteArticulation";
import type { WhitePoseVote } from "./whitePoseVote";
import type { Names, WhiteName } from "./whiteReview";
import { qualifiedLimb, term } from "./whiteVocabulary";

export type ArticulationPosture = {
  kind:"single-support" | "kneeling" | "raised" | "airborne" | "held-object" | "mixed-end" | "unknown";
  members:string[];
};

type Input = {
  graph?:Topology;
  names:ReadonlyMap<string,WhiteName>;
  evidence:readonly Chain[];
  poseVote:WhitePoseVote;
  passes:readonly Names[];
  visible:ReadonlySet<string>;
};
type Part = NonNullable<WhiteName["articulationSuggestion"]>["part"];
const parts:Record<Part,RegExp> = {
  forearm:/^(前臂|小臂|forearm|lower arm)$/,
  hand:/^(拳头|手|手掌|手套|hand|fist|palm|glove)$/,
  foot:/^(足部?|脚部?|脚掌|鞋子?|靴子?|foot|shoe|boot)$/,
  shin:/^(小腿|shin|calf|lower leg)$/,
  thigh:/^(大腿|thigh|upper leg)$/,
  knee:/^(膝部?|膝盖|knee)$/,
  "held-object":/^(?:武器|手持物|长?[刀剑枪矛棍弓杖]|法杖|武士刀|步枪|剑身|刀刃|weapon|sword|blade|spear|staff|rifle|bow)$/,
};
function matches(part:Part,name:string) {
  return parts[part].test(term(name).replace(/^(?:左侧|右侧|左|右|left |right )/,""));
}

export function reviewWhiteArticulation(input:Input) {
  const {evidence,visible,passes,poseVote} = input;
  const names = new Map(input.names);
  const mergeBlocks:[string,string][]=[];
  const postures:ArticulationPosture[]=[];
  const pending = new Set(passes.flatMap(p=>[...p.split]));
  const assigned = new Map(poseVote.decisions.flatMap(d=>d.role==="unknown" ? [] :
    d.members.map(id=>[id,d.role] as const)));
  const seen = (id:string) => visible.has(id) && names.has(id) && !pending.has(id);
  const candidates = (id:string) => names.get(id)?.choices ?? [];
  function advise(chain:Chain,id:string,part:Part) {
    const row=names.get(id);
    if (!seen(id) || !row || row.poseSuggestion || row.reverseEvidence || row.articulationEvidence ||
        row.skeletalConflict || (assigned.has(id) && assigned.get(id)!==chain.family)) return;
    const matching=row.choices.filter(label=>matches(part,label));
    // The articulated chain does not establish anatomical left vs right.
    const label=matching.length===1 ? matching[0] : undefined;
    const name=label && !/^(?:左|右|left |right )/.test(term(label)) ? label : undefined;
    const family=part==="held-object" ? undefined : chain.family;
    // Do not replace a consistent garment, side qualifier or hand shape.
    if (row.suggested && (matches(part,row.suggested) || !qualifiedLimb(row.suggested) ||
        qualifiedLimb(row.suggested)===family)) return;
    const misplacedFoot=part==="shin" && chain.summary==="ankle" && chain.root?.source==="region-path" &&
      row.choices.some(n=>matches("foot",n)) && candidates(chain.distal).some(n=>matches("foot",n));
    if (!matching.length && !misplacedFoot &&
        !row.choices.some(s=>qualifiedLimb(s) && qualifiedLimb(s)!==family)) return;
    names.set(id,{...row,suggested:undefined,articulationEvidence:chain,
      articulationSuggestion:name ? {part,name} : {part}});
  }
  const feet=new Map<string,Chain>();
  const knees=new Set<string>(), objects=new Set<string>();
  for (const e of evidence) {
    const {proximal,distal,root,joint,terminal,contact,object}=e;
    if (!root || !e.members.includes(proximal) || !e.members.includes(distal) || !seen(proximal) || !seen(distal) || proximal===distal ||
        !(joint.radius>0) || !Number.isFinite(joint.bendDegrees)) continue;
    if (e.members.some(id=>assigned.has(id) && assigned.get(id)!==e.family)) continue;
    if (e.family==="leg" && root.kind==="hip") {
      if (e.summary==="knee" && e.jointContact.state==="supported" && e.jointContact.reference &&
          joint.bendDegrees>=45 && !knees.has(distal)) {
        knees.add(distal);
        postures.push({kind:"kneeling",members:[proximal,distal]});
        mergeBlocks.push([proximal,distal]);
        advise(e,proximal,"thigh"); advise(e,distal,"shin");
      }
      if (terminal!=="foot-like" || !contact.reference || contact.state==="unknown" ||
          !candidates(distal).some(n=>matches("foot",n))) continue;
      // The full terminal includes heel and toes. It supersedes the narrow
      // probe at the end of the limb, which can miss a grounded heel.
      if (!feet.has(distal) || root.source==="region-path") feet.set(distal,e);
    }
    if (e.family==="arm" && root.kind==="shoulder" && terminal==="hand-like" && object &&
        object.aspect>=3 && !e.members.includes(object.id) && seen(object.id) && !objects.has(object.id) && candidates(object.id).some(n=>matches("held-object",n)) &&
        candidates(distal).some(n=>matches("hand",n) || /握.*手/.test(n))) {
      objects.add(object.id);
      postures.push({kind:"held-object",members:[distal,object.id]});
      mergeBlocks.push([distal,object.id],[proximal,object.id],[proximal,distal]);
      advise(e,distal,"hand"); advise(e,object.id,"held-object");
    }
  }

  // A lifted foot needs a measured plane. A whole-body claim also requires
  // two distinct legs from the same hip region and the same support surface.
  const [a,b]=feet.values();
  const paired=feet.size===2 && a.root?.id===b.root?.id && a.contact.reference===b.contact.reference &&
    !a.members.some(id=>b.members.includes(id)) && !knees.size;
  if (paired && [a,b].some(e=>e.contact.state==="clearance")) {
    const [low,high]=a.contact.state==="supported" ? [a,b] : [b,a];
    postures.push({kind:low.contact.state==="supported" ? "single-support":"airborne",
      members:[low.distal,high.distal]});
  } else for (const e of feet.values()) {
    if (e.contact.state==="clearance") postures.push({kind:"raised",members:[e.distal]});
  }
  for (const e of feet.values()) {
    mergeBlocks.push([e.proximal,e.distal]);
    advise(e,e.distal,"foot");
    if (e.summary==="ankle") advise(e,e.proximal,"shin");
  }

  // A named shoe can include a long hidden strip behind multiple trouser
  // panels. Require substantial seams AND overlapping full-mesh envelopes.
  const graph=input.graph;
  if (graph) for (const [id,row] of names) {
    if (!seen(id) || row.reverseEvidence || row.articulationEvidence || row.poseSuggestion ||
        !row.choices.length || !row.choices.every(n=>matches("foot",n))) continue;
    const box=graph.bounds[id];
    if (!box) continue;
    const spans=box.slice(0,3).map((x,i)=>box[i+3]-x);
    const axis=spans.indexOf(Math.max(...spans)), length=spans[axis];
    // Topology uses a 100-unit overall scale. Half-length overlap with two
    // long panels rejects ordinary ankle seams, even on large stylised feet.
    if (length<30) continue;
    const panels=new Set<string>();
    const seams=graph.joins.filter(j=>j.a===id || j.b===id);
    const total=seams.reduce((sum,j)=>sum+j.length,0);
    // Join lengths use model units, boxes use normalized units.
    for (const edge of seams) {
      const other=edge.a===id ? edge.b : edge.b===id ? edge.a : undefined;
      if (!other || edge.edges<3 || !(edge.length>.1*total) || !seen(other) ||
          !candidates(other).some(n=>/裤腿|小腿|大腿|\b(trouser|calf|thigh)\b/.test(term(n)))) continue;
      const side=graph.bounds[other];
      if (!side) continue;
      const overlap=Math.min(side[axis+3],box[axis+3])-Math.max(side[axis],box[axis]);
      if (overlap>=.5*length && side[axis+3]-side[axis]>=.65*length) panels.add(other);
    }
    if (panels.size<2) continue;
    names.set(id,{...row,mixedEnd:true,suggested:undefined});
    postures.push({kind:"mixed-end",members:[id,...panels]});
    for (const panel of panels) mergeBlocks.push([id,panel]);
  }
  return {names,postures,mergeBlocks};
}
