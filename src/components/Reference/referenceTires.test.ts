import { partitionSemanticCandidates, type SemanticCandidate } from "./semanticReference";
import { expect, it } from "vitest";
import { inspectWheelPhotos, bindTireBands, tireBandFromPhotos, tireBandsFromGeometry, tireFacesFromGeometry } from "./referenceTires";

const tireBandFromPhoto = (pixels: ReturnType<typeof photo>) => tireBandFromPhotos([{ slot: 0, pixels }]);

function photo(inner: number, visible = 2, opaque = false, rimStyle?: "colored" | "thin") {
  const width = 192,
    height = 104;
  const data = new Uint8ClampedArray(width * height * 4);
  for (let y = 0; y < height; y++)
    for (let x = 0; x < width; x++) {
      const d = Math.min(...[36, 155].slice(0, visible).map((cx) => Math.hypot(x - cx, y - 68)));
      const frame = x >= 25 && x <= 164 && y >= 21 && y <= 43;
      const value = frame ? 160 : d <= inner * 32 ? 180 : d <= 32 ? 28 : 245;
      let rgb = [value, value, value];
      if (!frame && d < inner * 32 - 2) {
        if (rimStyle === "colored" && x > width / 2) rgb = [212, 130, 58];
        if (rimStyle === "thin") rgb = [28, 28, 28];
      }
      data.set([...rgb, frame || d <= 32 || opaque ? 255 : 0], (y * width + x) * 4);
    }
  return { width, height, data };
}

it("measures the dark annulus on both wheels from the reference pixels", () => {
  for (const inner of [0.61, 0.78]) {
    const band = tireBandFromPhoto(photo(inner));
    expect(band).not.toBeNull();
    expect(Math.abs(band!.inner - inner)).toBeLessThan(0.075);
  }
});

it("leaves a single wheel, uniform dark disk and opaque backdrop unresolved", () => {
  expect(tireBandFromPhoto(photo(0.7, 1))).toBeNull();
  expect(tireBandFromPhoto(photo(0))).toBeNull();
  expect(tireBandFromPhoto(photo(0.7, 2, true))).toBeNull();
});

it("selects only the annulus on both round source parts and rejects unpaired shapes", () => {
  const vertices: number[] = [],
    faces: number[] = [],
    ranges = [];
  for (const x of [0, 80]) {
    const firstFace = faces.length / 3;
    for (let i = 0; i < 64; i++) {
      for (const r of [8, 23]) {
        const a = (Math.PI * i) / 32,
          b = (Math.PI * (i + 1)) / 32;
        const start = vertices.length / 3;
        vertices.push(
          x + r * Math.cos(a),
          -3,
          r * Math.sin(a),
          x + r * Math.cos(b),
          3,
          r * Math.sin(b),
          x + (r + 1) * Math.cos(a),
          3,
          (r + 1) * Math.sin(a),
        );
        faces.push(start, start + 1, start + 2);
      }
    }
    ranges.push({ firstFace, endFace: faces.length / 3 });
  }
  expect(tireFacesFromGeometry({ vertices, faces }, ranges, 0.7, 3.3)).toEqual(
    Array.from({ length: 128 }, (_, i) => 2 * i + 1),
  );
  expect(tireFacesFromGeometry({ vertices, faces }, ranges.slice(0, 1), 0.7, 3.3)).toBeNull();
});

it("withholds conflicting side views and leaves independently bounded details intact", () => {
  expect(
    tireBandFromPhotos([
      { slot: 0, pixels: photo(0.68) },
      { slot: 1, pixels: photo(0) },
    ]),
  ).toBeNull();
  const tire = { ...tireBandFromPhoto(photo(0.68))!, faces: [0, 2] };
  const part: SemanticCandidate = {
    name: "wheel",
    kind: "part",
    accepted: true,
    color: null,
    id: "wheel",
    evidence: { image: 1, point: [0.2, 0.5] },
    partIds: [1],
    contour: [],
    anchor: null,
    faceIndices: [0, 1, 2, 3],
  };
  const ranges = [{ firstFace: 0, endFace: 4 }],
    parts = new Map([[1, [0, 1, 2, 3]]]);
  const bound = bindTireBands([part], tire, ranges, parts, false)!;
  expect(bound.map((c) => c.accepted)).toEqual([false, true]);
  expect(
    partitionSemanticCandidates(bound.map((c) => ({ ...c, accepted: true }))).map((c) => c.faceIndices),
  ).toEqual([
    [1, 3],
    [0, 2],
  ]);
  expect(
    bindTireBands([{ ...part, kind: "detail", faceIndices: [0] }], tire, ranges, parts, false),
  ).toBeNull();
});

function profiledWheels(shortCrease: boolean, shoulder = 0.65) {
  const vertices: number[] = [];
  const faces: number[] = [];
  const ranges = [];
  const expected: number[] = [];
  const sectors = 32;
  for (const [wheel, center] of [0, 80].entries()) {
    const firstFace = faces.length / 3;
    for (const side of [-1, 1]) {
      const start = vertices.length / 3;
      const profile = [[0.25, 0.08], [0.43, 0.08], [0.59, 0.08], [shoulder, 0.08], [0.77, 0.31], [0.81, 0.31], [1, 0.31]];
      for (const [radius, depth] of profile) {
        for (let i = 0; i < sectors; i++) {
          const angle = (2 * Math.PI * (i + 0.5)) / sectors;
          // The second wheel has a steep wall over only a short arc.
          const axial = shortCrease && wheel && radius === shoulder && i >= 6 ? 0.31 : depth;
          vertices.push(
            center + 24 * radius * Math.cos(angle),
            side * 24 * axial,
            24 * radius * Math.sin(angle),
          );
        }
      }
      for (let ring = 0; ring < profile.length - 1; ring++) {
        for (let i = 0; i < sectors; i++) {
          const a = start + ring * sectors + i;
          const b = start + ring * sectors + (i + 1) % sectors;
          if (ring === 5 || (ring === 4 && (!shortCrease || wheel === 0))) {
            expected.push(faces.length / 3, faces.length / 3 + 1);
          }
          faces.push(...(side < 0
            ? [a, a + sectors, b, b, a + sectors, b + sectors]
            : [a, b, a + sectors, b, b + sectors, a + sectors]));
        }
      }
    }
    ranges.push({ firstFace, endFace: faces.length / 3 });
  }
  return { mesh: { vertices, faces }, ranges, expected };
}

it("starts at a circular sidewall crease while ignoring a short crease on the other wheel", () => {
  const { mesh, ranges, expected } = profiledWheels(true);
  expect(tireFacesFromGeometry(mesh, ranges, 0.82, 80 / 24)).toEqual(expected);
  expect(tireBandsFromGeometry(mesh, ranges, 0.82, 80 / 24, true)?.rimFaces).toEqual([]);
});

it("stops two photo sampling steps before the crease and excludes straddling triangles", () => {
  const count = (shoulder: number) => {
    const { mesh, ranges } = profiledWheels(false, shoulder);
    return tireBandsFromGeometry(mesh, ranges, 0.82, 80 / 24, true)!.rimFaces.length;
  };
  // Each complete strip has two triangles per sector on both sides of both wheels.
  const strip = 2 * 32 * 2 * 2;
  expect(count(0.70)).toBe(2 * strip);
  expect(count(0.73)).toBe(strip);
});

it("requires broad near-neutral inner ring evidence on both wheels from consistent side views", () => {
  const neutral = photo(0.78);
  const colored = photo(0.78, 2, false, "colored");
  const thin = photo(0.78, 2, false, "thin");
  const observation = tireBandFromPhoto(neutral);
  expect(observation?.rimPoint).toBeTruthy();
  expect(tireBandFromPhoto(colored)?.rimPoint).toBeNull();
  expect(tireBandFromPhoto(thin)?.rimPoint).toBeNull();
  expect(tireBandFromPhotos([{ slot: 0, pixels: neutral }, { slot: 1, pixels: colored }])?.rimPoint).toBeNull();
});

it("binds the paired rims only within accepted wheels and preserves independently bounded detail", () => {
  const { mesh, ranges, expected } = profiledWheels(false);
  const bands = tireBandsFromGeometry(mesh, ranges, 0.82, 80 / 24, true)!;
  expect(bands.faces).toEqual(expected);
  expect(bands.rimFaces.length).toBeGreaterThan(0);
  expect(bands.rimFaces.includes(0)).toBe(false);
  expect(bands.rimFaces.some((face) => bands.faces.includes(face))).toBe(false);
  const wholeWheels: SemanticCandidate[] = ranges.map(({ firstFace, endFace }, i) => ({
    name: "wheel",
    kind: "part",
    accepted: true,
    color: null,
    id: String(i),
    evidence: { image: 1, point: [i ? 0.8 : 0.2, 0.65] },
    partIds: [i],
    contour: [],
    anchor: null,
    faceIndices: Array.from({ length: endFace - firstFace }, (_, j) => firstFace + j),
  }));
  const existing: SemanticCandidate = {
    ...wholeWheels[0],
    id: "detail",
    kind: "detail",
    faceIndices: [bands.rimFaces[0]],
    includeOpposite: true,
    oppositeFaces: [bands.rimFaces[1]],
  };
  const parts = new Map(wholeWheels.map((wheel, i) => [i, wheel.faceIndices]));
  const tire = { ...tireBandFromPhoto(photo(0.78))!, ...bands };
  const bound = bindTireBands([...wholeWheels, existing], tire, ranges, parts, false)!;
  const rim = bound.find((candidate) => candidate.id === "paired-rims");
  expect(rim?.color).toBeNull();
  expect(rim?.faceIndices).toEqual(bands.rimFaces.slice(2));
  expect(rim?.evidence).toEqual({ image: 1, point: tire.rimPoint });
  expect(bound.find((candidate) => candidate.id === existing.id)).toEqual(existing);
  const confirmed = partitionSemanticCandidates(bound.map(c => ({ ...c, accepted: true })));
  const selected = confirmed.flatMap(c => c.faceIndices);
  expect(new Set(selected).size).toBe(selected.length);
  expect(selected.length).toBe(mesh.faces.length / 3);
  const pending = [{ ...wholeWheels[0], accepted: false }, wholeWheels[1]];
  expect(bindTireBands(pending, tire, ranges, parts, false)?.map((c) => c.id)).toEqual([
    "0", "1", "paired-tires",
  ]);
});

it("distinguishes missing silhouettes from conflicting wheel evidence for template fitting", () => {
  expect(inspectWheelPhotos([{slot: 0, pixels: photo(0.78, 2, true)}])).toBeNull();
  expect(inspectWheelPhotos([{slot: 0, pixels: photo(0.62)}, {slot: 1, pixels: photo(0.82)}])).toBe("conflict");
});
