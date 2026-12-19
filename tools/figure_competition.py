"""Compete complete 3D limb hypotheses against one shared body."""
from dataclasses import dataclass
from itertools import combinations, permutations

import numpy as np


# The landmarks were read on a 100-pixel grid. Below half a cell at
# model scale, distinct terminal centers cannot be established reliably.
TERMINAL_RADIUS = .05
AMBIGUITY = .10


@dataclass(eq=False)
class Candidate:
    kind: str
    sources: tuple
    points: np.ndarray
    error: float
    gap: float
    score: float

    def output(self):
        return dict(views=''.join(view for view, _ in self.sources),
                    sources=dict(self.sources), points=self.points.tolist(),
                    error=self.error, gap=self.gap)


def same_chain(a, b, span):
    separation = np.linalg.norm(a.points-b.points, axis=1) / span
    return ((separation[-1] <= TERMINAL_RADIUS and separation.mean() <= .07)
            or (separation[1:3].max() <= .035 and separation[-1] <= .085))


def pairing_supported(candidate, partner=None):
    # Two cameras that disagree with the reported grouping are weak on
    # their own. A reciprocal pairing supplies the missing identity check.
    if len(candidate.sources) != 2:
        return True
    (view_a, row_a), (view_b, row_b) = candidate.sources
    if row_a == row_b:
        return True
    return (partner is not None and (view_a, row_b) in partner.sources
            and (view_b, row_a) in partner.sources)


def compete(candidates, span):
    """Keep only physical chains that survive plausible competing bodies."""
    if not candidates:
        return []
    compatible = np.ones((len(candidates), len(candidates)), dtype=bool)
    chains = np.eye(len(candidates), dtype=bool)
    for i, j in combinations(range(len(candidates)), 2):
        a, b = candidates[i], candidates[j]
        duplicate = same_chain(a, b, span)
        chains[i, j] = chains[j, i] = a.kind == b.kind and duplicate
        # A shared end cannot witness two limbs, even if they take distinct
        # routes through the mesh or are assigned different anatomical kinds.
        terminal_distance = np.linalg.norm(a.points[-1]-b.points[-1]) / span
        sources = set(a.sources) | set(b.sources)
        same_row = len({index for _, index in sources}) == 1
        shared_observation = len(sources) < len(a.sources) + len(b.sources)
        wrong_pairing = a.kind == b.kind and (
            not pairing_supported(a, b) or not pairing_supported(b, a))
        if duplicate or terminal_distance <= TERMINAL_RADIUS or same_row or shared_observation or wrong_pairing:
            compatible[i, j] = compatible[j, i] = False

    groups = []
    for kind in ('arm', 'leg'):
        ids = [i for i, candidate in enumerate(candidates) if candidate.kind == kind]
        singles = [(i,) for i in ids if pairing_supported(candidates[i])]
        pairs = [(i, j) for i, j in combinations(ids, 2) if compatible[i, j]]
        options = [(), *singles, *pairs]
        groups.append(sorted(((sum(candidates[i].score for i in ids), ids)
                              for ids in options), reverse=True))

    def best_body(excluded):
        arms, legs = [[(score, ids) for score, ids in group
                      if not any(i in excluded for i in ids)] for group in groups]
        score, body = 0., ()
        for arm_score, arm in arms:
            if arm_score + legs[0][0] <= score:
                break
            for leg_score, leg in legs:
                if arm_score + leg_score <= score:
                    break
                if all(compatible[a, b] for a in arm for b in leg):
                    score, body = arm_score + leg_score, arm + leg
                    break
        return score, body

    score, body = best_body(set())
    stable = [i for i in body if score-best_body(set(np.flatnonzero(chains[i])))[0] > AMBIGUITY]
    # Alternate fits can help downstream spatial localization. A fit that
    # replaces a confirmed limb must agree with all other confirmed limbs.
    alternatives = {}
    for i in stable:
        peers = [k for k in stable if k != i]
        alternatives[i] = [i]
        alternatives[i].extend(
            j for j in np.flatnonzero(chains[i]) if j != i
            and all(compatible[j, k] for k in peers)
            and (pairing_supported(candidates[j]) or any(
                pairing_supported(candidates[j], candidates[k]) for k in peers)))

    for i, j in combinations(stable, 2):
        a, b = alternatives[i], alternatives[j]
        alternatives[i] = [p for p in a if p == i or all(compatible[p, q] for q in b)]
        alternatives[j] = [q for q in b if q == j or all(compatible[p, q] for p in a)]
    return [(candidates[i], [candidates[j].output() for j in sorted(
        alternatives[i], key=lambda j: (j != i, -candidates[j].score))]) for i in stable]


def branch_indices(selected, limb_kinds):
    """Retain reply row indices where possible after re-pairing view rows."""
    indexed = []
    for kind in ('arm', 'leg'):
        limbs = [(candidate, fits) for candidate, fits in selected if candidate.kind == kind]
        if not limbs:
            continue
        slots = [i for i, value in enumerate(limb_kinds) if value == kind]
        indices = max(permutations(slots, len(limbs)),
                      key=lambda ids: sum(idx == source for idx, (c, _) in zip(ids, limbs)
                                          for _, source in c.sources))
        indexed.extend(dict(kind=kind, index=idx, fits=fits)
                       for idx, (_, fits) in zip(indices, limbs))
    return sorted(indexed, key=lambda branch: branch['index'])
