import type { Point } from "./band";

export interface LocalVertexMove {
  vertex: number;
  position: Point;
}

export interface LocalGeometryPreview {
  vertices: Float32Array;
  faceIndices: number[];
  moves: LocalVertexMove[];
}
