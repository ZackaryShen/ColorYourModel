import { skeletonAnchor, skeletonLimb, skeletonPlan, skeletonUncertain, type Branch, type SkeletonPlan } from "./whiteSkeleton";
import { limb, term } from "./whiteVocabulary";
import type { Names } from "./whiteReview";

const support = /^(底座|地台|平台)(边缘|边框|底面|顶面)?$|^(base|pedestal|platform)( edge| rim| bottom| top)?$/;
const trunk = /^(裤腰|腰布|腰带|腰|腰胯|腰胯部|骨盆|髋部?|上身|下身|躯干|upper torso|lower torso|torso|pelvis|hips?|waist|waistband|belt)$/;
type Landmark = ReturnType<typeof skeletonAnchor> | "limb" | "support";

export function skeletonSupport(name: string) {
  return support.test(name.normalize("NFKC").trim().toLowerCase());
}

function landmark(name: string): Landmark {
  return skeletonAnchor(name) ?? (skeletonLimb(name) && !skeletonUncertain(name) ? "limb" : undefined) ??
    (skeletonSupport(name) ? "support" : undefined);
}

export function confirmedSkeletonPlan(active: ReadonlySet<string>, passes: Names[]) {
  const names = new Map<string, string>();
  const exclude: string[] = [];
  const uncertain: string[] = [];
  for (const id of active) {
    const labels = passes.flatMap(pass => {
      const name = pass.names.get(id);
      return name ? [{ name, kind: landmark(name) }] : [];
    });
    // A landmark must survive at least two inspections, including a view
    // after the first. Unknown labels still count when they are explicit.
    const winner = labels.find(({ kind }) => kind && labels.filter(x => x.kind === kind).length >
      Math.max(1, labels.length / 2));
    if (winner && winner.kind !== "support") names.set(id, winner.name);
    else if (labels.some(({ kind }) => kind === "support")) exclude.push(id);
    if (labels.some(({ name }) => skeletonUncertain(name))) uncertain.push(id);
  }
  const plan = skeletonPlan(names, []);
  return plan && { ...plan, exclude, uncertain };
}

export function sameSkeletonPlan(a: SkeletonPlan | undefined, b: SkeletonPlan) {
  const same = (x: string[], y: string[]) => x.length === y.length && x.every(id => y.includes(id));
  return !!a && a.upper === b.upper && a.lower === b.lower &&
    same(a.tips, b.tips) && same(a.exclude, b.exclude) &&
    same(a.uncertain ?? [], b.uncertain ?? []) &&
    same(a.trunkCandidates ?? [], b.trunkCandidates ?? []);
}

export function poseSkeletonPlan(active: ReadonlySet<string>, passes: Names[],
  initial?: SkeletonPlan, confirmed?: SkeletonPlan): SkeletonPlan | undefined {
  if (!initial && !confirmed) return;
  const labels = (id: string) => passes.flatMap(pass => pass.names.get(id) ?? []);
  const excluded = new Set([...(initial?.exclude ?? []),...(confirmed?.exclude ?? [])]);
  const uncertain = new Set([...(initial?.uncertain ?? []),...(confirmed?.uncertain ?? [])]);
  const weakRoots = new Set<string>();
  for (const id of active) {
    const names = labels(id);
    if (names.some(name => landmark(name) === "support")) excluded.add(id);
    if (names.some(skeletonUncertain)) uncertain.add(id);
  }
  const root = (side: "upper" | "lower") => {
    const id = confirmed?.[side] ?? initial?.[side];
    if (!id || excluded.has(id) || uncertain.has(id) || passes.some(pass=>pass.split.has(id))) return;
    const names = labels(id);
    if (names.filter(name=>skeletonAnchor(name) === side).length <= Math.max(1,names.length / 2)) weakRoots.add(id);
    return id;
  };
  // Overview views can agree on a shared torso junction even if the close-up
  // labels the small part of that junction it sees as a limb.
  const trunkCandidates = new Set([...active].filter(id => {
    if (passes.length < 2 || excluded.has(id) || uncertain.has(id)) return false;
    return passes.slice(0,2).every(pass => trunk.test(term(pass.names.get(id) ?? "")));
  }));
  const tips = [...new Set([...(initial?.tips ?? []),...(confirmed?.tips ?? []),
    ...[...active].filter(id => labels(id).some(skeletonLimb))])].filter(id=>!trunkCandidates.has(id));
  const upper = root("upper"), lower = root("lower");
  return {upper,lower,tips,exclude:[...excluded],uncertain:[...uncertain],weakRoots:[...weakRoots],
    trunkCandidates:[...trunkCandidates]};
}

type Root = NonNullable<NonNullable<Branch["joint"]>["root"]>;
export type SkeletalConflict = { partner: string; root: Root };

export function skeletalConstraints(branches: Branch[], plan?: SkeletonPlan) {
  const barriers = new Map<string, Set<string>>();
  const attachments = new Map<string, SkeletalConflict[]>();
  const tips = new Set(plan?.tips ?? []);
  for (const { joint } of branches) {
    if (!joint) continue;
    const { proximal, distal, root } = joint;
    if (!tips.has(proximal) || !tips.has(distal)) continue;
    for (const [id, partner] of [[proximal, distal], [distal, proximal]]) {
      const neighbors = barriers.get(id) ?? new Set<string>();
      neighbors.add(partner);
      barriers.set(id, neighbors);
      if (!root || !plan?.upper || !plan.lower || plan.upper === plan.lower) continue;
      const roots = attachments.get(id) ?? [];
      roots.push({ partner, root });
      attachments.set(id, roots);
    }
  }
  return {
    blocksMerge: (a: string, b: string) => barriers.get(a)?.has(b) ?? false,
    conflictingLabel(id: string, name: string) {
      const family = limb(name);
      const [first, ...rest] = attachments.get(id) ?? [];
      if (family && first && rest.every(({ root }) => root === first.root) &&
          family !== (first.root === "upper" ? "arm" : "leg")) return first;
    },
  };
}

export type SkeletalConstraints = ReturnType<typeof skeletalConstraints>;
