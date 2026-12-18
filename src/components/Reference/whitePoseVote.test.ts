import { describe, expect, it } from "vitest";
import { voteWhitePose, type PoseObservation } from "./whitePoseVote";
import type { Branch, SkeletonPlan } from "./whiteSkeleton";
import type { WhiteCut } from "./whiteSplit";
import type { Topology } from "./whiteTopology";

const group = (id: string, ...faces: number[]) => ({
  id, name: id, faceIndices: Uint32Array.from(faces), source: null,
});
const limb = (id: string, source: PoseObservation["source"], role: PoseObservation["role"],
  name: string = role): PoseObservation => ({ id, source, role, name });
const routes = (target: string, upper: number, lower: number, via: string[] = []): Branch => ({
  target, upper: { root: "chest", distance: upper, via }, lower: { root: "pelvis", distance: lower, via },
});
const plan: SkeletonPlan = { upper: "chest", lower: "pelvis", tips: [], exclude: ["deck"] };

function lounger() {
  const first = group("first-calf", 1, 2);
  const shoe = group("first-shoe", 3, 4);
  const second = group("second-leg", 5, 6);
  const wrist = group("wrist", 7, 8);
  const fist = group("fist", 9, 10);
  const sleeve = group("sleeve", 11, 12);
  const coat = group("coat-remainder", 13, 14);
  const prop = group("effect", 15, 16);
  const regions = [first, shoe, second, wrist, fist, sleeve, coat, prop];
  const branches: Branch[] = [
    {target: wrist.id, lower: { root: "pelvis", distance: 26, via: [], uncertain: true }},
    {target: fist.id, lower: { root: "pelvis", distance: 36, via: [wrist.id], uncertain: true },
      joint: {proximal: wrist.id, distal: fist.id, center: [5, 5, 5], axis: [0, 0, 1],
        radius: 4, bendDegrees: 40}},
    routes(first.id, 27, 21),
    routes(shoe.id, 38, 31, [first.id]),
    routes(second.id, 23, 21),
    routes(prop.id, 38, 32, [first.id]),
  ];
  const topology: Topology = {bounds: {}, branches, joins: [
    {a: first.id, b: shoe.id, edges: 6, length: 8, angle: 20, sharp: 0},
    {a: prop.id, b: first.id, edges: 3, length: 2, angle: 45, sharp: 0},
  ]};
  const cuts: WhiteCut[] = [
    {parent: "forearm-fist", children: [wrist, fist],
      joint: {center: [5, 5, 5], axis: [0, 0, 1], support: {
        end: 1,
        boxes: [[0, 20, 30, 16, 12], [0, 70, 30, 16, 12], [1, 43, 55, 5, 5]],
        witnesses: [
          [[[1, 2], [3, 6], [15, 2]], [[2, 3], [4, 4], [16, 3]]],
          [[[5, 9]], [[6, 8]]],
          [[[9, 7]], [[10, 8]]],
        ],
      }}},
    {parent: "coat", children: [sleeve, coat], limb: {proximal: wrist.id, distal: fist.id}},
  ];
  const observations = [
    limb(first.id, "initial", "leg", "calf"), limb(first.id, "detail", "leg", "calf"),
    limb(shoe.id, "initial", "leg", "shoe"),
    limb(second.id, "initial", "leg", "leg"), limb(second.id, "overview", "leg", "foot"),
    limb(wrist.id, "overview", "leg", "lower leg"), limb(fist.id, "overview", "leg", "shoe"),
    limb(wrist.id, "detail", "arm", "forearm"), limb(fist.id, "detail", "arm", "closed fist"),
    limb(sleeve.id, "detail", "arm", "sleeve"), limb(prop.id, "initial", "leg", "lower limb"),
  ];
  return { topology, cuts, observations, regions, plan: {...plan, weakRoots: ["pelvis"]} };
}

const decision = (result: ReturnType<typeof voteWhitePose>, id: string) =>
  result.decisions.find(row => row.members.includes(id))!;

describe("white-pose competition", () => {
  it("compares a grounded fist with two distinct feet and combines fragments of one foot only once", () => {
    const result = voteWhitePose(lounger());
    const hand = decision(result, "fist");
    expect(hand).toMatchObject({role: "arm", suggestions: {
      wrist: "forearm", fist: "closed fist", sleeve: "sleeve",
    }});
    expect(hand.members.sort()).toEqual(["fist", "sleeve", "wrist"]);
    const supporting = hand.reasons.find(reason => reason.code === "extra-support")!;
    expect(supporting.members).toEqual(expect.arrayContaining(["first-calf", "first-shoe", "second-leg"]));
    expect(supporting.members).not.toContain("effect");
    expect(decision(result, "first-calf").role).toBe("leg");
    expect(decision(result, "second-leg").role).toBe("leg");
    expect(hand.scores.arm).toBeGreaterThan(hand.scores.leg);
  });

  it("abstains when only boxes remain, owner faces disagree, or one physical foot is missing", () => {
    const missing = lounger();
    delete missing.cuts[0].joint!.support!.witnesses;
    expect(decision(voteWhitePose(missing), "fist").role).toBe("unknown");
    const incomplete = lounger();
    incomplete.cuts[0].joint!.support!.witnesses![1][1] = [];
    expect(decision(voteWhitePose(incomplete), "fist").role).toBe("unknown");
    const unjoined = lounger();
    unjoined.topology.joins = unjoined.topology.joins.filter(join => join.b !== "first-shoe");
    expect(decision(voteWhitePose(unjoined), "fist").role).toBe("unknown");
    const shared = lounger();
    shared.topology.branches!.find(b => b.target === "second-leg")!.lower!.via = ["first-calf"];
    expect(decision(voteWhitePose(shared), "fist").role).toBe("unknown");
  });

  it("counts repeated knots, labels and support configurations once", () => {
    const fixture = lounger();
    const expected = voteWhitePose(fixture);
    const actual = voteWhitePose({...fixture,
      observations: [...fixture.observations, ...fixture.observations],
      cuts: [...fixture.cuts, ...fixture.cuts],
      topology: {...fixture.topology,
        branches: [...fixture.topology.branches!, ...fixture.topology.branches!]},
    });
    expect(actual).toEqual(expected);
  });

  it("allows physically separate feet to collect in a reviewed common trunk suffix", () => {
    const fixture = lounger();
    for (const branch of fixture.topology.branches!) {
      if (["first-calf", "first-shoe", "second-leg"].includes(branch.target)) branch.lower!.via.push("trunk");
    }
    expect(decision(voteWhitePose(fixture), "fist").role).toBe("unknown");
    const vetted = {...fixture, plan: {...fixture.plan, trunkCandidates: ["trunk"]}};
    expect(decision(voteWhitePose(vetted), "fist").role).toBe("arm");
    vetted.topology.branches!.find(branch => branch.target === "first-calf")!.lower!.via.unshift("shared-limb");
    vetted.topology.branches!.find(branch => branch.target === "second-leg")!.lower!.via.unshift("shared-limb");
    expect(decision(voteWhitePose(vetted), "fist").role).toBe("unknown");
  });

  it("does not copy a proximal garment name onto the measured next segment", () => {
    const fixture = lounger();
    const label = fixture.observations.find(row => row.id === "wrist" && row.source === "detail")!;
    label.name = "sleeve";
    expect(decision(voteWhitePose(fixture), "wrist")).toMatchObject({
      role: "arm", suggestions: {fist: "closed fist", sleeve: "sleeve"},
    });
    expect(decision(voteWhitePose(fixture), "wrist").suggestions).not.toHaveProperty("wrist");
  });

  it("uses a clean pelvis route with visual agreement for a regular leg", () => {
    const result = voteWhitePose({
      topology: { bounds: {}, joins: [], branches: [routes("calf", 45, 23)] },
      cuts: [], plan, observations: [limb("calf", "detail", "leg", "calf")],
    });
    expect(decision(result, "calf")).toMatchObject({role: "leg", suggestions: {calf: "calf"}});
    expect(result.hypotheses).toHaveLength(3);
  });

  it("compares opposite, separate body branches without a ground contact", () => {
    const topology: Topology = {
      bounds: {chest: [3, 0, 24, 13, 10, 30], pelvis: [3, 0, 8, 13, 10, 14],
        "left-shoulder": [0, 3, 24, 2, 6, 28], "right-shoulder": [13, 3, 24, 15, 6, 28]},
      branches: [routes("one", 13, 38, ["left-shoulder"]), routes("two", 13, 38, ["right-shoulder"]),
        routes("spur", 12, 38, ["left-shoulder"])], joins: [],
    };
    const result = voteWhitePose({topology, cuts: [], plan,
      observations: [limb("one", "detail", "arm", "upper arm"), limb("two", "detail", "arm", "forearm")]});
    expect(decision(result, "one").reasons).toContainEqual({code: "paired-root", role: "arm", members: ["one", "two"]});
    expect(decision(result, "spur").role).toBe("unknown");
    expect(result.hypotheses.length).toBeGreaterThan(1);
  });

  it("abstains on one root or opposing independent evidence", () => {
    const topology: Topology = { bounds: {}, branches: [routes("limb", 14, 38)], joins: [] };
    const observations = [limb("limb", "detail", "arm", "forearm"), limb("limb", "overview", "arm", "upper arm")];
    const input = { topology, observations, cuts: [] };
    expect(decision(voteWhitePose({...input, plan: {...plan, lower: undefined}}), "limb").role).toBe("unknown");
    const opposite = [limb("limb", "detail", "leg", "calf")];
    expect(decision(voteWhitePose({...input, plan, observations: opposite}), "limb").role).toBe("unknown");
    expect(decision(voteWhitePose({...input, plan: {...plan, weakRoots: ["chest"]}}), "limb").role).toBe("unknown");
  });

  it("has no anatomical hypotheses for a non-figure without torso anchors", () => {
    const result = voteWhitePose({
      topology: {bounds: {}, branches: [], joins: []}, cuts: [],
      observations: [limb("actuator", "initial", "arm", "arm"), limb("actuator", "overview", "arm", "arm")],
    });
    expect(result).toEqual({decisions: [], hypotheses: []});
  });
});
