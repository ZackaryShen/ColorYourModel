"""Propose a seed-constrained selection bounded by native concave contact seams."""

from dataclasses import dataclass
from hashlib import sha256

import numpy as np
from cym_patch import native_edge_keys, native_manifold_edges
from cym_regions import _integer
from cym_snap import _binary_cut, _graph
from cym_surface import _block_outside_edges, _face_geometry
from scipy.sparse.csgraph import connected_components, dijkstra

_MAX_MESH_FACES = 3_000_000
_MAX_WINDOW_FACES = 200_000
_MAX_SEEDS = 128
_BLOCK = 65536
_VALLEY_ANGLE = 15.0
# A closed curve can still cross ordinary skin. Require most of each curve to follow valleys.
_MIN_VALLEY_LENGTH = 0.70
_MAX_UNSUPPORTED_RUN = 0.25
_MIN_STABLE_AREA = 0.80


@dataclass
class _Window:
    ids: np.ndarray
    area: np.ndarray
    centers: np.ndarray
    a: np.ndarray
    b: np.ndarray
    endpoints: np.ndarray
    lengths: np.ndarray
    valleys: np.ndarray
    rim: np.ndarray
    radius: float


def _ids(values, maximum, limit, field):
    if not hasattr(values, "__len__") or not 1 <= len(values) <= limit:
        raise ValueError(f"Expected 1 to {limit} {field}")
    ids = sorted({_integer(value, field) for value in values})
    if ids[0] < 0 or ids[-1] >= maximum:
        raise ValueError(f"{field} are outside the native range")
    return np.array(ids, dtype=np.intp)


def _seeds(observations, count):
    if not isinstance(observations, (list, tuple)) or not 2 <= len(observations) <= 4:
        raise ValueError("Use two to four independently verified views")
    views = []
    for row in observations:
        if not isinstance(row, dict) or row.keys() != {"positive", "negative"}:
            raise ValueError("Each view needs positive and negative native face IDs")
        views.append(
            tuple(
                _ids(row[key], count, _MAX_SEEDS, key)
                for key in ("positive", "negative")
            )
        )
    footprints = {(tuple(positive), tuple(negative)) for positive, negative in views}
    positive = np.unique(np.concatenate([row[0] for row in views]))
    negative = np.unique(np.concatenate([row[1] for row in views]))
    if len(footprints) != len(views) or min(len(positive), len(negative)) < 2:
        raise ValueError("Use different native evidence from the checked directions")
    if np.intersect1d(positive, negative).size:
        raise ValueError("Positive and negative seeds overlap")
    return views, positive, negative


def _window(vertices, faces, positive, negative):
    _, seed_area = _face_geometry(vertices, faces[np.r_[positive, negative]])
    if np.any(seed_area <= 0):
        raise ValueError("Seed faces must have positive area")
    points = vertices[faces[np.r_[positive, negative]]].astype(float).mean(axis=1)
    center = points[: len(positive)].mean(axis=0)
    reach = np.linalg.norm(points - center, axis=1)
    radius = max(1.65 * reach.max(), 2.8 * reach[: len(positive)].max())
    if radius <= 0:
        raise ValueError("The seeds have no spatial extent")

    inside = np.empty(len(faces), dtype=bool)
    distances = np.empty(len(faces), dtype=np.float32)
    for start in range(0, len(faces), _BLOCK):
        block = slice(start, start + _BLOCK)
        xyz = vertices[faces[block]].astype(float).mean(axis=1) - center
        distances[block] = np.linalg.norm(xyz / radius, axis=1)
        inside[block] = distances[block] < 1.0
    if np.count_nonzero(inside) > _MAX_WINDOW_FACES:
        raise ValueError("Contact window exceeds the local face budget")
    ids = np.flatnonzero(inside)
    own = faces[ids]
    normals, area2 = _face_geometry(vertices, own)
    a_slots, b_slots = native_manifold_edges(own)
    a, b = a_slots // 3, b_slots // 3
    start, end = own[b, b_slots % 3], own[b, (b_slots + 1) % 3]
    vectors = vertices[end].astype(float) - vertices[start]
    lengths = np.linalg.norm(vectors, axis=1)
    rotation = np.cross(normals[b], normals[a])
    cosine = np.einsum("ij,ij->i", normals[b], normals[a])
    valid = (
        (area2[a] > 0)
        & (area2[b] > 0)
        & (lengths > 0)
        & (cosine > np.cos(np.deg2rad(175.0)))
    )
    keys = native_edge_keys(start, end)
    valid &= ~_block_outside_edges(faces, inside, keys)
    angle = np.degrees(
        np.arctan2(np.linalg.norm(rotation[valid], axis=1), cosine[valid])
    )
    signed = np.copysign(angle, np.einsum("ij,ij->i", rotation[valid], vectors[valid]))
    return _Window(
        ids,
        area2 / 2,
        vertices[own].astype(float).mean(axis=1),
        a[valid],
        b[valid],
        np.column_stack((start[valid], end[valid])),
        lengths[valid],
        np.maximum(-signed, 0),
        distances[ids] > 0.91,
        float(radius),
    )


def _cut(window, positive, negative):
    # A crease is expensive to walk across and cheap to use as part of a frontier.
    a, b = window.a, window.b
    folds = np.minimum(window.valleys / 32.0, 1.0)
    step = np.linalg.norm(window.centers[a] - window.centers[b], axis=1)
    step = np.maximum(step, window.lengths * 0.1) * (1.0 + 3.0 * folds)
    graph = _graph(a, b, len(window.ids), step)
    front = dijkstra(graph, indices=positive, directed=False, min_only=True)
    back = dijkstra(graph, indices=negative, directed=False, min_only=True)
    owners = np.where(front < back, 1, 2).astype(np.uint8)
    hard = np.zeros(len(owners), dtype=np.uint8)
    seed_radius = window.radius * 0.055
    hard[(front <= seed_radius) & (front < back) & ~window.rim] = 1
    hard[((back <= seed_radius) & (back < front)) | window.rim] = 2
    hard[positive], hard[negative] = 1, 2
    confidence = np.zeros(len(owners))
    both = np.isfinite(front) & np.isfinite(back) & ((front + back) > 0)
    confidence[both] = abs(front[both] - back[both]) / (front[both] + back[both])
    prior = window.area / window.radius * confidence
    pair = window.lengths * (1.0 - 0.90 * folds)
    preferred = _binary_cut(a, b, pair, 12.0 * prior, owners, hard) == 1
    comparison = _binary_cut(a, b, pair, np.zeros_like(prior), owners, hard) == 1
    return preferred, comparison


def _boundaries(vertices, window, selected):
    frontier = np.flatnonzero(selected[window.a] != selected[window.b])
    parts = window.endpoints[frontier]
    nodes, inverse, degree = np.unique(parts, return_inverse=True, return_counts=True)
    if not len(nodes) or np.any(degree != 2):
        return []
    edges = inverse.reshape(-1, 2)
    count, component = connected_components(
        _graph(*edges.T, len(nodes)), directed=False
    )
    if not 1 <= count <= 2:
        return []
    loops = []
    for component_id in range(count):
        in_loop = component[edges[:, 0]] == component_id
        ids = frontier[in_loop]
        native_edges = window.endpoints[ids]
        xyz = vertices[native_edges].astype(float)
        weights = window.lengths[ids]
        length = weights.sum()
        supported = window.valleys[ids] >= _VALLEY_ANGLE
        weak_run = 0.0
        if not supported.all():
            _, weak = np.unique(edges[in_loop][~supported], return_inverse=True)
            weak_a, weak_b = weak.reshape(-1, 2).T
            _, runs = connected_components(
                _graph(weak_a, weak_b, int(weak.max()) + 1), directed=False
            )
            weak_run = (
                np.bincount(runs[weak_a], weights=weights[~supported]).max() / length
            )
        center = np.average(xyz.mean(axis=1), axis=0, weights=weights)
        samples = (xyz - center).reshape(-1, 3)
        _, singular, basis = np.linalg.svd(
            samples * np.repeat(np.sqrt(weights / length / 2), 2)[:, None],
            full_matrices=False,
        )
        keys = native_edge_keys(*native_edges.T)
        digest = sha256(np.sort(keys).astype("<u8", copy=False).tobytes()).hexdigest()
        a, b = window.a[ids], window.b[ids]
        inner = window.centers[np.where(selected[a], a, b)]
        outer = window.centers[np.where(selected[a], b, a)]
        normal = basis[-1]
        side = (inner - outer) @ normal
        if np.dot(weights, side) < 0:
            normal = -normal
            side = -side
        loops.append(
            {
                "edgeCount": len(ids),
                "edgeSha256": digest,
                "length": float(length),
                "centerWorld": center.tolist(),
                "normalWorld": normal.tolist(),
                "planeRms": float(singular[-1]),
                "planeSideAgreement": float(weights[side > 0].sum() / length),
                "concaveLengthFraction": float(weights[supported].sum() / length),
                "maxUnsupportedRunFraction": float(weak_run),
            }
        )
    return sorted(loops, key=lambda loop: -loop["length"])


def _closed_selection(window, selected):
    degree = np.bincount(np.r_[window.a, window.b], minlength=len(selected))
    if np.any(window.rim[selected]) or np.any(degree[selected] != 3):
        return False
    inside = selected[window.a] & selected[window.b]
    _, found = connected_components(
        _graph(window.a[inside], window.b[inside], len(selected)), directed=False
    )
    return len(np.unique(found[selected])) == 1


def _reject(reason, **evidence):
    return np.empty(0, dtype=np.uint32), dict(
        status="rejected", reason=reason, **evidence
    )


def propose_contact_seam(scene, observations, *, parents):
    """Return sorted native IDs and geometry evidence from two or more verified directions.

    Each observation holds positive and negative native face IDs. The caller checks the views
    and freshness. Parents restrict the result without changing which physical edges exist.
    """
    vertices, faces = scene.v, scene.f
    if len(faces) > _MAX_MESH_FACES:
        return _reject("mesh_budget")
    revision = scene.revision
    labels = scene.regions.labels.copy()
    try:
        views, positive, negative = _seeds(observations, len(faces))
        allowed = _ids(parents, 2**32, 4, "positive parent labels")
        if 0 in allowed or not np.isin(allowed, labels).all():
            return _reject("unknown_parent")
        if not np.isin(labels[positive], allowed).all():
            return _reject("positive_seed_outside_parents")
        window = _window(vertices, faces, positive, negative)
    except (TypeError, ValueError) as error:
        return _reject("invalid_scope", detail=str(error))
    stats = {
        "windowFaces": len(window.ids),
        "windowRadiusWorld": window.radius,
        "viewCount": len(views),
        "parents": allowed.tolist(),
    }
    if not len(window.a):
        return _reject("no_manifold_edges", **stats)
    fore = np.searchsorted(window.ids, positive)
    back = np.searchsorted(window.ids, negative)
    _, component = connected_components(
        _graph(window.a, window.b, len(window.ids)), directed=False
    )
    anchor = component[fore[0]]
    if np.any(component[fore] != anchor):
        return _reject("disconnected_positive_seeds", **stats)
    if any(
        np.all(component[np.searchsorted(window.ids, row[1])] != anchor)
        for row in views
    ):
        return _reject("missing_same_surface_negative", **stats)

    selected, comparison = _cut(window, fore, back)
    if (
        not selected[fore].all()
        or np.any(selected[back])
        or not _closed_selection(window, selected)
    ):
        return _reject("open_or_disconnected_selection", **stats)
    union = window.area[selected | comparison].sum()
    overlap = window.area[selected & comparison].sum()
    stats["stableAreaIoU"] = float(overlap / union) if union else 0.0
    if stats["stableAreaIoU"] < _MIN_STABLE_AREA:
        return _reject("unstable_under_prior_change", **stats)
    ids = window.ids[selected]
    outside = ~np.isin(labels[ids], allowed)
    if outside.any():
        return _reject(
            "crosses_unapproved_parent", outsideFaces=int(outside.sum()), **stats
        )
    loops = _boundaries(vertices, window, selected)
    stats["boundaries"] = loops
    if not loops or any(
        loop["edgeCount"] < 6
        or loop["concaveLengthFraction"] < _MIN_VALLEY_LENGTH
        or loop["maxUnsupportedRunFraction"] > _MAX_UNSUPPORTED_RUN
        for loop in loops
    ):
        return _reject("weak_or_incomplete_concave_frontier", **stats)
    if revision != scene.revision or not np.array_equal(labels, scene.regions.labels):
        return _reject("scene_changed", **stats)
    sources, counts = np.unique(labels[ids], return_counts=True)
    return ids.astype(np.uint32), dict(
        status="ready",
        method="native_concave_contact_seam",
        area=float(window.area[selected].sum()),
        faceCount=len(ids),
        sourceLabels=dict(zip(map(int, sources), map(int, counts), strict=True)),
        **stats,
    )
