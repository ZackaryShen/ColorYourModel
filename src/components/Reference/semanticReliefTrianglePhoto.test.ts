import { describe, expect, it, vi } from "vitest";
import { findInvertedTriangle, findInvertedTrianglePhotoEvidence } from "./semanticReliefTrianglePhoto";
import { inside, type Point } from "./referenceGeometry";

function fixture(mode: "visible" | "missing" | "open" | "light-lip" | "painted", center: Point = [.535, .58]) {
  const width = 400, height = 400;
  const data = new Uint8ClampedArray(width * height * 4);
  const [x, y] = center.map(value => value * (width - 1));
  const vertices: Point[] = [[x - 11, y - 5], [x + 11, y - 5], [x, y + 10]];
  function distance([ax, ay]: Point, [bx, by]: Point, px: number, py: number) {
    const dx = bx - ax, dy = by - ay;
    const t = Math.max(0, Math.min(1, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)));
    return Math.hypot(px - ax - t * dx, py - ay - t * dy);
  }
  for (let row = 0; row < height; row++) for (let column = 0; column < width; column++) {
    let value = 180;
    if (mode !== "missing") {
      const distances = vertices.map((point, edge) => distance(point, vertices[(edge + 1) % 3], column, row));
      const closest = distances.indexOf(Math.min(...distances));
      if (!(mode === "open" && closest === 2) && distances[closest] <= 1.3) {
        value = mode === "light-lip" && closest === 0 ? 220 : 110;
      } else if (mode !== "painted" && mode !== "open" && closest > 0 && distances[closest] <= 3.5) {
        value = 214;
      }
    }
    data.set([value, value, value, 255], (row * width + column) * 4);
  }
  return { data, width, height };
}

describe("inverted relief triangle photo evidence", () => {
  it("recovers the physical center from a nearby hint and a light or dark lip", () => {
    for (const mode of ["visible", "light-lip"] as const) {
      const measured = findInvertedTriangle(fixture(mode), [.51, .61]);
      expect(measured && inside(measured, [[.507,.567],[.563,.567],[.535,.605]])).toBe(true);
    }
  });

  it("rejects a flat patch, an open boundary and a remote cue", () => {
    expect(findInvertedTriangle(fixture("missing"), [.53, .58])).toBeNull();
    expect(findInvertedTriangle(fixture("open"), [.53, .58])).toBeNull();
    expect(findInvertedTriangle(fixture("visible"), [.53, .75])).toBeNull();
  });

  it("rejects a flat painted outline with no light shoulders on either diagonal", () => {
    expect(findInvertedTriangle(fixture("painted"), [.53, .58])).toBeNull();
  });

  it("recovers a weakly shaded boundary only with independent local source evidence", async () => {
    let pixels = fixture("painted");
    vi.stubGlobal("Image", class {
      naturalWidth = pixels.width;
      naturalHeight = pixels.height;
      async decode() {}
    });
    const spy = vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({
      drawImage() {}, getImageData: () => pixels,
    } as unknown as CanvasRenderingContext2D);
    try {
      const proof = vi.fn().mockResolvedValue(false);
      const url = "data:image/jpeg;base64,AA==";
      await expect(findInvertedTrianglePhotoEvidence(url, [[.53,.58]], proof)).resolves.toBeNull();
      expect(proof).toHaveBeenCalledWith(url, expect.objectContaining({ size: [400, 400], mask: expect.any(String) }));
      proof.mockResolvedValue(true);
      const measured = await findInvertedTrianglePhotoEvidence(url, [[.53,.58]], proof);
      expect(measured && inside(measured, [[.507,.567],[.563,.567],[.535,.605]])).toBe(true);
      pixels = fixture("visible");
      proof.mockResolvedValue(false);
      await expect(findInvertedTrianglePhotoEvidence(url, [[.53,.58]], proof)).resolves.toBeNull();
    } finally {
      spy.mockRestore();
      vi.unstubAllGlobals();
    }
  });
});
