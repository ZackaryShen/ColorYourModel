import { Box3, Vector3 } from "three";
import { STLLoader } from "three/examples/jsm/loaders/STLLoader.js";
import type { BandMesh, Point } from "./band";
import type { LocalGeometryPreview, LocalVertexMove } from "./localGeometry";

export type GearEdit = {mode: "wheel" | "axle"; firstFace: number; endFace: number; delta: number};

// Plate-aligned, separate 3MF parts only. Fit a cylinder in OpenSCAD,
// then transfer the measured envelope to the existing indexed surface.
export async function editRunningGear(
  mesh: BandMesh, edit: GearEdit, hidden: Set<number>, render: (source: string) => Promise<string>,
): Promise<LocalGeometryPreview> {
  const {firstFace, endFace, mode, delta} = edit;
  const count = mesh.faces.length / 3;
  if (!Number.isInteger(firstFace) || !Number.isInteger(endFace) || firstFace < 0 ||
      firstFace >= endFace || endFace > count) throw Error("Pick a separate 3MF part.");
  const ids = new Set<number>(), box = new Box3(), p = new Vector3();
  for (let f = firstFace; f < endFace; f++) {
    if (hidden.has(mesh.segmentLabels[f])) throw Error("This part contains hidden faces.");
    for (let k = 0; k < 3; k++) {
      const id = mesh.faces[3*f+k];
      ids.add(id);
      box.expandByPoint(p.fromArray(mesh.vertices,3*id));
    }
  }
  const size = box.getSize(new Vector3()).toArray();
  const center = box.getCenter(new Vector3()).toArray();
  const wheel = mode === "wheel";
  const [u,v,axis] = [0,1,2].sort((a,b) => wheel ? size[b]-size[a] : size[a]-size[b]);
  const diameter = Math.max(size[u], size[v]), length = size[axis];
  const dimension = wheel ? diameter : length;
  if (!Number.isFinite(delta) || Math.abs(delta) < .01 || Math.abs(delta) > Math.min(2, dimension*.05))
    throw Error("Use a change of 0.01–2 mm, up to 5% of the dimension.");
  if (!(diameter > 0 && length > 0) ||
      Math.min(size[u], size[v]) < diameter * (wheel ? .98 : .8) ||
      (wheel ? length > diameter*.55 : length < diameter*3))
    throw Error("Expected a plate-aligned wheel or long round pin.");

  const radius = diameter/2;
  const radial = (a: ArrayLike<number>, i: number) => Math.hypot(a[i+u]-center[u],a[i+v]-center[v]);
  const sectors = new Set<number>();
  let bore = Infinity;
  for (const id of ids) {
    const i = id*3, r = radial(mesh.vertices,i);
    bore = Math.min(bore,r);
    // Allow flattened pin bases but reject square stock and sparse arcs.
    if (r > radius * (wheel ? 1.02 : 1.15)) throw Error("Part exceeds the circular envelope.");
    if (r >= radius * (wheel ? .94 : .65)) {
      const angle = Math.atan2(mesh.vertices[i+v]-center[v],mesh.vertices[i+u]-center[u]);
      sectors.add(Math.round(angle*8/Math.PI) & 15);
    }
  }
  if (sectors.size < 14 || (wheel && (bore < .01*radius || bore > .65*radius)))
    throw Error("Incomplete circular profile or missing wheel bore.");

  const source = `$fn=128; cylinder(d=${wheel ? diameter+delta : diameter},h=${wheel ? length : length+delta});`;
  const solid = new STLLoader().parse(new TextEncoder().encode(await render(source)).buffer);
  solid.computeBoundingBox();
  const extent = solid.boundingBox!.getSize(new Vector3());
  solid.dispose();
  const change = (wheel ? extent.x : extent.z) - dimension;
  if (!Number.isFinite(change) || Math.abs(change-delta) > .005) throw Error("Template dimensions disagree.");

  const original = mesh.vertices instanceof Float32Array ? mesh.vertices : new Float32Array(mesh.vertices);
  const vertices = original.slice();
  const moves: LocalVertexMove[] = [];
  const edited = new Box3();
  // Keep the inner wheel fixed. Blend over the outer 23% of the radius,
  // the nominal tire band for this template. Keep pin end chamfers rigid.
  const lip = radius*.77;
  for (const id of ids) {
    const i = id*3;
    if (wheel) {
      const r = radial(vertices,i);
      if (r > lip) {
        const gain = change*.5*(r-lip)/(radius-lip)/r;
        for (const k of [u,v]) vertices[i+k] += (vertices[i+k]-center[k])*gain;
      }
    } else {
      const t = (vertices[i+axis]-center[axis])/(length*.5-diameter*.5);
      vertices[i+axis] += change*.5*(Math.max(-1,Math.min(1,t)) + (axis === 2 ? 1 : 0));
    }
    edited.expandByPoint(p.fromArray(vertices,i));
    if (p.x !== original[i] || p.y !== original[i+1] || p.z !== original[i+2])
      moves.push({vertex:id, position:p.toArray() as Point});
  }
  if (!moves.length || edited.min.z < box.min.z-.001) throw Error("Edit crosses the build plate.");
  const faceIndices: number[] = [], other = new Box3();
  for (let f = 0; f < count; f++) {
    if (f >= firstFace && f < endFace) {
      if (!wheel || [0,1,2].some(k => radial(vertices,mesh.faces[3*f+k]*3) > lip)) faceIndices.push(f);
      continue;
    }
    other.makeEmpty();
    for (let k = 0; k < 3; k++) {
      const id = mesh.faces[3*f+k];
      if (ids.has(id)) throw Error("Part shares vertices with another object.");
      other.expandByPoint(p.fromArray(vertices,id*3));
    }
    if (edited.intersectsBox(other)) throw Error("Insufficient clearance from a neighboring part.");
  }
  return {vertices,moves,faceIndices};
}
