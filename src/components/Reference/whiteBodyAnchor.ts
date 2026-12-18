import { Vector3 } from "three";
import type { MeshData } from "../../types/mesh";
import type { GeometryPreviewGroup as Group } from "./geometryPreview";
import type { WhiteCut } from "./whiteSplit";
import { traceSkeleton, type Branch, type SkeletonPlan } from "./whiteSkeleton";
import { probeBodySections, traceLimbExtensions, type LimbExtensionSegment, type LimbTraceSection } from "./whiteLimbTrace";
import { sharedEdges } from "./whiteTopology";
import { supportSections } from "./whiteContacts";

type Mesh = Pick<MeshData, "vertices" | "faces">;
type Point = [number, number, number];
export type BodyAnchorPlan = SkeletonPlan & {
  armTips?: string[]; legTips?: string[];
  verifiedHips?: readonly BodyAnchor[];
};
export type BodyAnchor = {
  kind: "shoulder" | "hip";
  // Mesh-space attachment estimate. Radius is the local contour scale.
  center: Point;
  axis: Point;
  radius: number;
  root: string;
  limb: string;
  witnesses: string[];
  distalGuide?: { center: Point; axis: Point; radius: number };
};
export type AnchorSplitCandidate = {
  parent: string;
  anchor: BodyAnchor;
  segment?: LimbExtensionSegment;
  clip?: { center: Point; axis: Point };
  plane?: { center: Point; axis: Point; seedFace: number };
  proximal?: string;
  distal?: string;
};
type MeasuredAnchor = BodyAnchor & { approach?: Point[]; limbEntry?: Point };
type Job = {
  mesh: Mesh;
  groups: Group[];
  branches?: Branch[];
  plan: BodyAnchorPlan;
  contacts?: readonly WhiteCut[];
};

const point = (p: readonly number[]) => new Vector3().fromArray(p);
const invalid = (p: readonly number[]) => p.length !== 3 || !p.every(Number.isFinite);

function modelScale({vertices}: Mesh) {
  const low = [Infinity, Infinity, Infinity], high = [-Infinity, -Infinity, -Infinity];
  for (let i = 0; i < vertices.length; i++) {
    low[i % 3] = Math.min(low[i % 3], vertices[i]);
    high[i % 3] = Math.max(high[i % 3], vertices[i]);
  }
  return Math.max(...high.map((x, i) => x - low[i]));
}

function transverseRadius({vertices, faces}: Mesh, group: Group, axis: Vector3) {
  const u = new Vector3(Math.abs(axis.x) > .7 ? 0 : 1, Math.abs(axis.x) > .7 ? 1 : 0, 0);
  u.projectOnPlane(axis).normalize();
  const w = axis.clone().cross(u), p = new Vector3();
  let u0 = Infinity, u1 = -Infinity, w0 = Infinity, w1 = -Infinity;
  for (const face of group.faceIndices) for (let j = 0; j < 3; j++) {
    p.fromArray(vertices, 3 * faces[3 * face + j]);
    const x = p.dot(u), y = p.dot(w);
    u0 = Math.min(u0, x); u1 = Math.max(u1, x);
    w0 = Math.min(w0, y); w1 = Math.max(w1, y);
  }
  return Math.min(u1 - u0, w1 - w0) / 2;
}

function pathEntries(job: Job) {
  const {plan, mesh, groups} = job;
  const more = [...new Set(plan.trunkCandidates ?? [])]
    .filter(id => !plan.exclude.includes(id) && !plan.uncertain?.includes(id));
  const scale = modelScale(mesh);
  if (!Number.isFinite(scale) || scale <= 0) return [];
  const armTips = plan.armTips ?? [], legTips = plan.legTips ?? [];
  const tips = [...new Set([...armTips, ...legTips])].filter(id =>
    !plan.exclude.includes(id) && !plan.uncertain?.includes(id) && !more.includes(id));
  if (!tips.length) return [];
  const scans: SkeletonPlan[] = [{...plan, tips, captureAnchors: true}];
  // A recognized shared torso can be tested when a specific landmark is
  // missing. Its routes still need distinct verified limb-side sections.
  if ((!plan.upper && armTips.length >= 2) || (!plan.lower && legTips.length >= 2)) {
    for (const root of more.slice(0, 2)) scans.push({...plan, tips, captureAnchors: true,
      upper: plan.upper || root, lower: plan.lower || root});
  }
  const entries = scans.flatMap(scan => traceSkeleton(mesh, groups, scan, 100 / scale).flatMap(branch =>
    (["upper", "lower"] as const).flatMap(side => {
      const candidates = side === "upper" ? armTips : legTips;
      const route = branch[side], samples = route?.samples;
      if (!route || route.uncertain || !samples || !candidates.includes(branch.target)) return [];
      const torso = new Set([route.root, ...more]);
      const firstTorso = samples.findIndex(s => torso.has(s.region));
      if (firstTorso < 3) return [];
      const lastLimb = samples.findIndex((s, i) => i < firstTorso && samples[i + 1]?.region !== branch.target);
      if (lastLimb < 2 || samples[0].region !== branch.target ||
          samples.slice(0, firstTorso).some(s => s.region !== branch.target && tips.includes(s.region))) return [];
      return [{side, target: branch.target, torso: samples[firstTorso].region, samples, firstTorso, lastLimb,
        root: route.root}];
    })));
  return entries;
}

function seamMeasurements(job: Job, entries: ReturnType<typeof pathEntries>) {
  const cross = entries.filter(entry => entry.side === "upper").map(entry => ({
    entry, groups: new Set(entry.samples.slice(entry.lastLimb + 1, entry.firstTorso + 1).map(s => s.region)),
    from: point(entry.samples[entry.lastLimb].point), length: 0, count: 0, center: new Vector3(),
  }));
  if (!cross.length) return cross;
  const owner = new Int32Array(job.mesh.faces.length / 3).fill(-1);
  job.groups.forEach((group, i) => {
    for (const face of group.faceIndices) owner[face] = i;
  });
  const byLimb = new Map(cross.map(row => [row.entry.target, row]));
  const { vertices, faces } = job.mesh;
  const p = new Vector3(), q = new Vector3();
  sharedEdges(vertices.length / 3, faces.length / 3, e => faces[e], (a, b, f, g) => {
    const left = job.groups[owner[f]]?.id, right = job.groups[owner[g]]?.id;
    const row = byLimb.get(left) ?? byLimb.get(right);
    if (!row || !row.groups.has(left === row.entry.target ? right : left)) return;
    p.fromArray(vertices, a * 3); q.fromArray(vertices, b * 3);
    const length = p.distanceTo(q);
    if (!(length > 0)) return;
    row.center.addScaledVector(p, length / 2).addScaledVector(q, length / 2);
    row.length += length;
    row.count++;
  });
  return cross;
}

export function deriveBodyAnchors(job: Job): BodyAnchor[] {
  const exclusions = new Set([...job.plan.exclude, ...job.plan.uncertain ?? []]);
  const groups = new Map(job.groups.map(group => [group.id, group]));
  const entries = pathEntries(job);
  const seams = seamMeasurements(job, entries);
  const measured = entries.flatMap(({side, target, torso, samples, firstTorso, lastLimb, root}): MeasuredAnchor[] => {
    const limb = groups.get(target);
    if (!limb || firstTorso === lastLimb) return [];
    const entry = point(samples[lastLimb].point);
    const worldTorso = point(samples[firstTorso].point);
    const back = samples[Math.max(0, lastLimb - Math.max(5, Math.floor(lastLimb / 3)))].point;
    const axis = entry.clone().sub(point(back)).normalize();
    const width = transverseRadius(job.mesh, limb, axis);
    if (!Number.isFinite(width) || width <= 0 || entry.distanceTo(worldTorso) > 2.5 * width) return [];
    const offsets = [-1.15, -.95, -.75, -.55, -.4, -.25, -.12, 0, .12];
    const probeRadius = side === "lower" && torso === root ? .68 * width : width;
    const sections = probeBodySections(job.mesh, job.groups, entry, axis, probeRadius,
      offsets.map(offset=>offset*width/probeRadius), exclusions);
    const witnesses = [...new Set(samples.slice(lastLimb, firstTorso + 1).map(s => s.region))];
    const torsoEntry = point(samples[firstTorso].point);
    const clean = (i: number) => sections[i].filter(section => section.owner === target);
    if (side === "lower") {
      const lower = sections.flatMap((_, i) => clean(i));
      if (!lower.length) return [];
      const calibrated = lower[lower.length - 1];
      const inside = samples.slice(firstTorso);
      const local = inside.findIndex(s => s.region !== torso);
      let lastTorso = local > 0 ? inside[local - 1] : inside[inside.length - 1];
      if (local < 0) {
        // When the common torso itself is the root, both geodesics terminate
        // at its landmark. Step back one measured radius plus a sampling
        // margin, so a single neck neighborhood cannot witness both sides.
        const root = point(lastTorso.point);
        lastTorso = [...inside].reverse().find(s => root.distanceTo(point(s.point)) >= 1.2 * calibrated.radius) ?? inside[0];
      }
      const near = point(lastTorso.point);
      if (near.distanceTo(torsoEntry) < 1.2 * calibrated.radius) return [];
      const distal = near.clone().sub(torsoEntry).normalize().negate();
      const next = lower[lower.length - 2];
      const outward = next ? point(next.center).sub(point(calibrated.center)).normalize() : axis.clone().negate();
      if (!Number.isFinite(outward.length()) || outward.dot(axis) > -.35) return [];
      return [{kind: "hip", center: near.toArray(), axis: distal.toArray(), radius: calibrated.radius,
        root: torso, limb: target, witnesses,
        approach: inside.slice(0, inside.indexOf(lastTorso) + 1).reverse().filter(({point:p}) =>
          torsoEntry.distanceTo(point(p)) >= 1.2 * calibrated.radius).map(sample=>sample.point),
        limbEntry: torsoEntry.toArray(),
        distalGuide: {center: calibrated.center, axis: outward.toArray(), radius: calibrated.radius}}];
    }
    // Two successive closed loops owned by the same user-visible limb keep
    // the direction on its actual tube, before it widens into the torso.
    for (let i = sections.length - 1; i > 0; i--) {
      const near = clean(i), far = clean(i - 1);
      if (near.length !== 1 || far.length !== 1) continue;
      const [a] = near, [b] = far;
      const center = point(a.center), distal = point(b.center);
      const outward = distal.clone().sub(center).normalize();
      if (outward.dot(axis) > -.45 || Math.max(a.radius, b.radius) > 1.7 * Math.min(a.radius, b.radius)) continue;
      if (center.distanceTo(worldTorso) > 2.6 * a.radius) continue;
      return [{ kind: "shoulder", center: a.center,
        axis: outward.toArray(), radius: a.radius, root: torso, limb: target,
        witnesses }];
    }
    // Open coat seams cannot furnish a closed loop. Use a long, indexed,
    // manifold boundary on the same route and report a surface attachment.
    const seam = seams.find(s => s.entry.target === target && s.count >= 8 && s.length >= 1.1 * width);
    if (seam) {
      const center = seam.center.clone().divideScalar(seam.length);
      if (center.distanceTo(entry) <= 1.2 * width) return [{kind: "shoulder", center: center.toArray(),
        axis: axis.negate().toArray(), radius: Math.min(width, seam.length / (2 * Math.PI)),
        root: torso, limb: target, witnesses}];
    }
    return [];
  });
  // A single plausible attachment could be a pipe, decoration, or armrest.
  // Require spatially separate proximal attachments into the same body region.
  const out = new Map<string, {anchor: BodyAnchor; adjustment: number}>();
  for (const [i,a] of measured.entries()) for (const b of measured.slice(i+1)) {
    if (b.kind !== a.kind || a.root !== b.root || a.limb === b.limb ||
        a.witnesses.includes(b.limb) || b.witnesses.includes(a.limb)) continue;
    const gap = 1.15 * (a.radius + b.radius);
    const refA = point(a.center), refB = point(b.center);
    let closest: {p: Point; q: Point; shift:number} | undefined;
    for (const p of a.approach ?? [a.center]) for (const q of b.approach ?? [b.center]) {
      if (point(p).distanceTo(point(q)) < gap) continue;
      const shift = point(p).distanceTo(refA) + point(q).distanceTo(refB);
      if (!closest || shift < closest.shift) closest = {p,q,shift};
    }
    if (!closest) continue;
    for (const [row, center] of [[a,closest.p],[b,closest.q]] as const) {
      const {approach: _path, limbEntry, ...geometry} = row;
      const key = `${row.kind}:${row.limb}`;
      if ((out.get(key)?.adjustment ?? Infinity) <= closest.shift) continue;
      const axis = limbEntry ? point(limbEntry).sub(point(center)).normalize().toArray() : row.axis;
      out.set(key,{anchor:{...geometry,center,axis},adjustment:closest.shift});
    }
  }
  return [...out.values()].map(row=>row.anchor);
}

function supportingFoot(
  mesh: Mesh, group: Group, minimumShare: number,
  supports: readonly NonNullable<ReturnType<typeof supportSections>>[],
) {
  const ids = new Set(group.faceIndices);
  const p = new Vector3(), sum = new Vector3();
  const scale = modelScale(mesh);
  for (const support of supports) {
    if (!support?.witnesses) continue;
    for (const [i, samples] of support.witnesses.entries()) {
      if (support.boxes[i]?.length !== 5 || samples.length !== 2) continue;
      sum.set(0, 0, 0);
      let total = 0, seedFace: number | undefined;
      let valid = true;
      for (const sample of samples) {
        let length = 0, own = 0;
        for (const [face, span] of sample) {
          length += span;
          if (!ids.has(face) || !Number.isFinite(span) || span <= 0) continue;
          seedFace ??= face;
          own += span;
          for (let j = 0; j < 3; j++) sum.addScaledVector(p.fromArray(mesh.vertices, 3 * mesh.faces[3 * face + j]), span / 3);
        }
        if (!(length > 0 && own / length > minimumShare)) valid = false;
        total += own;
      }
      if (valid && seedFace !== undefined) {
        const radius = Math.min(...support.boxes[i].slice(3, 5)) * scale / 200;
        return { center: sum.divideScalar(total), seedFace, radius,
          normal: support.normal && point(support.normal).normalize() };
      }
    }
  }
}

function footCandidates(job: Job & { requested: readonly string[] }, anchors: BodyAnchor[]) {
  const hips = anchors.filter(anchor => anchor.kind === "hip");
  const sameDeck = new Map<string, NonNullable<ReturnType<typeof supportingFoot>>>();
  const measured = (job.contacts ?? []).flatMap(cut => cut.joint?.support ?? []);
  function footOf(anchor: BodyAnchor, group: Group, lowestShare: number) {
    const recorded = supportingFoot(job.mesh, group, lowestShare, measured);
    if (recorded || !anchor.distalGuide) return recorded;
    // A model may reach this phase without a prior wrist cut. Reconstruct
    // the two support contours directly from the local measured leg axis.
    const local = anchor.distalGuide.axis.map(Math.abs);
    const normal = [0,0,0];
    normal[local.indexOf(Math.max(...local))] = 1;
    const own = supportSections(job.mesh, [[], Array.from(group.faceIndices)], normal);
    return own && supportingFoot(job.mesh, group, lowestShare, [own]);
  }
  return anchors.flatMap((anchor): AnchorSplitCandidate[] => {
    if (anchor.kind !== "hip" || !job.requested.includes(anchor.limb)) return [];
    const group = job.groups.find(region => region.id === anchor.limb);
    const foot = group && footOf(anchor, group, .55);
    const distal = anchor.distalGuide;
    if (!group || !foot || !distal) return [];
    const pair = hips.some(other => {
      if (other.limb === anchor.limb || other.root !== anchor.root) return false;
      const peer = job.groups.find(region => region.id === other.limb);
      if (!peer) return false;
      const support = sameDeck.get(peer.id) ?? footOf(other, peer, .12);
      if (!support) return false;
      sameDeck.set(peer.id, support);
      return support.center.distanceTo(foot.center) > 1.15 * (support.radius + foot.radius) &&
        (!support.normal || !foot.normal || support.normal.dot(foot.normal) > .9);
    });
    if (!pair) return [];
    const guide = point(distal.center).sub(foot.center);
    if (guide.length() <= 2 * distal.radius || guide.clone().normalize().dot(point(distal.axis)) > -.35) return [];
    const limit = guide.length();
    const calfAxis = guide.normalize().addScaledVector(point(distal.axis), -.45).normalize();
    const axis = foot.normal && foot.normal.dot(calfAxis) >= .8 ?
      calfAxis.addScaledVector(foot.normal, 1.5).normalize() : calfAxis;
    const unit = Math.min(anchor.radius, transverseRadius(job.mesh, group, axis));
    if (!(unit > 0)) return [];
    // Keep the scan step independent of the permissive probe radius so a
    // narrow ankle is not filtered out by the larger knee cross-section.
    const offsets = Array.from({length: 28}, (_, i) => .35 + i * .1)
      .filter(offset => offset * unit < .65 * limit);
    const loops = probeBodySections(job.mesh, [group], foot.center, axis, .8 * unit,
      offsets.map(offset => offset / .8), new Set());
    const neck = ankleNeck(loops, foot.radius, unit, axis);
    if (!neck) return [];
    return [{parent: group.id, anchor, plane: {
      center: neck.center, axis: axis.negate().toArray(), seedFace: foot.seedFace,
    }}];
  });
}

export function ankleNeck(loops: LimbTraceSection[][], footRadius: number, unit: number, axis: Vector3) {
  let best: { section: LimbTraceSection; ratio: number } | undefined;
  for (const [i, row] of loops.entries()) {
    if (row.length !== 1 || i < 2 || i + 2 >= loops.length) continue;
    const after = loops.slice(i + 1, i + 8).filter(rows => rows.length === 1);
    const before = loops.slice(Math.max(0, i - 6), i).filter(rows => rows.length === 1);
    if (after.length < 3 || before.length < 2) continue;
    const [section] = row;
    const leg = Math.max(...after.map(([probe]) => probe.radius));
    const ratio = section.radius / Math.min(footRadius, leg);
    // The upper leg profile must widen while the lower shoe profile narrows
    // on approach. Allow brief missing contours at a fused fold.
    if (ratio > .9 || before[0][0].radius < 1.13 * section.radius ||
        before[before.length-1][0].radius > before[0][0].radius ||
        after[after.length-1][0].radius < 1.1 * section.radius ||
        [...before, ...after].some(([probe]) =>
          point(probe.center).sub(point(section.center)).projectOnPlane(axis).length() > .75 * unit) ||
        (best && ratio >= best.ratio)) continue;
    if (!invalid(section.center)) best = { section, ratio };
  }
  return best?.section;
}

export function shoulderClip(anchor: BodyAnchor, segment: LimbExtensionSegment) {
  if (anchor.kind !== "shoulder" || segment.parent !== anchor.limb) return;
  const center = point(anchor.center), axis = point(anchor.axis);
  const local = segment.sections.map(section => point(section.center).sub(center));
  const distance = local.map(p => p.dot(axis));
  // A shoulder attachment restricts a real tube that reaches it. The plane
  // is irrelevant to a remote cuff and never authorizes a second sweep.
  if (!local.some(p => p.length() <= 2.5 * anchor.radius) ||
      distance.filter(d => d > .15 * anchor.radius).length < 3 ||
      distance.every(d => d > .5 * anchor.radius)) return;
  return { center: anchor.center, axis: anchor.axis };
}

export function anchoredLimbCandidates(job: Job & { requested: readonly string[] }): AnchorSplitCandidate[] {
  const anchors = job.plan.verifiedHips ?? deriveBodyAnchors(job);
  const roles = new Map<string, Set<BodyAnchor["kind"]>>();
  for (const anchor of anchors) {
    const kinds = roles.get(anchor.limb) ?? new Set<BodyAnchor["kind"]>();
    kinds.add(anchor.kind);
    roles.set(anchor.limb, kinds);
  }
  const unconflicted = anchors.filter(anchor => roles.get(anchor.limb)?.size === 1);
  const shoulders = unconflicted.filter(anchor => anchor.kind === "shoulder" && job.requested.includes(anchor.limb));
  const shoulderCandidates = shoulders.length && job.branches?.some(branch => branch.joint) ?
    traceLimbExtensions(job.mesh, job.groups, job.branches, job.plan.exclude).flatMap(({proximal, distal, segments}) =>
      segments.flatMap((segment): AnchorSplitCandidate[] => shoulders.flatMap(anchor => {
        const clip = shoulderClip(anchor, segment);
        return clip ? [{parent: segment.parent, anchor, segment, clip, proximal, distal}] : [];
      }))) : [];
  return [...footCandidates(job, unconflicted), ...shoulderCandidates];
}
