import { createOpenSCAD } from "openscad-wasm";
import {
  bandFaces,
  bandTemplate,
  fitBand,
  type BandMesh,
  type Point,
} from "./band";

export interface BandJob {
  mesh: BandMesh;
  points: Point[];
  wallFace: number;
  width: number;
  notch: number;
  hidden: number[];
}
self.onmessage = async (event: MessageEvent<BandJob>) => {
  try {
    const { mesh, points, wallFace, width, notch, hidden } = event.data;
    const frame = fitBand(points);
    const scad = await createOpenSCAD({ print: () => {}, printErr: () => {} });
    const stl = await scad.renderToStl(
      bandTemplate(frame.radius, width, notch),
    );
    self.postMessage({
      indices: bandFaces(mesh, frame, stl, wallFace, new Set(hidden)),
    });
  } catch (error) {
    self.postMessage({ error: String(error) });
  }
};
