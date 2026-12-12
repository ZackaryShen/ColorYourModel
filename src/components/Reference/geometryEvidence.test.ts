import { expect, it } from "vitest";
import { matchEvidence } from "./geometryEvidence";
import type { GeometryClass } from "./geometryClasses";

it("checks the photo point only when the silhouette distinguishes the visible side", () => {
  const silhouette = Uint8Array.from({length: 10000}, (_,i) => +(i % 100 < 40 || i > 8000));
  const numbers = Uint8Array.from(silhouette, (s,i) => s ? (i<5000 ? 1 : 2) : 0);
  const view = { silhouette, numbers, columns: 100 };
  const data = new Uint8ClampedArray(40000);
  const image = { data, width:100, height:100 } as ImageData;
  const group: GeometryClass = { name:"body", numbers:[1], evidence:{ image:1,point:[.2,.2] }, members:[] };
  silhouette.forEach((pixel,i) => data[i*4+3] = pixel*255);
  const check = matchEvidence(view, image)!;
  expect(check(group)).toBe(true);
  expect(check({...group,numbers:[2]})).toBe(false);
  data.fill(255);
  expect(matchEvidence(view, image)).toBeUndefined();
});
