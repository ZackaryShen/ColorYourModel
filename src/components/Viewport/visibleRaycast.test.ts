import { expect, it } from "vitest";
import * as THREE from "three";
import { acceleratedRaycast, MeshBVH } from "three-mesh-bvh";
import { visibleRaycast } from "./visibleRaycast";
import { useAppStore } from "../../store/appStore";
import type { MeshData } from "../../types/mesh";

it("hits a rear triangle through a hidden region with the production BVH, and restores nearest-hit mode", () => {
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.Float32BufferAttribute([
    -1,-1,1, 1,-1,1, 0,1,1, -1,-1,0, 1,-1,0, 0,1,0,
  ], 3));
  geometry.boundsTree = new MeshBVH(geometry);
  const mesh = new THREE.Mesh(geometry, new THREE.MeshBasicMaterial());
  mesh.raycast = acceleratedRaycast;
  const ray = new THREE.Raycaster(new THREE.Vector3(0,0,3), new THREE.Vector3(0,0,-1));
  ray.firstHitOnly = true;
  expect(ray.intersectObject(mesh, false).map(h => h.faceIndex)).toEqual([0]);
  useAppStore.setState({ meshData: { segmentLabels: [17,25] } as MeshData, hiddenSegments: new Set([17]) });
  expect(visibleRaycast(ray, mesh).map(h => h.faceIndex)).toEqual([1]);
  useAppStore.setState({ hiddenSegments: new Set() });
  expect(visibleRaycast(ray, mesh).map(h => h.faceIndex)).toEqual([0]);
});
