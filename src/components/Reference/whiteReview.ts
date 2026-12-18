import { skeletonUncertain, type Branch } from "./whiteSkeleton";
import { limb, qualifiedLimb, term } from "./whiteVocabulary";
import type { SkeletalConflict, SkeletalConstraints } from "./whiteConstraints";
import type { Topology } from "./whiteTopology";
import type { GeometryPreviewGroup as Group } from "./geometryPreview";
import type { WhiteCut } from "./whiteSplit";
import type { PoseDecision, WhitePoseVote } from "./whitePoseVote";
import type { ReverseLimbEvidence } from "./whiteReverseEvidence";
import type { WhiteArticulationEvidence } from "./whiteArticulation";
import type { ArticulationPosture } from "./whiteArticulationPolicy";

export { limb } from "./whiteVocabulary";

// Match the provider command. Reserve both child IDs for each potential split.
export const WHITE_REGION_LIMIT = 48;
export const WHITE_CUT_LIMIT = 3;

export type Names = { roll: number; merges: [string,string][]; names: Map<string,string>; split: Set<string> };
export function readNames(raw: unknown, visible: number[][], numbers: Map<string, number>): Names {
  const data = raw as {parts: unknown; split: unknown; roll?: number; merges?: unknown};
  if (!Array.isArray(data?.parts) || !Array.isArray(data.split)) throw Error("Invalid region response");
  const shown = new Set(visible.flat());
  const keys = new Map([...numbers].filter(([,n]) => shown.has(n)).map(([key,n]) => [n,key]));
  const names = new Map<string,string>(), split = new Set<string>(), disputed = new Set<string>();
  for (const id of data.split) {
    const key = keys.get(id);
    if (key) split.add(key);
  }
  for (const item of data.parts) {
    if (!Array.isArray(item) || item.length !== 2 || typeof item[1] !== "string") continue;
    const key = keys.get(item[0]), name = item[1].trim();
    if (!key || !name || [...name].length>64 || /[\x00-\x1f\x7f]/.test(name)) continue;
    if (names.has(key) && names.get(key)!==name) disputed.add(key);
    names.set(key,name);
  }
  for (const id of [...disputed,...split]) names.delete(id);
  const roll = [90,180,270].includes(data.roll ?? 0) ? data.roll! : 0;
  const merges: [string,string][] = [];
  if (Array.isArray(data.merges)) for (const pair of data.merges) {
    if (!Array.isArray(pair) || pair.length !== 2) continue;
    const a=keys.get(pair[0]), b=keys.get(pair[1]);
    if (a && b && a!==b && names.has(a) && names.has(b)) merges.push([a,b]);
  }
  return {names,split,roll,merges};
}

// Bound worker cost and reserve two IDs per cut for the second inspection.
export function splitTargets(groups: Group[], first: Names, numbers: Map<string,number>, graph?: Topology) {
  const budget = Math.min(WHITE_CUT_LIMIT, Math.floor((WHITE_REGION_LIMIT-numbers.size)/2));
  const requested = groups.filter(g => first.split.has(g.id)).slice(0,budget);
  const large = groups.find(g => first.names.has(g.id));
  if (large && requested.length < budget) requested.push(large);
  // Isolated elongated pieces lack seam evidence. Check their cross sections
  // independently even when vision has given the entire piece a single name.
  if (graph && requested.length < budget) {
    const linked = new Set(graph.joins.filter(j=>j.edges>=2).flatMap(j=>[j.a,j.b]));
    for (const g of groups) {
      if (requested.includes(g) || linked.has(g.id) || !numbers.has(g.id)) continue;
      const b = graph.bounds[g.id];
      const spans = [b[3]-b[0],b[4]-b[1],b[5]-b[2]].sort((x,y)=>y-x);
      if (spans[0] >= 1.5*spans[1]) requested.push(g);
      if (requested.length === budget) break;
    }
  }
  return requested;
}

export function replaceParents(groups: Group[], cuts: WhiteCut[]) {
  const children = new Map(cuts.map(c => [c.parent,c.children]));
  return groups.flatMap(g => children.get(g.id) ?? [g]);
}

export function reviewWhiteCuts(cuts: WhiteCut[], review: {
  second: Names | null;
  detail: Names | null;
  reverseShown: number[][];
  detailShown: number[][];
  numbers: Map<string, number>;
  branches: Branch[];
}) {
  const { second, detail, reverseShown, detailShown, numbers, branches } = review;
  if (!second) return [];
  return cuts.flatMap(cut => {
    const ids = cut.children.map(g => g.id);
    if (ids.length !== 2) return [];
    if (cut.limb) {
      const isolated=numbers.get(ids[0]);
      const seen=(rows:number[][])=>isolated !== undefined && rows.some(row=>row.includes(isolated));
      return detail && seen(reverseShown) && seen(detailShown) ? [{...cut,reviewOnly:true as const}] : [];
    }
    const distinct = (pass: Names) => {
      const labels = ids.map(id => pass.names.get(id));
      return labels.every(Boolean) && term(labels[0]!) !== term(labels[1]!);
    };
    if (ids.every(id => second.names.has(id)) && (distinct(second) || detail && distinct(detail))) return [cut];
    // A disagreeing rear view may mark one child for another split. Keep
    // the local result available for manual review when both surfaces were inspected.
    const together = (rows: number[][]) => rows.some(row => ids.every(id => row.includes(numbers.get(id) ?? 0)));
    const measured = cut.joint && branches.some(({joint}) =>
      joint && ids.includes(joint.proximal) && ids.includes(joint.distal));
    if (measured && detail && distinct(detail) && together(reverseShown) && together(detailShown) &&
        ids.some(id => second.split.has(id)) && ids.every(id => second.names.has(id) || second.split.has(id))) {
      return [{...cut,reviewOnly:true as const}];
    }
    return [];
  });
}

export function detailTargets(groups: Group[], cuts: WhiteCut[], first: Names, second: Names,
  numbers: Map<string,number>, figure = false) {
  const children = cuts.flatMap(c=>c.children);
  const inspected = cuts.flatMap(c=>c.limb ? c.children.slice(0,1) : c.children);
  const ordinary = replaceParents(groups,cuts).filter(g=>!children.includes(g) && numbers.has(g.id));
  const priority = (id:string) => {
    const a=first.names.get(id), b=second.names.get(id);
    if (a && b) return term(a)===term(b) ? 3 : 0;
    return a || b ? 1 : 2;
  };
  // Keep cut partners together. Spend the remaining three sheets on anatomy
  // before repeated scenery disagreements. A dense head patch can contain a
  // face even if both overview images show only hair.
  const slots=12; // Three sheets with four detail rows each.
  const size=groups.reduce((sum,g)=>sum+g.faceIndices.length,0);
  const rank=(g:Group)=>{
    const p=priority(g.id);
    if (!figure) return p;
    const words=[first,second].map(pass=>term(pass.names.get(g.id) ?? ""));
    const anatomy=words.some(s=>qualifiedLimb(s) ||
      /头发|^头$|面部|躯干|腰|手[腕臂掌]|上衣|马甲|外套|裤腿|小腿|大腿|衣袖|\b(head|face|hair|torso|waist|vest|coat|shirt|trousers)\b/.test(s));
    if (p===3) return groups.length>slots && anatomy && g.faceIndices.length>size/slots ? 0 : Infinity;
    return anatomy ? p : 2+p;
  };
  const ranked=ordinary.map(g=>({g,score:rank(g)})).filter(({score})=>figure ? Number.isFinite(score) : score<3);
  ranked.sort((a,b)=>a.score-b.score || (figure ? b.g.faceIndices.length-a.g.faceIndices.length : 0)
    || numbers.get(a.g.id)!-numbers.get(b.g.id)!);
  return [...inspected.filter(g=>numbers.has(g.id)), ...ranked.map(({g})=>g)].slice(0,slots);
}

export interface WhiteName {
  number: number;
  choices: string[];
  suggested?: string;
  categoryOnly?: true;
  contactEvidence?: true;
  scopeConflict?: true;
  poseConflict?: boolean;
  skeletalConflict?: SkeletalConflict;
  poseEvidence?: PoseDecision;
  poseSuggestion?: string;
  reverseEvidence?: ReverseLimbEvidence;
  reverseSuggestion?: { part: "forearm" | "hand"; name?: string };
  articulationEvidence?: WhiteArticulationEvidence;
  mixedEnd?: true;
  mixedWrist?: true;
  articulationSuggestion?: {
    part: "forearm" | "hand" | "thigh" | "knee" | "shin" | "foot" | "held-object";
    name?: string;
  };
}
export interface WhiteReview {
  names: Map<string, WhiteName>;
  cuts: WhiteCut[];
  guides: string[];
  detailIds: number[][];
  merges: WhiteMerge[];
  calls: number;
  branches?: Branch[];
  poseVote?: WhitePoseVote;
  reverseEvidence?: ReverseLimbEvidence[];
  articulation?: WhiteArticulationEvidence[];
  articulationPostures?: ArticulationPosture[];
}

export function reconcile(numbers: Map<string, number>, observations: Names[], cuts:WhiteCut[] = [],
  constraints?: SkeletalConstraints) {
  const result = new Map<string, WhiteName>();
  for (const [id, number] of numbers) {
    const votes = new Map<string, {name:string; count:number}>();
    for (const pass of observations) {
      const name = pass.names.get(id);
      if (!name) continue;
      const key = term(name);
      const previous = votes.get(key);
      votes.set(key,{name: previous?.name ?? name, count:(previous?.count ?? 0)+1});
    }
    if (!votes.size) continue;
    const ordered = [...votes.values()].sort((a,b) => b.count-a.count);
    const allow = ordered[0].count >= 2 && !observations.some(o => o.split.has(id));
    const row: WhiteName = {number,choices:ordered.map(v=>v.name),suggested:allow ? ordered[0].name : undefined};
    const conflict = row.suggested && constraints?.conflictingLabel(id,row.suggested);
    if (conflict) {
      row.skeletalConflict=conflict;
      delete row.suggested;
    }
    result.set(id,row);
  }
  for (const cut of cuts) {
    if (cut.limb) {
      const [isolated,remainder] = cut.children;
      const isolatedNumber=numbers.get(isolated.id), remainderNumber=numbers.get(remainder.id);
      if (isolatedNumber) result.set(isolated.id,{
        number:isolatedNumber, choices:result.get(isolated.id)?.choices ?? [],
      });
      if (remainderNumber) result.set(remainder.id,{number:remainderNumber,choices:[]});
      const parent=result.get(cut.parent);
      if (parent) delete parent.suggested;
      else {
        const number=numbers.get(cut.parent);
        if (number) result.set(cut.parent,{number,choices:[]});
      }
      continue;
    }
    const families=new Set(cut.children.flatMap(c=>result.get(c.id)?.choices.map(limb).filter(Boolean) ?? []));
    if (cut.reviewOnly || families.size>1) for (const child of cut.children) {
      const row = result.get(child.id);
      if (!row) continue;
      if (families.size>1) row.poseConflict=true;
      delete row.suggested;
    }
  }
  return result;
}

export function applyWhitePoseVote(names: Map<string, WhiteName>, vote: WhitePoseVote,
  observations: Names[], reviewedCuts: WhiteCut[], visible: ReadonlySet<string>) {
  const decisions = new Map<string, PoseDecision>();
  for (const decision of vote.decisions) {
    for (const id of decision.members) decisions.set(id,decision);
  }
  const split = new Set(observations.flatMap(pass => [...pass.split]));
  for (const cut of reviewedCuts) {
    split.add(cut.parent);
    if (cut.limb) split.add(cut.children[1].id);
  }
  for (const [id, row] of names) {
    if (!visible.has(id)) continue;
    const decision = decisions.get(id);
    if (!decision) continue;
    const {role} = decision;
    const measured = row.skeletalConflict?.root;
    if (measured && role !== "unknown" && role !== (measured === "upper" ? "arm" : "leg")) continue;
    const families = new Set(row.choices.map(qualifiedLimb).filter(Boolean));
    const incompatible = role !== "unknown" && families.size > 0 && !families.has(role);
    if (row.poseConflict || row.skeletalConflict || families.size > 1 || incompatible) {
      row.poseConflict = true;
      delete row.suggested;
      row.poseEvidence = decision;
    }
    const choice = decision.suggestions[id];
    if (!row.suggested && !split.has(id) && role !== "unknown" &&
        choice && row.choices.includes(choice) && qualifiedLimb(choice) === role) {
      row.poseEvidence = decision;
      row.poseSuggestion = choice;
    }
  }
}

export function reverseLegName(name: string) {
  return !skeletonUncertain(name) && (qualifiedLimb(name)==="leg" ||
    /^(?:左侧|右侧|左|右)?(?:小腿|大腿|下肢|裤腿|脚踝|膝盖|鞋)(?:的)?(?:末端|近端|远端|上段|下段)$/.test(term(name)));
}

export function applyWhiteReverseEvidence(names: ReadonlyMap<string, WhiteName>, evidence: ReverseLimbEvidence[],
  vote: WhitePoseVote, observations: Names[], visible: ReadonlySet<string>) {
  const corrected = new Map(names);
  const protectedIds = new Set([
    ...vote.decisions.flatMap(decision=>decision.role==="unknown" ? [] : decision.members),
    ...evidence.flatMap(chain=>chain.legSupports.flatMap(support=>support.members)),
    ...evidence.flatMap(chain=>chain.hips.map(hip=>hip.limb)),
  ]);
  const split = new Set(observations.flatMap(pass=>[...pass.split]));
  const hasLegName = (row?: WhiteName) => row?.choices.some(reverseLegName) ?? false;
  const partNames = {
    forearm:/^(?:(?:左|右|内侧|外侧|前侧|后侧)(?:的|\s)*)*(?:前臂|小臂)$|^(?:(?:left|right) )?(?:forearm|lower arm)$/,
    hand:/^(?:左|右)?(?:手|手掌|拳头|张开的手|张开的手掌)$|^(?:(?:left|right) )?(?:hand|palm|fist|clenched hand)$/,
  };
  for (const chain of evidence) {
    if (![chain.proximal,chain.distal].some(id=>hasLegName(names.get(id)))) continue;
    const upper = chain.extraContact.member===chain.distal &&
      chain.upperWitness?.proximalTube.members.includes(chain.proximal);
    for (const [part,id] of [["forearm",chain.proximal],["hand",chain.distal]] as const) {
      const row = names.get(id);
      if (!row || !visible.has(id) || protectedIds.has(id) || row.skeletalConflict ||
          (row.suggested && !reverseLegName(row.suggested))) continue;
      const name = row.choices.find(choice=>partNames[part].test(term(choice)));
      const maySuggest = upper && !split.has(id);
      if (!hasLegName(row) && !(maySuggest && name)) continue;
      const next: WhiteName = {...row,reverseEvidence:chain};
      delete next.suggested;
      delete next.poseSuggestion;
      if (maySuggest) next.reverseSuggestion = {part,name};
      corrected.set(id,next);
    }
  }
  return corrected;
}

export function namedGroups(groups:Group[], review: WhiteReview, enabled: Set<string>, names: Map<string,string>) {
  const changed = replaceParents(groups,review.cuts.filter(c => enabled.has(c.parent)));
  return changed.map(g => {
    const name = names.get(g.id);
    return name ? {...g,name} : g;
  });
}

export type WhiteMerge = { name: string; members: string[] };

// Greedily grow connected components. A veto between ANY two members also
// blocks indirect paths through a third patch (e.g. around a sharp crease).
export function mergeWhiteRegions(graph: Topology, observations: Names[],
  names: Map<string,WhiteName>, cuts: WhiteCut[], constraints?: SkeletalConstraints,
  mergeBlocks: readonly (readonly [string,string])[] = []) {
  const edges: {a:string; b:string; votes:number; score:number}[] = [];
  const barriers = new Map<string,Set<string>>();
  function block(a:string,b:string) {
    if (!barriers.has(a)) barriers.set(a,new Set());
    barriers.get(a)!.add(b);
  }
  for (const [a,b] of mergeBlocks) {
    block(a,b);
    block(b,a);
  }
  const split = new Set(cuts.flatMap(c=>[c.parent,...c.children.map(g=>g.id)]));
  for (const {a,b,length,angle,sharp,edges:count} of graph.joins) {
    if (split.has(a) || split.has(b)) continue;
    const leftRow=names.get(a), rightRow=names.get(b);
    if (leftRow?.categoryOnly || rightRow?.categoryOnly || leftRow?.poseSuggestion || rightRow?.poseSuggestion || leftRow?.reverseEvidence || rightRow?.reverseEvidence ||
        leftRow?.articulationSuggestion || rightRow?.articulationSuggestion || leftRow?.mixedEnd || rightRow?.mixedEnd) continue;
    const left=leftRow?.suggested, right=rightRow?.suggested;
    if (!left || !right || term(left)!==term(right)) continue;
    // Distinct authored ranges are independent pieces even if welded by an importer.
    if (a.split(":").slice(0,3).join(":")!==b.split(":").slice(0,3).join(":")) continue;
    // Preview threshold: twice CYM's 15° planar tolerance; reject seams with
    // more than a quarter of their length bent past 45° even if the mean is low.
    if (angle>30 || sharp>.25) {
      block(a,b); block(b,a);
      continue;
    }
    if (count<2) continue;
    let votes=0, requests=0;
    for (const pass of observations) {
      if (term(pass.names.get(a) ?? "")!==term(left) || term(pass.names.get(b) ?? "")!==term(left)) continue;
      votes++;
      if (pass.merges.some(([x,y])=>x===a && y===b || x===b && y===a)) requests++;
    }
    if (votes>=2 || requests) edges.push({a,b,votes:votes+requests,score:length/(1+angle)});
  }
  edges.sort((x,y)=>y.votes-x.votes || y.score-x.score);
  const clusters = new Map<string,Set<string>>();
  for (const {a,b} of edges) {
    const x=clusters.get(a) ?? new Set([a]), y=clusters.get(b) ?? new Set([b]);
    if (x===y || [...x].some(i=>[...y].some(j=>
      barriers.get(i)?.has(j) || constraints?.blocksMerge(i,j)))) continue;
    const joined=new Set([...x,...y]);
    for (const key of joined) clusters.set(key,joined);
  }
  return [...new Set(clusters.values())].map(ids=>{
    const members=[...ids];
    return {name:names.get(members[0])!.suggested!,members};
  });
}

export function mergedSelection<T extends Group>(selected:T[], merges:WhiteMerge[]) {
  const byId=new Map(selected.map(g=>[g.id,g]));
  const joined=new Map<string,T>();
  const hidden=new Set<string>();
  for (const {members,name} of merges) {
    if (!members.every(id=>byId.has(id))) continue;
    const [first,...rest]=members;
    joined.set(first,{...byId.get(first)!,name,faceIndices:members.flatMap(id=>byId.get(id)!.faceIndices)});
    for (const id of rest) hidden.add(id);
  }
  return selected.filter(g=>!hidden.has(g.id)).map(g=>joined.get(g.id) ?? g);
}
