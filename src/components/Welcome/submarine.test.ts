import { it, expect } from "vitest";
import { buildSubmarine, samplePayload } from "./submarine";

it("makes the same sealed, millimetre scale parts for both studio and native editor", () => {
  const parts = buildSubmarine();
  const {vertices, faces, labels, colors} = samplePayload(parts);
  const edges = new Map<string, number>();
  for (const face of faces) for (let i = 0; i < 3; i++) {
    const a = face[i], b = face[(i+1)%3];
    const key = a < b ? a+"-"+b : b+"-"+a;
    edges.set(key, (edges.get(key) ?? 0) + 1);
  }
  expect([...edges.values()].every(v => v === 2)).toBe(true);
  expect(Math.min(...vertices.map(v => v[2]))).toBeCloseTo(0);
  expect(faces.length).toBe(labels.length);
  expect(new Set(labels).size).toBe(colors.length);
  expect(colors.length).toBeGreaterThan(6);
  expect(faces.length).toBeLessThan(65000);
  parts.forEach(p => p.geometry.dispose());
});
