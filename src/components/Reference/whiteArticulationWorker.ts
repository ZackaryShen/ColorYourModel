import { measureWhiteArticulation } from "./whiteArticulation";
import { measureArticulationLinks } from "./whiteArticulationLinks";
import type { Join } from "./whiteTopology";

export type ArticulationJob = Parameters<typeof measureWhiteArticulation>[0] & { joins?: readonly Join[] };

export function measureWhiteArticulationReview(job: ArticulationJob) {
  const articulated = measureWhiteArticulation(job);
  return [...articulated,...measureArticulationLinks(job,articulated)];
}
