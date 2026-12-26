"""Recover isolated native triangles enclosed by one detail selection."""

import itertools
from operator import index

import numpy as np
from cym_patch import native_manifold_edges

_SCAN_FACES = 100_000
# Normal continuity for flat fittings and gently curved details, in degrees.
_MAX_HINGE = {True: 8.0, False: 24.0}
_MAX_NEIGHBOR_SPREAD = {True: 12.0, False: 32.0}
# Equilateral quality is 1. Compare area with the immediate tessellation.
_MIN_QUALITY = 0.18
_MIN_AREA_RATIO = 0.25
_MAX_AREA_RATIO = 3.0


def _incident_faces(faces, selected_vertices):
    blocks = []
    for first in range(0, len(faces), _SCAN_FACES):
        block = faces[first : first + _SCAN_FACES]
        blocks.append(first + np.flatnonzero(selected_vertices[block].any(axis=1)))
    return np.concatenate(blocks)


def _geometry_ok(vertices, quad, flat):
    triangles = vertices[quad].astype(np.float64)
    sides = np.roll(triangles, -1, axis=2) - triangles
    area_vectors = np.cross(sides[:, :, 0], -sides[:, :, 2])
    area2 = np.linalg.norm(area_vectors, axis=2)
    good = np.isfinite(area2).all(axis=1) & (area2 > 0).all(axis=1)
    normals = np.divide(
        area_vectors,
        area2[:, :, None],
        out=np.zeros_like(area_vectors),
        where=np.isfinite(area2[:, :, None]) & (area2[:, :, None] > 0),
    )
    quality = 2 * np.sqrt(3.0) * area2[:, 0] / np.square(sides[:, 0]).sum(axis=(1, 2))
    surrounding_area = np.median(area2[:, 1:], axis=1)
    hinge = np.einsum("ni,nji->nj", normals[:, 0], normals[:, 1:])
    neighbor_pairs = np.sum(normals[:, 1:] * normals[:, [2, 3, 1]], axis=2)
    return (
        good
        & (quality >= _MIN_QUALITY)
        & (area2[:, 0] >= _MIN_AREA_RATIO * surrounding_area)
        & (area2[:, 0] <= _MAX_AREA_RATIO * surrounding_area)
        & (hinge >= np.cos(np.deg2rad(_MAX_HINGE[flat]))).all(axis=1)
        & (neighbor_pairs >= np.cos(np.deg2rad(_MAX_NEIGHBOR_SPREAD[flat]))).all(axis=1)
    )


def _clean_vertex_fans(faces, checked):
    # Each incident triangle becomes a directed edge in the link of the vertex.
    marked = np.isin(faces.ravel(), checked)
    slots = np.flatnonzero(marked)
    vertex_ids = faces.ravel()[slots]
    order = np.argsort(vertex_ids, kind="stable")
    slots, vertex_ids = slots[order], vertex_ids[order]
    cuts = np.r_[0, np.flatnonzero(vertex_ids[1:] != vertex_ids[:-1]) + 1, len(slots)]
    clean = set()
    for first, stop in itertools.pairwise(cuts):
        face_id, corner = np.divmod(slots[first:stop], 3)
        a = faces[face_id, (corner + 1) % 3].tolist()
        b = faces[face_id, (corner + 2) % 3].tolist()
        edge = dict(zip(a, b, strict=True))
        incoming = set(b)
        if len(edge) != len(a) or len(incoming) != len(b) or any(x == y for x, y in edge.items()):
            continue
        tips = edge.keys() - incoming
        if len(tips) > 1:
            continue
        current = next(iter(tips)) if tips else a[0]
        walked = set()
        while current in edge and current not in walked:
            walked.add(current)
            current = edge[current]
        if len(walked) == len(edge):
            clean.add(int(vertex_ids[first]))
    return clean


def _aliased_vertices(vertices, checked):
    # Coincident vertices with different native IDs can hide a second surface.
    by_xyz = {}
    aliased = set()
    for vertex_id in checked.tolist():
        xyz = tuple(vertices[vertex_id])
        old = by_xyz.setdefault(xyz, vertex_id)
        if old != vertex_id:
            aliased.update((old, vertex_id))
    levels = [np.unique(vertices[checked, axis]) for axis in range(3)]
    initial, *rest = sorted(range(3), key=lambda axis: len(levels[axis]))
    for first in range(0, len(vertices), _SCAN_FACES):
        block = vertices[first : first + _SCAN_FACES]
        possible = np.flatnonzero(np.isin(block[:, initial], levels[initial]))
        for axis in rest:
            possible = possible[np.isin(block[possible, axis], levels[axis])]
        for offset in possible:
            known = by_xyz.get(tuple(block[offset]))
            if known is not None and known != first + offset:
                aliased.add(known)
    return aliased


def enclosed_detail_faces(vertices, faces, labels, parent, ids, *, flat=False):
    """Return sorted uint32 additions to a native detail, without modifying inputs.

    Use original labels, where all selected faces still belong to parent.
    Only one triangle at a time can be proposed across the existing border.
    """
    vertices, faces, labels = map(np.asarray, (vertices, faces, labels))
    selected = np.asarray(ids)
    if vertices.ndim != 2 or vertices.shape[1] != 3 or vertices.dtype.kind not in "fiu":
        raise ValueError("Expected native world-space XYZ coordinates")
    max_index = np.iinfo(np.uint32).max
    if (
        faces.ndim != 2
        or faces.shape[1] != 3
        or faces.dtype.kind not in "iu"
        or len(faces) > max_index
        or len(vertices) > max_index
        or (faces.size and (faces.min() < 0 or faces.max() >= len(vertices)))
    ):
        raise ValueError("Expected valid native triangle indices")
    if labels.shape != (len(faces),) or labels.dtype.kind not in "iu":
        raise ValueError("Expected one integer label per native face")
    if selected.ndim != 1 or (
        selected.size
        and (selected.dtype.kind not in "iu" or selected.min() < 0 or selected.max() >= len(faces))
    ):
        raise ValueError("Expected valid native selection indices")
    parent = index(parent)
    if len(selected) and not np.all(labels[selected] == parent):
        raise ValueError("Selected native faces must belong to the supplied parent")
    if len(selected) < 3:
        return np.empty(0, dtype=np.uint32)

    selection = np.zeros(len(faces), dtype=bool)
    selection[selected] = True
    selected_vertices = np.zeros(len(vertices), dtype=bool)
    selected_vertices[faces[selected]] = True
    incident = _incident_faces(faces, selected_vertices)
    local = faces[incident]
    a, b = native_manifold_edges(local)
    neighbors = np.full(local.size, -1, dtype=np.intp)
    neighbors[a] = b // 3
    neighbors[b] = a // 3
    neighbors = neighbors.reshape(-1, 3)
    is_selected = selection[incident]
    candidate = np.flatnonzero(
        ~is_selected & (labels[incident] == parent) & ((neighbors >= 0) & is_selected[neighbors]).all(axis=1)
    )
    other = neighbors[candidate]
    distinct = (other[:, 0] != other[:, 1]) & (other[:, 1] != other[:, 2]) & (other[:, 0] != other[:, 2])
    candidate = candidate[distinct]
    quad = np.column_stack((candidate, neighbors[candidate]))
    with np.errstate(over="ignore", divide="ignore", invalid="ignore"):
        ok = _geometry_ok(vertices, local[quad], flat)
    candidate = candidate[ok]
    if not len(candidate):
        return np.empty(0, dtype=np.uint32)
    checked = np.unique(local[candidate])
    clean = _clean_vertex_fans(local, checked) - _aliased_vertices(vertices, checked)
    keep = np.isin(local[candidate], list(clean)).all(axis=1)
    return incident[candidate[keep]].astype(np.uint32)
