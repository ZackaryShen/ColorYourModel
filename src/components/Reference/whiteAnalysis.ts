import { orientJoints, skeletonPlan, skeletonHints, limbHints, type SkeletonPlan } from "./whiteSkeleton";
import { confirmedSkeletonPlan, sameSkeletonPlan, skeletalConstraints } from "./whiteConstraints";
import { graphHints, type Topology } from "./whiteTopology";
import { whiteAtlas, detailAtlas, type WhiteView } from "./whiteAtlas";
import { mergeWhiteRegions, detailTargets, readNames, reconcile, replaceParents, reviewWhiteCuts, splitTargets,
  type Names, type WhiteReview } from "./whiteReview";
import type { WhiteCut } from "./whiteSplit";
import type { GeometryPreviewGroup as Group } from "./geometryPreview";

type Atlas = ReturnType<typeof whiteAtlas>;
type Step = "initial" | "split" | "rotate" | "detail";

export async function analyzeWhiteMesh(groups: Group[], faceCount: number, io: {
  current: () => boolean;
  status: (step: Step) => void;
  topology: (regions: Group[], skeleton?: SkeletonPlan) => Promise<Topology | null>;
  capture: (review: boolean, roll?: number) => WhiteView[];
  inspect: (atlas: Atlas & ReturnType<typeof graphHints> & {
    contacts: number[][]; paths: number[][]; limbs: number[][];
  }, detail: boolean) => Promise<unknown>;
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
    const limbs = limbHints(graph.branches ?? [],atlas.numbers,atlas.visible);
    const answer = await io.inspect({...atlas,contacts,paths,limbs,...graphHints(graph,atlas.numbers,atlas.visible)},detail);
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
  const regions = replaceParents(groups,cuts);
  if (cuts.length || skeleton) graph = await buildGraph(regions,skeleton);
  const rear = io.capture(true,first.roll);
  const reverseAtlas = whiteAtlas(rear,regions,faceCount,numbers,cuts,front);
  const second = await inspect(reverseAtlas);
  let detail: Names | null = null;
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
      detail = await inspect(atlas,true);
      if (detail) {
        detailIds.push(...atlas.visible);
        passes.push(detail);
      }
    }
  }
  const reviewedCuts = reviewWhiteCuts(cuts,{
    second,detail,reverseShown:reverseAtlas.visible,detailShown:detailIds,numbers,branches:graph.branches ?? [],
  });
  // Re-evaluate disputed first-view landmarks before using geometry to
  // constrain the review. This pass stays local to the mesh worker.
  const active = new Set(regions.filter(g => numbers.has(g.id)).map(g => g.id));
  const confirmed = confirmedSkeletonPlan(active,passes);
  if (confirmed && !sameSkeletonPlan(skeleton,confirmed)) graph = await buildGraph(regions,confirmed);
  const constraints = skeletalConstraints(graph.branches ?? [],confirmed);
  const manual = new Map(reviewedCuts.filter(cut => cut.reviewOnly).map(cut => [cut.parent,cut]));
  const names = reconcile(numbers,passes,cuts.map(cut => manual.get(cut.parent) ?? cut),constraints);
  const merges = mergeWhiteRegions(graph,passes,names,cuts,constraints);
  const available=new Set(replaceParents(groups,reviewedCuts).map(g=>g.id));
  const branches = confirmed && graph.branches?.filter(b => available.has(b.target) && names.has(b.target))
    .map(branch => {
      const { joint } = branch;
      if (joint && (!available.has(joint.proximal) || !available.has(joint.distal) ||
        !constraints.blocksMerge(joint.proximal,joint.distal))) return { ...branch, joint: undefined };
      return branch;
    });
  return names.size ? {names,cuts:reviewedCuts,guides,detailIds,calls,merges,branches} : null;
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
