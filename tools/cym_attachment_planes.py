"""Find a bounded parent surface attached to a named native cavity."""

from hashlib import sha256

import numpy as np
from cym_patch import native_edge_keys, native_manifold_edges
from cym_regions import _label
from cym_surface import _face_geometry
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

_MAX_CAVITY_FACES = 170_000
_MAX_RESULT_FACES = 100_000
_MAX_DEPTH = 2
_MIN_CLOSURE = 0.80
_MIN_STABILITY = 0.45


def _graph(a, b, size, weights=None):
    if weights is None:
        weights = np.ones(len(a), np.uint8)
    return coo_matrix((weights, (a, b)), shape=(size, size)).tocsr()


def _boundary(vertices, faces, labels, cavity, parent):
    cavity_ids = np.flatnonzero(labels == cavity)
    if len(cavity_ids) < 6 or len(cavity_ids) > _MAX_CAVITY_FACES:
        return None, "cavity_scope"
    slots_a, slots_b = native_manifold_edges(faces)
    left, right = slots_a // 3, slots_b // 3
    crossing = ((labels[left] == cavity) & (labels[right] == parent)) | (
        (labels[right] == cavity) & (labels[left] == parent)
    )
    if not crossing.any():
        return None, "no_cavity_parent_contact"
    edge_slots = np.flatnonzero(crossing)
    left, right = left[edge_slots], right[edge_slots]
    parent_faces = np.where(labels[left] == parent, left, right)
    cavity_faces = np.where(labels[left] == cavity, left, right)
    side = slots_a[edge_slots] % 3
    start = faces[left, side]
    end = faces[left, (side + 1) % 3]
    lengths = np.linalg.norm(vertices[end].astype(float) - vertices[start], axis=1)
    good = lengths > 0
    if good.sum() < 6:
        return None, "short_cavity_parent_contact"
    edge = np.column_stack((start[good], end[good]))
    nodes, inverse, degree = np.unique(edge, return_inverse=True, return_counts=True)
    links = inverse.reshape(-1, 2)
    count, components = connected_components(
        _graph(*links.T, len(nodes)), directed=False
    )
    masses = np.bincount(
        components[links[:, 0]], weights=lengths[good], minlength=count
    )
    main = int(masses.argmax())
    keep = components[links[:, 0]] == main
    edge = edge[keep]
    parent_faces, cavity_faces, lengths = (
        parent_faces[good][keep],
        cavity_faces[good][keep],
        lengths[good][keep],
    )
    closure = float(lengths.sum() / lengths[good].sum())
    main_degree = degree[components == main]
    if closure < _MIN_CLOSURE or np.count_nonzero(main_degree != 2) > max(
        2, 0.02 * len(main_degree)
    ):
        return None, "open_attachment_boundary"
    digest = sha256(
        np.sort(native_edge_keys(*edge.T)).astype("<u8").tobytes()
    ).hexdigest()
    return {
        "edge": edge,
        "parentFaces": parent_faces,
        "cavityFaces": cavity_faces,
        "lengths": lengths,
        "closure": closure,
        "perimeter": float(lengths.sum()),
        "digest": digest,
    }, None


def _grow(vertices, faces, labels, boundary, parent):
    parent_seed = np.unique(boundary["parentFaces"])
    normals, area2 = _face_geometry(vertices, faces[parent_seed])
    valid = area2 > 0
    if not valid.any():
        return None, "degenerate_parent_contact"
    normal = np.average(normals[valid], weights=area2[valid], axis=0)
    normal /= np.linalg.norm(normal)
    points = vertices[faces[parent_seed]].astype(float).mean(axis=1)
    center = np.average(points, weights=area2, axis=0)
    radius = max(boundary["perimeter"] / (2 * np.pi), np.sqrt(area2.sum()))
    parent_mask = labels == parent
    parent_ids = np.flatnonzero(parent_mask)
    if len(parent_ids) > _MAX_RESULT_FACES * 5:
        return None, "parent_scope"
    local = np.full(len(faces), -1, dtype=np.int32)
    local[parent_ids] = np.arange(len(parent_ids))
    local_seed = local[parent_seed]
    slots_a, slots_b = native_manifold_edges(faces[parent_ids])
    a, b = slots_a // 3, slots_b // 3
    same = (local[parent_ids[a]] >= 0) & (local[parent_ids[b]] >= 0)
    graph = _graph(
        local[parent_ids[a[same]]], local[parent_ids[b[same]]], len(parent_ids)
    )
    depth = np.full(len(parent_ids), np.inf)
    depth[np.unique(local_seed)] = 0
    frontier = list(np.unique(local_seed))
    while frontier:
        current = frontier.pop(0)
        if depth[current] >= _MAX_DEPTH:
            continue
        for nxt in graph[current].indices:
            if depth[nxt] == np.inf:
                depth[nxt] = depth[current] + 1
                frontier.append(int(nxt))
    centroids = vertices[faces[parent_ids]].astype(float).mean(axis=1)
    local_normals, local_area = _face_geometry(vertices, faces[parent_ids])
    normal_ok = local_normals @ normal >= np.cos(np.deg2rad(10))
    distance = np.abs((centroids - center) @ normal)
    radial = np.linalg.norm(
        centroids - center - ((centroids - center) @ normal)[:, None] * normal, axis=1
    )
    keep = (
        (depth <= _MAX_DEPTH)
        & normal_ok
        & (distance <= 0.25 * radius)
        & (radial <= 1.8 * radius)
        & (local_area > 0)
    )
    if not keep.any() or keep.sum() > _MAX_RESULT_FACES:
        return None, "flat_attachment_scope"
    # Keep only the seed-connected component after geometric pruning.
    a_keep = local[parent_ids[a[same]]]
    b_keep = local[parent_ids[b[same]]]
    graph_keep = _graph(
        a_keep[keep[a_keep] & keep[b_keep]],
        b_keep[keep[a_keep] & keep[b_keep]],
        len(parent_ids),
    )
    _, components = connected_components(graph_keep, directed=False)
    roots = np.unique(components[local_seed])
    keep &= np.isin(components, roots)
    selected = parent_ids[keep]
    stability = float(local_area[keep & (depth <= 1)].sum() / local_area[keep].sum())
    return {
        "ids": selected,
        "center": center,
        "normal": normal,
        "area": float(local_area[keep].sum()),
        "areaFraction": float(
            local_area[keep].sum() / local_area[parent_mask[parent_ids]].sum()
        ),
        "stability": stability,
        "radius": radius,
        "localArea": local_area,
        "keep": keep,
    }, None


def propose_attachment_planes(scene, cavity_ids, parent_ids, *, seed_views=None):
    """Return bounded parent faces bordering one or more native cavity labels."""
    cavities = np.unique(np.asarray([_label(x) for x in cavity_ids], dtype=np.uint32))
    parents = np.unique(np.asarray([_label(x) for x in parent_ids], dtype=np.uint32))
    if not len(cavities) or not len(parents) or 0 in cavities or 0 in parents:
        return [], {"status": "rejected", "reason": "empty_scope"}
    if seed_views is not None and not 2 <= len(seed_views) <= 4:
        return [], {"status": "rejected", "reason": "need_independent_views"}
    result, diagnostics = (
        [],
        {
            "status": "ok",
            "cavities": cavities.tolist(),
            "parents": parents.tolist(),
            "candidates": 0,
        },
    )
    labels = scene.regions.labels.copy()
    for cavity in cavities:
        for parent in parents:
            boundary, reason = _boundary(
                scene.v, scene.f, labels, int(cavity), int(parent)
            )
            if boundary is None:
                diagnostics.setdefault("rejections", []).append(
                    {"cavity": int(cavity), "parent": int(parent), "reason": reason}
                )
                continue
            growth, reason = _grow(scene.v, scene.f, labels, boundary, int(parent))
            if growth is None:
                diagnostics.setdefault("rejections", []).append(
                    {"cavity": int(cavity), "parent": int(parent), "reason": reason}
                )
                continue
            if growth["stability"] < _MIN_STABILITY:
                diagnostics.setdefault("rejections", []).append(
                    {
                        "cavity": int(cavity),
                        "parent": int(parent),
                        "reason": "unstable_plane",
                    }
                )
                continue
            ids = np.asarray(growth["ids"], dtype=np.uint32)
            facts = {
                "parent": int(parent),
                "cavity": int(cavity),
                "method": "native_cavity_attachment_plane",
                "faceCount": len(ids),
                "area": growth["area"],
                "areaFraction": growth["areaFraction"],
                "centerWorld": growth["center"].tolist(),
                "normalWorld": growth["normal"].tolist(),
                "stability": growth["stability"],
                "boundarySha256": boundary["digest"],
                "commonEdges": len(boundary["edge"]),
                "boundaryLength": boundary["perimeter"],
                "closure": boundary["closure"],
                "seedViews": seed_views or [],
            }
            result.append((np.sort(ids), facts))
    diagnostics["candidates"] = len(result)
    return result, diagnostics
