import { growTemplate } from "./templateBoundary";
import type { SemanticCandidate } from "./semanticReference";
import type { Point } from "./referenceGeometry";
import type { RimReferencePixels } from "./referenceRim";
import { buildTireRimMask, type RimMask, type ScadRenderer } from "./tireRimMask";

type Mesh = { vertices: ArrayLike<number>; faces: ArrayLike<number> };
type FaceRange = { firstFace: number; endFace: number };
type Circle = { x: number; y: number; radius: number };
type BandSample = { inner: number; point: Point; rgb: number[] };
export type PhotoBand = BandSample & { spacing: number; rimPoint: Point | null };

// Leave two radial samples between the rim and the sidewall, matching the contrast window.
const radialStep = 0.025;
const rimMargin = 2 * radialStep;
const rimInner = 0.5; // Keep the axle and central hub out of the annulus.
const luminance = (rgb: number[]) => rgb[0] * 0.299 + rgb[1] * 0.587 + rgb[2] * 0.114;
const neutral = (rgb: number[]) => Math.max(...rgb) - Math.min(...rgb) <= 40;

function silhouette(image: RimReferencePixels) {
  const scale = Math.min(1, 240 / Math.max(image.width, image.height));
  const w = Math.round(image.width * scale),
    h = Math.round(image.height * scale);
  if (w < 32 || h < 32) return null;
  const sample = (x: number, y: number) => {
    const px = Math.min(image.width - 1, Math.floor(((x + 0.5) * image.width) / w));
    const py = Math.min(image.height - 1, Math.floor(((y + 0.5) * image.height) / h));
    return (py * image.width + px) * 4;
  };
  const ids = new Int32Array(w * h),
    queue = new Int32Array(w * h);
  let largest = 0,
    size = 0,
    nextId = 0,
    opaque = 0;
  let box = [0, 0, 0, 0];
  for (let i = 0; i < ids.length; i++) {
    if (image.data[sample(i % w, Math.floor(i / w)) + 3] >= 128) opaque++;
    else ids[i] = -1;
  }
  if (opaque > 0.97 * ids.length) return null;
  for (let i = 0; i < ids.length; i++) {
    if (ids[i]) continue;
    const id = ++nextId;
    queue[0] = i;
    ids[i] = id;
    let end = 1,
      left = w,
      right = 0,
      top = h,
      bottom = 0;
    for (let k = 0; k < end; k++) {
      const pos = queue[k],
        x = pos % w,
        y = Math.floor(pos / w);
      left = Math.min(left, x);
      right = Math.max(right, x);
      top = Math.min(top, y);
      bottom = Math.max(bottom, y);
      for (const j of [x > 0 ? pos - 1 : -1, x + 1 < w ? pos + 1 : -1, pos - w, pos + w]) {
        if (j >= 0 && j < ids.length && !ids[j]) {
          ids[j] = id;
          queue[end++] = j;
        }
      }
    }
    if (end > size) {
      size = end;
      largest = id;
      box = [left, top, right, bottom];
    }
  }
  if (size < 300 || box[2] - box[0] <= box[3] - box[1]) return null;
  const hit = (x: number, y: number) => x >= 0 && y >= 0 && x < w && y < h && ids[y * w + x] === largest;
  return { w, h, sample, box, hit };
}

function findWheelArc(shape: NonNullable<ReturnType<typeof silhouette>>, leftHalf: boolean) {
  const [left, top, right, bottom] = shape.box;
  const width = right - left,
    middle = (right + left) / 2;
  const arc = Array.from({ length: 28 }, (_, i) => {
    const angle = 0.1 + ((Math.PI - 0.2) * i) / 27;
    return [Math.cos(angle), Math.sin(angle)];
  });
  // Most of the lower tire outline should separate opaque rubber from background.
  let best = 0,
    circle: Circle | null = null;
  for (let x = leftHalf ? left : middle; x < (leftHalf ? middle : right); x += 1.5) {
    for (let y = top + (bottom - top) * 0.4; y <= bottom; y += 1.5) {
      for (let radius = width * 0.09; radius <= width * 0.24; radius += 1.5) {
        let hits = 0,
          error = 0;
        for (const [c, s] of arc) {
          const at = (r: number) => shape.hit(Math.round(x + c * r), Math.round(y + s * r));
          if (at(radius - 1.5) && !at(radius + 1.5)) {
            hits++;
            if (at(radius - 0.5) && !at(radius + 0.5)) error++;
          }
        }
        const score = hits + error / (arc.length + 1);
        if (hits >= arc.length * 0.76 && score > best) {
          best = score;
          circle = { x, y, radius };
        }
      }
    }
  }
  return circle;
}

function radialTransition(
  image: RimReferencePixels,
  shape: NonNullable<ReturnType<typeof silhouette>>,
  circle: Circle,
) {
  const levels: number[] = [];
  const points: { x: number; y: number; rgb: number[]; luminance: number }[][] = [];
  for (let i = 0; i < 28; i++) {
    const samples = [];
    const r = circle.radius * (0.3 + i * radialStep);
    for (let k = 0; k < 96; k++) {
      const angle = (k * 2 * Math.PI) / 96;
      const x = Math.round(circle.x + r * Math.cos(angle)),
        y = Math.round(circle.y + r * Math.sin(angle));
      if (!shape.hit(x, y)) continue;
      const start = shape.sample(x, y);
      const rgb = Array.from(image.data.subarray(start, start + 3));
      samples.push({ x, y, rgb, luminance: luminance(rgb) });
    }
    samples.sort((a, b) => a.luminance - b.luminance);
    levels.push(samples.length >= 64 ? samples[Math.floor(samples.length * 0.72)].luminance : NaN);
    points.push(samples);
  }
  // A broad dark outer band must follow a brighter rim. A solid dark disk has no transition.
  let best = 0,
    band: BandSample | null = null;
  for (let i = 5; i < 23; i++) {
    const inner = (levels[i - 2] + levels[i - 1]) / 2;
    const outer = (levels[i + 1] + levels[i + 2] + levels[i + 3]) / 3;
    const contrast = inner - outer;
    if (outer > 84 || !(contrast > Math.max(18, best))) continue;
    const samples = points[i + 2],
      p = samples[Math.floor(samples.length * 0.5)];
    if (!neutral(p.rgb)) continue;
    best = contrast;
    band = { inner: 0.3 + i * radialStep, point: [(p.x + 0.5) / shape.w, (p.y + 0.5) / shape.h], rgb: p.rgb };
  }
  if (!band) return null;
  const bright = luminance(band.rgb) + 18;
  const observed: Point[] = [];
  let tested = 0;
  for (const [i, samples] of points.entries()) {
    const radius = 0.3 + i * radialStep;
    if (radius < band.inner * rimInner || radius > band.inner - rimMargin) continue;
    tested++;
    if (!(levels[i] >= bright)) continue;
    // Require a substantial arc of near-neutral pixels as well as a bright 72nd percentile.
    const support = samples.filter((sample) => sample.luminance >= bright && neutral(sample.rgb));
    if (support.length < 0.4 * 96) continue;
    const p = support[Math.floor(support.length / 2)];
    observed.push([(p.x + 0.5) / shape.w, (p.y + 0.5) / shape.h]);
  }
  const rimPoint = observed.length >= Math.max(3, Math.ceil(tested / 2))
    ? observed[Math.floor(observed.length / 2)]
    : null;
  return { ...band, rimPoint };
}

function inspectWheelPhoto(image: RimReferencePixels): PhotoBand | "conflict" | null {
  const shape = silhouette(image);
  if (!shape) return null;
  const a = findWheelArc(shape, true),
    b = findWheelArc(shape, false);
  if (
    !a ||
    !b ||
    b.x - a.x < 2.5 * Math.max(a.radius, b.radius) ||
    Math.abs(a.y - b.y) > Math.max(a.radius, b.radius) * 0.45 ||
    Math.min(a.radius, b.radius) / Math.max(a.radius, b.radius) < 0.76
  )
    return null;
  const first = radialTransition(image, shape, a),
    second = radialTransition(image, shape, b);
  if (!first || !second || Math.abs(first.inner - second.inner) > 0.1) return "conflict";
  return {
    ...first,
    inner: (first.inner + second.inner) / 2,
    rimPoint: first.rimPoint && second.rimPoint ? first.rimPoint : null,
    spacing: Math.hypot(a.x - b.x, a.y - b.y) / ((a.radius + b.radius) / 2),
  };
}

type WheelPhoto = { slot: number; pixels: RimReferencePixels };

export function tireBandFromPhotos(images: WheelPhoto[]) {
  const band = inspectWheelPhotos(images);
  return band === "conflict" ? null : band;
}

export function inspectWheelPhotos(images: WheelPhoto[]) {
  let selected: (PhotoBand & { slot: number }) | null = null;
  for (const image of images) {
    const observation = inspectWheelPhoto(image.pixels);
    if (!observation) continue;
    if (observation === "conflict" || (selected && Math.abs(selected.inner - observation.inner) > 0.1))
      return "conflict" as const;
    if (!selected) selected = { ...observation, slot: image.slot };
    else if (!observation.rimPoint) selected.rimPoint = null;
  }
  return selected;
}

function roundPart(mesh: Mesh, range: FaceRange) {
  const lo = [Infinity, Infinity, Infinity],
    hi = [-Infinity, -Infinity, -Infinity];
  for (let k = range.firstFace * 3; k < range.endFace * 3; k++) {
    const v = mesh.faces[k] * 3;
    for (let j = 0; j < 3; j++) {
      lo[j] = Math.min(lo[j], mesh.vertices[v + j]);
      hi[j] = Math.max(hi[j], mesh.vertices[v + j]);
    }
  }
  const extent = hi.map((h, j) => h - lo[j]);
  const [axle, u, v] = [0, 1, 2].sort((a, b) => extent[a] - extent[b]);
  const radius = (extent[u] + extent[v]) / 4;
  if (!(radius > 0) || extent[axle] > radius || extent[u] < 0.9 * extent[v]) return null;
  const center = hi.map((h, j) => (h + lo[j]) / 2);
  const sectors = new Float64Array(32);
  for (let k = range.firstFace * 3; k < range.endFace * 3; k++) {
    const p = mesh.faces[k] * 3,
      x = mesh.vertices[p + u] - center[u],
      y = mesh.vertices[p + v] - center[v];
    const bin = Math.min(31, Math.floor(((Math.atan2(y, x) + Math.PI) * 16) / Math.PI));
    sectors[bin] = Math.max(sectors[bin], Math.hypot(x, y));
  }
  if (Math.min(...sectors) < 0.9 * Math.max(...sectors)) return null;
  return { ...range, axle, u, v, radius, center };
}

type Wheel = NonNullable<ReturnType<typeof roundPart>>;

function sidewallCreases(mesh: Mesh, wheel: Wheel, inner: number | null) {
  // The photo limit can sit on the rubber when the rim lip is partly hidden.
  // Search inward by up to 7.5% of the wheel radius for a crease present on both sides.
  // With no side image use only the outer half, leaving four samples clear of the tread.
  const upper = inner ?? (1 - 4 * radialStep);
  const lower = inner === null ? 0.5 : inner - 0.075;
  const tolerance = 0.004;
  const sectors = 24;
  const axes = [wheel.u, wheel.v, wheel.axle];
  const handedness = (wheel.u + 1) % 3 === wheel.v ? 1 : -1;
  type EdgeSide = { radius: number; radialNormal: number; axialNormal: number };
  const edges = new Map<number, EdgeSide>();
  const rings: { radius: number; sector: number }[][] = [[], []];
  const vertexCount = mesh.vertices.length / 3;
  for (let face = wheel.firstFace; face < wheel.endFace; face++) {
    const ids = [mesh.faces[face * 3], mesh.faces[face * 3 + 1], mesh.faces[face * 3 + 2]];
    const points = ids.map((id) =>
      axes.map((axis) => (mesh.vertices[id * 3 + axis] - wheel.center[axis]) / wheel.radius),
    );
    const radii = points.map(([x, y]) => Math.hypot(x, y));
    if (!radii.some((r) => r >= lower && r <= upper)) continue;
    const [a, b, c] = points;
    const [dx, dy, dz] = b.map((value, i) => value - a[i]);
    const [ex, ey, ez] = c.map((value, i) => value - a[i]);
    const nx = dy * ez - dz * ey;
    const ny = dz * ex - dx * ez;
    const nz = dx * ey - dy * ex;
    const length = Math.hypot(nx, ny, nz);
    if (!(length > 0)) continue;
    for (let i = 0; i < 3; i++) {
      const j = (i + 1) % 3;
      const k = (i + 2) % 3;
      const radius = (radii[i] + radii[j]) / 2;
      const [x, y, z] = points[i].map((value, axis) => (value + points[j][axis]) / 2);
      const projectedLength = Math.hypot(points[i][0] - points[j][0], points[i][1] - points[j][1]);
      if (
        radius < lower || radius > upper || Math.abs(z) < 0.04 ||
        Math.abs(radii[i] - radii[j]) > 0.25 * projectedLength
      ) continue;
      const radialNormal = (handedness * (nx * x + ny * y)) / (length * Math.hypot(x, y));
      const axialNormal = (handedness * nz * Math.sign(z)) / length;
      const key = Math.min(ids[i], ids[j]) * vertexCount + Math.max(ids[i], ids[j]);
      const current = { radius: radii[k], radialNormal, axialNormal };
      const neighbor = edges.get(key);
      if (!neighbor) {
        edges.set(key, current);
        continue;
      }
      edges.delete(key);
      const [inside, outside] = current.radius < neighbor.radius ? [current, neighbor] : [neighbor, current];
      // The steep inner lip meets a face oriented outward along the axle.
      if (
        inside.radius >= radius || outside.radius <= radius ||
        inside.radialNormal > -0.7 || outside.axialNormal < 0.85
      ) continue;
      const angle = Math.atan2(y, x);
      const sector = Math.min(sectors - 1, Math.floor((angle + Math.PI) * sectors / (2 * Math.PI)));
      rings[z < 0 ? 0 : 1].push({ radius, sector });
    }
  }
  const boundaries = rings.map((side) => {
    side.sort((a, b) => b.radius - a.radius);
    const counts = new Uint32Array(sectors);
    let covered = 0;
    let end = 0;
    for (const { radius, sector } of side) {
      while (end < side.length && side[end].radius >= radius - tolerance) {
        if (counts[side[end].sector]++ === 0) covered++;
        end++;
      }
      if (covered >= 0.8 * sectors) return radius - tolerance;
      if (--counts[sector] === 0) covered--;
    }
    return null;
  });
  const [left, right] = boundaries;
  // A matching crease on the opposite side distinguishes the sidewall from local grooves.
  return left !== null && right !== null && Math.abs(left - right) <= 0.025 ? [left, right] as const : null;
}

export function pairedWheels(
  mesh: Mesh,
  ranges: FaceRange[],
  spacing: number | null,
) {
  const wheels = ranges.map((range) => roundPart(mesh, range)).filter((w) => w !== null);
  if (wheels.length !== 2) return null;
  const [a, b] = wheels;
  if (
    a.axle !== b.axle ||
    Math.min(a.radius, b.radius) < 0.76 * Math.max(a.radius, b.radius) ||
    Math.abs(a.center[a.axle] - b.center[a.axle]) > 0.45 * Math.max(a.radius, b.radius) ||
    Math.hypot(a.center[a.u] - b.center[a.u], a.center[a.v] - b.center[a.v]) <
      2.5 * Math.max(a.radius, b.radius)
  )
    return null;
  const distance = Math.hypot(a.center[a.u] - b.center[a.u], a.center[a.v] - b.center[a.v]);
  const relativeSpacing = distance / ((a.radius + b.radius) / 2);
  if (spacing !== null && Math.abs(relativeSpacing / spacing - 1) > 0.2) return null;
  return wheels;
}

function classifyBands(
  mesh: Mesh,
  wheels: Wheel[],
  inner: number,
  hasRimEvidence: boolean,
  wheelBoundaries: ReturnType<typeof sidewallCreases>[],
  masks?: RimMask[],
) {
  const faces: number[] = [];
  const rimFaces: number[] = [];
  let rimsFound = 0;
  for (const [i, wheel] of wheels.entries()) {
    const boundaries = wheelBoundaries[i];
    const mask = masks?.[i];
    const rimStart = rimFaces.length;
    for (let f = wheel.firstFace; f < wheel.endFace; f++) {
      let x = 0;
      let y = 0;
      let depth = 0;
      let minRadius = Infinity;
      let maxRadius = 0;
      let minDepth = Infinity;
      let maxDepth = -Infinity;
      for (let k = 0; k < 3; k++) {
        const idx = mesh.faces[f * 3 + k] * 3;
        const u = mesh.vertices[idx + wheel.u] - wheel.center[wheel.u];
        const v = mesh.vertices[idx + wheel.v] - wheel.center[wheel.v];
        x += u;
        y += v;
        if (boundaries) {
          const axial = mesh.vertices[idx + wheel.axle] - wheel.center[wheel.axle];
          depth += axial;
          if (mask) {
            minDepth = Math.min(minDepth, axial);
            maxDepth = Math.max(maxDepth, axial);
          }
          const radius = Math.hypot(u, v);
          minRadius = Math.min(minRadius, radius);
          maxRadius = Math.max(maxRadius, radius);
        }
      }
      // Keep an entire triangle on the rubber side of the crease.
      const radial = boundaries ? minRadius : Math.hypot(x / 3, y / 3);
      const side = depth < 0 ? 0 : 1;
      const threshold = wheel.radius * (boundaries ? boundaries[side] : inner);
      if (radial >= threshold) faces.push(f);
      else if (hasRimEvidence && boundaries && maxRadius <= threshold - wheel.radius * rimMargin) {
        if (!mask) {
          if (minRadius >= threshold * rimInner) rimFaces.push(f);
          continue;
        }
        const points = [0, 1, 2].map((k): [number, number] => {
          const idx = mesh.faces[f * 3 + k] * 3;
          return [
            mesh.vertices[idx + wheel.u] - wheel.center[wheel.u],
            mesh.vertices[idx + wheel.v] - wheel.center[wheel.v],
          ];
        });
        // A face crossing the axle midplane must fit both measured sections.
        if (mask[side](maxRadius, points) &&
            (minDepth >= 0 || maxDepth <= 0 || mask[1 - side](maxRadius, points))) rimFaces.push(f);
      }
    }
    if (rimFaces.length > rimStart) rimsFound++;
  }
  return faces.length ? { faces, rimFaces: rimsFound === wheels.length ? rimFaces : [] } : null;
}

export function tireBandsFromGeometry(
  mesh: Mesh,
  ranges: FaceRange[],
  inner: number,
  spacing: number,
  hasRimEvidence: boolean,
) {
  const wheels = pairedWheels(mesh, ranges, spacing);
  if (!wheels) return null;
  return classifyBands(mesh, wheels, inner, hasRimEvidence, wheels.map(wheel => sidewallCreases(mesh, wheel, inner)));
}

export async function tireRimFacesFromGeometry(
  mesh: Mesh,
  ranges: FaceRange[],
  inner: number,
  spacing: number,
  hubRatio: number,
  render: ScadRenderer,
): Promise<number[] | null> {
  if (!Number.isFinite(inner) || !Number.isFinite(spacing) || spacing <= 0 ||
      !Number.isFinite(hubRatio) || hubRatio < 0.4 || hubRatio > 0.7) return null;
  const wheels = pairedWheels(mesh, ranges, spacing);
  if (!wheels) return null;
  const wheelBoundaries = wheels.map(wheel => sidewallCreases(mesh, wheel, inner));
  try {
    const masks: RimMask[] = [];
    if (hubRatio !== rimInner) {
      if (!wheelBoundaries.every(boundaries => boundaries !== null)) return null;
      for (const [i, wheel] of wheels.entries()) {
        const boundaries = wheelBoundaries[i];
        masks.push(await wheelMask(wheel, boundaries, hubRatio, render));
      }
    }
    const result = classifyBands(mesh, wheels, inner, true, wheelBoundaries, masks)?.rimFaces;
    return result?.length ? result : null;
  } catch {
    return null;
  }
}

export function tireFacesFromGeometry(mesh: Mesh, ranges: FaceRange[], inner: number, spacing: number) {
  return tireBandsFromGeometry(mesh, ranges, inner, spacing, false)?.faces ?? null;
}

export function bindTireBands(
  candidates: SemanticCandidate[],
  tire: PhotoBand & { slot: number; faces: number[]; rimFaces?: number[] },
  ranges: FaceRange[],
  parts: ReadonlyMap<number, number[]>,
  zh: boolean,
): SemanticCandidate[] | null {
  const rubber = new Set(tire.faces);
  const wholeRange = (candidate: SemanticCandidate) =>
    candidate.kind === "part" && !candidate.contour.length
      ? ranges.find((range) =>
        candidate.faceIndices.length === range.endFace - range.firstFace &&
        candidate.faceIndices.every((face) => face >= range.firstFace && face < range.endFace),
      )
      : undefined;
  const wholeWheels = new Map(candidates.map((candidate) => [candidate, wholeRange(candidate)]));
  // The remainder may be re-enabled after review. Keep bounded details out of it too.
  const independentlyClaimed = new Set<number>();
  for (const candidate of candidates) {
    if (wholeWheels.get(candidate)) continue;
    for (const face of candidate.faceIndices) independentlyClaimed.add(face);
    if (candidate.includeOpposite) {
      for (const face of candidate.oppositeFaces ?? []) independentlyClaimed.add(face);
    }
  }
  if (tire.faces.some(face => independentlyClaimed.has(face))) return null;
  const rim = new Set<number>();
  const rimFaces = tire.rimFaces;
  if (tire.rimPoint && rimFaces?.length) {
    const wheelRanges = ranges.filter((range) =>
      rimFaces.some((face) => face >= range.firstFace && face < range.endFace),
    );
    const acceptedRanges = new Set(candidates.filter((candidate) => candidate.accepted).map((candidate) =>
      wholeWheels.get(candidate),
    ));
    if (wheelRanges.length === 2 && wheelRanges.every((range) => acceptedRanges.has(range))) {
      const unclaimed = rimFaces.filter((face) => !rubber.has(face) && !independentlyClaimed.has(face));
      if (wheelRanges.every((range) => unclaimed.some((face) => face >= range.firstFace && face < range.endFace))) {
        for (const face of unclaimed) rim.add(face);
      }
    }
  }
  const result: SemanticCandidate[] = [];
  for (const candidate of candidates) {
    if (!candidate.faceIndices.some((face) => rubber.has(face) || rim.has(face))) {
      result.push(candidate);
      continue;
    }
    const whole = wholeWheels.get(candidate);
    if (!whole) return null;
    const rest = candidate.faceIndices.filter((face) => !rubber.has(face) && !rim.has(face) && !independentlyClaimed.has(face));
    if (rest.length)
      result.push({
        ...candidate,
        name: (zh ? "车轮其余表面" : "Remaining wheel surfaces") + " · " + candidate.name,
        faceIndices: rest,
        kind: "detail",
        accepted: false,
        geometryRelief: true,
      });
  }
  result.push({
    id: "paired-tires",
    name: zh ? "前后轮胎外圈" : "Front and rear tire bands",
    kind: "material",
    color: "#" + tire.rgb.map((v) => v.toString(16).padStart(2, "0")).join(""),
    evidence: { image: tire.slot + 1, point: tire.point },
    accepted: true,
    geometryRelief: true,
    faceIndices: tire.faces,
    partIds: [...parts].filter(([, faces]) => faces.some((f) => rubber.has(f))).map(([id]) => id),
    contour: [],
    anchor: null,
  });
  if (rim.size && tire.rimPoint) result.push({
    id: "paired-rims",
    name: zh ? "前后轮辋" : "Front and rear wheel rims",
    kind: "detail",
    color: null,
    evidence: { image: tire.slot + 1, point: tire.rimPoint },
    accepted: true,
    geometryRelief: true,
    faceIndices: [...rim],
    partIds: [...parts].filter(([, faces]) => faces.some((face) => rim.has(face))).map(([id]) => id),
    contour: [],
    anchor: null,
  });
  return result;
}

function wheelMask(wheel: Wheel, boundaries: readonly [number, number], hubRatio: number, render: ScadRenderer) {
  const section = (crease: number) => ({
    inner: wheel.radius * crease * hubRatio,
    outer: wheel.radius * (crease - rimMargin),
  });
  return buildTireRimMask(wheel.radius, [section(boundaries[0]), section(boundaries[1])], render);
}

export type WheelPrior = FaceRange & { tread: number[]; rim: number[]; core: number[]; shoulder: number[]; lip: number[]; web: number[] };

// Without side imagery require two independent, bilateral lip fits. This is a
// geometric proposal only. AI must still identify both original objects as wheels.
export async function fitWheelPrior(
  mesh: Mesh, ranges: FaceRange[], photo: PhotoBand | null, render: ScadRenderer, hubRatio = rimInner,
): Promise<WheelPrior[] | null> {
  if (photo && (!photo.rimPoint || !Number.isFinite(photo.spacing) || photo.spacing <= 0)) return null;
  if (!(hubRatio >= 0.4 && hubRatio <= 0.7)) return null;
  const wheels = pairedWheels(mesh, ranges, photo?.spacing ?? null);
  if (!wheels) return null;
  const fits = wheels.map(w => sidewallCreases(mesh, w, photo?.inner ?? null));
  if (!fits.every(f => f !== null)) return null;
  const result: WheelPrior[] = [];
  for (const [i, wheel] of wheels.entries()) {
    const fit = fits[i];
    let mask: RimMask;
    try {
      mask = await wheelMask(wheel, fit, hubRatio, render);
    } catch {
      return null;
    }
    const bands = classifyBands(mesh, [wheel], fit[0], true, [fit], [mask]);
    if (!bands?.rimFaces.length) return null;
    const { firstFace, endFace, center, u, v } = wheel;
    const used = new Set([...bands.faces, ...bands.rimFaces]);
    const core: number[] = [], shoulder: number[] = [], web: number[] = [];
    // Keep the narrow lip and crossing triangles separate from the centre.
    const outer = (Math.min(...fit) - rimMargin) * wheel.radius;
    const hub = Math.min(...fit) * wheel.radius * hubRatio;
    for (let face = firstFace; face < endFace; face++) {
      if (used.has(face)) continue;
      let radius = 0, minRadius = Infinity;
      for (let k = 0; k < 3; k++) {
        const j = mesh.faces[face * 3 + k] * 3;
        const r = Math.hypot(mesh.vertices[j + u] - center[u], mesh.vertices[j + v] - center[v]);
        radius = Math.max(radius, r);
        minRadius = Math.min(minRadius, r);
      }
      // Long radial faces crossing the hub cut belong to a connecting web.
      if (radius > outer) shoulder.push(face);
      else if (minRadius < hub && radius >= hub && radius - minRadius > hub / 2) web.push(face);
      else core.push(face);
    }
    const lip = growTemplate(mesh, bands.rimFaces, shoulder);
    result.push({ firstFace, endFace, tread: bands.faces, rim: bands.rimFaces, core, web,
      lip: [...lip], shoulder: shoulder.filter(f => !lip.has(f)) });
  }
  return result;
}

const wheelName = /^(?:[前后]?(?:车轮|轮胎|轮|轮组|轮总成|轮轮胎)|(?:front |rear |back )?(?:wheel|tyre|tire)(?: assembly)?)$/i;

export function bindWheelPrior(
  items: SemanticCandidate[], wheels: WheelPrior[], zh: boolean, photo?: (PhotoBand & { slot: number }) | null,
): SemanticCandidate[] | null {
  if (wheels.length !== 2) return null;
  const replacements = new Map<SemanticCandidate, SemanticCandidate[]>();
  for (const { firstFace, endFace, tread, rim, core, shoulder, lip, web } of wheels) {
    const inside = (face: number) => face >= firstFace && face < endFace;
    const touching = items.filter(c => c.faceIndices.some(inside) || c.oppositeFaces?.some(inside));
    const [item] = touching;
    if (touching.length !== 1 || !item.accepted || item.kind !== "part" || item.contour.length ||
        item.faceIndices.length !== endFace - firstFace || !item.faceIndices.every(inside) ||
        !wheelName.test(item.name.trim())) return null;
    const region = (key: string, label: string, faceIndices: number[]): SemanticCandidate => ({
      ...item, id: `wheel:${item.id}:${key}`, name: item.name.replace(/^([前后]轮)轮胎$/, "$1") + " · " + label,
      kind: "detail", geometryRelief: true, faceIndices,
      color: key === "tread" && photo ? "#" + photo.rgb.map(v => v.toString(16).padStart(2, "0")).join("") : null,
    });
    replacements.set(item, [
      region("tread", zh ? "轮胎外圈" : "Tire band", tread),
      region("rim", zh ? "轮辋" : "Rim", rim),
      region("core", zh ? "轮心区域" : "Centre", core),
      region("web", zh ? "径向连接面" : "Radial web", web),
      region("lip", zh ? "轮辋内缘" : "Rim lip", lip),
      region("shoulder", zh ? "轮缘过渡区" : "Lip transition", shoulder),
    ].filter(c => c.faceIndices.length));
  }
  return items.flatMap(item => replacements.get(item) ?? [item]);
}

// Changing the cut can create or remove an entire band. Replace each wheel
// atomically so a vanished band's faces cannot remain in two candidates.
export function refreshWheelPrior(items: SemanticCandidate[], next: SemanticCandidate[]) {
  const parent = (id: string) => id.slice(0, id.lastIndexOf(":"));
  const current = new Map(items.map(c => [c.id, c]));
  const emitted = new Set<string>();
  return items.flatMap(item => {
    if (!item.id.startsWith("wheel:")) return [item];
    const key = parent(item.id);
    if (emitted.has(key)) return [];
    emitted.add(key);
    return next.filter(c => parent(c.id) === key).map(c => {
      const previous = current.get(c.id);
      return previous ? { ...previous, faceIndices: c.faceIndices } : c;
    });
  });
}
