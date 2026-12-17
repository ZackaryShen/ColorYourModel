import type { RearProfile } from "./motorcycleRear";
import { refineJunctions } from "./motorcycleHardware";
import { Triangle, Vector3 } from "three";
import { Finish, panelFinish, type Patch } from "./fairingFinish";
import { creaseNeighbors } from "./templateBoundary";

type Mesh = { vertices: ArrayLike<number>; faces: ArrayLike<number> };
type Frame = { front: Vector3; along: Vector3; up: Vector3; across: Vector3; radius: number; base: number };
type Range = { firstFace: number; endFace: number };

// Use the same 6° tight patch cut as the tank side panel fit. For tiny
// bevels interpolate material evidence along shared edges, attenuated at
// folds. Non-manifold edges, part boundaries and excluded faces block it.
export function refinePanels(
  mesh: Mesh,
  ranges: Range[],
  frame: Frame,
  labels: Uint8Array,
  parts: (string | undefined)[],
  rear: RearProfile | null = null,
) {
  const band: number[] = [];
  const count = labels.length,
    owner = new Uint8Array(count);
  ranges.forEach(({ firstFace, endFace }, index) => {
    for (let f = firstFace; f < endFace; f++)
      if (labels[f]) {
        owner[f] = index + 1;
        band.push(f);
      }
  });
  const neighbors = creaseNeighbors(mesh, band);
  const triangle = new Triangle(),
    point = new Vector3(),
    normal = new Vector3();
  const { front, along, up, across, radius, base } = frame;
  const x = new Float32Array(count),
    depth = new Float32Array(count),
    height = new Float32Array(count);
  const facing = new Float32Array(3 * count),
    area = new Float32Array(count),
    visited = new Uint8Array(count);
  const to = new Int32Array(3 * count),
    weights = new Float32Array(3 * count);
  const bevels: number[] = [];
  const cut = Math.cos(Math.PI / 30),
    falloff = 1 - Math.cos((40 * Math.PI) / 180);
  for (const seed of band) {
    if (visited[seed]) continue;
    const patch: Patch = {
      x: 0,
      depth: 0,
      height: 0,
      along: 0,
      outward: 0,
      up: 0,
      area: 0,
      span: 0,
      width: 0,
      rise: 0,
    };
    let start = Infinity,
      end = -Infinity,
      low = Infinity,
      high = -Infinity,
      inner = Infinity,
      outer = -Infinity;
    const faces = [seed];
    visited[seed] = 1;
    for (const f of faces) {
      triangle.a.fromArray(mesh.vertices, mesh.faces[3 * f] * 3);
      triangle.b.fromArray(mesh.vertices, mesh.faces[3 * f + 1] * 3);
      triangle.c.fromArray(mesh.vertices, mesh.faces[3 * f + 2] * 3);
      triangle.getMidpoint(point).sub(front);
      triangle.getNormal(normal);
      const size = (area[f] = triangle.getArea() / (radius * radius));
      const side = point.dot(across);
      x[f] = point.dot(along) / base;
      height[f] = point.dot(up) / radius;
      depth[f] = Math.abs(side) / radius;
      start = Math.min(start, x[f]);
      end = Math.max(end, x[f]);
      low = Math.min(low, height[f]);
      high = Math.max(high, height[f]);
      inner = Math.min(inner, depth[f]);
      outer = Math.max(outer, depth[f]);
      patch.area += size;
      patch.x += x[f] * size;
      patch.depth += depth[f] * size;
      patch.height += height[f] * size;
      // Retain per-face directions for folded surfaces whose patch average cancels.
      facing[3 * f] = normal.dot(along);
      facing[3 * f + 1] = normal.dot(across) * Math.sign(side);
      facing[3 * f + 2] = normal.dot(up);
      patch.along += facing[3 * f] * size;
      patch.outward += facing[3 * f + 1] * size;
      patch.up += facing[3 * f + 2] * size;
      // The red sweep sits on the outward flank. Do not climb onto
      // the roof or wrap under the return at the edge of the shell.
      if (
        x[f] > 0.6 &&
        x[f] < 1.06 &&
        height[f] > 0.9 &&
        depth[f] > 0.4 &&
        facing[3 * f + 2] > -0.45 &&
        facing[3 * f + 2] < 0.56
      )
        bevels.push(f);
      const verts = [triangle.a, triangle.b, triangle.c];
      neighbors(f, -1, (next, k, dot) => {
        if (owner[next] !== owner[f]) return;
        if (!visited[next] && dot > cut) {
          visited[next] = 1;
          faces.push(next);
        }
        to[3 * f + k] = next;
        weights[3 * f + k] =
          (verts[k].distanceTo(verts[(k + 1) % 3]) / radius) * (0.04 + 0.96 * Math.exp((dot - 1) / falloff));
      });
    }
    if (!patch.area) continue;
    patch.span = end - start;
    patch.width = outer - inner;
    patch.rise = high - low;
    patch.x /= patch.area;
    patch.depth /= patch.area;
    patch.height /= patch.area;
    patch.along /= patch.area;
    patch.outward /= patch.area;
    patch.up /= patch.area;
    for (const f of faces) {
      labels[f] =
        1 +
        panelFinish(
          patch,
          { x: x[f], depth: depth[f], height: height[f] },
          labels[f] - 1,
          parts[f] ?? "",
          base / radius,
        );
    }
  }

  // Area anchors wide faces while edge length gives thin chamfers their
  // surrounding colour. Keep these dimensionless under uniform scaling.
  let previous = new Float32Array(count * 4),
    next = new Float32Array(count * 4);
  for (const f of band) previous[4 * f + labels[f] - 1] = 1;
  for (let pass = 0; pass < 12; pass++) {
    for (const f of band) {
      const first = 4 * f;
      let sum = 0;
      for (let c = 0; c < 4; c++) {
        let vote = labels[f] === c + 1 ? 3.5 * area[f] : 0;
        for (let i = 3 * f; i < 3 * f + 3; i++) vote += weights[i] * previous[4 * to[i] + c];
        next[first + c] = vote;
        sum += vote;
      }
      if (sum > 0) for (let c = 0; c < 4; c++) next[first + c] /= sum;
    }
    [previous, next] = [next, previous];
  }
  for (const f of band) {
    let best = 0;
    for (let c = 0; c < 4; c++) {
      const vote = previous[4 * f + c];
      if (vote > best) {
        labels[f] = c + 1;
        best = vote;
      }
    }
  }
  // Walk up to 1/20 wheel radius along narrow chamfers. A hop costs
  // half the altitude across the shared edge, normalized by wheel radius.
  // Reuse the now idle diffusion buffer for edge widths.
  const widths = weights.fill(0);
  for (const f of bevels) {
    if (labels[f] !== Finish.Shell + 1 || parts[f]) continue;
    neighbors(f, Math.cos(Math.PI / 6), (other, k) => {
      if (owner[f] !== owner[other]) return;
      const a = triangle.a.fromArray(mesh.vertices, mesh.faces[3 * f + k] * 3);
      const b = triangle.b.fromArray(mesh.vertices, mesh.faces[3 * f + ((k + 1) % 3)] * 3);
      widths[3 * f + k] = (area[f] * radius) / a.distanceTo(b);
    });
  }
  extendAccent(bevels, labels, to, widths);
  refineJunctions(band, parts, labels, base / radius, x, depth, height, area, facing, rear);
}

export function extendAccent(band: number[], labels: Uint8Array, to: Int32Array, widths: Float32Array) {
  const limit = 0.05;
  const distances = new Float32Array(labels.length).fill(Infinity);
  // Synchronous passes keep both mirror halves independent of face order.
  const updates = new Map<number, number>();
  for (let pass = 0; pass < 12; pass++) {
    for (const f of band) {
      if (labels[f] !== Finish.Shell + 1) continue;
      for (let i = 3 * f; i < 3 * f + 3; i++) {
        if (!(widths[i] > 0)) continue;
        const source = to[i];
        const cost = Math.fround(widths[i] + (labels[source] === Finish.Trim + 1 ? 0 : distances[source]));
        if (cost < limit && cost < (updates.get(f) ?? distances[f])) updates.set(f, cost);
      }
    }
    if (!updates.size) break;
    for (const [f, cost] of updates) distances[f] = cost;
    updates.clear();
  }
  for (const f of band) if (distances[f] < limit) labels[f] = Finish.Trim + 1;
}
