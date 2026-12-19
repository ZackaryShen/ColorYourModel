"""Elect an existing split from leave-one-view-out geometry candidates."""

from collections.abc import Mapping
from itertools import combinations
from math import fsum

import numpy as np


VOTERS = ('AB', 'AC', 'BC')
BASELINE = 'ABC'
# Experimental tolerance: each side must share at least 90% of its union area.
MIN_IOU = 0.90


def elect(areas, parent, masks):
    """Return (candidate key or None, JSON-ready report).

    Areas and masks share global face indices. Invalid inputs raise ValueError.
    Candidates with a zero-area side cannot vote or represent the consensus.
    """
    areas = np.asarray(areas)
    if (areas.ndim != 1 or areas.dtype.kind not in 'fiu'
            or not np.isfinite(areas).all() or np.any(areas < 0)):
        raise ValueError('areas must be a one-dimensional array of finite nonnegative numbers')
    parent = np.asarray(parent)
    if parent.dtype != bool or parent.shape != areas.shape:
        raise ValueError('parent must be a boolean array matching areas')
    if not isinstance(masks, Mapping) or masks.keys() - (*VOTERS, BASELINE):
        raise ValueError('masks must be a mapping of ABC, AB, AC or BC candidates')

    with np.errstate(over='ignore'):
        weights = areas[parent].astype(float, copy=False)
        parent_area = float(weights.sum())
    if not np.isfinite(parent_area):
        raise ValueError('parent surface area must be finite')

    candidates, excluded = {}, {}
    for key in (*VOTERS, BASELINE):
        if key not in masks:
            continue
        mask = np.asarray(masks[key])
        if mask.dtype != bool or mask.shape != areas.shape:
            raise ValueError(f'{key} must be a boolean array matching areas')
        if np.any(mask & ~parent):
            raise ValueError(f'{key} selects faces outside parent')
        mask = mask[parent]
        if not weights[mask].any() or not weights[~mask].any():
            excluded[key] = 'zero_area_side'
        else:
            candidates[key] = mask

    pair_scores, support_groups = {}, []
    for left, right in combinations(candidates, 2):
        a, b = candidates[left], candidates[right]
        target_iou = float(weights[a & b].sum() / weights[a | b].sum())
        complement_iou = float(weights[~a & ~b].sum() / weights[~a | ~b].sum())
        agrees = min(target_iou, complement_iou) >= MIN_IOU
        pair_scores[left, right] = dict(
            candidates=[left, right], target_iou=target_iou, complement_iou=complement_iou,
            disputed_area=float(weights[a ^ b].sum()), agrees=agrees,
        )
        if agrees and right != BASELINE:
            support_groups.append([left, right])

    voters = [key for key in VOTERS if key in candidates]
    disputed = np.zeros(weights.shape, dtype=bool)
    for key in voters[1:]:
        disputed |= candidates[voters[0]] ^ candidates[key]
    report = dict(
        winner=None, reason=None, min_iou=MIN_IOU, parent_area=parent_area,
        excluded=excluded, voters=voters, pair_scores=list(pair_scores.values()),
        support_groups=support_groups, disputed_area=float(weights[disputed].sum()),
        consensus=[], rankings={},
    )
    if len(voters) < 2:
        report['reason'] = 'insufficient_votes'
        return None, report
    if not support_groups:
        report['reason'] = 'no_agreement'
        return None, report
    if len(support_groups) == 2:
        # Only three pairs are possible. Two edges disagree across their ends.
        report['reason'] = 'chain_conflict'
        return None, report

    consensus = voters if len(support_groups) == 3 else support_groups[0]
    rankings = {}
    for key in (*consensus, BASELINE):
        if key not in candidates:
            continue
        scores = []
        for voter in consensus:
            if key == voter:
                scores.append((1.0, 1.0))
            else:
                pair = pair_scores.get((key, voter)) or pair_scores[voter, key]
                scores.append((pair['target_iou'], pair['complement_iou']))
        support = sum(min(score) >= MIN_IOU for score in scores)
        # ABC can represent an existing consensus only if every voter agrees.
        if support == len(consensus):
            rankings[key] = dict(support=support, worst_iou=min(map(min, scores)),
                                 mean_iou=fsum(map(sum, scores)) / (2 * len(scores)))

    winner = max(rankings, key=lambda k: (rankings[k]['support'], rankings[k]['worst_iou'],
                                          rankings[k]['mean_iou'], k == BASELINE))
    report.update(winner=winner, reason='consensus', consensus=consensus, rankings=rankings)
    return winner, report
