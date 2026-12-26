"""Use a measured OpenSCAD envelope to stop CYM growth across fused parts."""

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from cym_patch import native_manifold_edges
from cym_regions import _label
from cym_surface import _face_geometry


def contact_samples(scene, observations):
    """Resolve current pixels before edits invalidate the camera history."""
    if not 2 <= len(observations) <= 8:
        raise ValueError('Pick the target in 2-8 current views')
    directions, seeds = [], set()
    for view, pixels in observations.items():
        if view not in scene.frames or not 1 <= len(pixels) <= 16:
            raise ValueError('Need 1-16 pixels per current view')
        directions.append(scene.frames[view]['camera']['toward_camera'])
        for x, y in pixels:
            hit = scene.views.pick(view, x, y)
            if hit is None:
                raise ValueError('Target sample hit the background')
            seeds.add(hit['face'])
    # Same-direction zooms do not add depth evidence.
    axes = np.asarray(directions)
    if np.min(axes @ axes.T) >= .99999:
        raise ValueError('Rotate to another direction before sampling')
    return sorted(seeds)


def _inside(vertices, planes):
    # Test the entire native triangle, including long thin faces at a contact.
    inside = np.ones(len(vertices), dtype=bool)
    for n in planes:
        inside &= np.einsum('ij,j->i', vertices, n[:3]) <= n[3]
    return inside


def _profile_faces(vertices, faces, axis, span, profile):
    from cym_solid import solid_profile

    lo, hi = span
    ring = solid_profile(profile, lo, hi)
    depth = 'xyz'.index(axis)
    x, y = np.delete(vertices, depth, axis=1).T
    odd = np.zeros(len(vertices), dtype=bool)
    edge = odd.copy()
    for (x0, y0), (x1, y1) in zip(ring, np.roll(ring, -1, axis=0)):
        side = (x - x0) * (y1 - y0) - (y - y0) * (x1 - x0)
        edge |= ((side == 0) & (x >= min(x0, x1)) & (x <= max(x0, x1))
                 & (y >= min(y0, y1)) & (y <= max(y0, y1)))
        odd ^= ((y0 > y) != (y1 > y)) & ((side < 0) == (y1 > y0))
    inside = (edge | odd) & (vertices[:, depth] >= lo) & (vertices[:, depth] <= hi)
    valid = inside[faces].all(axis=1)
    # A long triangle can bridge a notch despite having three inside vertices.
    # Discard proper crossings; tangencies and an edge on the wall are allowed.
    block = 50_000  # Bound scratch space for three projected edges per triangle.
    for start in range(0, len(faces), block):
        part = valid[start:start + block]
        ids = np.flatnonzero(part)
        if not len(ids):
            continue
        a = faces[start + ids]
        b = np.roll(a, -1, axis=1)
        ax, ay = x[a], y[a]
        dx, dy = x[b] - ax, y[b] - ay
        for (x0, y0), (x1, y1) in zip(ring, np.roll(ring, -1, axis=0)):
            u = (x0 - ax) * dy - (y0 - ay) * dx
            w = (x1 - ax) * dy - (y1 - ay) * dx
            left = (ax - x0) * (y1 - y0) - (ay - y0) * (x1 - x0)
            right = left + dx * (y1 - y0) - dy * (x1 - x0)
            part[ids[((u * w < 0) & (left * right < 0)).any(axis=1)]] = False
    return valid


def contact_faces(v, f, labels, parents, seeds, angle, kind, **shape):
    """Keep only seeded manifold components whose vertices pass the solid test."""
    from cym_solid import solid_planes

    allowed = {_label(x) for x in parents}
    if not allowed or 0 in allowed or len(allowed) != len(parents):
        raise ValueError('Choose distinct positive parent labels')
    if not 0 <= angle <= 180:
        raise ValueError('Maximum fold must be in [0,180] degrees')
    if not seeds or any(_label(i) >= len(f) for i in seeds):
        raise ValueError('Need native face samples')
    vertices = v.astype(float, copy=False)
    if kind == 'profile':
        valid = _profile_faces(vertices, f, **shape)
    else:
        inside = _inside(vertices, solid_planes(kind, **shape))
        valid = inside[f].all(axis=1)
    valid &= np.isin(labels, list(allowed))
    ids = np.flatnonzero(valid)
    normals, area2 = _face_geometry(vertices, f[ids])
    valid[ids[area2 == 0]] = False
    if not valid[seeds].all():
        raise ValueError('A sampled triangle is outside the solid, degenerate or in another parent')

    # Check incidence on the full mesh before masking out protected neighbors.
    left, right = (edge // 3 for edge in native_manifold_edges(f))
    keep = valid[left] & valid[right]
    local = np.empty(len(f), np.int64)
    local[ids] = np.arange(len(ids))
    a, b = local[left[keep]], local[right[keep]]
    if angle < 180:
        cross = np.linalg.norm(np.cross(normals[a], normals[b]), axis=1)
        dot = np.einsum('ij,ij->i', normals[a], normals[b])
        passed = np.arctan2(cross, dot) <= np.deg2rad(angle) + 8 * np.finfo(float).eps
        a, b = a[passed], b[passed]
    graph = coo_matrix((np.ones(len(a), np.uint8), (a, b)), shape=(len(ids), len(ids)))
    _, component = connected_components(graph, directed=False)
    picked = np.unique(component[local[seeds]])
    selected = np.isin(component, picked)
    return ids[selected], dict(components=len(picked), selectedFaces=int(selected.sum()),
                               area=float(area2[selected].sum() / 2),
                               unseededFaces=int(valid.sum() - selected.sum()))
