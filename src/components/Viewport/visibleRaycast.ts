import { optimizedViewport } from "../../utils/performanceMode";
import { raycastBlocks } from "./renderShell";
import { pickedChild } from "./brushBuffers";
import type { Mesh, Raycaster } from "three";
import { useAppStore } from "../../store/appStore";
import { filterVisibleHits } from "../../utils/segmentVisibility";

export function visibleRaycast(raycaster: Raycaster, mesh: Mesh) {
  const state = useAppStore.getState();
  // The nearest BVH hit may be shader-hidden. Request deeper hits only while needed.
  raycaster.firstHitOnly = state.hiddenSegments.size === 0;
  const g = mesh.geometry;
  const hits = optimizedViewport && g?.userData.pickSnapshot && !g.boundsTree && !g.index && g.drawRange.count > 3 * 20_000
    ? raycastBlocks(raycaster, mesh)
    : raycaster.intersectObject(mesh, false);
  if (mesh.geometry?.boundsTree && mesh.geometry.userData.pickSnapshot) {
    for (const hit of hits) {
      if (hit.faceIndex != null) hit.faceIndex = pickedChild(mesh.geometry, hit.faceIndex, mesh.worldToLocal(hit.point.clone()));
    }
  }
  return filterVisibleHits(hits, state.hiddenSegments, state.meshData?.segmentLabels);
}
