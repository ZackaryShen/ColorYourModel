type Vector = readonly [number, number, number];
type ReliefMesh = { vertices: ArrayLike<number>; faces: ArrayLike<number> };
type FaceIds = readonly number[] | Uint32Array;

interface SlotRefinementOptions {
  active?: () => boolean;
  towardCamera?: Vector;
}

interface Incident {
  id: number;
  opposite: number;
}

interface SeedEdge {
  vertex: number;
  seed: Incident;
  other?: Incident;
  count: number;
}

// A floor may continue through a drafted bevel. An outward turn of comparable
// curvature marks a lip; keep the shallow triangulation transitions on either side.
const MAX_BEVEL_COS = Math.cos(Math.PI / 4);
const MAX_OUTWARD_COS = Math.cos(Math.PI / 12);

function dot(a: Vector, b: Vector) {
  return a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
}

function delta(vertices: ArrayLike<number>, a: number, b: number): Vector {
  return [
    vertices[3 * b] - vertices[3 * a],
    vertices[3 * b + 1] - vertices[3 * a + 1],
    vertices[3 * b + 2] - vertices[3 * a + 2],
  ];
}

function unitNormal({ vertices, faces }: ReliefMesh, face: number): Vector | null {
  const a = faces[3 * face], b = faces[3 * face + 1], c = faces[3 * face + 2];
  const [ux, uy, uz] = delta(vertices, a, b), [vx, vy, vz] = delta(vertices, a, c);
  const x = uy * vz - uz * vy, y = uz * vx - ux * vz, z = ux * vy - uy * vx;
  const length = Math.hypot(x, y, z);
  return length > 0 && Number.isFinite(length) ? [x / length, y / length, z / length] : null;
}

function sharesInsetBoundary(mesh: ReliefMesh, edge: SeedEdge, other: Incident, towardCamera?: Vector) {
  const inside = unitNormal(mesh, edge.seed.id);
  const next = unitNormal(mesh, other.id);
  if (!inside || !next) return false;
  const cosine = dot(inside, next);
  if (cosine < MAX_BEVEL_COS) return false;
  if (cosine >= MAX_OUTWARD_COS) return true;
  const orientation = towardCamera && dot(inside, towardCamera) < 0 ? -1 : 1;
  const bend = dot(inside, delta(mesh.vertices, edge.vertex, other.opposite)) +
    dot(next, delta(mesh.vertices, edge.vertex, edge.seed.opposite));
  return bend * orientation >= 0;
}

/** Add one manifold bevel ring around an already verified slot floor, using fine first hits from the same lock. */
export async function refineSemanticReliefSlot(
  mesh: ReliefMesh,
  editableFaceIds: FaceIds,
  faceIndices: FaceIds,
  fineFirstHit: Int32Array | Uint32Array,
  { active = () => true, towardCamera }: SlotRefinementOptions = {},
): Promise<number[]> {
  let started = performance.now();
  async function checkpoint() {
    if (!active()) throw new DOMException("Relief refinement cancelled", "AbortError");
    if (performance.now() - started < 10) return;
    await new Promise<void>(resolve => setTimeout(resolve, 0));
    if (!active()) throw new DOMException("Relief refinement cancelled", "AbortError");
    started = performance.now();
  }
  await checkpoint();
  if (mesh.vertices.length % 3 || mesh.faces.length % 3) return [];
  const count = mesh.faces.length / 3;
  const editable = new Uint8Array(count);
  for (const id of editableFaceIds) {
    if (Number.isInteger(id) && id >= 0 && id < count) editable[id] = 1;
  }
  const seed = [...new Set(Array.from(faceIndices).filter(id => editable[id]))].sort((a, b) => a - b);
  if (!seed.length || !fineFirstHit.length) return seed;

  const visible = new Uint8Array(count);
  for (let i = 0; i < fineFirstHit.length; i++) {
    const id = fineFirstHit[i];
    if (editable[id]) visible[id] = 1;
    if ((i & 4095) === 0) await checkpoint();
  }
  if (!seed.some(id => visible[id])) return seed;

  const vertexCount = mesh.vertices.length / 3;
  const numericKeys = vertexCount <= Math.sqrt(Number.MAX_SAFE_INTEGER);
  const edges = new Map<number | string, SeedEdge>();
  function key(a: number, b: number) {
    const low = Math.min(a, b), high = Math.max(a, b);
    return numericKeys ? low * vertexCount + high : `${low}/${high}`;
  }
  function visit(id: number, use: (a: number, b: number, opposite: number) => void) {
    const a = mesh.faces[3 * id], b = mesh.faces[3 * id + 1], c = mesh.faces[3 * id + 2];
    if (a === b || b === c || a === c) return;
    use(a, b, c);
    use(b, c, a);
    use(c, a, b);
  }
  for (const id of seed) {
    visit(id, (a, b, opposite) => {
      const edgeKey = key(a, b);
      if (!edges.has(edgeKey)) edges.set(edgeKey, { vertex: a, seed: { id, opposite }, count: 0 });
    });
  }

  // Count all incidences, including context. A third incident face makes this edge non-manifold.
  const known = new Set(seed);
  for (let id = 0; id < count; id++) {
    visit(id, (a, b, opposite) => {
      const edge = edges.get(key(a, b));
      if (!edge) return;
      edge.count++;
      if (visible[id] && !known.has(id)) edge.other = { id, opposite };
    });
    if ((id & 2047) === 0) await checkpoint();
  }
  for (const edge of edges.values()) {
    if (edge.count === 2 && edge.other && sharesInsetBoundary(mesh, edge, edge.other, towardCamera)) {
      known.add(edge.other.id);
    }
  }
  await checkpoint();
  return [...known].sort((a, b) => a - b);
}
