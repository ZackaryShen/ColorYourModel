#!/usr/bin/env python3
"""Score the first reference-partition preview against CYM on the same mesh.

Requires NumPy and SciPy. Each case names a model and a native baseline JSON
from record_geometry_fusion_baseline. Truth/fused paths are JSON label
arrays in native face order (0 for unclaimed). Use an optional JSON array of
ROI face IDs to score a fixed subset of the mesh. A manualRepair entry
records one operator, which route was first, and the two timed operations
with final label files. Times are seconds on the same monotonic clock.
"""

import argparse
import json
import math
from collections import defaultdict
from pathlib import Path
from statistics import mean

import numpy as np
from scipy.optimize import linear_sum_assignment


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def face_areas(mesh):
    vertices = np.asarray(mesh["vertices"], dtype=np.float64)
    faces = np.asarray(mesh["faces"], dtype=np.int64)
    a, b, c = vertices[faces].transpose(1, 0, 2)
    return np.linalg.norm(np.cross(b - a, c - a), axis=1) / 2


def region_iou(areas, truth, predicted):
    if not len(areas) or not np.isfinite(areas).all() or areas.sum() <= 0:
        raise ValueError("The scoring ROI must contain finite, nonzero surface area")
    truth = np.asarray(truth)
    predicted = np.asarray(predicted)
    for labels in (truth, predicted):
        if (labels.ndim != 1 or len(labels) != len(areas)
                or not np.issubdtype(labels.dtype, np.integer) or (labels < 0).any()):
            raise ValueError("Expected a nonnegative integer label for every face")

    actual_ids, actual_index = np.unique(truth, return_inverse=True)
    selected_ids, selected_index = np.unique(predicted, return_inverse=True)
    actual = np.bincount(actual_index, weights=areas)
    selected = np.bincount(selected_index, weights=areas)
    intersection = np.zeros((len(actual), len(selected)))
    np.add.at(intersection, (actual_index, selected_index), areas)
    union = actual[:, None] + selected[None, :] - intersection
    ious = np.divide(intersection, union, out=np.zeros_like(intersection), where=union > 0)
    actual_mask = actual_ids != 0
    selected_mask = selected_ids != 0
    scores = ious[np.ix_(actual_mask, selected_mask)]
    row, col = linear_sum_assignment(scores, maximize=True)
    count = max(scores.shape)
    minimum = float(scores[row, col].min()) if len(row) == count != 0 else float(count == 0)
    return {
        "iou": float(scores[row, col].sum() / count) if count else 1.0,
        "truthRegions": int(actual_mask.sum()),
        "candidateRegions": int(selected_mask.sum()),
        "minimumPairedIoU": minimum,
    }


def clamp(value):
    return min(1, max(0, value))


def component_scores(q0, q1, t0, t1, edits):
    quality = None
    if q0 is not None and q1 is not None:
        gain = clamp((q1 - q0) / (0.25 * (1 - q0))) if q0 < 1 else 0
        quality = 25 * (q1 + gain)
    saved = None
    if t0 is not None and t1 is not None:
        saved = 25 * clamp((t0 - t1) / (0.30 * t0)) if t0 > 0 else 0
    parameters = 25 * mean(edits) if edits and None not in edits else None
    components = [quality, saved, parameters]
    total = sum(components) if None not in components else None
    return {
        "initialQuality": quality,
        "manualTime": saved,
        "parameterEdits": parameters,
        "total": total,
        "passed": total >= 80 if total is not None else None,
    }


def average_by_model(cases, field):
    if not cases or any(row.get(field) is None for row in cases):
        return None
    groups = defaultdict(list)
    for case in cases:
        groups[case["model"]].append(case[field])
    return mean(mean(measurements) for measurements in groups.values())


def valid_edit(edit):
    if edit is None:
        return None
    requested = edit["requestedMm"]
    actual = edit["actualMm"]
    iou = edit["regionIou"]
    if not all(map(math.isfinite, (requested, actual, iou))) or not 0 <= iou <= 1:
        raise ValueError("Invalid parameter-edit measurements")
    return (requested * actual > 0
            and abs(actual - requested) <= max(0.2, abs(requested) * 0.10)
            and iou >= 0.80
            and edit["outsideUnchanged"] is True)


def read_manual_operation(root, operation, areas, truth, indices):
    started = operation["startedAt"]
    finished = operation["finishedAt"]
    if not all(map(math.isfinite, (started, finished))) or 0 > started or finished < started:
        raise ValueError("Invalid manual operation interval")
    intervals = sorted(operation.get("excludingWaits", []))
    previous_end = started
    waits = 0
    for wait_start, wait_end in intervals:
        if (not all(map(math.isfinite, (wait_start, wait_end)))
                or not previous_end <= wait_start < wait_end <= finished):
            raise ValueError("Manual wait intervals must be ordered, disjoint and within the operation")
        waits += wait_end - wait_start
        previous_end = wait_end
    final = np.asarray(read_json(root / operation["finalLabels"]))
    if final.ndim != 1 or len(final) != len(areas):
        raise ValueError("Final labels must match the native mesh")
    quality = region_iou(areas[indices], truth[indices], final[indices])
    return {
        "operationSeconds": finished - started - waits,
        "waitingSeconds": waits,
        "verified": quality["minimumPairedIoU"] >= .90,
        **quality,
    }


def score(manifest):
    root = manifest.parent
    document = read_json(manifest)
    rows = []
    order = defaultdict(list)
    for case in document["cases"]:
        row = {key: case[key] for key in ("name", "model")}
        geo = read_json(root / case["geometry"])
        areas = face_areas(geo)
        indices = slice(None)
        if case.get("roi"):
            indices = np.asarray(read_json(root / case["roi"]))
            if (indices.ndim != 1 or not np.issubdtype(indices.dtype, np.integer)
                    or (indices < 0).any() or (indices >= len(areas)).any()
                    or len(set(indices)) != len(indices)):
                raise ValueError("Invalid ROI indices")
        if case.get("truth"):
            truth = np.asarray(read_json(root / case["truth"]))
            baseline = np.asarray(geo["labels"])
            if len(truth) != len(areas):
                raise ValueError("Independent label count must match the native mesh")
            row["baseline"] = region_iou(areas[indices], truth[indices], baseline[indices])
            row["q0"] = row["baseline"]["iou"]
            if case.get("fused"):
                fused = np.asarray(read_json(root / case["fused"]))
                if len(fused) != len(areas):
                    raise ValueError("Fused label count must match the native mesh")
                row["fused"] = region_iou(areas[indices], truth[indices], fused[indices])
                row["q1"] = row["fused"]["iou"]
            if case.get("manualRepair"):
                repair = case["manualRepair"]
                operator = repair["operator"]
                first = repair["first"]
                if not isinstance(operator, str) or not operator.strip() or first not in ("baseline", "fused"):
                    raise ValueError("The repair needs an operator and the first route")
                attempts = {
                    route: read_manual_operation(root, repair[route], areas, truth, indices)
                    for route in ("baseline", "fused")
                }
                row["manualRepair"] = attempts
                order[operator].append(first)
                if all(value["verified"] for value in attempts.values()):
                    row["t0"] = attempts["baseline"]["operationSeconds"]
                    row["t1"] = attempts["fused"]["operationSeconds"]
        rows.append(row)

    aggregate = {key: average_by_model(rows, key) for key in ("q0", "q1", "t0", "t1")}
    balanced = bool(order) and all(abs(routes.count("baseline") - routes.count("fused")) <= 1
                                   for routes in order.values())
    if not balanced:
        aggregate["t0"] = aggregate["t1"] = None
    edits = [valid_edit(edit) for edit in document["edits"]]
    grade = component_scores(**aggregate, edits=edits)
    return {"cases": rows, "aggregate": aggregate, "editPasses": edits, "balancedOperatorOrder": balanced, "score": grade}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    print(json.dumps(score(args.manifest), ensure_ascii=False, indent=2))
