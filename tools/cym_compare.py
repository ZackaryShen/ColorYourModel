"""Compare named-region stability between two CYM previews on one native mesh.

Geometry maximizes the sum of area-based IoUs, with zero padding for unmatched
regions. The strict-name mean includes every name present in either preview.
Both means are null when neither preview names a region.
"""

import argparse
import json
from pathlib import Path

import numpy as np
from scipy.optimize import linear_sum_assignment

from cym_scene import Scene
from score_reference_partition import face_areas


def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Preview JSON contains duplicate keys")
    return fields


def read_named_preview(path, scene):
    doc = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_fields)
    if not isinstance(doc, dict) or doc.get("meshSha256") != scene.fingerprint:
        raise ValueError(f"{path}: meshSha256 does not match the supplied native mesh")

    values = doc.get("labels")
    if (not isinstance(values, list) or len(values) != len(scene.f)
            or any(type(value) is not int or not 0 <= value < 2**32 for value in values)):
        raise ValueError(f"{path}: expected one uint32 label per mesh face")
    labels = np.array(values, dtype=np.uint32)

    raw_names = doc.get("names")
    if not isinstance(raw_names, dict):
        raise ValueError(f"{path}: expected a names object")
    names = {}
    keys = set()
    for raw_id, name in raw_names.items():
        if (not raw_id.isascii() or not raw_id.isdecimal() or len(raw_id) > 10
                or not 0 < int(raw_id) < 2**32):
            raise ValueError(f"{path}: invalid named label ID {raw_id!r}")
        label = int(raw_id)
        key = " ".join(name.casefold().split()) if isinstance(name, str) else ""
        if not key or key in keys or label in names:
            raise ValueError(f"{path}: empty or conflicting named label {raw_id!r}: {name!r}")
        names[label] = {"label": label, "name": name, "normalizedName": key}
        keys.add(key)

    regions = [names[label] for label in sorted(names)]
    if not regions:
        return np.zeros(len(labels), dtype=np.int32), regions

    named_ids = np.array([region["label"] for region in regions], dtype=np.uint32)
    # Map only known labels to dense indices. Index zero denotes absent naming.
    indices = np.searchsorted(named_ids, labels)
    np.minimum(indices, len(named_ids) - 1, out=indices)
    indices = np.where(named_ids[indices] == labels, indices + 1, 0)
    if not np.bincount(indices, minlength=len(regions) + 1)[1:].all():
        raise ValueError(f"{path}: names contains labels with no faces")
    return indices, regions


def measure(areas, labels_a, regions_a, labels_b, regions_b):
    count_a, count_b = len(regions_a), len(regions_b)
    total = float(areas.sum())
    if not np.isfinite(total) or total <= 0:
        raise ValueError("The mesh must have finite, positive total surface area")

    # Only named regions enter the assignment. Zero is used for coverage only.
    stride = count_b + 1
    pair = labels_a.astype(np.int64, copy=False) * stride + labels_b
    area_by_pair = np.bincount(pair, weights=areas, minlength=(count_a + 1) * stride)
    area_by_pair = area_by_pair.reshape(count_a + 1, stride)
    measured_total = float(area_by_pair.sum())
    overlap = area_by_pair[1:, 1:]
    area_a = area_by_pair[1:, :].sum(axis=1)
    area_b = area_by_pair[:, 1:].sum(axis=0)
    union = area_a[:, None] + area_b[None, :] - overlap
    iou = np.divide(overlap, union, out=np.zeros_like(overlap), where=union > 0)

    def pair_row(a, b, score):
        region_a = regions_a[a] if a is not None else None
        region_b = regions_b[b] if b is not None else None
        return {
            "a": region_a,
            "b": region_b,
            "iou": float(score),
            "overlapArea": float(overlap[a, b]) if a is not None and b is not None else 0.0,
        }

    row_indices, col_indices = linear_sum_assignment(iou, maximize=True)
    matched = [(a, b) for a, b in zip(row_indices, col_indices) if iou[a, b] > 0]
    matched_a = {a for a, _ in matched}
    matched_b = {b for _, b in matched}
    matches = [pair_row(a, b, iou[a, b]) for a, b in matched]
    different_names = [
        row for row in matches if row["a"]["normalizedName"] != row["b"]["normalizedName"]
    ]
    geometric_denominator = max(count_a, count_b)

    by_name_a = {region["normalizedName"]: i for i, region in enumerate(regions_a)}
    by_name_b = {region["normalizedName"]: i for i, region in enumerate(regions_b)}
    by_name = []
    same_name_area = 0.0
    contradictory_area = 0.0
    for name in sorted(by_name_a.keys() | by_name_b.keys()):
        a, b = by_name_a.get(name), by_name_b.get(name)
        shared = a is not None and b is not None
        by_name.append(pair_row(a, b, iou[a, b] if shared else 0.0))
        if shared:
            same_name_area += float(overlap[a, b])
            contradictory_area += float(overlap[a, :b].sum() + overlap[a, b + 1:].sum())
        elif a is not None:
            contradictory_area += float(overlap[a].sum())

    a_only = float(area_by_pair[1:, 0].sum())
    b_only = float(area_by_pair[0, 1:].sum())
    both_unnamed = float(area_by_pair[0, 0])
    both_named = float(overlap.sum())
    return {
        "scope": "Cross-preview stability without a ground-truth comparison",
        "faceCount": len(areas),
        "totalSurfaceArea": total,
        "namedCoverage": {
            "a": (both_named + a_only) / (both_named + a_only + b_only + both_unnamed),
            "b": (both_named + b_only) / (both_named + b_only + a_only + both_unnamed),
        },
        "surfaceAreaFractions": {
            "bothNamed": both_named / measured_total,
            "sameName": same_name_area / measured_total,
            "contradictoryNames": contradictory_area / measured_total,
            "oneUnnamed": (a_only + b_only) / measured_total,
            "aNamedOnly": a_only / measured_total,
            "bNamedOnly": b_only / measured_total,
            "bothUnnamed": both_unnamed / measured_total,
        },
        "geometricStability": {
            "meanIou": float(iou[row_indices, col_indices].sum()) / geometric_denominator
            if geometric_denominator else None,
            "denominator": geometric_denominator,
            "matches": matches,
            "matchedWithDifferentNames": different_names,
            "unmatchedA": [pair_row(a, None, 0) for a in range(count_a) if a not in matched_a],
            "unmatchedB": [pair_row(None, b, 0) for b in range(count_b) if b not in matched_b],
        },
        "strictNameStability": {
            "meanIou": sum(row["iou"] for row in by_name) / len(by_name) if by_name else None,
            "denominator": len(by_name),
            "regions": by_name,
        },
    }


def compare(mesh, preview_a, preview_b):
    scene = Scene(mesh)
    labels_a, regions_a = read_named_preview(preview_a, scene)
    labels_b, regions_b = read_named_preview(preview_b, scene)
    areas = face_areas({"vertices": scene.v, "faces": scene.f})
    return {
        "meshSha256": scene.fingerprint,
        "previewA": str(preview_a),
        "previewB": str(preview_b),
        **measure(areas, labels_a, regions_a, labels_b, regions_b),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mesh", type=Path)
    parser.add_argument("preview_a", type=Path)
    parser.add_argument("preview_b", type=Path)
    args = parser.parse_args()
    try:
        report = compare(args.mesh, args.preview_a, args.preview_b)
    except (KeyError, ValueError, OSError) as error:
        parser.exit(2, f"{error}\n")
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
