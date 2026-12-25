"""Trace one steep side of a visible groove on the original surface."""

import numpy as np
from scipy.sparse.csgraph import connected_components, dijkstra
from scipy.spatial import cKDTree

from cym_folds import _folds, _marks, _topology
from cym_regions import _label
from cym_snap import _graph
from cym_surface import _face_geometry
from cym_views import SIZE


def _guide(path, side):
    path = np.asarray(path)
    side = np.asarray(side)
    if (path.ndim != 2 or path.shape[1] != 2 or not 2 <= len(path) <= 32
            or side.shape != (2,) or any(x.dtype.kind not in 'iu' or x.min() < 0 or x.max() >= SIZE
                                         for x in (path, side))):
        raise ValueError('Trace a path of 2-32 pixels and mark the desired side')
    path = path.astype(float)
    lengths = np.linalg.norm(np.diff(path, axis=0), axis=1)
    arc = np.r_[0., lengths.cumsum()]
    if lengths.min() < 1 or not 30 <= arc[-1] <= 2000:
        raise ValueError('Use a distinct 30-2000 pixel path in a close-up')
    # Equal screen spacing avoids weighting a densely clicked end more heavily.
    sample = np.linspace(0, arc[-1], int(arc[-1] // 2) + 1)
    points = np.column_stack([np.interp(sample, arc, row) for row in path.T])
    normal = np.gradient(points, axis=0)[:, ::-1] * [-1, 1]
    step = np.linalg.norm(normal, axis=1)
    if step.min() < .5:
        raise ValueError('Trace the fold once without doubling back')
    normal /= step[:, None]
    tree = cKDTree(points)
    _, nearest = tree.query(side)
    offset = normal[nearest] @ (side - points[nearest])
    if abs(offset) < 3:
        raise ValueError('Mark the desired wall at least three pixels off the guide')
    return points, normal * np.sign(offset), tree, float(arc[-1])


def _anchors(scene, frame, view_id, parent, points, tolerance, normal, side):
    labels = scene.regions.labels
    a, b, angle, virtual = _folds(scene, scene.views.visible_faces(view_id))
    keep = (angle < 0) & (labels[a // 3] == parent) & (labels[b // 3] == parent)
    if not keep.any():
        return None
    a, b = a[keep], b[keep]
    pixels, edge, _ = _marks(scene, frame, a, b, virtual[keep])
    if not len(pixels):
        return None
    y, x = np.divmod(pixels, SIZE)
    positions = np.column_stack((x, y)) + .5
    d, nearest = cKDTree(positions).query(points)
    match = d <= tolerance
    # A few incidental folds crossing the guide cannot establish a crease.
    if np.count_nonzero(match) <= len(points) / 2:
        return None
    # A loose trace may lie across the click from the actual crease.
    # Resolve direction against the visible valley rather than crossing it.
    guide = np.flatnonzero(match)
    aligned = positions[nearest[match]]
    pivot = int(np.argmin(np.linalg.norm(aligned - side, axis=1)))
    if normal[guide[pivot]] @ (side - aligned[pivot]) <= 0:
        return None
    touched = edge[nearest[match]]
    return np.column_stack((a[touched], b[touched])) // 3


def _wall(scene, frame, parent, hits, points, normal, tree, span, tolerance, visible):
    # Stay on this label even when another surface projects close to the guide.
    faces = np.flatnonzero(scene.regions.labels == parent)
    index = np.full(len(scene.f), -1, np.intp)
    index[faces] = np.arange(len(faces))
    a, b, _ = _topology(scene)
    i, j = index[a // 3], index[b // 3]
    joined = (i >= 0) & (j >= 0)
    i, j = i[joined], j[joined]
    centers = scene.regions._geometry()[0][faces]
    step = np.linalg.norm(centers[i] - centers[j], axis=1)
    # Bound the search to a thin stroke on the surface even under foreshortening.
    radius = np.clip(span / 5, 20, SIZE / 8)
    depth = dijkstra(_graph(i, j, len(faces), step), indices=np.unique(index[hits]),
                     directed=False, limit=radius / frame.scale, min_only=True)
    local = np.flatnonzero(np.isfinite(depth))
    xyz = (centers[local] - frame.origin) @ frame.basis.T * frame.scale
    xy = xyz[:, :2] + SIZE / 2
    dist, nearest = tree.query(xy)
    offset = xy - points[nearest]
    sides = normal[nearest]
    across = np.einsum('ij,ij->i', offset, sides)
    end = (nearest == 0) | (nearest == len(points) - 1)
    along = np.abs(offset[:, 0] * sides[:, 1] - offset[:, 1] * sides[:, 0])

    normals, area2 = _face_geometry(scene.v, scene.f[faces[local]])
    normals = normals @ frame.basis.T
    # Beyond 45 degrees the normal points more across the fold than at the
    # camera. The other steep wall has the opposite sign.
    incline = -np.einsum('ij,ij->i', normals[:, :2], sides)
    accepted = ((area2 > 0) & (normals[:, 2] > 0) & (incline > normals[:, 2])
                & (across >= -tolerance) & (dist <= max(tolerance, radius / 2))
                & (~end | (along <= tolerance / 2)))
    wall = np.zeros(len(faces), bool)
    wall[local[accepted]] = visible[faces[local[accepted]]]
    if not wall.any():
        return []
    inside = wall[i] & wall[j]
    _, parts = connected_components(_graph(i[inside], j[inside], len(faces)), directed=False)
    # Require the connected wall to run along the traced valley. The steepest
    # part can start just past a row of shallow bevel triangles.
    close = np.isfinite(depth) & (depth <= tolerance / frame.scale)
    # Vote by guide samples, not triangle count or surface area.
    rank = np.flatnonzero(wall & close)
    if not len(rank):
        return []
    xy = ((centers[rank] - frame.origin) @ frame.basis.T)[:, :2] * frame.scale + SIZE / 2
    distance, nearest = cKDTree(xy).query(points)
    votes = parts[rank[nearest[distance <= tolerance]]]
    if not len(votes):
        return []
    winner = np.argmax(np.bincount(votes))
    if np.sum(votes == winner) <= len(points) / 2:
        return []
    result = faces[wall & (parts == winner)]
    return result.tolist() if len(result) < len(faces) else []


def propose_groove(scene, view_id, parent, path, side, *, corroborating=()):
    """Use an unfiltered camera to locate a valley, returning native faces only."""
    parent = _label(parent)
    meta = scene.frames.get(view_id)
    if not meta or meta['filtered'] or meta['revision'] != scene.revision or parent not in scene.names:
        raise ValueError('Use a named parent and a current unfiltered close-up')
    points, normal, tree, span = _guide(path, side)
    # Permit small drawing errors, never more than ~2% of the full view.
    tolerance = float(np.clip(span / 20, 5, 16))
    frame, _ = scene.views._get_frame(view_id)
    hits = _anchors(scene, frame, view_id, parent, points, tolerance, normal, side)
    stats = dict(guideLength=span, sampled=len(points), supported=0 if hits is None else len(hits))
    if hits is None:
        return [], dict(stats, selectedFaces=0, reason='missing_valley')
    visible = np.zeros(len(scene.f), bool)
    for id_ in [view_id, *corroborating]:
        view = scene.frames.get(id_)
        if not view or view['filtered'] or view['revision'] != scene.revision:
            raise ValueError('Use current unfiltered close-ups')
        visible[scene.views.visible_faces(id_)] = True
    faces = _wall(scene, frame, parent, hits, points, normal, tree, span, tolerance, visible)
    return faces, dict(stats, selectedFaces=len(faces), reason='supported' if faces else 'no_continuous_wall')
