"""Native connected residual components and their named boundary evidence."""

from itertools import product
from types import SimpleNamespace

import numpy as np
from cym_islands import _islands
from cym_panel_geometry import _components, _inputs
from cym_patch import native_edge_keys
from cym_regions import _FACE_BLOCK_SIZE, _integer, _label
from cym_surface import _face_geometry
from cym_views import _camera

_MAX_FACES = 2_000_000
_FOLD_BINS = (0, 10, 25, 45, 70, 110, 180)
_CORNERS = np.array(list(product((0, 1), repeat=3)), dtype=bool)


def _boundary_edges(faces, ids, named_vertices):
    triangles = faces[ids]
    hits = named_vertices[triangles]
    selected = np.flatnonzero(hits & hits[:, [1, 2, 0]])
    if not len(selected):
        empty = np.empty(0, dtype=np.intp)
        return np.empty(0, dtype=np.uint64), empty, empty, empty
    start = triangles.ravel()[selected]
    end = triangles[selected // 3, (selected + 1) % 3]
    keys = native_edge_keys(start, end)
    order = np.argsort(keys)
    sorted_keys = keys[order]
    different = np.r_[True, sorted_keys[1:] != sorted_keys[:-1], True]
    slots = order[different[:-1] & different[1:]]
    slots = slots[start[slots] != end[slots]]
    return keys[slots], ids[selected[slots] // 3], start[slots], end[slots]


def _named_contacts(v, f, labels, named_mask, ids):
    """Certify global incidence only for selected boundary edges."""
    empty = np.empty(0, dtype=np.intp)
    if not named_mask.any():
        return empty, empty, empty, empty, np.empty((0, 3))
    # A named counterpart must use both endpoints of the native edge.
    named_vertices = np.zeros(len(v), dtype=bool)
    named_vertices[f[named_mask]] = True
    keys, own, start, end = _boundary_edges(f, ids, named_vertices)
    if not len(keys):
        return empty, empty, empty, empty, np.empty((0, 3))

    endpoints = np.zeros(len(v), dtype=bool)
    endpoints[start] = endpoints[end] = True
    incidence = np.zeros(len(keys), dtype=np.intp)
    others = np.full(len(keys), -1, dtype=np.intp)
    for offset in range(0, len(f), _FACE_BLOCK_SIZE):
        block = f[offset:offset + _FACE_BLOCK_SIZE]
        hits = endpoints[block]
        possible, edge = np.nonzero(hits & hits[:, [1, 2, 0]])
        a, b = block[possible, edge], block[possible, (edge + 1) % 3]
        observed = native_edge_keys(a, b)
        slot = np.searchsorted(keys, observed)
        in_range = slot < len(keys)
        slot, a, b, possible, observed = (
            data[in_range] for data in (slot, a, b, possible, observed)
        )
        matched = keys[slot] == observed
        slot, a, b, face = slot[matched], a[matched], b[matched], possible[matched] + offset
        np.add.at(incidence, slot, 1)
        opposite = ((a == end[slot]) & (b == start[slot]) & (face != own[slot])
                    & named_mask[face])
        others[slot[opposite]] = face[opposite]

    take = np.flatnonzero((incidence == 2) & (others >= 0))
    normal, area2 = _face_geometry(v, f[others[take]])
    positive = area2 > 0
    take = take[positive]
    return own[take], others[take], start[take], end[take], normal[positive]


def _contact_evidence(v, labels, ids, normals, contacts):
    own, other, start, end, other_normal = contacts
    if not len(own):
        return {}
    own_normal = normals[np.searchsorted(ids, own)]
    cosine = np.einsum("ij,ij->i", own_normal, other_normal)
    angle = np.rad2deg(np.arccos(np.clip(cosine, -1, 1)))
    length = np.hypot.reduce(v[end] - v[start], axis=1)
    neighbors = {}
    contact_labels = labels[other]
    order = np.argsort(contact_labels, kind="stable")
    grouped_labels = contact_labels[order]
    breaks = np.flatnonzero(grouped_labels[1:] != grouped_labels[:-1]) + 1
    for take in np.split(order, breaks):
        label = contact_labels[take[0]]
        lengths = length[take]
        endpoints, inverse = np.unique(
            np.column_stack((start[take], end[take])), return_inverse=True
        )
        local = inverse.reshape(-1, 2)
        count, runs = _components(len(endpoints), local[:, 0], local[:, 1])
        run_lengths = np.bincount(runs[local[:, 0]], weights=lengths)
        total = float(run_lengths.sum())
        longest = float(run_lengths.max())
        histogram = {
            "boundsDegrees": list(_FOLD_BINS),
            "edgeCounts": np.histogram(angle[take], _FOLD_BINS)[0].tolist(),
            "lengthWorld": np.histogram(angle[take], _FOLD_BINS, weights=lengths)[0].tolist(),
        }
        neighbors[int(label)] = {
            "sharedEdges": len(take), "candidateFaces": len(np.unique(own[take])),
            "neighborFaces": len(np.unique(other[take])), "lengthWorld": total,
            "contactRuns": int(count), "dominantRunFraction": longest / total,
            "foldAngleHistogram": histogram,
        }
    return neighbors


def _suggest_views(triangles, normals, weights, center, extremes, model_center):
    mean_normal = weights @ normals
    coherence = np.linalg.norm(mean_normal)
    away = center - model_center
    if coherence >= .15:
        direction = mean_normal / coherence
    else:
        moment = normals.T @ (weights[:, None] * normals)
        direction = np.linalg.eigh(moment)[1][:, -1]
        if direction @ away < 0:
            direction = -direction

    # The tilted pair gives distinct lines of sight into the same neighborhood.
    reference = np.eye(3)[np.argmin(np.abs(direction))]
    side = np.cross(direction, reference)
    side /= np.linalg.norm(side)
    tilt = np.tan(np.deg2rad(34))
    directions = [direction, direction + tilt * side, direction - tilt * side]
    if coherence < .15:
        directions.append(-direction)

    bounds = np.stack((triangles.min(axis=(0, 1)), triangles.max(axis=(0, 1))))
    corners = np.where(_CORNERS, bounds[1], bounds[0]) - center
    views = []
    for ray in directions:
        azimuth = float(np.rad2deg(np.arctan2(ray[0], -ray[1])) % 360)
        elevation = float(np.rad2deg(np.arctan2(ray[2], np.hypot(*ray[:2]))))
        screen = _camera(azimuth, elevation)[:2]
        radius = float(np.max(np.abs(corners @ screen.T)))
        # True projected extent is at least the extent of these six mesh vertices.
        span = float(np.ptp(extremes @ screen.T, axis=0).max())
        zoom = min(6., .38 * span / radius) if radius and span else 1.
        views.append({"azimuth": azimuth, "elevation": elevation, "zoom": zoom, "focus": center.tolist()})
    return views, {"method": "surface-normal", "normalCoherence": float(coherence), "occlusionTested": False}


def propose_gap_components(v, f, labels, *, named, limit=8):
    """Return single residual islands in area order, with sorted native IDs.

    Named keys are label IDs. Seam and camera facts support review without
    selecting a destination or asserting visibility through the surrounding mesh.
    """
    limit = _integer(limit, "limit")
    if not 1 <= limit <= 30:
        raise ValueError("Limit must be in [1, 30]")
    named_ids = {_label(value) for value in named} - {0}
    v, f, labels, _ = _inputs(v, f, labels, None)
    if len(f) > _MAX_FACES:
        return [], {"status": "native_face_budget", "candidates": 0, "nativeFaces": len(f)}
    named_mask = np.isin(labels, np.array(list(named_ids), dtype=np.uint32))
    residue = (labels > 0) & ~named_mask
    stats = {"status": "ok", "candidates": 0, "nativeFaces": len(f),
                 "residualFaces": int(residue.sum()), "positiveComponents": 0}
    if not residue.any():
        return [], stats

    native_ids = np.flatnonzero(residue).astype(np.uint32)
    regions = SimpleNamespace(_vertices=v, _faces=f, labels=labels)
    _, components, _, areas, owners = _islands(regions, residue)
    low, high = v.argmin(axis=0), v.argmax(axis=0)
    axes = np.arange(3)
    bounds = v[low, axes], v[high, axes]
    scale = float(np.max(bounds[1] - bounds[0]))
    # Screen out dust at one ten-millionth of model extent squared or
    # one ten-thousandth of the largest residual component's surface area.
    minimum_area = max((scale * np.sqrt(1e-7)) ** 2, float(areas.max()) * 1e-4)
    positive = int(np.count_nonzero(areas > 0))
    eligible = np.flatnonzero(areas > minimum_area)
    selected = eligible[np.argsort(-areas[eligible], kind="stable")[:limit]]
    stats.update(positiveComponents=positive, eligibleComponents=len(eligible),
                 dustComponents=positive - len(eligible), minimumArea=minimum_area)
    if not len(selected):
        return [], stats

    slots = np.full(len(areas), -1, dtype=np.intp)
    slots[selected] = np.arange(len(selected))
    face_slots = slots[components]
    retained = face_slots >= 0
    by_component = np.argsort(face_slots[retained], kind="stable")
    grouped = native_ids[retained][by_component]
    offsets = np.r_[0, np.cumsum(np.bincount(face_slots[retained]))]

    own, other, start, end, other_normal = _named_contacts(v, f, labels, named_mask, grouped)
    contact_slots = face_slots[np.searchsorted(native_ids, own)]

    extremes = v[np.r_[low, high]]
    model_center = bounds[0] + (bounds[1] - bounds[0]) / 2
    rows = []
    for slot, component in enumerate(selected):
        ids = grouped[offsets[slot]:offsets[slot + 1]]
        triangles = v[f[ids]]
        normals, area2 = _face_geometry(v, f[ids])
        weights = area2 / area2.sum()
        center = weights @ triangles.mean(axis=1)
        views, camera_evidence = _suggest_views(triangles, normals, weights, center, extremes,
                                                model_center)
        take = contact_slots == slot
        contacts = tuple(data[take] for data in (own, other, start, end, other_normal))
        rows.append((ids, {
            "parent": int(owners[component]), "firstFace": int(ids[0]), "faceCount": len(ids),
            "centerWorld": center.tolist(), "area": float(areas[component]),
            "neighbors": _contact_evidence(v, labels, ids, normals, contacts),
            "suggestedViews": views, "cameraEvidence": camera_evidence,
        }))
    stats["candidates"] = len(rows)
    return rows, stats
