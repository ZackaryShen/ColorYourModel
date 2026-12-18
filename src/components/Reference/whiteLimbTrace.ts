import { Vector3 } from "three";
import type { GeometryPreviewGroup as Group } from "./geometryPreview";
import type { MeshData } from "../../types/mesh";
import type { LimbJoint } from "./whiteLimbJoint";
import type { Branch } from "./whiteSkeleton";
import { sharedEdges } from "./whiteTopology";

type Mesh = Pick<MeshData, "vertices" | "faces">;
export type LimbTraceSection = {
  center: [number, number, number];
  axis: [number, number, number];
  radius: number;
  reach: number;
};
export type LimbExtensionSegment = {
  parent: string;
  faceIndices: Uint32Array;
  sections: LimbTraceSection[];
  seedFace: number;
  entryGap?: { before: LimbTraceSection };
};
export type LimbExtension = {
  proximal: string;
  distal: string;
  segments: LimbExtensionSegment[];
};

type Ring = {
  center: Vector3;
  axis: Vector3;
  radius: number;
  reach: number;
  faces: number[];
  parent: number;
};
const sectionOf = ({center,axis,radius,reach}: Ring): LimbTraceSection => ({
  center: center.toArray(), axis: axis.toArray(), radius, reach,
});

type Crossing = { point: Vector3; links: { key: number; face: number }[] };
// Four repeated contours keep a single valid-looking section from deciding a cut.
const requiredSections = 4;
// Travel is measured in seed-seam radii. The bounded sweep follows only a
// local extension, using conservative limits from articulated-model replay.
const lengthLimit = 17;
const step = .55;
// The first section and the last step that crosses the travel limit are included.
export const MAX_LIMB_TRACE_SECTIONS = Math.ceil(lengthLimit/step)+1;
// Each joint scans the full face list before probing its local neighborhood.
// Bound that setup work on dense meshes while letting one measured joint run.
const jointLimit = 8;
const faceScanBudget = 8_000_000;
const assembly = (id: string) => id.startsWith("geometry:") ? id.split(":").slice(0, 3).join(":") : "";

class LocalSurface {
  private readonly near: number[] = [];
  private incident = new Map<number, number[]>();
  private vertexCount: number;
  private delta = new Vector3();

  constructor(
    private mesh: Mesh,
    private owners: Int32Array,
    center: Vector3,
    private unit: number,
    excluded: Set<number>,
  ) {
    const { faces, vertices } = mesh;
    this.vertexCount = vertices.length / 3;
    const reach = (lengthLimit + 6) * unit;
    for (let face = 0; face < faces.length / 3; face++) {
      if (owners[face] < 0 || excluded.has(owners[face])) continue;
      const a = 3 * faces[3 * face], b = 3 * faces[3 * face + 1], c = 3 * faces[3 * face + 2];
      // Keep triangles whose bounds overlap the search even if a long edge
      // crosses it without placing a vertex inside.
      if ([0, 1, 2].some(k => Math.min(vertices[a+k], vertices[b+k], vertices[c+k]) > center.getComponent(k) + reach ||
        Math.max(vertices[a+k], vertices[b+k], vertices[c+k]) < center.getComponent(k) - reach)) continue;
      this.near.push(face);
    }
  }

  private point(i: number) {
    return new Vector3().fromArray(this.mesh.vertices, 3 * i);
  }

  private edge(i: number, j: number) {
    return Math.min(i, j) * this.vertexCount + Math.max(i, j);
  }

  private index() {
    if (this.incident.size) return;
    for (const face of this.near) for (let k = 0; k < 3; k++) {
      const vertex = this.mesh.faces[3 * face + k];
      const row = this.incident.get(vertex);
      if (row) row.push(face);
      else this.incident.set(vertex, [face]);
    }
  }

  rings(center: Vector3, axis: Vector3, lateral: number, maxRadius: number) {
    const { faces, vertices } = this.mesh;
    const intersections = new Map<number, Crossing>();
    const reach2 = (5.5 * this.unit) ** 2;
    for (const face of this.near) {
      const a = faces[3 * face], b = faces[3 * face + 1], c = faces[3 * face + 2];
      const signed = (i: number) => axis.x * (vertices[3*i] - center.x) +
        axis.y * (vertices[3*i+1] - center.y) + axis.z * (vertices[3*i+2] - center.z);
      const da = signed(a), db = signed(b), dc = signed(c);
      if ((da > 0) === (db > 0) && (db > 0) === (dc > 0)) continue;
      const ids = [a, b, c], ds = [da, db, dc];
      const crossings: { key: number; node: Crossing }[] = [];
      for (let i = 0; i < 3; i++) {
        const j = (i+1) % 3;
        if ((ds[i] > 0) === (ds[j] > 0)) continue;
        const key = this.edge(ids[i], ids[j]);
        const node = intersections.get(key) ?? {
          point: this.point(ids[i]).lerp(this.point(ids[j]), ds[i] / (ds[i] - ds[j])),
          links: [],
        };
        if (node.point.distanceToSquared(center) > reach2) break;
        crossings.push({ key, node });
      }
      if (crossings.length !== 2) continue;
      const [left, right] = crossings;
      for (const [a, b] of [[left, right], [right, left]]) {
        intersections.set(a.key, a.node);
        a.node.links.push({ key: b.key, face });
      }
    }

    const seen = new Set<number>(), rings: Ring[] = [];
    for (const start of intersections.keys()) {
      if (seen.has(start)) continue;
      const component = [start];
      seen.add(start);
      let closed = true;
      for (const key of component) {
        const links = intersections.get(key)!.links;
        if (links.length !== 2) closed = false;
        for (const link of links) {
          if (seen.has(link.key)) continue;
          seen.add(link.key);
          component.push(link.key);
        }
      }
      if (!closed || component.length < 3) continue;

      const positions: Vector3[] = [], witness: number[] = [];
      const weights = new Map<number, number>();
      let key = start, from = -1, area2 = 0, perimeter = 0;
      const centroid = new Vector3();
      do {
        const node = intersections.get(key)!;
        const link = node.links.find(link => link.key !== from);
        if (!link) break;
        const a = node.point.clone().sub(center);
        const b = intersections.get(link.key)!.point.clone().sub(center);
        const area = this.delta.crossVectors(a, b).dot(axis);
        const length = a.distanceTo(b);
        area2 += area;
        perimeter += length;
        centroid.addScaledVector(a, area).addScaledVector(b, area);
        positions.push(node.point);
        witness.push(link.face);
        const owner = this.owners[link.face];
        weights.set(owner, (weights.get(owner) ?? 0) + length);
        from = key;
        key = link.key;
      } while (key !== start && witness.length < component.length);

      // Area-equivalent radius and contour reach distinguish a tube from a
      // long slit. A circular section has a perimeter of about 6.28 radii.
      const radius = Math.sqrt(Math.abs(area2) / (2 * Math.PI));
      if (key !== start || witness.length !== component.length || radius < .45 * this.unit ||
        radius > maxRadius || perimeter > 11 * radius) continue;
      centroid.divideScalar(3 * area2).add(center);
      if (centroid.distanceTo(center) > lateral) continue;
      const reach = Math.sqrt(positions.reduce((max, p) => Math.max(max, p.distanceToSquared(centroid)), 0));
      if (reach > 2.1 * radius) continue;
      const parent = [...weights].find(([, length]) => length >= .72 * perimeter)?.[0] ?? -1;
      rings.push({ center: centroid, axis: axis.clone(), radius, reach, faces: witness, parent });
    }
    return rings;
  }

  follows(before: Ring, after: Ring, acrossGap: boolean) {
    this.index();
    const { faces, vertices } = this.mesh;
    const a = before.center, b = after.center;
    const axis = b.clone().sub(a);
    const length = axis.length();
    if (!(length > 0)) return false;
    axis.divideScalar(length);
    const reach2 = (Math.max(before.reach, after.reach) + .85 * this.unit) ** 2;
    const verticesIn = (ring: Ring) => [...new Set(ring.faces.flatMap(face => [
      faces[3 * face], faces[3 * face + 1], faces[3 * face + 2],
    ]))];
    const from = verticesIn(before), to = verticesIn(after);
    const walk = (starts: number[], ends: Set<number>, blocked: Set<number>) => {
      const queue = [...starts];
      const back = new Map(starts.map(i => [i, -1]));
      for (const i of queue) {
        if (ends.has(i)) {
          const path = [i];
          while (back.get(path[path.length - 1]) !== -1) path.push(back.get(path[path.length - 1])!);
          return path;
        }
        for (const face of this.incident.get(i) ?? []) for (let k = 0; k < 3; k++) {
          const j = faces[3*face+k];
          if (back.has(j) || blocked.has(j)) continue;
          this.delta.fromArray(vertices, 3 * j).sub(a);
          const along = this.delta.dot(axis);
          if (along < -.8 * this.unit || along > length + .8 * this.unit ||
            this.delta.lengthSq() - along ** 2 > reach2) continue;
          back.set(j, i);
          queue.push(j);
        }
      }
    };
    const path = walk(from, new Set(to), new Set());
    if (!path) return false;
    // An open cuff can still have paths around both sides of the fold.
    // The same indexed vertex must never provide both routes.
    const separated = (ids: number[], end: number, distance: number) => {
      const p = this.point(end);
      return ids.filter(i => this.point(i).distanceToSquared(p) > distance ** 2);
    };
    const separation = acrossGap ? .7 : .35;
    return Boolean(walk(
      separated(from, path[path.length - 1], separation * before.radius),
      new Set(separated(to, path[0], separation * after.radius)),
      new Set(path),
    ));
  }

  segment(rings: Ring[], group: Group): LimbExtensionSegment | undefined {
    const { vertices, faces } = this.mesh;
    const first = rings[0], last = rings[rings.length - 1];
    const edges = new Map<number, number[]>();
    const inside = new Set<number>();
    const owner = first.parent;
    const spans = rings.slice(1).map((next, i) => {
      const prev = rings[i], delta = next.center.clone().sub(prev.center);
      return { prev, next, delta, length2: delta.lengthSq() };
    });
    const p = new Vector3();
    for (const face of this.near) {
      if (this.owners[face] !== owner) continue;
      p.set(0, 0, 0);
      for (let k = 0; k < 3; k++) p.add(this.delta.fromArray(vertices, 3 * faces[3 * face + k]));
      p.divideScalar(3);
      // Cap the patch at the measured sections. An endpoint never extends
      // the crop into the body or over an unmeasured opening.
      if (this.delta.copy(p).sub(first.center).dot(first.axis) < 0 ||
        this.delta.copy(p).sub(last.center).dot(last.axis) > 0) continue;
      if (!spans.some(({ prev, next, delta, length2 }) => {
        const d = this.delta.copy(p).sub(prev.center);
        const t = Math.max(0, Math.min(1, d.dot(delta) / length2));
        const reach = (1 - t) * prev.reach + t * next.reach;
        return d.addScaledVector(delta, -t).lengthSq() <= (1.12 * reach) ** 2;
      })) continue;
      inside.add(face);
      for (let k = 0; k < 3; k++) {
        const edge = this.edge(faces[3 * face + k], faces[3 * face + (k+1)%3]);
        const row = edges.get(edge);
        if (row) row.push(face);
        else edges.set(edge, [face]);
      }
    }
    const seedFace = rings[1].faces.find(face => inside.has(face));
    if (seedFace === undefined) return;
    const connected = [seedFace], visited = new Set(connected);
    for (const face of connected) for (let k = 0; k < 3; k++) {
      const row = edges.get(this.edge(faces[3 * face + k], faces[3 * face + (k+1)%3]))!;
      if (row.length !== 2) continue;
      const next = row[0] === face ? row[1] : row[0];
      if (visited.has(next)) continue;
      visited.add(next);
      connected.push(next);
    }
    // Each interior witness must substantially belong to this single patch.
    if (rings.slice(1, -1).some(ring => {
      const own = ring.faces.filter(face => this.owners[face] === owner);
      return own.filter(face => visited.has(face)).length < .75 * own.length;
    }) || connected.length >= group.faceIndices.length) return;

    return {
      parent: group.id, seedFace,
      faceIndices: Uint32Array.from(connected.sort((a,b) => a-b)),
      sections: rings.map(sectionOf),
    };
  }
}

function trace(surface: LocalSurface, joint: LimbJoint, proximal: number) {
  const start = new Vector3().fromArray(joint.center);
  const unit = joint.radius;
  const direction = new Vector3().fromArray(joint.axis).normalize().negate();
  const pass = (rings: Ring[], offset: number, maxRadius: number) => {
    const last = rings[rings.length - 1];
    const center = last?.center ?? start;
    const predicted = center.clone().addScaledVector(direction, offset * unit);
    return surface.rings(predicted, direction, (offset > 1 ? 1.75 : .95) * unit, maxRadius * unit);
  };
  const advance = (rings: Ring[], ring: Ring) => {
    const past = rings[rings.length - 2]?.center ?? rings[0]?.center ?? start;
    const tangent = ring.center.clone().sub(past).normalize();
    // Replay-based limit of about 49° between tangents. Larger turns
    // are too ambiguous to extend this local trace without a new seed.
    if (tangent.dot(direction) < .65) return false;
    direction.multiplyScalar(.35).addScaledVector(tangent, .65).normalize();
    rings.push(ring);
    return true;
  };
  const first: Ring[] = [], resumed: Ring[] = [];
  let rings = first, traveled = 0, smallest = Infinity;
  // Sample at roughly half a seed radius. The first probe clears the seam;
  // wider probes are reserved for short folds with new closed contours.
  while (traveled < lengthLimit) {
    let offset = rings.length ? step : .85;
    let next = pass(rings, offset, rings === first ? 2.15 : 3.55);
    const before = rings[rings.length - 1];
    if (!next.length && rings === first && first.length >= requiredSections &&
      first.slice(-requiredSections).every(ring => ring.parent === proximal)) {
      // Search only in the fitted direction, once, past a short open cuff.
      // A recovered ring needs two independent indexed routes and several
      // subsequent sections before it can contribute any candidate faces.
      for (offset = 2*step; offset <= 4.25; offset += step) {
        next = pass(first, offset, 3.55);
        if (next.length > 1) return [first];
        const candidate = next[0];
        if (!candidate || candidate.parent === proximal || candidate.parent < 0 ||
          !surface.follows(before, candidate, true)) continue;
        rings = resumed;
        break;
      }
      if (rings !== resumed) break;
    }
    if (next.length !== 1) break;
    const ring = next[0];
    if (!first.length && ring.parent !== proximal) break;
    // Stop at sudden growth, or sustained growth after a cuff narrows.
    // The replay-derived limits use the seed radius and smallest local ring.
    if (rings.length && (ring.radius > rings[rings.length-1].radius + .42 * unit ||
      (rings === resumed && ring.radius > 1.42 * smallest) ||
      !surface.follows(rings[rings.length-1], ring, false))) break;
    if (rings === resumed && !rings.length) {
      // The gap affects the center displacement, so retain the fitted
      // entry tangent until new adjacent centroids can determine direction.
      rings.push(ring);
    } else if (!advance(rings, ring)) break;
    smallest = Math.min(smallest, ring.radius);
    traveled += offset;
    if (rings === resumed && rings.length === 1) smallest = ring.radius;
  }
  // A widened cuff must narrow again before it can support a local tube.
  if (resumed.length >= requiredSections && resumed[0].radius > 1.35 * first[first.length - 1].radius &&
    resumed.slice(1, requiredSections + 1).every(ring => ring.radius > .9 * resumed[0].radius)) return [first];
  return [first, resumed];
}

export function traceLimbExtensions(
  mesh: Mesh, groups: Group[], branches: Branch[], excludedGroups: readonly string[] = [],
): LimbExtension[] {
  const jointBudget = Math.max(1, Math.min(jointLimit, Math.floor(faceScanBudget / (mesh.faces.length / 3))));
  const joints = branches.filter(branch => branch.joint && branch.target === branch.joint.distal)
    .slice(0, jointBudget);
  if (!joints.length) return [];
  const indices = new Map(groups.map((group, i) => [group.id, i]));
  const assemblies = groups.map(group => assembly(group.id));
  const excludedIds = new Set(excludedGroups);
  const owners = new Int32Array(mesh.faces.length / 3).fill(-1);
  groups.forEach((group, i) => { for (const face of group.faceIndices) owners[face] = i; });
  return joints.flatMap(branch => {
    const joint = branch.joint!;
    const proximal = indices.get(joint.proximal), distal = indices.get(joint.distal);
    if (proximal === undefined || distal === undefined || proximal === distal ||
      assemblies[proximal] !== assemblies[distal] || excludedIds.has(joint.proximal) || excludedIds.has(joint.distal) ||
      !(joint.radius > 0) || !Number.isFinite(joint.radius) ||
      joint.center.length !== 3 || joint.axis.length !== 3 ||
      ![...joint.center, ...joint.axis].every(Number.isFinite) || Math.hypot(...joint.axis) < .001) return [];
    const excluded = new Set([distal]);
    groups.forEach(({id}, i) => {
      if (assemblies[i] !== assemblies[proximal] || excludedIds.has(id)) excluded.add(i);
    });
    const roots = new Set([indices.get(branch.upper?.root ?? ""), indices.get(branch.lower?.root ?? "")]);
    const surface = new LocalSurface(mesh, owners, new Vector3().fromArray(joint.center), joint.radius, excluded);
    const segments: LimbExtensionSegment[] = [];
    const [initial, recovered] = trace(surface, joint, proximal);
    for (const rings of recovered ? [initial, recovered] : [initial]) {
      for (let start = 0, end = 0; start < rings.length; start = end) {
        const parent = rings[start].parent;
        for (end = start + 1; end < rings.length && rings[end].parent === parent; end++) { /* contiguous run */ }
        if (end - start < requiredSections || parent < 0 || parent === proximal || roots.has(parent)) continue;
        const segment = surface.segment(rings.slice(start, end), groups[parent]);
        if (!segment) continue;
        if (rings === recovered && start <= 1) {
          segment.entryGap = { before: sectionOf(initial[initial.length - 1]) };
        }
        segments.push(segment);
      }
    }
    return segments.length ? [{ proximal: joint.proximal, distal: joint.distal, segments }] : [];
  });
}

export function probeBodySections(
  mesh: Mesh, groups: Group[], origin: Vector3, axis: Vector3, radius: number,
  offsets: readonly number[], exclude: ReadonlySet<string>,
) {
  if (!Number.isFinite(radius) || radius <= 0 || axis.lengthSq() < .99) return [];
  const owners = new Int32Array(mesh.faces.length / 3).fill(-1);
  groups.forEach(({id,faceIndices}, i) => {
    if (!exclude.has(id)) for (const face of faceIndices) owners[face] = i;
  });
  const surface = new LocalSurface(mesh, owners, origin, radius, new Set());
  return offsets.map(offset => {
    const center = origin.clone().addScaledVector(axis, offset * radius);
    return surface.rings(center, axis, 1.6 * radius, 2.6 * radius).map(ring => ({
      ...sectionOf(ring), faces: ring.faces, owner: groups[ring.parent]?.id,
    }));
  });
}

export function measureCutRim(
  mesh: Mesh, proximal: Group, distal: Group, direction: readonly number[],
): Omit<LimbJoint,"bendDegrees" | "root"> | undefined {
  const faces = [...proximal.faceIndices, ...distal.faceIndices];
  const count = proximal.faceIndices.length;
  const links = new Map<number, number[]>();
  const vertices = mesh.vertices;
  const center = new Vector3(), p = new Vector3(), q = new Vector3();
  let perimeter = 0;
  sharedEdges(vertices.length / 3, faces.length,
    e => mesh.faces[3 * faces[Math.floor(e / 3)] + e % 3], (a,b,left,right)=>{
      if ((left < count) === (right < count)) return;
      links.set(a, [...links.get(a) ?? [], b]);
      links.set(b, [...links.get(b) ?? [], a]);
      const span = p.fromArray(vertices, 3*a).distanceTo(q.fromArray(vertices, 3*b));
      perimeter += span;
      center.addScaledVector(p.add(q), span / 2);
    });
  if (!(perimeter > 0) || links.size < 8 || [...links.values()].some(row=>row.length!==2)) return;
  center.divideScalar(perimeter);
  const normal = new Vector3();
  const start = links.keys().next().value!;
  let at = start, last = -1, visited = 0;
  do {
    const [a,b] = links.get(at)!;
    const next = a === last ? b : a;
    normal.add(p.fromArray(vertices, 3*at).sub(center).cross(q.fromArray(vertices, 3*next).sub(center)));
    [last,at] = [at,next];
    visited++;
  } while (at !== start && visited < links.size);
  if (visited !== links.size || at !== start) return;
  const radius = Math.sqrt(normal.length() / (2 * Math.PI));
  const axis = new Vector3().fromArray(direction).normalize();
  if (!(radius > 0) || Math.abs(normal.normalize().dot(axis)) < .65 ||
      [...links.keys()].some(vertex=>p.fromArray(vertices,3*vertex).distanceTo(center)>2.8*radius)) return;
  return {proximal:proximal.id,distal:distal.id,center:center.toArray(),axis:axis.toArray(),radius};
}
