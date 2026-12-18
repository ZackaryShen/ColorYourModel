import { applyFigureConsensus, isFigure } from "./whiteFigureConsensus";
import { orientJoints, skeletonPlan, skeletonHints, limbHints, skeletonAnchor, skeletonUncertain,
  type Branch, type SkeletonPlan } from "./whiteSkeleton";
import { qualifiedLimb, term } from "./whiteVocabulary";
import { confirmedSkeletonPlan, poseSkeletonPlan, sameSkeletonPlan, skeletalConstraints, skeletonSupport } from "./whiteConstraints";
import { graphHints, type Join, type Topology } from "./whiteTopology";
import { whiteAtlas, detailAtlas, type WhiteView } from "./whiteAtlas";
import { applyWhitePoseVote, applyWhiteReverseEvidence, mergeWhiteRegions, detailTargets, readNames, reconcile, replaceParents,
  reviewWhiteCuts, reverseLegName, splitTargets,
  WHITE_CUT_LIMIT, WHITE_REGION_LIMIT, type Names, type WhiteReview } from "./whiteReview";
import { voteWhitePose, type PoseObservation } from "./whitePoseVote";
import type { WhiteCut } from "./whiteSplit";
import type { BodyAnchor, BodyAnchorPlan } from "./whiteBodyAnchor";
import type { ReverseEvidencePlan, ReverseLimbEvidence } from "./whiteReverseEvidence";
import type { WhiteArticulationEvidence } from "./whiteArticulation";
import { reviewWhiteArticulation } from "./whiteArticulationPolicy";
import type { ShoePlan } from "./whiteShoe";
import type { GeometryPreviewGroup as Group } from "./geometryPreview";

type Atlas = ReturnType<typeof whiteAtlas>;
type Step = "initial" | "split" | "rotate" | "detail" | "verify";
const anchorTorso = /^(躯干(?:外套)?|腰胯|腰布|裤腰|腰带|骨盆|髋部?|(?:upper |lower )?torso|pelvis|hips?|waistband)$/;

export async function analyzeWhiteMesh(groups: Group[], faceCount: number, io: {
  current: () => boolean;
  status: (step: Step) => void;
  topology: (regions: Group[], skeleton?: SkeletonPlan) => Promise<Topology | null>;
  capture: (review: boolean, roll?: number) => WhiteView[];
  reviewReady?: (review: WhiteReview) => void;
  inspect: (atlas: Atlas & ReturnType<typeof graphHints> & {
    contacts: number[][]; paths: number[][]; limbs: number[][];
  }, detail: boolean) => Promise<unknown>;
  cut: (targets: Group[], requested: string[], branches?: Branch[], exclude?: string[],
    anchorPlan?: BodyAnchorPlan, anchorContacts?: readonly WhiteCut[], shoePlan?: ShoePlan) => Promise<WhiteCut[] | null>;
  measureReverse?: (regions: Group[], branches: Branch[], plan: ReverseEvidencePlan,
    contacts: readonly WhiteCut[]) => Promise<ReverseLimbEvidence[] | null>;
  measureArticulation?: (regions: Group[], branches: Branch[], plan: BodyAnchorPlan,
    contacts: readonly WhiteCut[], anchors: readonly BodyAnchor[], joins: readonly Join[]) =>
    Promise<WhiteArticulationEvidence[] | null>;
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
  const inspect = async (atlas: Atlas, detail = false, evidence = graph) => {
    check();
    if (!atlas.visible.some(ids => ids.length)) return null;
    guides.push(...atlas.images);
    calls++;
    const contacts = contactHints(cuts,atlas.numbers,atlas.visible);
    const paths=skeletonHints(graph.branches ?? [],atlas.numbers,atlas.visible);
    const limbs = limbHints(graph.branches ?? [],atlas.numbers,atlas.visible);
    const answer = await io.inspect({...atlas,contacts,paths,limbs,...graphHints(evidence,atlas.numbers,atlas.visible)},detail);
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
  let reverseAtlas = whiteAtlas(rear,regions,faceCount,numbers,cuts,front);
  let reviewGraph = graph;
  if (cuts.length<WHITE_CUT_LIMIT && numbers.size+2<=WHITE_REGION_LIMIT && graph.branches?.some(b=>b.joint)) {
    // Keep the original cuts and their IDs even if tracing or OpenSCAD fails.
    const intact = new Set(regions.map(g=>g.id));
    const requested = groups.filter(g=>intact.has(g.id) && numbers.has(g.id)).map(g=>g.id);
    if (requested.length) {
      io.status("split");
      const next = await io.cut(regions,requested,graph.branches,skeleton?.exclude);
      check();
      const candidate = next?.find(c=>c.limb && requested.includes(c.parent));
      if (candidate) {
        const numbered = new Map(numbers);
        for (const child of candidate.children) numbered.set(child.id,numbered.size+1);
        const proposed = [...cuts,candidate];
        const proposedRegions = replaceParents(groups,proposed);
        const atlas = whiteAtlas(rear,proposedRegions,faceCount,numbered,proposed,front,true);
        const child = numbered.get(candidate.children[0].id)!;
        if (atlas.visible.some(row=>row.includes(child))) {
          const proposedGraph = await io.topology(proposedRegions);
          check();
          if (proposedGraph) {
            reviewGraph = proposedGraph;
            for (const part of candidate.children) numbers.set(part.id,numbered.get(part.id)!);
            cuts = proposed;
            reverseAtlas = atlas;
          }
        }
      }
      io.status("rotate");
    }
  }
  const second = await inspect(reverseAtlas,false,reviewGraph);
  let detail: Names | null = null;
  if (second) {
    passes.push(second);
    // A joint sheet depends on the measured axis and its paired views.
    // Preserve that context and row order for the whole request.
    const figure = !cuts.some(c=>c.joint) && isFigure(passes);
    const focus = detailTargets(groups,cuts,first,second,numbers,figure);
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
          const sheet=detailAtlas([...front,...rear],focus.slice(i,i+4),numbers,faceCount,oriented,figure);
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
      detail = await inspect(atlas,true,reviewGraph);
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
  const firstGraph = graph;
  if (confirmed && !sameSkeletonPlan(skeleton,confirmed)) graph = await buildGraph(regions,confirmed);
  const constraints = skeletalConstraints(graph.branches ?? [],confirmed);
  const manual = new Map(reviewedCuts.filter(cut => cut.reviewOnly).map(cut => [cut.parent,cut]));
  const names = reconcile(numbers,passes,cuts.flatMap(cut =>
    cut.limb ? manual.get(cut.parent) ?? [] : manual.get(cut.parent) ?? cut),constraints);
  const sources = ["initial","overview","detail"] as const;
  const observations = passes.flatMap((pass,i) => [...pass.names].flatMap(([id,name]): PoseObservation[] => {
    const role = qualifiedLimb(name);
    return role && !skeletonUncertain(name) ? [{id,name,role,source:sources[i]}] : [];
  }));
  // Review new landmark disputes and possible props locally after all views.
  // Retain measured sections from the early pass without their root votes.
  const plan = poseSkeletonPlan(active,passes,skeleton,confirmed);
  let poseGraph = graph;
  if (plan && !sameSkeletonPlan(confirmed ?? skeleton,plan)) {
    if (sameSkeletonPlan(skeleton,plan)) poseGraph = firstGraph;
    else {
      const updated = plan.upper || plan.lower ? await io.topology(regions,plan) : null;
      check();
      poseGraph = updated ?? {...graph,branches:[]};
    }
    const branches = new Map(poseGraph.branches?.map(branch => [branch.target,branch]));
    for (const {target,joint} of firstGraph.branches ?? []) {
      const branch = branches.get(target);
      if (joint && !branch?.joint) branches.set(target,{...branch,target,joint:{...joint,root:undefined}});
    }
    poseGraph = {...poseGraph,branches:[...branches.values()]};
  }
  const poseVote = voteWhitePose({
    topology:{...poseGraph,bounds:{...reviewGraph.bounds,...poseGraph.bounds}},
    cuts,plan,observations,regions:replaceParents(groups,cuts),
  });
  const visible = new Set([...groups,...reviewedCuts.flatMap(cut=>cut.children)].map(g=>g.id));
  applyWhitePoseVote(names,poseVote,passes,reviewedCuts,visible);
  applyFigureConsensus(names,passes,graph,cuts);
  const mergeCuts = cuts.filter(cut=>!cut.limb || manual.has(cut.parent));
  const merges = mergeWhiteRegions(graph,passes,names,mergeCuts,constraints);
  const available=new Set(replaceParents(groups,reviewedCuts).map(g=>g.id));
  const branches = confirmed && graph.branches?.filter(b => available.has(b.target) && names.has(b.target))
    .map(branch => {
      const { joint } = branch;
      if (joint && (!available.has(joint.proximal) || !available.has(joint.distal) ||
        !constraints.blocksMerge(joint.proximal,joint.distal))) return { ...branch, joint: undefined };
      return branch;
    });
  if (!names.size) return null;
  let review: WhiteReview = {names,cuts:reviewedCuts,guides,detailIds,calls,merges,branches,poseVote};
  const refinable = new Map(reviewedCuts.filter(cut=>cut.limb).map(cut=>[cut.parent,cut]));
  const hasRoom = reviewedCuts.length < WHITE_CUT_LIMIT;
  if (!hasRoom && !refinable.size && !io.measureReverse && !io.measureArticulation) return review;

  const split = new Set(cuts.map(cut=>cut.parent));
  const votes = new Map<string, {arm: number; leg: number}>();
  for (const {id,role} of observations) {
    const counts = votes.get(id) ?? {arm:0,leg:0};
    counts[role]++;
    votes.set(id,counts);
  }
  const classified = new Map<string, "arm" | "leg">();
  for (const [id,{arm,leg}] of votes) {
    if (arm >= 2 && arm > leg) classified.set(id,"arm");
    if (leg >= 2 && leg > arm) classified.set(id,"leg");
  }
  for (const {role,members} of poseVote.decisions) {
    if (role !== "unknown") for (const id of members) classified.set(id,role);
  }
  const support = new Set(plan?.exclude), uncertain = new Set(plan?.uncertain);
  const trunkCounts = new Map<string, number>();
  for (const {names} of passes) for (const [id,name] of names) {
    if (!active.has(id)) continue;
    if (skeletonSupport(name)) support.add(id);
    if (skeletonUncertain(name)) uncertain.add(id);
    if (anchorTorso.test(term(name))) trunkCounts.set(id,(trunkCounts.get(id) ?? 0)+1);
  }
  const excluded = new Set([...support,...uncertain]);
  const tips = (role: "arm" | "leg") => [...new Set([
    ...[...classified].filter(([,chosen])=>chosen===role).map(([id])=>id),
    ...observations.filter(row=>row.role===role).map(row=>row.id),
  ])].filter(id=>active.has(id) && !excluded.has(id));
  const armTips = tips("arm"), legTips = tips("leg");
  const trunkCandidates = new Set([...(plan?.trunkCandidates ?? []),
    ...[...trunkCounts].flatMap(([id,count])=>count>=(plan ? 1 : 2) ? [id] : []),
  ].filter(id=>!excluded.has(id)));
  const hasAnchorPlan = !!plan || trunkCandidates.size>0 &&
    (armTips.filter(id=>classified.get(id)==="arm").length>=2 ||
      legTips.filter(id=>classified.get(id)==="leg").length>=2);
  const recover = (id?:string) => id && active.has(id) && !excluded.has(id) ? id : undefined;
  const upper = recover(plan?.upper) ?? recover(skeleton?.upper);
  const lower = recover(plan?.lower) ?? recover(skeleton?.lower);
  const weakRoots = [...new Set([...(plan?.weakRoots ?? []),
    ...[upper,lower].filter((id): id is string => !!id && id!==plan?.upper && id!==plan?.lower),
  ])];
  const anchorPlan = {...plan,upper,lower,weakRoots,armTips,legTips,trunkCandidates:[...trunkCandidates],
    tips:plan?.tips ?? [],exclude:[...support],uncertain:[...uncertain]};
  const requested = groups.filter(g=>numbers.has(g.id) &&
    (refinable.has(g.id) || hasRoom && !split.has(g.id))).map(g=>g.id);
  const legHints = [...new Set(passes.flatMap(({names})=>[...names].flatMap(([id,name])=>
    active.has(id) && !support.has(id) && reverseLegName(name) ? [id] : [])))];
  const canSplit = hasAnchorPlan && requested.length > 0 && (armTips.length > 0 || legTips.length > 0);
  const hasWitnesses = cuts.some(cut=>
    (cut.joint?.support?.witnesses?.filter(depths=>depths.length===2 && depths.every(edges=>edges.length>0)).length ?? 0)>=3);
  const measureReverse = hasWitnesses && legHints.length >= 2 && (lower || trunkCandidates.size)
    ? io.measureReverse : undefined;
  const measuredBranches = poseGraph.branches ?? [];
  const articulationRoots = (side: "upper" | "lower") => [...new Set(passes.flatMap(({names})=>
    [...names].flatMap(([id,name])=>recover(id) && skeletonAnchor(name)===side ? [id] : [])))];
  const upperCandidates = articulationRoots("upper"), lowerCandidates = articulationRoots("lower");
  const articulationUpper = upper ?? (upperCandidates.length===1 ? upperCandidates[0] : undefined);
  const articulationLower = lower ?? (lowerCandidates.length===1 ? lowerCandidates[0] : undefined);
  const articulationTrunks = [...new Set([...trunkCandidates,...[...trunkCounts.keys()].filter(id=>!excluded.has(id))])];
  const canMeasureArticulation = new Set([...armTips,...legTips]).size>=2 &&
    (articulationUpper || articulationLower || articulationTrunks.length || support.size);
  const measureArticulation = canMeasureArticulation ? io.measureArticulation : undefined;
  if (!canSplit && !measureReverse && !measureArticulation) return review;

  // The completed visual review is available even if this local refinement is stopped.
  io.reviewReady?.(review);
  io.status(canSplit ? "split" : "verify");
  const [result,reverseEvidence] = await Promise.all([
    canSplit ? io.cut(regions,requested,measuredBranches,anchorPlan.exclude,anchorPlan,cuts).catch(()=>null) : null,
    measureReverse ?
      measureReverse(regions,measuredBranches,{...anchorPlan,legHints},cuts).catch(()=>null) : null,
  ]);
  check();
  let anchored = result?.find(cut=>cut.anchor && requested.includes(cut.parent));
  if (!anchored && hasRoom && reverseEvidence?.length) {
    const untouched = new Set(requested.filter(id=>!split.has(id)));
    const paired = reverseEvidence.find(({hips,legSupports})=>
      hips[0].root===hips[1].root && hips[0].limb!==hips[1].limb &&
      hips.every((hip,i)=>hip.distalGuide && legSupports[i].members.includes(hip.limb)) &&
      hips.some(hip=>untouched.has(hip.limb)));
    if (paired) {
      const targets = paired.hips.map(hip=>hip.limb).filter(id=>untouched.has(id));
      io.status("split");
      const retried = await io.cut(regions,targets,measuredBranches,anchorPlan.exclude,
        {...anchorPlan,verifiedHips:paired.hips},cuts).catch(()=>null);
      check();
      anchored = retried?.find(cut=>cut.anchor?.kind==="hip" && targets.includes(cut.parent));
    }
  }
  if (anchored) {
    const prior = refinable.get(anchored.parent);
    if (!prior || anchored.anchor?.kind==="shoulder") {
      const updatedNames = new Map(names);
      if (prior) for (const child of prior.children) updatedNames.delete(child.id);
      // These numbers are local to the review and never enter a provider request.
      anchored.children.forEach((child,i)=>updatedNames.set(child.id,{number:numbers.size+i+1,choices:[]}));
      review = {...review,names:updatedNames,cuts:reviewedCuts.filter(cut=>cut.parent!==prior?.parent).concat(anchored)};
    }
  }
  if (reverseEvidence?.length) {
    const corrected = applyWhiteReverseEvidence(review.names,reverseEvidence,poseVote,passes,visible);
    review = {...review,names:corrected,reverseEvidence,
      merges:mergeWhiteRegions(graph,passes,corrected,mergeCuts,constraints)};
  }
  if (!measureArticulation) return review;
  const anchors = [...reverseEvidence?.flatMap(chain=>chain.hips) ?? [],...review.cuts.flatMap(cut=>cut.anchor ?? [])];
  const articulationPlan = {...anchorPlan,upper:articulationUpper,lower:articulationLower,
    trunkCandidates:articulationTrunks,weakRoots:[...new Set([...weakRoots,...[
      articulationUpper!==upper ? articulationUpper : undefined,
      articulationLower!==lower ? articulationLower : undefined,
    ].filter((id): id is string=>!!id)])]};
  io.status("verify");
  const articulation = await measureArticulation(regions,measuredBranches,articulationPlan,cuts,anchors,poseGraph.joins)
    .catch(()=>null);
  check();
  if (!articulation) return review;
  const policy = reviewWhiteArticulation({names:review.names,evidence:articulation,poseVote,passes,visible,graph:poseGraph});
  review = {...review,articulation,articulationPostures:policy.postures,names:policy.names,
    merges:mergeWhiteRegions(graph,passes,policy.names,mergeCuts,constraints,policy.mergeBlocks)};
  if (review.cuts.length>=WHITE_CUT_LIMIT) return review;
  const usedParents = new Set([...cuts,...review.cuts].map(cut=>cut.parent));
  const mixed = policy.postures.find(({kind,members:[parent]})=>
    kind==="mixed-end" && policy.names.get(parent)?.mixedEnd && !usedParents.has(parent) &&
    groups.some(group=>group.id===parent));
  if (!mixed) return review;
  const [parent,...panels] = mixed.members;
  const group = regions.find(region=>region.id===parent);
  if (!group || panels.length<2 || panels.some(id=>!regions.some(region=>region.id===id))) return review;

  // Publish the mixed-region warning before the optional split request.
  io.reviewReady?.(review);
  io.status("split");
  const shoeCuts = await io.cut(regions,[parent],undefined,undefined,undefined,undefined,{parent,panels}).catch(()=>null);
  check();
  const shoe = shoeCuts?.find(cut=>cut.parent===parent && cut.shoe && cut.reviewOnly && cut.children.length===2);
  if (!shoe || shoe.children[0].id===shoe.children[1].id) return review;
  const remaining = new Set(group.faceIndices);
  if (shoe.children.some(child=>!child.faceIndices.length || policy.names.has(child.id) ||
      child.faceIndices.some(face=>!remaining.delete(face))) || remaining.size) return review;
  const updatedNames = new Map(policy.names);
  const lastNumber = Math.max(numbers.size,...[...updatedNames.values()].map(row=>row.number));
  shoe.children.forEach((child,i)=>updatedNames.set(child.id,{number:lastNumber+i+1,choices:[]}));
  return {...review,names:updatedNames,cuts:[...review.cuts,shoe]};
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
