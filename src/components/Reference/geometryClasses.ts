import type { GeometryPreviewGroup } from "./geometryPreview";
import type { SemanticRegion } from "./semanticReference";

export interface GeometryClass {
  name: string;
  members: GeometryPreviewGroup[];
  numbers: number[];
  evidence: SemanticRegion["evidence"];
}

type Reply = {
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
        !regionIds.length || new Set(regionIds).size !== regionIds.length) continue;
    const members = regionIds.flatMap(n => index.get(byId.get(n) ?? "") ?? []);
    if (members.length !== regionIds.length) continue;
    for (const member of members) {
      if (used.has(member.id)) conflicts.add(member.id);
      used.add(member.id);
    }
    classes.push({ name: name.trim(), numbers: regionIds, members,
      evidence: { image: sourceSlots[image - 1] + 1, point } });
  }
  return classes.filter(c => !c.members.some(m => conflicts.has(m.id)));
}

// Contour or component edits can change a region without changing its key.
export function validClasses(classes: GeometryClass[], eligible: GeometryPreviewGroup[]) {
  const index = new Map(eligible.map(g => [g.id, g.faceIndices]));
  return classes.filter(c => c.members.every(m => {
    const faces = index.get(m.id);
    return faces && faces.length === m.faceIndices.length && faces.every((f, i) => f === m.faceIndices[i]);
  }));
}

type Row = GeometryPreviewGroup & { color: string };
export function classifiedSelection(rows: Row[], classes: GeometryClass[], includePending: boolean,
  overrides: ReadonlyMap<string, boolean>, split = new Set<GeometryClass>()) {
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
    // A removed bridge can disconnect remaining members. Restore their CYM
    // boundaries until the whole proposal is accepted again.
    if (!group || split.has(group) || group.members.some(m => overrides.get(m.id) === false)) {
      selected.push(row);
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
