"""Advisory continuity and internal-fold evidence for one native residual."""

import numpy as np
from cym_gap_geometry import _FOLD_BINS, _MAX_FACES, _named_contacts
from cym_panel_geometry import _components
from cym_patch import native_edge_keys, native_manifold_edges
from cym_surface import _block_outside_edges, _face_geometry

_CONTINUOUS_DEGREES = 25
_FOLD_SCALES = (18, 25, 35)
_MAX_ISLAND_FACES = 12_000


def _continuity(neighbors):
    small = _FOLD_BINS.index(_CONTINUOUS_DEGREES)
    evidence = {}
    smooth = {}
    for key, facts in sorted(neighbors.items(), key=lambda entry: int(entry[0])):
        histogram = facts["foldAngleHistogram"]
        if tuple(histogram["boundsDegrees"]) != _FOLD_BINS:
            raise ValueError("Expected native gap fold-angle bins")
        lengths = np.asarray(histogram["lengthWorld"], dtype=float)
        if lengths.shape != (len(_FOLD_BINS) - 1,) or np.any(~np.isfinite(lengths) | (lengths < 0)):
            raise ValueError("Expected nonnegative native contact lengths")
        length = float(lengths.sum())
        smooth_length = float(lengths[:small].sum())
        fraction = smooth_length / length if length else 0.0
        label = int(key)
        evidence[str(label)] = {
            "smoothContactLengthWorld": round(smooth_length, 5),
            "sharpContactLengthWorld": round(float(lengths[small:].sum()), 5),
            "smoothContactFraction": round(fraction, 5),
        }
        # A locally smooth minority does not make a mostly sharp contact a
        # continuous surface. Keep its lengths in the evidence either way.
        if fraction >= 0.60 and smooth_length > 0:
            smooth[label] = smooth_length
    return evidence, smooth


def _fold_graph(vertices, faces, ids):
    local = faces[ids]
    normals, doubled = _face_geometry(vertices, local)
    first, second = native_manifold_edges(local)
    a, b = first // 3, second // 3
    start = local[a, first % 3]
    end = local[a, (first + 1) % 3]
    scope = np.zeros(len(faces), dtype=bool)
    scope[ids] = True
    use = (doubled[a] > 0) & (doubled[b] > 0)
    # A third incidence outside the island still invalidates an inner edge.
    use &= ~_block_outside_edges(faces, scope, native_edge_keys(start, end))
    a, b = a[use], b[use]
    dot = np.einsum("ij,ij->i", normals[a], normals[b])
    angle = np.degrees(np.arccos(np.clip(dot, -1.0, 1.0)))
    return doubled * 0.5, a, b, angle


def _separated_support(vertices, faces, labels, ids, competing):
    ids = np.asarray(ids)
    if len(ids) > _MAX_ISLAND_FACES or len(faces) > _MAX_FACES:
        return {"status": "geometry_budget"}
    if ids.ndim != 1 or ids.dtype.kind not in "iu" or (np.diff(ids.astype(np.int64)) <= 0).any():
        raise ValueError("Expected sorted unique native gap IDs")
    if not len(ids) or ids[0] < 0 or ids[-1] >= len(faces):
        raise ValueError("Expected current native gap IDs")
    vertices = np.asarray(vertices, dtype=float)
    faces, labels = np.asarray(faces), np.asarray(labels)
    own, other, start, end, _ = _named_contacts(vertices, faces, labels, np.isin(labels, competing), ids)
    source = labels[other]
    local = np.searchsorted(ids, own)
    lengths = np.linalg.norm(vertices[start] - vertices[end], axis=1)
    area, a, b, angle = _fold_graph(vertices, faces, ids)
    total = area.sum()
    maximum_shared = 0.0
    stable_partitions = []
    for threshold in _FOLD_SCALES:
        cross = angle <= threshold
        _, components = _components(len(ids), a[cross], b[cross])
        count = int(components.max()) + 1
        areas = np.bincount(components, weights=area, minlength=count)
        support = np.vstack(
            [
                np.bincount(components[local[source == key]], weights=lengths[source == key], minlength=count)
                for key in competing
            ]
        )
        shared = (support > 0).sum(axis=0) > 1
        maximum_shared = max(maximum_shared, float(areas[shared].sum() / total) if total else 0.0)
        top = support.argmax(axis=1)
        owned = support[np.arange(len(top)), top]
        # Each competitor needs its own positive-area side of the fold and
        # at least 70% of its actual native boundary supported on that side.
        if (
            not total
            or len(np.unique(top)) != len(competing)
            or np.any(owned <= 0)
            or np.any(owned < 0.70 * support.sum(axis=1))
            or np.any(areas[top] < 0.12 * total)
            or areas[top].sum() < 0.85 * total
            or np.any(support[:, top].sum(axis=0) - owned > 0.20 * owned)
        ):
            continue
        stable_partitions.append((threshold, components, top))
    stable = len(stable_partitions) == len(_FOLD_SCALES)
    if stable:
        _, first, start = stable_partitions[0]
        _, last, end = stable_partitions[-1]
        for old, new in zip(start, end, strict=True):
            left, right = first == old, last == new
            if area[left & right].sum() < 0.85 * area[left | right].sum():
                stable = False
                break
    return {
        "status": "checked",
        "separatesContinuousSupport": stable,
        "testedDegrees": list(_FOLD_SCALES),
        "maxSharedComponentAreaFraction": round(maximum_shared, 5),
    }


def summarize_gap_competition(facts, *, vertices=None, faces=None, labels=None, ids=None):
    """Summarize native contacts for visual inspection without selecting a destination."""
    evidence, smooth = _continuity(facts["neighbors"])
    # Count substantial competing contact runs relative to both the strongest
    # continuous run and a characteristic length of the island.
    cutoff = max(0.33 * max(smooth.values(), default=0.0), 0.08 * np.sqrt(facts["area"]))
    competing = [key for key, length in smooth.items() if length >= cutoff]
    if len(competing) >= 2:
        assessment = "competing_continuous_support"
    elif competing:
        assessment = "one_continuous_support"
    else:
        assessment = "uncertain_contact"
    result = {
        "assessment": assessment,
        "continuousNeighborCount": len(competing),
        "continuousNeighbors": competing,
        "neighborContinuity": evidence,
        "continuityAngleDegrees": _CONTINUOUS_DEGREES,
    }
    geometry = (vertices, faces, labels, ids)
    if len(competing) >= 2 and all(value is not None for value in geometry):
        result["nativeFold"] = _separated_support(vertices, faces, labels, ids, competing)
    return result
