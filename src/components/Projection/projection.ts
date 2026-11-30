import type { MeshData } from "../../types/mesh";

export function clampProjectionWidth(width: number) {
  return Math.max(0.01, Math.min(1e6, width));
}

export type Axis = [number, number, number];
export type Mode = "local" | "whole";
export interface Params {
  mode: Mode;
  anchor: Axis;
  right: Axis;
  up: Axis;
  widthMm: number;
  rotationDeg: number;
  mirror: boolean;
  colorLimit: number;
}
export interface SourcePreview {
  pixels: Uint8Array<ArrayBuffer>;
  width: number;
  height: number;
}
export function decodeSourcePreview(response: ArrayBuffer): SourcePreview {
  if (response.byteLength < 8) throw Error("Incomplete projection image");
  const header = new DataView(response);
  const width = header.getUint32(0, true);
  const height = header.getUint32(4, true);
  if (!width || !height || width * height * 4 !== response.byteLength - 8) {
    throw Error("Invalid projection image dimensions");
  }
  return { width, height, pixels: new Uint8Array(response, 8) };
}
export interface BakePreview {
  converted: MeshData;
  covered: number;
  palette: number[][];
  warning?: string;
}
export const materials = [
  ["white-marble", "白大理石", "White marble"],
  ["black-marble", "黑大理石", "Black marble"],
  ["granite", "花岗岩", "Granite"],
  ["terrazzo", "水磨石", "Terrazzo"],
  ["oak", "橡木", "Oak"],
  ["walnut", "胡桃木", "Walnut"],
  ["bamboo", "竹纹", "Bamboo"],
  ["canvas", "帆布", "Canvas"],
  ["leather", "皮革", "Leather"],
] as const;
export const materialUrls = import.meta.glob<string>("../../../assets/projection/*.png", {
  eager: true,
  query: "?url",
  import: "default",
});

let sequence = Date.now();
export const nextId = () => (sequence = Math.max(Date.now(), sequence + 1));
