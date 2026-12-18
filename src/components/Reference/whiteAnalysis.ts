import { whiteAtlas, detailAtlas, type WhiteView } from "./whiteAtlas";
import { detailTargets, readNames, reconcile, replaceParents, splitTargets, type WhiteReview } from "./whiteReview";
import type { WhiteCut } from "./whiteSplit";
import type { GeometryPreviewGroup as Group } from "./geometryPreview";

type Atlas = ReturnType<typeof whiteAtlas>;
type Step = "initial" | "split" | "rotate" | "detail";

export async function analyzeWhiteMesh(groups: Group[], faceCount: number, io: {
  current: () => boolean;
  status: (step: Step) => void;
  capture: (review: boolean) => WhiteView[];
  inspect: (atlas: Atlas, detail: boolean) => Promise<unknown>;
  cut: (targets: Group[], requested: string[]) => Promise<WhiteCut[] | null>;
}): Promise<WhiteReview | null> {
  const check = () => {
    if (!io.current()) throw new DOMException("Cancelled", "AbortError");
  };
  const guides: string[] = [];
  let calls = 0;
  const inspect = async (atlas: Atlas, detail = false) => {
    check();
    if (!atlas.visible.some(ids => ids.length)) return null;
    guides.push(...atlas.images);
    calls++;
    const answer = await io.inspect(atlas,detail);
    check();
    return readNames(answer, atlas.visible, atlas.numbers);
  };
  check();
  io.status("initial");
  const front = io.capture(false);
  const initial = whiteAtlas(front,groups,faceCount);
  const numbers = initial.numbers;
  const first = await inspect(initial);
  if (!first) return null;
  const targets = splitTargets(groups,first,numbers);
  const passes = [first];
  const detailIds: number[] = [];
  let cuts: WhiteCut[] = [];
  if (targets.length) {
    io.status("split");
    const result = await io.cut(targets,[...first.split]);
    check();
    if (!result) throw Error("OpenSCAD failed");
    cuts = result;
  }
  io.status("rotate");
  const rear = io.capture(true);
  const second = await inspect(whiteAtlas(rear, replaceParents(groups,cuts), faceCount, numbers,
    cuts.flatMap(c => c.children)));
  if (second) {
    passes.push(second);
    const focus = detailTargets(groups,cuts,first,second,numbers);
    if (focus.length) {
      io.status("detail");
      const atlas = detailAtlas([...front,...rear],focus,numbers,faceCount);
      const detail = await inspect(atlas,true);
      if (detail) {
        detailIds.push(...atlas.visible.flat());
        passes.push(detail);
      }
    }
  }
  const names = reconcile(numbers,passes);
  // Never expose a cut that the second camera set could not inspect.
  cuts = cuts.filter(c => c.children.every(g => second?.names.has(g.id)) &&
    new Set(c.children.map(g => second?.names.get(g.id))).size === 2);
  return names.size ? {names,cuts,guides,detailIds,calls} : null;
}
