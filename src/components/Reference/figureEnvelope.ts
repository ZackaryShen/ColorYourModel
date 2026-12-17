import { STLLoader } from "three/examples/jsm/loaders/STLLoader.js";

// A flattened sphere limits travel into the print relative to the marker pitch.
// Only this local template runs in OpenSCAD. No model-supplied source is executed.
export async function figureEnvelope(
  render: (source: string) => Promise<string>,
) {
  const stl = await render("scale([1,1,0.7]) sphere(r=1,$fn=16);");
  const solid = new STLLoader().parse(new TextEncoder().encode(stl).buffer);
  const rings = new Map<number, number>();
  const pos = solid.getAttribute("position");
  for (let i = 0; i < pos.count; i++) {
    const z = Math.abs(pos.getZ(i));
    rings.set(
      z,
      Math.max(rings.get(z) ?? 0, Math.hypot(pos.getX(i), pos.getY(i))),
    );
  }
  solid.dispose();
  const profile = [...rings].sort(([a], [b]) => a - b);
  if (profile.length < 2) throw Error("Empty figure envelope");
  if (profile[0][0] > 0) profile.unshift([0, profile[0][1]]);
  return profile;
}
