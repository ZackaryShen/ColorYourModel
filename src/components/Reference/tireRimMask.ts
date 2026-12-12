import { STLLoader } from "three/examples/jsm/loaders/STLLoader.js";

export type ScadRenderer = (source: string) => Promise<string>;

type RimSection = { inner: number; outer: number };
type PlanarPoint = [number, number];
type ContainsFace = (maxRadius: number, points: PlanarPoint[]) => boolean;
export type RimMask = [ContainsFace, ContainsFace];

function closestRadius([a, b, c]: PlanarPoint[]) {
  const cross = ([x, y]: PlanarPoint, [u, v]: PlanarPoint) => x * v - y * u;
  const signs = [cross(a, b), cross(b, c), cross(c, a)];
  if (signs.some(x => x !== 0) && (signs.every(x => x >= 0) || signs.every(x => x <= 0))) return 0;
  let closest = Infinity;
  for (const [[x, y], [u, v]] of [[a, b], [b, c], [c, a]]) {
    const dx = u - x, dy = v - y;
    const lengthSquared = dx * dx + dy * dy;
    const t = lengthSquared ? Math.min(1, Math.max(0, -(x * dx + y * dy) / lengthSquared)) : 0;
    closest = Math.min(closest, Math.hypot(x + t * dx, y + t * dy));
  }
  return closest;
}

export async function buildTireRimMask(radius: number, sections: [RimSection, RimSection], render: ScadRenderer): Promise<RimMask> {
  const segments = 96;
  // Circumscribe the measured outer limit so STL faceting does not shorten it.
  const apothemRatio = Math.cos(Math.PI / segments);
  const [back, front] = sections.map(({ inner, outer }) => ({ inner, outer: outer / apothemRatio }));
  const tolerance = radius * 1e-5;
  if (!Number.isFinite(radius) || radius <= 0 || sections.some(({ inner, outer }) =>
    !Number.isFinite(inner) || !Number.isFinite(outer) || inner <= 0 || outer <= inner || outer > radius
  )) throw Error("Invalid rim mask dimensions.");

  // The two sides can have slightly different crease radii. Revolve their joined
  // cross-section around the measured axle in the wheel's local coordinates.
  const outerStep = Math.abs(back.outer - front.outer) > tolerance ? [[back.outer, 0], [front.outer, 0]] : [];
  const innerStep = Math.abs(back.inner - front.inner) > tolerance ? [[front.inner, 0], [back.inner, 0]] : [];
  const profile = [
    [back.outer, -radius], ...outerStep, [front.outer, radius],
    [front.inner, radius], ...innerStep, [back.inner, -radius],
  ];
  const stl = await render(`rotate_extrude($fn=${segments}) polygon(${JSON.stringify(profile)});`);
  const solid = new STLLoader().parse(new TextEncoder().encode(stl).buffer);
  try {
    const positions = solid.getAttribute("position");
    function readCap(z: number, expected: RimSection): ContainsFace {
      let inner = Infinity, outer = 0;
      for (let i = 0; i < positions.count; i++) {
        if (Math.abs(positions.getZ(i) - z) > tolerance) continue;
        const r = Math.hypot(positions.getX(i), positions.getY(i));
        inner = Math.min(inner, r);
        outer = Math.max(outer, r);
      }
      if (Math.abs(inner - expected.inner) > tolerance || Math.abs(outer - expected.outer) > tolerance) {
        throw Error("OpenSCAD did not generate the expected annular section.");
      }
      // Use the cap's inner circumradius and outer apothem to keep the whole
      // source triangle within the faceted STL. Never split the imported mesh.
      const outerApothem = outer * apothemRatio;
      return (maxRadius, points) => maxRadius <= outerApothem + tolerance && closestRadius(points) >= inner;
    }
    return [readCap(-radius, back), readCap(radius, front)];
  } finally {
    solid.dispose();
  }
}
