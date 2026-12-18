import type { Branch, SkeletonPlan } from "./whiteSkeleton";
import type { WhiteCut } from "./whiteSplit";
import type { Topology } from "./whiteTopology";
import type { GeometryPreviewGroup as Group } from "./geometryPreview";

const roles = ["arm", "leg", "unknown"] as const;
type Role = typeof roles[number];
type Limb = Exclude<Role, "unknown">;

export type PoseObservation = {
  id: string;
  source: "initial" | "overview" | "detail";
  role: Limb;
  name: string;
};

export type PoseReason = {
  code: "joint-chain" | "root-route" | "local-view" | "overview-view" | "paired-support" |
    "paired-root" | "extra-support" | "uncertain-root" | "insufficient" | "ambiguous";
  role?: Limb;
  members: string[];
};

export type PoseDecision = {
  members: string[];
  role: Role;
  margin: number;
  scores: Record<Role, number>;
  reasons: PoseReason[];
  suggestions: Record<string, string>;
};

export type PoseHypothesis = {
  score: number;
  assignments: { members: string[]; role: Role }[];
};

export type WhitePoseVote = { decisions: PoseDecision[]; hypotheses: PoseHypothesis[] };

type Chain = {
  members: string[];
  branches: Branch[];
  local: PoseObservation[];
  legViews: number;
  foot: string[];
  upstreamOfJoint: string[];
  measured: boolean;
  root?: Limb;
  detail?: Limb;
  overall?: Limb;
  reasons: PoseReason[];
};

type Footprint = { owner: number; x: number; y: number; width: number; height: number; index: number };
type SupportPair = { legs: [number, number]; extra: number; evidence: string[] };
type RootPair = { limbs: [number, number]; role: Limb };

const normalize = (name: string) => name.normalize("NFKC").trim().toLowerCase();
const handShape = (name: string) => /拳|手掌|^(左|右)?(手|手部|张开的手)$|\b(fist|hand|palm)\b/.test(normalize(name));
const footShape = (name: string) => !/脚踝|脚腕|\bankle\b/.test(normalize(name)) &&
  /脚|鞋|靴|\b(feet|foot|shoe|boot)\b/.test(normalize(name));
const sleeveShape = (name: string) => /衣袖|袖口|袖子|\b(sleeve|cuff)\b/.test(normalize(name));

function clean(branch: Branch, side: "upper" | "lower", plan: SkeletonPlan) {
  const route = branch[side];
  if (!route || !plan[side] || route.root !== plan[side] || route.uncertain ||
      !Number.isFinite(route.distance) || route.distance <= 0) return;
  return route;
}

function rootVote(branch: Branch, plan: SkeletonPlan): Limb | undefined {
  const upper = clean(branch, "upper", plan);
  const lower = clean(branch, "lower", plan);
  if (!upper || !lower || upper.root === lower.root ||
      plan.weakRoots?.some(id => id === upper.root || id === lower.root)) return;
  // Same relative margin as the closed-joint route check. A length difference
  // small enough to come from the anchor landmark itself casts no root vote.
  if (upper.distance <= .75 * lower.distance && lower.distance - upper.distance > 2) return "arm";
  if (lower.distance <= .75 * upper.distance && upper.distance - lower.distance > 2) return "leg";
}

function consensus<T>(values: Iterable<T>) {
  const kinds = new Set(values);
  return kinds.size === 1 ? kinds.values().next().value : undefined;
}

function collectChains(branches: Branch[], cuts: readonly WhiteCut[], plan: SkeletonPlan,
  observations: readonly PoseObservation[]) {
  const omitted = new Set([plan.upper, plan.lower, ...plan.exclude, ...(plan.uncertain ?? []),
    ...(plan.trunkCandidates ?? []), ...cuts.map(c => c.parent)]);
  const representative = new Map<string, string>();
  const representativeOf = (id: string): string => {
    let root = representative.get(id);
    if (!root) {
      representative.set(id, id);
      return id;
    }
    while (root !== representative.get(root)) root = representative.get(root)!;
    return root;
  };
  const measuredIds = new Set<string>();
  const upstreamOfJoint = new Set<string>();
  const partitioned = new Set(cuts.flatMap(cut => cut.children.map(child => child.id)));
  const jointCandidates = branches.flatMap(({joint}) => joint && joint.radius > 0 && joint.proximal !== joint.distal &&
    [joint.radius, joint.bendDegrees, ...joint.center, ...joint.axis].every(Number.isFinite) &&
    !omitted.has(joint.proximal) && !omitted.has(joint.distal) ? [joint] : []);
  const joints = jointCandidates.filter(candidate => !jointCandidates.some(other =>
    (candidate.proximal === other.proximal && candidate.distal !== other.distal) ||
    (candidate.distal === other.distal && candidate.proximal !== other.proximal)));
  for (const {proximal, distal} of joints) {
    representative.set(representativeOf(distal), representativeOf(proximal));
    measuredIds.add(proximal);
    measuredIds.add(distal);
  }
  for (const {limb, children} of cuts) {
    // Only the isolated tube was physically traced to this exact joint.
    if (!limb || !joints.some(joint =>
      joint.proximal === limb.proximal && joint.distal === limb.distal)) continue;
    representative.set(children[0].id, representativeOf(limb.proximal));
    omitted.add(children[1].id);
    upstreamOfJoint.add(limb.proximal);
  }
  for (const {target} of branches) {
    if (!omitted.has(target)) representativeOf(target);
  }
  for (const {id} of observations) {
    if (!omitted.has(id) && (!partitioned.has(id) || representative.has(id))) representativeOf(id);
  }
  const chains = new Map<string, string[]>();
  for (const id of representative.keys()) {
    const key = representativeOf(id), row = chains.get(key) ?? [];
    row.push(id);
    chains.set(key, row);
  }

  return [...chains.values()].map((members): Chain => {
    const set = new Set(members);
    const rows = observations.filter(row => set.has(row.id));
    const local = rows.filter(row => row.source === "detail");
    const routes = branches.filter(branch => set.has(branch.target));
    const measured = members.some(id => measuredIds.has(id));
    const root = consensus(routes.flatMap(branch => rootVote(branch, plan) ?? []));
    const detail = consensus(local.map(row => row.role));
    // A first view and a subsequent full overview share one bounded vote.
    const overall = consensus(rows.filter(row => row.source !== "detail").map(row => row.role));
    const reasons: PoseReason[] = [];
    if (measured) reasons.push({ code: "joint-chain", members });
    if (root) reasons.push({ code: "root-route", role: root, members });
    if (routes.some(b => b.upper?.uncertain || b.lower?.uncertain ||
        plan.weakRoots?.some(id => id === b.upper?.root || id === b.lower?.root))) {
      reasons.push({ code: "uncertain-root", members });
    }
    if (detail) reasons.push({ code: "local-view", role: detail, members: [...new Set(local.map(row => row.id))] });
    if (overall) reasons.push({ code: "overview-view", role: overall, members });
    const legViews = new Set(rows.filter(row => row.role === "leg").map(row => row.source)).size;
    const foot = rows.filter(row => row.role === "leg" && footShape(row.name)).map(row => row.id);
    return {members, branches: routes, measured, local, root, detail, overall, reasons, legViews, foot,
      upstreamOfJoint: members.filter(id => upstreamOfJoint.has(id))};
  });
}

function sectionOwnership(cuts: readonly WhiteCut[], regions: readonly Group[]) {
  const ids = new Set(cuts.flatMap(cut => cut.joint?.support?.witnesses?.flatMap(samples =>
    samples.flatMap(edges => edges.map(([face]) => face))) ?? []));
  const owner = new Map<number, string>();
  if (ids.size) for (const region of regions) for (const face of region.faceIndices) {
    if (ids.has(face)) owner.set(face, owner.has(face) ? "" : region.id);
  }
  return owner;
}

function sectionShare(samples: [number, number][][], owner: Map<number, string>, ids: string[]) {
  // Require similar face ownership at both independently sampled heights.
  if (samples.length !== 2 || samples.some(edges => !edges.length)) return 0;
  return Math.min(...samples.map(edges => {
    let length = 0, owned = 0;
    for (const [face, span] of edges) {
      length += span;
      if (ids.includes(owner.get(face) ?? "")) owned += span;
    }
    return length > 0 ? owned / length : 0;
  }));
}

function connectedFoot(proximal: Branch, chains: Chain[], topology: Topology, plan: SkeletonPlan) {
  const near = clean(proximal, "lower", plan);
  if (!near) return [];
  return chains.flatMap(chain => chain.branches.flatMap(branch => {
    if (!chain.foot.includes(branch.target) || chain.detail === "arm" || chain.root === "arm") return [];
    const route = clean(branch, "lower", plan);
    if (!route || route.via[0] !== proximal.target || route.distance < near.distance + 2 ||
        !topology.joins.some(({a, b, edges, length}) => edges >= 3 && length > 0 &&
          ((a === proximal.target && b === branch.target) || (a === branch.target && b === proximal.target)))) return [];
    return [branch.target];
  }));
}

function footprintPairs(chains: Chain[], topology: Topology, cuts: readonly WhiteCut[], plan: SkeletonPlan,
  regions: readonly Group[]) {
  if (!plan.lower) return [];
  const weak = Boolean(plan.weakRoots?.includes(plan.lower));
  const trunkCandidates = plan.trunkCandidates ?? [];
  const ownership = sectionOwnership(cuts, regions);
  const result: SupportPair[] = [];
  for (const cut of cuts) {
    const joint = cut.joint;
    const support = joint?.support;
    if (!joint || !support) continue;
    const tip = cut.children[support.end]?.id;
    const extra = chains.findIndex(chain => chain.measured && chain.members.includes(tip));
    if (extra < 0) continue;
    const chain = chains[extra];
    if (chain.detail !== "arm" || !chain.local.some(row => row.id === tip && handShape(row.name)) ||
        chain.root === "leg") continue;
    const footprints = support.boxes.flatMap(([owner, x, y, width, height], index): Footprint[] =>
      [x, y, width, height].every(Number.isFinite) && width > 0 && height > 0 ? [{owner, x, y, width, height, index}] : []);
    const focus = footprints.find(box => box.owner === 1);
    if (!focus || footprints.filter(box => box.owner === 1).length !== 1) continue;
    const measure = (box: Footprint) => support.witnesses?.[box.index];
    const measuredFocus = measure(focus);
    if (!measuredFocus || sectionShare(measuredFocus, ownership, [tip]) <= .5) continue;
    const area = (box: Footprint) => box.width * box.height;
    // Replay showed two comparably broad contacts and a much smaller fist.
    // These conservative ratios gate only this three-contact explanation.
    const broad = footprints.filter(box => box.owner === 0 && area(box) >= 2 * area(focus));
    const owners = broad.map(box => chains.flatMap((candidate, i) => {
      if (i === extra || candidate.root === "arm" ||
          (candidate.detail !== "leg" && (candidate.detail || candidate.overall !== "leg")) ||
          (weak && candidate.legViews < 2)) return [];
      const samples = measure(box);
      const candidates = candidate.branches.flatMap(branch => {
        const route = clean(branch, "lower", plan);
        if (!route || !samples ||
            route.via.some(id => chain.members.includes(id))) return [];
        // A meaningful contribution at both depths excludes grazes by props.
        // Leave a small margin above half so two competing owners cannot win.
        const foot = connectedFoot(branch, chains, topology, plan)
          .filter(id => sectionShare(samples, ownership, [id]) >= .1);
        const ids = [...new Set([...candidate.members, ...foot])];
        if (sectionShare(samples, ownership, ids) < .55) return [];
        return [{path: route.via, ids}];
      });
      return candidates.length ? [{ i, paths: candidates }] : [];
    }));
    for (const [i, a] of broad.entries()) for (let j = i + 1; j < broad.length; j++) {
      const b = broad[j];
      if (Math.max(area(a), area(b)) > 2.5 * Math.min(area(a), area(b)) ||
          (Math.abs(a.x - b.x) * 2 < a.width + b.width && Math.abs(a.y - b.y) * 2 < a.height + b.height) ||
          owners[i].length !== 1 || owners[j].length !== 1) continue;
      const [left] = owners[i], [right] = owners[j];
      const first = chains[left.i].members, second = chains[right.i].members;
      if (left.i === right.i) continue;
      for (const x of left.paths) for (const y of right.paths) {
        // Two legs can share the route after entering a common torso region.
        // Earlier shared pieces still make the two routes non-independent.
        let xEnd = x.path.length, yEnd = y.path.length;
        while (xEnd > 0 && yEnd > 0 && x.path[xEnd - 1] === y.path[yEnd - 1] &&
            trunkCandidates.includes(x.path[xEnd - 1])) { xEnd--; yEnd--; }
        if (x.path.some(id => second.includes(id)) ||
            x.path.slice(0, xEnd).some(id => y.path.slice(0, yEnd).includes(id)) ||
            y.path.some(id => first.includes(id)) || x.ids.some(id => y.ids.includes(id))) continue;
        result.push({legs: [left.i, right.i], extra, evidence: [...x.ids, ...y.ids]});
      }
    }
  }
  return result;
}

function bilateralRoots(chains: Chain[], bounds: Topology["bounds"], plan: SkeletonPlan) {
  if (!plan.upper || !plan.lower) return [];
  const center = (id: string) => {
    const box = bounds[id];
    if (!box || box.length !== 6 || !box.every(Number.isFinite)) return;
    return [0, 1, 2].map(i => (box[i] + box[i + 3]) / 2);
  };
  const head = center(plan.upper), pelvis = center(plan.lower);
  if (!head || !pelvis) return [];
  const axis = head.map((x, i) => x - pelvis[i]);
  const length = Math.hypot(...axis);
  if (length < 3) return [];
  const along = axis.map(x => x / length);
  const dot = (a: number[], b: number[]) => a.reduce((sum, x, i) => sum + x * b[i], 0);
  const attachments = chains.map(chain => {
    const role = chain.root;
    if (!role) return [];
    const side = role === "arm" ? "upper" : "lower";
    const origin = role === "arm" ? head : pelvis;
    return chain.branches.flatMap(branch => {
      const route = clean(branch, side, plan);
      const attachment = route?.via[route.via.length - 1];
      const point = attachment && center(attachment);
      if (!route || !point || rootVote(branch, plan) !== role) return [];
      const fromRoot = point.map((x, i) => x - origin[i]);
      const height = dot(fromRoot, along);
      const radial = fromRoot.map((x, i) => x - height * along[i]);
      const radius = Math.hypot(...radial);
      // Leave two quantization units around the centerline. The relative guard
      // scales with anchor separation for models with a long torso.
      if (radius < Math.max(2, .12 * length)) return [];
      return [{ role, via: route.via, radial, radius }];
    });
  });
  const pairs: RootPair[] = [];
  for (const [i, left] of attachments.entries()) for (let j = i + 1; j < attachments.length; j++) {
    const match = left.find(a => attachments[j].some(b => a.role === b.role &&
      a.via.every(id => !b.via.includes(id) && !chains[j].members.includes(id)) &&
      b.via.every(id => !chains[i].members.includes(id)) &&
      Math.max(a.radius, b.radius) <= 2.5 * Math.min(a.radius, b.radius) &&
      dot(a.radial, b.radial) <= -.5 * a.radius * b.radius));
    if (match) pairs.push({ limbs: [i, j], role: match.role });
  }
  return pairs;
}

// Each chain pays one point to explain it as an anatomical limb. A local view
// or a root comparison contributes two points, and all overview answers share
// one point. The best score has to clear the runner-up by two points.
function independentScore(chain: Chain, role: Role) {
  if (role === "unknown") return 0;
  return -1 + 2 * Number(chain.detail === role) + 2 * Number(chain.root === role) +
    Number(chain.overall === role);
}

type Mode = { pair?: SupportPair; rootPair?: RootPair };

function optimize(chains: Chain[], {pair, rootPair}: Mode, fixed?: { index: number; role: Role }) {
  const assigned = pair?.legs ?? rootPair?.limbs;
  const pairedRole = rootPair?.role ?? "leg";
  if (fixed && assigned?.includes(fixed.index) && fixed.role !== pairedRole) return;
  let score = 0;
  const assignment = chains.map((chain, i) => {
    const value = (role: Role) => independentScore(chain, role) +
      (pair?.extra === i && role === "arm" ? 2 : 0);
    const chosen = fixed?.index === i ? fixed.role : assigned?.includes(i) ? pairedRole :
      roles.reduce((best, role) => value(role) >= value(best) ? role : best);
    score += value(chosen);
    return chosen;
  });
  // At most one physical support configuration contributes to a hypothesis.
  if (assigned) score += 2;
  return {score, assignment, pair, rootPair};
}

type Fit = NonNullable<ReturnType<typeof optimize>>;

function uniqueLocalNames(chain: Chain, role: Role) {
  const names = new Map<string, Map<string, string>>();
  if (chain.detail !== role) return {};
  for (const {id, name} of chain.local) {
    // A measured continuation can carry a sleeve. Its existence does not
    // identify the adjacent segment's surface as the same garment.
    if (chain.upstreamOfJoint.includes(id) && sleeveShape(name)) continue;
    const choices = names.get(id) ?? new Map<string, string>();
    if (!choices.has(normalize(name))) choices.set(normalize(name), name);
    names.set(id, choices);
  }
  return Object.fromEntries([...names].flatMap(([id, choices]) =>
    choices.size === 1 ? [[id, choices.values().next().value!]] : []));
}

export function voteWhitePose({topology, cuts, plan, observations, regions = []}: {
  topology: Topology;
  cuts: readonly WhiteCut[];
  plan?: SkeletonPlan;
  observations: readonly PoseObservation[];
  regions?: readonly Group[];
}): WhitePoseVote {
  if (!plan || (!plan.upper && !plan.lower)) return {decisions: [], hypotheses: []};
  const chains = collectChains(topology.branches ?? [], cuts, plan, observations);
  const pairs = footprintPairs(chains, topology, cuts, plan, regions);
  const modes: Mode[] = [
    {},
    ...pairs.map(pair => ({pair})),
    ...bilateralRoots(chains, topology.bounds, plan).map(rootPair => ({rootPair})),
  ];
  const fits = (fixed?: Parameters<typeof optimize>[2]) =>
    modes.flatMap(mode => optimize(chains, mode, fixed) ?? []).sort((a, b) => b.score - a.score);
  const alternativesForAll: Fit[] = [];
  const decisions = chains.map((chain, index): PoseDecision => {
    const alternatives = roles.map(role => ({ role, best: fits({index, role})[0] }));
    alternativesForAll.push(...alternatives.map(({best}) => best));
    alternatives.sort((a, b) => b.best.score - a.best.score);
    const [first, second] = alternatives;
    const {role, best} = first;
    const margin = best.score - second.best.score;
    const pairReason = (fit: Fit) => fit.pair?.legs.includes(index) ? "paired-support" :
      fit.pair?.extra === index && role === "arm" ? "extra-support" : undefined;
    const supported = best.pair && pairReason(best);
    const agrees = role !== "unknown" && (supported ||
      (chain.root === role && (chain.detail === role || chain.overall === role)));
    const reasons = [...chain.reasons];
    if (supported && role !== "unknown") {
      reasons.push({ code: supported, role, members: best.pair!.evidence });
    }
    if (best.rootPair?.limbs.includes(index)) {
      reasons.push({ code: "paired-root", role: best.rootPair.role,
        members: best.rootPair.limbs.flatMap(i => chains[i].members) });
    }
    const decided = agrees && margin >= 2 ? role : "unknown";
    if (decided === "unknown") {
      reasons.push({ code: margin < 2 ? "ambiguous" : "insufficient", members: chain.members });
    }
    return {
      members: chain.members, role: decided, margin,
      scores: Object.fromEntries(alternatives.map(alt => [alt.role, alt.best.score])) as Record<Role, number>,
      reasons, suggestions: decided === "unknown" ? {} : uniqueLocalNames(chain, decided),
    };
  });
  // Report the best distinct joint assignments. Repeated support observations
  // cannot increase a configuration's score or crowd out a different answer.
  const seen = new Set<string>();
  const hypotheses = [...fits(), ...alternativesForAll].sort((a, b) => b.score - a.score)
    .flatMap(({score, assignment}): PoseHypothesis[] => {
    const key = assignment.join(",");
    if (seen.has(key)) return [];
    seen.add(key);
    return [{score, assignments: assignment.map((role, i) => ({ role, members: chains[i].members }))}];
    }).slice(0, 4);
  return {decisions, hypotheses};
}
