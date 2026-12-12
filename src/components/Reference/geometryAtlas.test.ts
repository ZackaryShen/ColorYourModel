import { expect, it, vi } from "vitest";
import { geometryAtlas, geometryAtlasMarkers } from "./geometryAtlas";

const width = 80;
const height = 40;
const cellSize = 3;
const at = (x: number, y: number) => y * width + x;

function fillRect(grid: Uint32Array, id: number, left: number, top: number, w: number, h: number) {
  for (let y = top; y < top + h; y++) {
    grid.fill(id, at(left, y), at(left + w, y));
  }
}

it("puts one continuous ID inside each visible region with enough room", () => {
  const grid = new Uint32Array(width * height);
  fillRect(grid, 5, 2, 4, 24, 24);
  fillRect(grid, 8, 26, 4, 12, 16);
  fillRect(grid, 11, 22, 28, 27, 4);
  fillRect(grid, 16, 48, 6, 30, 18);
  fillRect(grid, 0, 57, 12, 8, 9); // Visible through the hole in region 16.
  fillRect(grid, 16, 65, 30, 9, 9); // Also visible as a disconnected island.
  fillRect(grid, 50, 50, 0, 3, 2);

  const markers = geometryAtlasMarkers(grid, width, height, cellSize);
  expect(markers.map(({ id, region }) => [id, region]))
    .toEqual([[1, 5], [2, 16], [3, 8]]);
  for (const { region, x, y, radius } of markers) {
    const cx = Math.floor(x * width);
    const cy = Math.floor(y * height);
    expect(grid[at(cx, cy)]).toBe(region);
    if (region === 16) expect(cy).toBeLessThan(26);
    const cells = Math.ceil(radius / cellSize);
    for (let dy = -cells; dy <= cells; dy++) {
      for (let dx = -cells; dx <= cells; dx++) {
        if (Math.hypot(dx, dy) * cellSize <= radius) {
          expect(grid[at(cx + dx, cy + dy)]).toBe(region);
        }
      }
    }
  }
});

it("limits the atlas to 48 unique regions and leaves room for two-digit badges", () => {
  const size = 210;
  const grid = new Uint32Array(size * size);
  for (let i = 0; i < 49; i++) {
    const x = i % 7 * 30;
    const y = Math.floor(i / 7) * 30;
    for (let row = y; row < y + 30; row++) {
      grid.fill(i + 1, row * size + x, row * size + x + 30);
    }
  }
  const markers = geometryAtlasMarkers(grid, size, size, cellSize);
  expect(markers.map(({ id, region }) => [id, region]))
    .toEqual(Array.from({ length: 48 }, (_, i) => [i + 1, i + 1]));
  expect(markers[9].radius).toBeGreaterThan(markers[8].radius);
});

it("returns no labels when there are no geometry groups and respects cancellation", async () => {
  const frame = { image: "locked-view", pickFace: () => null };
  await expect(geometryAtlas(frame, [], () => true)).resolves.toEqual({
    targetDataUrl: frame.image, regionIds: [], byId: new Map(),
  });
  await expect(geometryAtlas(frame, [], () => false)).rejects.toHaveProperty("name", "AbortError");
});

it("binds the numbers drawn on the atlas to the first-hit groups", async () => {
  vi.stubGlobal("Image", class {
    naturalWidth = 640;
    naturalHeight = 640;
    decode = async () => {};
  });
  const context = {
    arc: vi.fn(), beginPath: vi.fn(), drawImage: vi.fn(), fill: vi.fn(), fillText: vi.fn(), stroke: vi.fn(),
    createImageData: (w: number, h: number) => ({ data: new Uint8ClampedArray(w * h * 4) }),
    putImageData: vi.fn(),
  };
  vi.spyOn(HTMLCanvasElement.prototype, "getContext")
    .mockReturnValue(context as unknown as CanvasRenderingContext2D);
  vi.spyOn(HTMLCanvasElement.prototype, "toDataURL").mockReturnValue("data:image/png;base64,ATLAS");
  try {
    const atlas = await geometryAtlas({
      image: "locked-view",
      pickFace: ([x, y]) => {
        if (y < 0.3 || y > 0.6) return null;
        if (x < 0.3) return 0;
        if (x < 0.6) return 100; // Occluding group is outside the requested atlas.
        if (x < 0.8) return 4;
        return x < 0.803 ? 6 : null;
      },
    }, [
      { id: "hidden", name: "", faceIndices: [1], source: null },
      { id: "thin", name: "", faceIndices: [6], source: null },
      { id: "panel", name: "", faceIndices: [4], source: null },
      { id: "shell", name: "", faceIndices: [0], source: null },
    ], () => true);
    expect(atlas).toMatchObject({
      targetDataUrl: "data:image/png;base64,ATLAS",
      regionIds: [1, 2],
      byId: new Map([[1, "shell"], [2, "panel"]]),
    });
    expect(context.fillText.mock.calls.map(([label]) => label)).toEqual(["1", "2"]);
    const { data } = context.putImageData.mock.calls[0][0];
    const alpha = (u: number, v: number) =>
      data[4 * (Math.floor(v * 256) * 256 + Math.floor(u * 256)) + 3];
    expect(alpha(0.1, 0.5)).toBeGreaterThan(0);
    expect(alpha(0.7, 0.5)).toBeGreaterThan(0);
    expect(alpha(0.5, 0.5)).toBe(0);
    expect(alpha(0.1, 0.1)).toBe(0);
  } finally {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  }
});

it("withholds a region split across distant visible parts", () => {
  const grid = new Uint32Array(width * height);
  fillRect(grid, 1, 1, 2, 20, 20);
  fillRect(grid, 1, 48, 2, 21, 20);
  expect(geometryAtlasMarkers(grid, width, height, cellSize)).toEqual([]);
});

it("requires at least 85% of the visible region in one island", () => {
  const grid = new Uint32Array(width * height);
  fillRect(grid, 1, 2, 2, 17, 20);
  fillRect(grid, 1, 45, 2, 6, 10);
  expect(geometryAtlasMarkers(grid, width, height, cellSize)).toHaveLength(1);
  grid[at(51, 2)] = 1;
  expect(geometryAtlasMarkers(grid, width, height, cellSize)).toHaveLength(0);
});
