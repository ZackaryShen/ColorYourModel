import type { GeometryPreviewGroup } from "./geometryPreview";
import type { SemanticRegion } from "./semanticReference";

export interface GeometryClass {
  name: string;
  members: GeometryPreviewGroup[];
  numbers: number[];
  evidence: SemanticRegion["evidence"];
  partnerEvidence?: SemanticRegion["evidence"];
  autoMerge?: boolean;
}

type Reply = {
  merges?: [number, number][];
  groups: { name: string; regionIds: number[]; evidence: SemanticRegion["evidence"] }[];
};

// Only IDs drawn on the guide can designate surfaces. Never accept face indexes from vision.
export function bindClasses(reply: Reply, byId: Map<number, string>, eligible: GeometryPreviewGroup[],
  sourceSlots: number[]): GeometryClass[] {
  const index = new Map(eligible.map(g => [g.id, g]));
  const used = new Set<string>();
  const conflicts = new Set<string>();
  const classes: GeometryClass[] = [];
  for (const { name, regionIds, evidence } of reply.groups) {
    const { image, point } = evidence;
    if (!name.trim() || [...name].length > 64 || !Number.isInteger(image) ||
        sourceSlots[image - 1] === undefined || point.length !== 2 ||
        !point.every(p => Number.isFinite(p) && p >= 0 && p <= 1) ||
        regionIds.length !== 1) continue;
    const member = index.get(byId.get(regionIds[0]) ?? "");
    if (!member) continue;
    if (used.has(member.id)) conflicts.add(member.id);
    used.add(member.id);
    classes.push({ name: name.trim(), numbers: regionIds, members: [member],
      evidence: { image: sourceSlots[image - 1] + 1, point } });
  }
  return classes.filter(c => !c.members.some(m => conflicts.has(m.id)));
}

// A name never authorizes a union. Even explicit pair suggestions must be
// disjoint, on the same source object and adjacent in the editable mesh.
export function pairClasses(names: GeometryClass[], merges: Reply["merges"], edges: [number, number][],
  verify: (a: GeometryClass, b: GeometryClass) => boolean): GeometryClass[] {
  const byNumber = new Map(names.map(c => [c.numbers[0], c]));
  // Geometry keys start with geometry:<firstFace>:<endFace>: within the original assembly.
  const object = (c: GeometryClass) => /^geometry:[0-9]+:[0-9]+:/.exec(c.members[0].id)?.[0];
  const partners = new Map<number, number[]>();
  for (const [a, b] of merges ?? []) {
    const x = byNumber.get(a), y = byNumber.get(b);
    if (!x || !y || a === b || x.name !== y.name || !connectedClass([a,b], edges)) continue;
    if (!object(x) || object(x) !== object(y)) continue;
    partners.set(a, [...(partners.get(a) ?? []), b]);
    partners.set(b, [...(partners.get(b) ?? []), a]);
  }
  const paired = new Set<number>();
  const classes: GeometryClass[] = [];
  for (const x of names) {
    const a = x.numbers[0];
    if (paired.has(a)) continue;
    const partnersOfA = partners.get(a);
    if (partnersOfA?.length !== 1 || partners.get(partnersOfA[0])?.length !== 1) {
      classes.push(x);
      continue;
    }
    const b = partnersOfA[0], y = byNumber.get(b)!;
    paired.add(b);
    classes.push({ ...x, numbers: [a,b], members: [x.members[0], y.members[0]],
      partnerEvidence: y.evidence, autoMerge: verify(x, y) });
  }
  return classes;
}

export function memberName(group: GeometryClass, id: string) {
  if (group.members.length === 1) return group.name;
  const suffix = " #" + group.numbers[group.members.findIndex(m => m.id === id)];
  return [...group.name].slice(0, 64 - suffix.length).join("") + suffix;
}

// Contour or component edits can change a region without changing its key.
export function validClasses(classes: GeometryClass[], eligible: GeometryPreviewGroup[]) {
  const index = new Map(eligible.map(g => [g.id, g.faceIndices]));
  return classes.flatMap(c => {
    const valid = c.members.filter(m => {
      const faces = index.get(m.id);
      return faces && faces.length === m.faceIndices.length && faces.every((f, i) => f === m.faceIndices[i]);
    });
    if (valid.length === c.members.length) return [c];
    // Editing one half invalidates the pair, but the other name still has its own evidence.
    if (!valid.length) return [];
    const i = c.members.indexOf(valid[0]);
    const evidence = i === 0 ? c.evidence : c.partnerEvidence;
    return evidence ? [{ name: c.name, members: valid, numbers: [c.numbers[i]], evidence }] : [];
  });
}

type Row = GeometryPreviewGroup & { color: string };
export function classifiedSelection(rows: Row[], classes: GeometryClass[], includePending: boolean,
  overrides: ReadonlyMap<string, boolean>, approved = new Set<GeometryClass>()) {
  const membership = new Map<string, GeometryClass>();
  for (const c of classes) for (const m of c.members) membership.set(m.id, c);
  const chosen = new Set<string>();
  const selected: Row[] = [];
  const merged = new Map<GeometryClass, Row>();
  for (const row of rows) {
    const group = membership.get(row.id);
    const checked = overrides.get(row.id) ?? (!!group || row.source !== null || includePending);
    if (!checked) continue;
    chosen.add(row.id);
    // Only an approved pair with both members selected can erase a boundary.
    if (!group || !approved.has(group) || group.members.some(m => overrides.get(m.id) === false)) {
      selected.push(group ? { ...row, name: memberName(group, row.id) } : row);
      continue;
    }
    let output = merged.get(group);
    if (!output) {
      output = { ...row, name: group.name, faceIndices: [] };
      selected.push(output);
      merged.set(group, output);
    }
    for (const face of row.faceIndices) output.faceIndices.push(face);
  }
  return { selected, chosen };
}

// Only shared mesh edges permit a merge. A projected overlap or a single common vertex
// cannot establish continuity between parts at different depths.
export function adjacentRegions(byId: Map<number, string>, eligible: GeometryPreviewGroup[],
  faces: ArrayLike<number>, vertexCount: number): [number, number][] {
  const ids = new Map([...byId].map(([id, key]) => [key, id]));
  const pairs: [number, number][] = [];
  const boundary = new Map<number, number>();
  if (!Number.isSafeInteger(vertexCount * vertexCount)) return pairs;
  for (const g of eligible) {
    const id = ids.get(g.id);
    if (id === undefined) continue;
    const neighbors = new Set<number>();
    for (const f of g.faceIndices) {
      for (let j = 0; j < 3; ++j) {
        const a = faces[3 * f + j], b = faces[3 * f + (j + 1) % 3];
        if (a === b || a >= vertexCount || b >= vertexCount) continue;
        const edge = Math.min(a,b) * vertexCount + Math.max(a,b);
        const owner = boundary.get(edge);
        if (owner === undefined) boundary.set(edge, id);
        else {
          if (owner !== id) neighbors.add(owner);
          boundary.delete(edge);
        }
      }
    }
    for (const other of neighbors) pairs.push([Math.min(id, other), Math.max(id, other)]);
  }
  return pairs;
}

export function connectedClass(ids: number[], edges: [number, number][]) {
  const seen = new Set([ids[0]]);
  for (const id of seen) {
    for (const [a,b] of edges) {
      if (id === a && ids.includes(b)) seen.add(b);
      if (id === b && ids.includes(a)) seen.add(a);
    }
  }
  return ids.length === seen.size;
}
