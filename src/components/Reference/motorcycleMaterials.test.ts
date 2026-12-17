import { expect, it } from "vitest";
import { motorcycleMaterials } from "./motorcycleMaterials";

function preview(colors = [25, 120, 232, 255], rotate = false, incomplete = false) {
  const vertices: number[] = [], faces: number[] = [];
  const groups = [
    ["wheel:a:tread", -2, 0, 0], ["wheel:b:tread", 2, 0, 0],
    ["body:saddle:0", 0, 0.3, 2], ["body:saddle:1", 0, -0.3, 2],
    ["body:fork:0", -2, 0.2, 0.6], ["body:fork:1", -2, -0.2, 0.6],
    ["body:tank:0", -1, -0.5, 1.7], ["body:arm:1", 1, 0.4, 0.2],
    ["photo-material-1", 1, 0.5, 1.6], ["geometry:1", -0.5, 0.4, 0.2],
  ].map(([id,x,y,z],i) => {
    for (const a of [-1, 0, 1]) {
      faces.push(faces.length);
      const u = +x + a * (i < 2 ? 1 : 0.1), v = +y, w = +z + (a ? 0 : 0.1);
      vertices.push(...(rotate ? [9-3*w, 3*u, 3*v] : [u,v,w]));
    }
    return { id: String(id), name: "", source: i === 8 ? 0 : null, faceIndices:[i], fitted: i >= 2 && i <= 7 };
  });
  if (incomplete) groups.splice(4,1);
  const data = new Uint8ClampedArray(Array.from({length: 400}, (_,i) => {
    const v = colors[i%4];
    return v === 255 ? [240, 30, 35, 255] : [v,v,v,255];
  }).flat());
  return motorcycleMaterials({vertices,faces}, groups, [{color:"#d52015"}], {data}, true);
}

it("uses fitted part identities in the axle frame and preserves the disjoint face sets", () => {
  const result = preview();
  expect(result?.map(g => g.faceIndices)).toEqual([[0,1,2,3,7],[6],[4,5,9],[8]]);
  expect(preview(undefined,true)).toEqual(result);
});
it("declines grayscale, missing anchors and palettes dominated by unrelated colors", () => {
  expect(preview([25,120,232,125])).toBeNull();
  expect(preview(undefined,false,true)).toBeNull();
  expect(preview([25,25,25,255])).toBeNull();
});
