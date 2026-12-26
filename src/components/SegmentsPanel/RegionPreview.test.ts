import { expect, it } from "vitest";
import { previewFaces } from "./RegionPreview";

it("previews small selections even near the end of a multi-million face plate", () => {
  const ids = new Uint32Array(1_879_325).fill(9);
  ids[127] = 3;
  ids[1_879_324] = 7;
  expect(previewFaces({ segmentLabels: ids }, [7, 3])).toEqual([127, 1_879_324]);
  expect(previewFaces({ segmentLabels: ids }, [9])).toHaveLength(250001);
});
