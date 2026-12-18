import { orientJoints, skeletonPlan, skeletonHints, type SkeletonPlan } from "./whiteSkeleton";
import { graphHints, type Topology } from "./whiteTopology";
import { whiteAtlas, detailAtlas, type WhiteView } from "./whiteAtlas";
import { mergeWhiteRegions, detailTargets, readNames, reconcile, replaceParents, splitTargets, type WhiteReview } from "./whiteReview";
import type { WhiteCut } from "./whiteSplit";
import type { GeometryPreviewGroup as Group } from "./geometryPreview";

type Atlas = ReturnType<typeof whiteAtlas>;
type Step = "initial" | "split" | "rotate" | "detail";

export async function analyzeWhiteMesh(groups: Group[], faceCount: number, io: {
  current: () => boolean;
  status: (step: Step) => void;
  topology: (regions: Group[], skeleton?: SkeletonPlan) => Promise<Topology | null>;
  capture: (review: boolean, roll?: number) => WhiteView[];
  inspect: (atlas: Atlas & ReturnType<typeof graphHints> & {contacts:number[][]; paths:number[][]}, detail: boolean) => Promise<unknown>;
  cut: (targets: Group[], requested: string[]) => Promise<WhiteCut[] | null>;
}): Promise<WhiteReview | null> {
  const check = () => {
    if (!io.current()) throw new DOMException("Cancelled", "AbortError");
  };
  let cuts: WhiteCut[] = [];
  const guides: string[] = [];
  let calls = 0;
  async function buildGraph(regions: Group[], skeleton?: SkeletonPlan) {
    const graph = await io.topology(regions,skeleton);
    check();
    if (!graph) throw Error("3D topology unavailable");
    return graph;
  }
  check();
  io.status("initial");
  let graph = await buildGraph(groups);
  const inspect = async (atlas: Atlas, detail = false) => {
    check();
    if (!atlas.visible.some(ids => ids.length)) return null;
    guides.push(...atlas.images);
    calls++;
    const contacts = contactHints(cuts,atlas.numbers,atlas.visible);
    const paths=skeletonHints(graph.branches ?? [],atlas.numbers,atlas.visible);
    const answer = await io.inspect({...atlas,contacts,paths,...graphHints(graph,atlas.numbers,atlas.visible)},detail);
    check();
    return readNames(answer, atlas.visible, atlas.numbers);
  };
  const front = io.capture(false);
  const initial = whiteAtlas(front,groups,faceCount);
  const numbers = initial.numbers;
  const first = await inspect(initial);
  if (!first) return null;
  const targets = splitTargets(groups,first,numbers,graph);
  const passes = [first];
  const detailIds: number[][] = [];
  if (targets.length) {
    io.status("split");
    const result = await io.cut(targets,[...first.split]);
    check();
    if (!result) throw Error("OpenSCAD failed");
    cuts = result;
  }
  io.status("rotate");
  const skeleton=skeletonPlan(first.names,cuts);
  if (cuts.length || skeleton) graph = await buildGraph(replaceParents(groups,cuts),skeleton);
  const rear = io.capture(true,first.roll);
  const second = await inspect(whiteAtlas(rear, replaceParents(groups,cuts), faceCount, numbers,
    cuts, front));
  if (second) {
    passes.push(second);
    const focus = detailTargets(groups,cuts,first,second,numbers);
    if (focus.length) {
      io.status("detail");
      // Yield between sheets and restore the original viewport even if a
      // local render fails. Avoid drawing the complete mesh after every tile.
      const oriented=orientJoints(cuts,graph.branches ?? []);
      const atlas: Atlas = {images:[],visible:[],numbers,joints:[]};
      for (let i=0;i<focus.length;i+=4) {
        await new Promise(resolve=>setTimeout(resolve,0));
        check();
        try {
          const sheet=detailAtlas([...front,...rear],focus.slice(i,i+4),numbers,faceCount,oriented);
          atlas.images.push(...sheet.images);
          atlas.visible.push(...sheet.visible);
        } finally {
          front[0].restore();
        }
      }
      for (const cut of cuts) {
        const pair=cut.children.map(g=>numbers.get(g.id) ?? 0);
        if (cut.joint && atlas.visible.some(row=>pair.every(id=>row.includes(id)))) atlas.joints.push(pair);
      }
      const detail = await inspect(atlas,true);
      if (detail) {
        detailIds.push(...atlas.visible);
        passes.push(detail);
      }
    }
  }
  const names = reconcile(numbers,passes,cuts);
  const merges = mergeWhiteRegions(graph,passes,names,cuts);
  // Never expose a cut that the second camera set could not inspect.
  cuts = cuts.filter(c => c.children.every(g => second?.names.has(g.id)) &&
    passes.slice(1).some(p=>c.children.every(g=>p.names.has(g.id)) &&
      new Set(c.children.map(g => p.names.get(g.id))).size === 2));
  const available=new Set(replaceParents(groups,cuts).map(g=>g.id));
  const branches=graph.branches?.filter(b=>available.has(b.target) && names.has(b.target));
  return names.size ? {names,cuts,guides,detailIds,calls,merges,branches} : null;
}

// A deck measurement is local to one cut. Never mix frames or leak hidden IDs.
export function contactHints(cuts:WhiteCut[],numbers:Map<string,number>,visible:number[][]) {
  const shown=new Set(visible.flat());
  for (const cut of cuts) {
    const support=cut.joint?.support;
    const ids=cut.children.map(g=>numbers.get(g.id));
    if (!support || ids.some(id=>!id || !shown.has(id))) continue;
    return support.boxes.map(([target,...box])=>[target ? ids[support.end]! : 0,...box]);
  }
  return [];
}
