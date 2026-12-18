import type { GeometryPreviewGroup as Group } from "./geometryPreview";
import type { WhiteCut } from "./whiteSplit";

// Match the provider command. Reserve both child IDs for each potential split.
export const WHITE_REGION_LIMIT = 48;
export const WHITE_CUT_LIMIT = 3;

export type Names = { names: Map<string,string>; split: Set<string> };
export function readNames(raw: unknown, visible: number[][], numbers: Map<string, number>): Names {
  const data = raw as {parts: unknown; split: unknown};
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
  return {names,split};
}

// Bound worker cost and reserve two IDs per cut for the second inspection.
export function splitTargets(groups: Group[], first: Names, numbers: Map<string,number>) {
  const budget = Math.min(WHITE_CUT_LIMIT, Math.floor((WHITE_REGION_LIMIT-numbers.size)/2));
  const requested = groups.filter(g => first.split.has(g.id)).slice(0,budget);
  const large = groups.find(g => first.names.has(g.id));
  if (large && requested.length < budget) requested.push(large);
  return requested;
}

export function replaceParents(groups: Group[], cuts: WhiteCut[]) {
  const children = new Map(cuts.map(c => [c.parent,c.children]));
  return groups.flatMap(g => children.get(g.id) ?? [g]);
}

export function detailTargets(groups: Group[], cuts: WhiteCut[], first: Names, second: Names,
  numbers: Map<string,number>) {
  const disputed = groups.filter(g => first.names.has(g.id) && second.names.has(g.id) &&
    first.names.get(g.id) !== second.names.get(g.id));
  // Earlier numbers have larger projected footprints in the initial atlas.
  disputed.sort((a,b) => numbers.get(a.id)!-numbers.get(b.id)!);
  return [...cuts.flatMap(c => c.children), ...disputed].filter(g => numbers.has(g.id)).slice(0,3);
}

export interface WhiteName { number: number; choices: string[]; suggested?: string }
export interface WhiteReview {
  names: Map<string, WhiteName>;
  cuts: WhiteCut[];
  guides: string[];
  detailIds: number[];
  calls: number;
}

function term(name:string) {
  const key = name.normalize("NFKC").toLowerCase().trim();
  // Preserve all qualifiers (including left/right and front/rear).
  if (/^(坐垫|座垫|座椅|车座)$/.test(key)) return "座垫";
  if (/^(手|脚|头|腿|颈|腰|脸|背|胸)部$/.test(key)) return key.slice(0,1);
  return key;
}

export function reconcile(numbers: Map<string, number>, observations: Names[]) {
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
    result.set(id,{number,choices:ordered.map(v=>v.name),suggested:allow ? ordered[0].name : undefined});
  }
  return result;
}

export function namedGroups(groups:Group[], review: WhiteReview, enabled: Set<string>, names: Map<string,string>) {
  const changed = replaceParents(groups,review.cuts.filter(c => enabled.has(c.parent)));
  return changed.map(g => {
    const name = names.get(g.id);
    return name ? {...g,name} : g;
  });
}
