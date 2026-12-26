import { buildLassoIndex } from "./lassoIndex";

self.onmessage = ({ data }: MessageEvent<{ vertices: Float32Array; faces: Uint32Array }>) => {
  const index = buildLassoIndex(data.vertices, data.faces);
  self.postMessage(index, { transfer: [index.offsets.buffer, index.incident.buffer, index.normals.buffer] });
};
