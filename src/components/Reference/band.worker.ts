/// <reference lib="webworker" />
import { tireRimFacesFromGeometry } from "./referenceTires";
import type { TireJob } from "./referenceTires.worker";
import { createOpenSCAD } from "openscad-wasm";
import {
  bandFaces,
  bandTemplate,
  fitBand,
  type BandMesh,
  type Point,
} from "./band";
import { editCircularRim, type RimEdit } from "./rimEdit";
import { editRecess, type RecessEdit, type RecessPick } from "./recessEdit";
import { findReferenceRimBand, type RimReferencePixels } from "./referenceRim";

export type BandJob = {
  mesh: BandMesh;
  hidden: number[];
} & (
  | { mode: "band"; points: Point[]; wallFace: number; width: number; notch: number }
  | { mode: "rim"; points: Point[]; edit: RimEdit }
  | { mode: "recess"; picks: RecessPick[]; edit: RecessEdit }
);

export type ReferenceBandJob = { mode: "reference"; mesh: BandMesh; images: RimReferencePixels[] };

export type RimMaskJob = Pick<TireJob, "mesh" | "ranges"> & {
  mode: "rim-mask";
  inner: number;
  spacing: number;
  hubRatio: number;
};

export type RimMaskResult = { band: number[] | null };

self.onmessage = async ({ data: job }: MessageEvent<BandJob | ReferenceBandJob | RimMaskJob>) => {
  if (job.mode === "rim-mask") {
    const band = await tireRimFacesFromGeometry(
      job.mesh, job.ranges, job.inner, job.spacing, job.hubRatio,
      async (source) => {
        // Each render consumes its OpenSCAD instance.
        const scad = await createOpenSCAD({ print: () => {}, printErr: () => {} });
        return scad.renderToStl(source);
      },
    );
    self.postMessage({ band } satisfies RimMaskResult);
    return;
  }
  try {
    const { mesh } = job;
    const scad = await createOpenSCAD({ print: () => {}, printErr: () => {} });
    if (job.mode === "reference") {
      self.postMessage({ band: await findReferenceRimBand(mesh, job.images, scad.renderToStl) });
      return;
    }
    const hidden = new Set(job.hidden);
    if (job.mode !== "band") {
      const result = job.mode === "recess"
        ? await editRecess(mesh, job.picks, job.edit, hidden, scad.renderToStl)
        : await editCircularRim(mesh, fitBand(job.points), job.edit, hidden, scad.renderToStl);
      (self as unknown as DedicatedWorkerGlobalScope).postMessage(
        { indices: result.faceIndices, vertices: result.vertices, moves: result.moves },
        [result.vertices.buffer],
      );
      return;
    }
    const { points, width, notch, wallFace } = job;
    const frame = fitBand(points);
    const stl = await scad.renderToStl(
      bandTemplate(frame.radius, width, notch),
    );
    self.postMessage({
      indices: bandFaces(mesh, frame, stl, wallFace, hidden),
    });
  } catch (error) {
    self.postMessage({ error: String(error) });
  }
};
