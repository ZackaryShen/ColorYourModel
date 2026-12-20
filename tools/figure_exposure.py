"""Conservative enclosure checks on the original triangle mesh."""

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components


# After normalizing the mesh to unit span, keep geometry near a boundary.
_DISTANCE_TOL = 1e-10
_BARYCENTRIC_TOL = 1e-9
_RAYS = np.asarray([(1., .371, .643), (-.271, 1., .493), (.627, -.413, 1.)])


def _mesh_components(vertices, faces, degenerate):
    # Weld only coincident positions. A real gap, however small, stays open.
    _, vertex_ids = np.unique(vertices, axis=0, return_inverse=True)
    welded = vertex_ids.reshape(-1)[faces]
    starts = welded.ravel()
    ends = np.roll(welded, -1, axis=1).ravel()
    keys = np.minimum(starts, ends).astype(np.uint64) << 32
    keys |= np.maximum(starts, ends).astype(np.uint64)
    order = np.argsort(keys, kind="stable")
    ordered = keys[order]
    offsets = np.r_[0, np.flatnonzero(ordered[1:] != ordered[:-1]) + 1, len(order)]
    pairs = offsets[:-1][np.diff(offsets) == 2]
    a, b = order[pairs], order[pairs + 1]
    valid = (starts[a] != starts[b]) & (a // 3 != b // 3)
    a, b = a[valid], b[valid]
    graph = coo_matrix((np.ones(len(a), dtype=bool), (a // 3, b // 3)),
                       shape=(len(faces), len(faces))).tocsr()
    count, labels = connected_components(graph, directed=False)
    opposite = starts[a] == ends[b]
    closed_edges = np.zeros(len(order), dtype=bool)
    closed_edges[a[opposite]] = True
    closed_edges[b[opposite]] = True
    bad_faces = degenerate | ~closed_edges.reshape(-1, 3).all(axis=1)
    closed = np.ones(count, dtype=bool)
    closed[labels[bad_faces]] = False
    return labels, np.flatnonzero(closed)


def _triangles_touch_box(triangles, low, high):
    """Use separating axes after the broad-phase box test."""
    local = triangles - (low + high) * .5
    radius = (high - low) * .5 + _DISTANCE_TOL
    edges = np.roll(local, -1, axis=1) - local
    normals = np.cross(edges[:, 0], edges[:, 1])[:, None, :]
    side_axes = np.cross(edges[:, :, None, :], np.eye(3)).reshape(-1, 9, 3)
    axes = np.concatenate((normals, side_axes), axis=1)
    limit = np.abs(axes) @ radius
    projected = np.einsum("nac,nvc->nav", axes, local)
    separated = (projected.min(axis=2) > limit) | (projected.max(axis=2) < -limit)
    return (~separated.any(axis=1)).any()


class _TriangleTree:
    def __init__(self, low, high, ids):
        self.low, self.high = low[ids].min(axis=0), high[ids].max(axis=0)
        self.ids = ids
        self.children = ()
        if len(ids) > 24:
            cut = len(ids) // 2
            axis = np.argmax(self.high - self.low)
            ranking = np.argpartition(low[ids, axis] + high[ids, axis], cut)
            self.children = tuple(_TriangleTree(low, high, ids[part])
                                  for part in (ranking[:cut], ranking[cut:]))
            self.ids = None

    def touches(self, low, high, face_low, face_high, triangles):
        if np.any((self.high < low - _DISTANCE_TOL) | (self.low > high + _DISTANCE_TOL)):
            return False
        if self.children:
            return any(node.touches(low, high, face_low, face_high, triangles)
                       for node in self.children)
        ids = self.ids[((face_high[self.ids] >= low - _DISTANCE_TOL)
                        & (face_low[self.ids] <= high + _DISTANCE_TOL)).all(axis=1)]
        return bool(len(ids)) and _triangles_touch_box(triangles[ids], low, high)

    def ray_leaves(self, point, inverse):
        first = (self.low - _DISTANCE_TOL - point) * inverse
        last = (self.high + _DISTANCE_TOL - point) * inverse
        if np.maximum(first, last).min() < max(0, np.minimum(first, last).max()):
            return
        if self.children:
            for node in self.children:
                yield from node.ray_leaves(point, inverse)
        else:
            yield self.ids

    def encloses(self, point, triangles):
        votes = []
        for direction in _RAYS:
            leaves = list(self.ray_leaves(point, 1. / direction))
            if not leaves:
                return False
            a, b, c = triangles[np.concatenate(leaves)].transpose(1, 0, 2)
            ab, ac = b - a, c - a
            p = np.cross(direction, ac)
            det = np.einsum("ij,ij->i", ab, p)
            normal = np.cross(ab, ac)
            scale = np.linalg.norm(normal, axis=1)
            parallel = np.abs(det) <= _DISTANCE_TOL * scale
            rel = point - a
            plane = np.einsum("ij,ij->i", rel, normal)
            if np.any(parallel & (np.abs(plane) <= _DISTANCE_TOL * scale)):
                continue
            safe_det = np.where(parallel, 1., det)
            q = np.cross(rel, ab)
            u = np.einsum("ij,ij->i", rel, p) / safe_det
            v = (q @ direction) / safe_det
            t = np.einsum("ij,ij->i", ac, q) / safe_det
            margin = np.minimum(np.minimum(u, v), 1. - u - v)
            hit = ~parallel & (t > _DISTANCE_TOL) & (margin >= -_BARYCENTRIC_TOL)
            # A projected edge/vertex hit can be counted twice. Discard that ray.
            if np.any(hit & (margin <= _BARYCENTRIC_TOL)):
                continue
            votes.append(np.count_nonzero(hit) % 2)
        return len(votes) >= 2 and all(votes)


def _mark_enclosed(tree, ids, low, high, triangles, result):
    box_low, box_high = low[ids].min(axis=0), high[ids].max(axis=0)
    if not tree.touches(box_low, box_high, low, high, triangles):
        # A connected box disjoint from the closed boundary lies entirely on
        # one side. A single point classifies every face in it.
        if tree.encloses(triangles[ids[0]].mean(axis=0), triangles):
            result[ids] = False
    elif len(ids) > 1:
        cut = len(ids) // 2
        axis = np.argmax(box_high - box_low)
        order = np.argpartition(low[ids, axis] + high[ids, axis], cut)
        _mark_enclosed(tree, ids[order[:cut]], low, high, triangles, result)
        _mark_enclosed(tree, ids[order[cut:]], low, high, triangles, result)


def classify_exposed_faces(vertices, faces, *, selected=None):
    """Return a full-length face mask, False only for certified enclosed faces.

    selected is a boolean mask of faces to check. Every mesh face can be
    part of a boundary, including faces outside selected. Unselected faces
    remain True. Open occluders, uncertain contacts, and faces of a single
    connected shell remain paintable. This does not find cavities sealed by
    overlapping open pieces or classify visibility from individual cameras.
    """
    vertices = np.asarray(vertices, dtype=np.float64)
    faces = np.asarray(faces)
    if vertices.ndim != 2 or vertices.shape[1] != 3 or not np.isfinite(vertices).all():
        raise ValueError("vertices must be a finite Nx3 array")
    if faces.ndim != 2 or faces.shape[1] != 3 or faces.dtype.kind not in "iu":
        raise ValueError("faces must be an integer Nx3 array")
    if faces.size and (faces.min() < 0 or faces.max() >= len(vertices)):
        raise ValueError("face index out of range")
    result = np.ones(len(faces), dtype=bool)
    selected = result.copy() if selected is None else np.asarray(selected)
    if selected.shape != result.shape or selected.dtype != bool:
        raise ValueError("selected must be a boolean mask with one value per face")
    if not selected.any():
        return result
    # Keep unrelated unused vertices from changing the geometry tolerance.
    used = vertices[faces.ravel()]
    origin = used.min(axis=0)
    span = (used.max(axis=0) - origin).max()
    if span == 0:
        return result
    triangles = ((used - origin) / span).reshape((-1, 3, 3))
    a, b, c = triangles.transpose(1, 0, 2)
    degenerate = np.linalg.norm(np.cross(b - a, c - a), axis=1) <= _DISTANCE_TOL ** 2
    labels, closed = _mesh_components(vertices, faces, degenerate)
    if not len(closed):
        return result
    low, high = triangles.min(axis=1), triangles.max(axis=1)
    selected_ids = np.flatnonzero(selected & ~degenerate)
    grouped = np.argsort(labels, kind="stable")
    counts = np.bincount(labels)
    offsets = np.r_[0, counts.cumsum()]
    for component in closed[np.argsort(-counts[closed], kind="stable")]:
        ids = grouped[offsets[component]:offsets[component + 1]]
        outside = selected_ids[(labels[selected_ids] != component) & result[selected_ids]]
        box_low, box_high = low[ids].min(axis=0), high[ids].max(axis=0)
        candidates = outside[((low[outside] > box_low + _DISTANCE_TOL)
                              & (high[outside] < box_high - _DISTANCE_TOL)).all(axis=1)]
        if len(candidates):
            _mark_enclosed(_TriangleTree(low, high, ids), candidates, low, high, triangles, result)
    return result


def paintable_sets(output, v, f, selections):
    """Export visible-surface candidates without changing anatomical node IDs."""
    import json

    if not selections:
        return {}
    scope = np.zeros(len(f), dtype=bool)
    for ids in selections.values():
        scope[ids] = True
    exterior = classify_exposed_faces(v, f, selected=scope)
    results = {}
    for name, ids in selections.items():
        keep = ids[exterior[ids]]
        filename = f'paintable-{name}.json' if len(keep) else None
        if filename:
            (output / filename).write_text(json.dumps(keep.tolist()))
        results[name] = dict(faces=filename, count=len(keep), enclosed=len(ids)-len(keep))
    return results
