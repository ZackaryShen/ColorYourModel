"""Offline geometry experiments. Requires NumPy and Pillow.

Run in the compare_geometry_partitions output directory. contours.json maps
each view to named polygons in pixels. Each view has a row-major .bin of
little-endian signed face IDs (-1 background). For instance, views 7 and 7b
share the mesh and the labels 7-reference.u32.

    python score_geometry_union.py reference raw coarse mid fine
    python score_geometry_union.py --transfer

Union scores assume perfect knowledge of the target. Transfer uses only the
first view's polygon to select faces, then measures those same faces on all
annotated views. Neither experiment measures automatic recognition.
"""

import argparse
import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw


def best_union(labels, target, budget=None):
    """Find the exact best IoU among unions, optionally with at most K labels."""
    if labels.shape != target.shape or not target.any():
        raise ValueError("Expected a visible target and corresponding labels")
    if budget is not None and budget < 1:
        raise ValueError("A union needs at least one label")
    ids, index = np.unique(labels, return_inverse=True)
    index = index.reshape(labels.shape)
    counts = np.bincount(index[target], minlength=len(ids))
    outside = np.bincount(index[~target], minlength=len(ids))
    # At optimum q, include every positive contribution TP - q * FP,
    # or just the largest K. Re-solve until the integer ratio stops changing.
    area = int(target.sum())
    num, den = 0, area
    while True:
        gain = counts * den - num * outside
        take = np.flatnonzero(gain > 0)
        if budget and len(take) > budget:
            take = take[np.argsort(-gain[take], kind="stable")[:budget]]
        hit = int(counts[take].sum())
        union = area + int(outside[take].sum())
        if hit * den == num * union:
            return ids[take], hit / union
        num, den = hit, union


def select_by_contour(levels, raw, faces, target):
    """Select whole patches supported by one projection. No other views are read."""
    if faces.shape != target.shape or not faces.size or faces.min() < 0 or faces.max() >= len(raw):
        raise ValueError("Invalid visible face IDs or target")
    levels = tuple(levels)
    if not levels:
        raise ValueError("At least one partition level is required")
    selected = np.zeros(len(raw), bool)
    undecided = np.ones(len(raw), bool)
    for labels in levels:
        if labels.shape != raw.shape:
            raise ValueError("Partitions must use identical face order and count")
        # Labels are face roots or CYM palette IDs. Compact before allocating counts.
        _, index = np.unique(labels, return_inverse=True)
        observed = index[faces]
        total = np.bincount(observed, minlength=index.max() + 1)
        hits = np.bincount(observed[target], minlength=len(total))
        # Experimental 5% tolerance for rasterization and hand-traced edges.
        accept = (hits > 0) & (20 * hits >= 19 * total)
        selected |= undecided & accept[index]
        undecided &= (hits[index] > 0) & ~selected

    # Only ambiguous leaves are intersected with the unabsorbed CYM vote.
    # A raw label may span multiple leaves, so it cannot be used by itself.
    if undecided.any():
        pair = (levels[-1][undecided].astype(np.uint64) << 32) | raw[undecided]
        _, index = np.unique(pair, return_inverse=True)
        sub = np.zeros(len(raw), dtype=np.int64)
        sub[undecided] = index + 1
        observed = sub[faces]
        total = np.bincount(observed, minlength=index.max() + 2)
        hits = np.bincount(observed[target], minlength=len(total))
        accept = (hits > 0) & (2 * hits >= total)
        selected[undecided] = accept[index + 1]
    return selected


def mesh_id(view):
    return view.rstrip("abcdefghijklmnopqrstuvwxyz")


def read_view(directory, view, size, polygon):
    face = np.fromfile(directory / f"{view}.bin", "<i4").reshape(size, size)
    if face.min() < -1:
        raise ValueError(f"{view}: invalid background ID")
    mask = Image.new("1", (size, size))
    ImageDraw.Draw(mask).polygon([tuple(p) for p in polygon], fill=1)
    visible = face >= 0
    return visible, face[visible], np.asarray(mask)[visible]


def read_labels(directory, view, method):
    return np.fromfile(directory / f"{mesh_id(view)}-{method}.u32", "<u4")


def projection(directory, view, size, polygon, method):
    visible, faces, target = read_view(directory, view, size, polygon)
    labels = read_labels(directory, view, method)
    return visible, labels[faces], target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("methods", nargs="*")
    parser.add_argument("--contours", type=Path, default=Path("contours.json"))
    parser.add_argument("--size", type=int, default=640)
    parser.add_argument("--transfer", action="store_true")
    args = parser.parse_args()
    if not args.methods and not args.transfer:
        parser.error("Specify partition methods or --transfer")
    directory = args.contours.parent
    contours = json.loads(args.contours.read_text(encoding="utf-8"))
    for key, parts in contours.items():
        for name, polygon in parts.items():
            for method in args.methods:
                _, labels, mask = projection(directory, key, args.size, polygon, method)
                chosen, score = best_union(labels, mask)
                _, three = best_union(labels, mask, 3)
                print(key, name, method, f"oracle={score:.3f} picks={len(chosen)} top3={three:.3f}")
            if args.transfer and key == mesh_id(key):
                _, faces, target = read_view(directory, key, args.size, polygon)
                levels = (read_labels(directory, key, method)
                          for method in ("reference", "coarse", "mid", "fine"))
                chosen = select_by_contour(levels, read_labels(directory, key, "raw"), faces, target)
                for view, regions in contours.items():
                    if mesh_id(view) == key and name in regions:
                        _, ids, truth = read_view(directory, view, args.size, regions[name])
                        mask = chosen[ids]
                        iou = (mask & truth).sum() / (mask | truth).sum()
                        print(key, name, f"view={view} transfer={iou:.3f}")


if __name__ == "__main__":
    main()
