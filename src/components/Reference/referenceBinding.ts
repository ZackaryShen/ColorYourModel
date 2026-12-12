import { invoke } from "@tauri-apps/api/core";
import type { MeshData } from "../../types/mesh";
import { decodeMeshResponse } from "../../utils/meshResponse";

export interface AuthoredAssemblyPlacement {
  objectId: number;
  firstFace: number;
  endFace: number;
  toObjectSpace?: AuthoredAssemblyPlacement["toAssembly"];
  toAssembly: readonly [number, number, number, number, number, number, number, number, number, number, number, number];
}

interface BindingDetails {
  revision: number;
  hiddenLabels: number[];
  authoredAssembly?: AuthoredAssemblyPlacement[];
}

/** One native response binds face indices to their exact mesh and visibility. */
export async function captureReference(tab: number): Promise<{
  mesh: MeshData;
  revision: number;
  hidden: number[];
  authoredAssembly?: AuthoredAssemblyPlacement[];
}> {
  const response = await invoke<ArrayBuffer | MeshData>("begin_reference", { tabId: tab });
  const mesh = decodeMeshResponse(response) as (MeshData & { details?: BindingDetails }) | null;
  const details = mesh?.details;
  if (mesh?.tabId !== tab || !details || !Number.isSafeInteger(details.revision)
      || details.revision < 0 || !Array.isArray(details.hiddenLabels)) {
    throw new Error("Incomplete reference region snapshot");
  }
  return {
    mesh,
    revision: details.revision,
    hidden: details.hiddenLabels,
    ...(details.authoredAssembly ? { authoredAssembly: details.authoredAssembly } : {}),
  };
}

export async function captureAssemblyReference(tab: number, revision: number, faceCount: number, originalObjects = false): Promise<MeshData> {
  const response = await invoke<ArrayBuffer | MeshData>("reference_assembly", {
    tabId: tab, revision, ...(originalObjects ? { originalObjects } : {}),
  });
  const mesh = decodeMeshResponse(response) as (MeshData & {
    details?: { revision: number; editableFaces: number; originalObjects?: boolean };
  }) | null;
  if (mesh?.tabId !== tab || mesh.details?.revision !== revision ||
      mesh.details.editableFaces !== faceCount || mesh.faceCount < faceCount ||
      (mesh.details.originalObjects === true) !== originalObjects || (originalObjects && mesh.faceCount !== faceCount)) {
    throw new Error("Incomplete assembly reference snapshot");
  }
  return mesh;
}

export type AssemblyPhotoParity = "direct" | "reflected" | "unknown";

export async function readAssemblyPhotoParity(
  tabId: number, revision: number, images: string[],
): Promise<AssemblyPhotoParity[]> {
  return invoke<AssemblyPhotoParity[]>("assembly_reference_parity", { tabId, revision, images });
}
