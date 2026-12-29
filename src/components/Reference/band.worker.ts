/// <reference lib="webworker" />
import { whiteTopology, type TopologyJob } from "./whiteTopology";
import { splitWhiteMesh, type SplitJob } from "./whiteSplit";
import { measureWhiteReverseEvidence } from "./whiteReverseEvidence";
import { measureWhiteArticulationReview, type ArticulationJob } from "./whiteArticulationWorker";
import { figureEnvelope } from "./figureEnvelope";
import { type StructureJob, structureGroups } from "./structure";
import { editStructure, type StructureEdit } from "./structureEdit";
import { editRunningGear, type GearEdit } from "./motorcycleEdit";
import { motorcycleMaterials } from "./motorcycleMaterials";
import { type WheelPrior, type PhotoBand, inspectWheelPhotos, type tireBandFromPhotos,
  fitWheelPrior, pairedWheels, tireBandsFromGeometry, tireRimFacesFromGeometry } from "./referenceTires";
import { motorcycleSurfaces, type BodyFit } from "./motorcycleSurfaces";
import type { MeshData } from "../../types/mesh";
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
  | GearEdit
  | StructureEdit
  | { mode: "band"; points: Point[]; wallFace: number; width: number; notch: number }
  | { mode: "rim"; points: Point[]; edit: RimEdit }
  | { mode: "recess"; picks: RecessPick[]; edit: RecessEdit }
);

export type FinishJob = {mode:"materials"; args: Parameters<typeof motorcycleMaterials>};

export type ReferenceBandJob = { mode: "reference"; mesh: BandMesh; images: RimReferencePixels[] };

export type TireJob = {
  mode: "wheels";
  mesh: Pick<MeshData, "faces" | "vertices">;
  ranges: { firstFace: number; endFace: number }[];
} & (
  | { allowUnmeasured: boolean; images: { slot: number; pixels: RimReferencePixels }[] }
  | { photo: PhotoBand | null; hubRatio: number }
);

export type TireResult = NonNullable<ReturnType<typeof tireBandFromPhotos>> & {
  slot: number;
  faces: number[];
  rimFaces: number[];
};

export type WheelResult = { tire: TireResult | null; prior: WheelPrior[] | null; bodyFit?: BodyFit };

// Each render consumes its OpenSCAD instance.
async function newRenderer() {
  const { createOpenSCAD } = await import("openscad-wasm");
  return createOpenSCAD({ print: () => {}, printErr: () => {} });
}

async function render(source: string) {
  const scad = await newRenderer();
  return scad.renderToStl(source);
}

async function screenWheels(data: TireJob) {
  const { mesh, ranges } = data;
  if ("hubRatio" in data) return fitWheelPrior(mesh, ranges, data.photo, render, data.hubRatio);
  const band = inspectWheelPhotos(data.images);
  if (band === "conflict") return null;
  const prior = band || data.allowUnmeasured ? await fitWheelPrior(mesh, ranges, band, render) : null;
  const faces = band && tireBandsFromGeometry(mesh, ranges, band.inner, band.spacing, band.rimPoint !== null);
  const tire = faces ? { ...band, ...faces } : null;
  const wheels = prior && ranges.length >= 4 && pairedWheels(mesh, ranges, band?.spacing ?? null);
  const bodyFit = wheels ? motorcycleSurfaces(mesh, ranges, wheels) : undefined;
  return { tire, prior, bodyFit } satisfies WheelResult;
}

export type RimMaskJob = Pick<TireJob, "mesh" | "ranges"> & {
  mode: "rim-mask";
  inner: number;
  spacing: number;
  hubRatio: number;
};

export type RimMaskResult = { band: number[] | null };

export type WhiteReverseJob = {mode:"white-reverse"} & Parameters<typeof measureWhiteReverseEvidence>[0];
export type WhiteArticulationJob = {mode:"white-articulation"} & ArticulationJob;

self.onmessage = async ({ data: job }: MessageEvent<{mode:"figure-envelope"} | TopologyJob | SplitJob |
  WhiteReverseJob | WhiteArticulationJob | StructureJob | BandJob | FinishJob | ReferenceBandJob | RimMaskJob | TireJob>) => {
  if (job.mode === "white-topology") {
    self.postMessage({band:whiteTopology(job)});
    return;
  }
  if (job.mode === "white-split") {
    self.postMessage({band: await splitWhiteMesh(job,render).catch(() => null)});
    return;
  }
  if (job.mode === "white-reverse") {
    try {
      self.postMessage({band:measureWhiteReverseEvidence(job)});
    } catch {
      self.postMessage({band:null});
    }
    return;
  }
  if (job.mode === "white-articulation") {
    try {
      self.postMessage({band:measureWhiteArticulationReview(job)});
    } catch {
      self.postMessage({band:null});
    }
    return;
  }
  if (job.mode === "figure-envelope") {
    self.postMessage({ band: await figureEnvelope(render).catch(() => null) });
    return;
  }
  if (job.mode === "structure") {
    self.postMessage({ band: await structureGroups(job.mesh, job.base).catch(() => null) });
    return;
  }
  if (job.mode === "materials") {
    self.postMessage({band: motorcycleMaterials(...job.args)});
    return;
  }
  if (job.mode === "wheels") {
    self.postMessage({ band: await screenWheels(job).catch(() => null) });
    return;
  }
  if (job.mode === "rim-mask") {
    const band = await tireRimFacesFromGeometry(
      job.mesh, job.ranges, job.inner, job.spacing, job.hubRatio,
      render,
    );
    self.postMessage({ band } satisfies RimMaskResult);
    return;
  }
  try {
    const { mesh } = job;
    const scad = await newRenderer();
    if (job.mode === "reference") {
      self.postMessage({ band: await findReferenceRimBand(mesh, job.images, scad.renderToStl) });
      return;
    }
    const hidden = new Set(job.hidden);
    if (job.mode !== "band") {
      const result = job.mode === "piece" ? await editStructure(mesh, job, hidden, scad.renderToStl)
        : job.mode === "recess"
        ? await editRecess(mesh, job.picks, job.edit, hidden, scad.renderToStl)
        : job.mode === "rim"
          ? await editCircularRim(mesh, fitBand(job.points), job.edit, hidden, scad.renderToStl)
          : await editRunningGear(mesh, job, hidden, scad.renderToStl);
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
