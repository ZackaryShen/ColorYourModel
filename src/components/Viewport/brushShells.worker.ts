import { buildBrushShells } from "./brushShells";

self.onmessage = ({ data }: MessageEvent<{ faces: Uint32Array; vertices: number }>) => {
  const shells = buildBrushShells(data.faces, data.vertices);
  self.postMessage(shells, { transfer: [shells.buffer as ArrayBuffer] });
};
