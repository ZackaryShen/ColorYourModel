import { invoke } from "@tauri-apps/api/core";
import type { MeshData } from "../../types/mesh";
import { decodeMeshResponse } from "../../utils/meshResponse";

interface BindingDetails {
  revision: number;
  hiddenLabels: number[];
}

/** One native response binds face indices to their exact mesh and visibility. */
export async function captureReference(tab: number): Promise<{
  mesh: MeshData;
  revision: number;
  hidden: number[];
}> {
  const response = await invoke<ArrayBuffer | MeshData>("begin_reference", { tabId: tab });
  const mesh = decodeMeshResponse(response) as (MeshData & { details?: BindingDetails }) | null;
  const details = mesh?.details;
  if (mesh?.tabId !== tab || !details || !Number.isSafeInteger(details.revision)
      || details.revision < 0 || !Array.isArray(details.hiddenLabels)) {
    throw new Error("Incomplete reference region snapshot");
  }
  return { mesh, revision: details.revision, hidden: details.hiddenLabels };
}
