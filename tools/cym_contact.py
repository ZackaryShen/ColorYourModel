"""Use a measured OpenSCAD envelope to stop CYM growth across fused parts."""

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from cym_outline_diagnostics import SilhouetteCutters, outline_error
from cym_patch import native_manifold_edges
from cym_regions import _label
from cym_surface import _face_geometry


def contact_samples(scene, observations, *, pick_sources=None):
    """Resolve current pixels before edits invalidate the camera history."""
    if not 2 <= len(observations) <= 8:
        raise ValueError('Pick the target in 2-8 current views')
    directions, seeds = [], set()
    for view, pixels in observations.items():
        if view not in scene.frames:
            raise ValueError(f'View {view!r} is no longer current. Render it again and use the new view_id. '
                             'Need 1-16 pixels per current view.')
        if not 1 <= len(pixels) <= 16:
            raise ValueError(f'Need 1-16 pixels per current view. View {view!r} received {len(pixels)}.')
        directions.append(scene.frames[view]['camera']['toward_camera'])
        for x, y in pixels:
            hit = scene.views.pick(view, x, y)
            if hit is None:
                raise ValueError(f'Target sample hit the background in view {view!r} at pixel [{x}, {y}]. '
                                 'Pick a point inside the visible target.')
            seeds.add(hit['face'])
            if pick_sources is not None:
                pick_sources.setdefault(hit['face'], []).append((view, x, y))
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
    return _face_mask_for_ring(vertices, faces, axis, span, solid_profile(profile, lo, hi))


def _face_mask_for_ring(vertices, faces, axis, span, ring):
    lo, hi = span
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


def silhouette_cutters(scene, outlines, observations):
    """Freeze camera geometry before the edit expires the view handles."""
    if outlines.keys() != observations.keys():
        outline_only = [view for view in outlines if view not in observations]
        sample_only = [view for view in observations if view not in outlines]
        raise ValueError('Use the same 2-4 current views for outlines and target samples. '
                         f'Only in outlines: {outline_only}; only in samples: {sample_only}.')
    if not 2 <= len(outlines) <= 4:
        raise ValueError('Use the same 2-4 current views for outlines and target samples. '
                         f'Received {len(outlines)} views.')
    picks = {}
    seeds = contact_samples(scene, observations, pick_sources=picks)
    order = {view: i for i, view in enumerate(outlines, 1)}
    source_pixels = {face: [(order[view], x, y) for view, x, y in sources] for face, sources in picks.items()}
    views = [(view, scene.frames[view]['camera'].get('azimuth'), scene.frames[view]['camera'].get('elevation'))
             for view in outlines]
    cutters = SilhouetteCutters(views, source_pixels)
    for view, polygon in outlines.items():
        camera = scene.frames[view]['camera']
        points = np.asarray(polygon, float)
        if (points.ndim != 2 or points.shape[1] != 2 or not 3 <= len(points) <= 32
                or not np.isfinite(points).all()):
            raise ValueError(f'Supply 3-32 finite pixel pairs per outline. Check view {view!r}.')
        profile = (points - camera['center_pixel']) / camera['pixels_per_unit']
        # Right x down points away from the camera. Use a right-handed frame.
        basis = np.array([camera['right'], camera['down'], -np.array(camera['toward_camera'])])
        origin = camera['origin']
        depth = (scene.v - origin) @ basis[2]
        # Pad the caps past the object, including a flat input mesh.
        margin = 1 / camera['pixels_per_unit']
        span = [float(depth.min() - margin), float(depth.max() + margin)]
        cutters.append(dict(origin=origin, basis=basis.tolist(), span=span,
                            profile=profile.tolist(), pixels_per_unit=camera['pixels_per_unit'],
                            center_pixel=camera['center_pixel']))
    return dict(kind='silhouettes', seeds=seeds, cutters=cutters)


def _intersect_silhouettes(vertices, faces, cutters, seeds):
    """Intersect each rendered extrusion on the original mesh, without remeshing."""
    from cym_solid import solid_profile

    diagnostics = cutters.take_diagnostics() if isinstance(cutters, SilhouetteCutters) else None
    if not 2 <= len(cutters) <= 4:
        raise ValueError('Expected 2-4 camera extrusions')
    bases = np.asarray([c['basis'] for c in cutters], float)
    if (bases.shape != (len(cutters), 3, 3)
            or not np.allclose(bases @ bases.transpose(0, 2, 1), np.eye(3), atol=1e-10)
            or not np.allclose(np.linalg.det(bases), 1)):
        raise ValueError('Expected right-handed camera frames')
    axes = bases[:, 2]
    # At 30 degrees one pixel of transverse error gives two pixels of depth error.
    if np.min(np.abs(axes @ axes.T)) > np.cos(np.pi / 6) + 1e-12:
        raise ValueError('Pick at least two directions 30-150 degrees apart')
    valid = np.ones(len(faces), bool)
    for i, (cut, basis) in enumerate(zip(cutters, bases), 1):
        origin = np.asarray(cut['origin'], float)
        if origin.shape != (3,) or not np.isfinite(origin).all():
            raise ValueError('Invalid camera origin')
        local = (vertices - origin) @ basis.T
        lo, hi = cut['span']
        ring = solid_profile(cut['profile'], lo, hi)
        valid[valid] = _face_mask_for_ring(local, faces[valid], 'z', cut['span'], ring)
        lost = [k for k in seeds if not valid[k]]
        if lost:
            raise outline_error(i, cut, ring, local[faces[lost[:4]]], lost, diagnostics)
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
    if kind == 'silhouettes':
        valid = _intersect_silhouettes(vertices, f, seeds=seeds, **shape)
    elif kind == 'profile':
        valid = _profile_faces(vertices, f, **shape)
    else:
        inside = _inside(vertices, solid_planes(kind, **shape))
        valid = inside[f].all(axis=1)
    seed_in_solid = valid[seeds]
    valid &= np.isin(labels, list(allowed))
    ids = np.flatnonzero(valid)
    normals, area2 = _face_geometry(vertices, f[ids])
    degenerate = ids[area2 == 0]
    valid[degenerate] = False
    if not valid[seeds].all():
        outside = [int(face) for face, inside in zip(seeds, seed_in_solid) if not inside]
        wrong_parent = {int(face): int(labels[face]) for face in seeds if labels[face] not in allowed}
        degenerate_seeds = np.intersect1d(seeds, degenerate).tolist()
        raise ValueError('A sampled triangle is outside the solid, degenerate or in another parent. '
                         f'Outside solid (faces): {outside}. Degenerate (faces): {degenerate_seeds}. '
                         f'Wrong parent (face to actual label): {wrong_parent}. '
                         f'Expected parent labels: {sorted(allowed)}.')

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
