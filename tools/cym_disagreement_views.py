"""Suggest temporary, depth-tested cameras for a named preview overlap."""

from itertools import combinations

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from cym_patch import native_manifold_edges
from cym_peer import _named_ids
from cym_surface import _face_geometry
from cym_views import SIZE, _camera, _rasterize


_FACE_BLOCK = 65_536
_MAX_PIXEL_TESTS = 8_000_000
_TILT = np.deg2rad(40)
_MIN_FACING = np.cos(np.deg2rad(85))
_WRAP_TARGET_LIMIT = 2
_WRAP_CAMERA_LIMIT = 6
_WRAP_SEPARATION = np.cos(np.deg2rad(20)) + 1e-12


def _components(faces, areas):
    a, b = (edge // 3 for edge in native_manifold_edges(faces))
    valid = (areas[a] > 0) & (areas[b] > 0)
    graph = coo_matrix((np.ones(np.count_nonzero(valid), dtype=np.uint8), (a[valid], b[valid])),
                       shape=(len(faces), len(faces))).tocsr()
    count, labels = connected_components(graph, directed=False)
    return labels, np.bincount(labels, weights=areas, minlength=count)


def _camera_target(vertices, faces, areas, normals, model_center):
    lo = np.full(3, np.inf)
    hi = np.full(3, -np.inf)
    area = areas.sum()
    centroid = np.zeros(3)
    for start in range(0, len(faces), _FACE_BLOCK):
        block = slice(start, start + _FACE_BLOCK)
        triangles = vertices[faces[block]]
        lo = np.minimum(lo, triangles.min(axis=(0, 1)))
        hi = np.maximum(hi, triangles.max(axis=(0, 1)))
        centroid += (areas[block] / area) @ triangles.mean(axis=1)

    normal = (areas / area) @ normals
    outward = centroid - model_center
    if np.linalg.norm(normal) < .2:
        normal = normals[np.argmax(areas)]
    normal = normal / np.linalg.norm(normal)
    tangent = outward - (outward @ normal) * normal
    if np.linalg.norm(tangent) <= 1e-6 * np.linalg.norm(hi - lo):
        axis = np.eye(3)[np.argmin(np.abs(normal))]
        tangent = axis - (axis @ normal) * normal
    tangent /= np.linalg.norm(tangent)
    side = np.cross(normal, tangent)
    return lo + (hi - lo) / 2, hi - lo, normal, tangent, side


def _cameras(target, model_span, *, primary, has_second):
    focus, span, normal, tangent, side = target
    offsets = (tangent, -tangent, side, -side) if primary else (tangent,)
    directions = [normal, *(np.cos(_TILT) * normal + np.sin(_TILT) * t for t in offsets)]
    if primary and not has_second:
        # Oblique views can clear an occluder blocking an axial tilt.
        diagonal = (tangent + side) / np.sqrt(2)
        directions.append(np.cos(_TILT) * normal + np.sin(_TILT) * diagonal)
        directions.append(np.cos(_TILT) * normal - np.sin(_TILT) * diagonal)

    for x, y, z in directions:
        azimuth = float(np.rad2deg(np.arctan2(x, -y)) % 360)
        elevation = float(np.rad2deg(np.arctan2(z, np.hypot(x, y))))
        basis = _camera(azimuth, elevation)
        model_extent = (np.abs(basis[:2]) @ model_span).max()
        part_extent = (np.abs(basis[:2]) @ span).max()
        zoom = float(np.clip(.65 * model_extent / part_extent, 1, 50))
        yield dict(azimuth=azimuth, elevation=elevation, zoom=zoom, focus=focus.tolist())


def _raster_faces(screen, faces, face_ids, *, viewport=SIZE, sample_region=None):
    """Keep in-frame triangles and cap the rasterizer's bounding-box work."""
    offered = []
    tests = 0
    if sample_region is not None:
        if sample_region.shape != (viewport, viewport) or sample_region.dtype != bool:
            raise ValueError("Expected a viewport-sized sample mask")
        table = np.pad(sample_region, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    for start in range(0, len(faces), _FACE_BLOCK):
        block = slice(start, start + _FACE_BLOCK)
        xy = screen[faces[block], :2]
        lo = np.clip(np.ceil(xy.min(axis=1) - .5), 0, viewport).astype(np.int32)
        hi = np.clip(np.floor(xy.max(axis=1) - .5) + 1, 0, viewport).astype(np.int32)
        width, height = np.maximum(0, hi - lo).T
        counts = width * height
        if sample_region is not None:
            # Drop only boxes missing the entire query. Keep the full depth
            # stack at each requested pixel and charge all retained boxes.
            x0, y0 = lo.T
            x1, y1 = hi.T
            hits = table[y1, x1] - table[y1, x0] - table[y0, x1] + table[y0, x0]
            counts[hits == 0] = 0
        tests += int(counts.sum(dtype=np.int64))
        if tests > _MAX_PIXEL_TESTS:
            return None
        offered.append(face_ids[block][counts > 0])
    return np.concatenate(offered)


def _observe(views, camera, slots, normals, areas, primary):
    zoom = camera['zoom']
    # Reframe expensive close-ups before committing to a single raster per angle.
    for attempt in dict.fromkeys((zoom, min(zoom, 2.), 1.)):
        camera = dict(camera, zoom=attempt)
        screen, basis, _, scale = views._project(**camera)
        face_ids = _raster_faces(screen, views._f, views._face_ids)
        if face_ids is not None:
            break
    else:
        return None
    if not len(face_ids):
        return None
    ids, _ = _rasterize(screen, views._f, face_ids, None)
    hit_slots = slots[ids[ids >= 0]]
    shown, pixels = np.unique(hit_slots[hit_slots >= 0], return_counts=True)
    facing = normals[shown] @ basis[2]
    front = facing >= _MIN_FACING
    shown, pixels, facing = shown[front], pixels[front], facing[front]
    if not len(shown):
        return None
    # Orthographic pixel footprints approximate the exposed proportion of each face.
    exposed = np.minimum(areas[shown], (pixels / scale**2) / facing)
    coverage = (float(exposed[primary[shown]].sum()), float(exposed.sum()), int(pixels.sum()))
    return dict(camera, visibleFaces=len(shown), visibleArea=coverage[1]), basis[2], coverage


def _pick_views(observed):
    if not observed:
        return []
    observed.sort(key=lambda row: row[2], reverse=True)
    pairs = []
    for first, second in combinations(observed, 2):
        dot = float(first[1] @ second[1])
        if abs(dot) > np.cos(np.deg2rad(20)) + 1e-12:
            continue
        preferred = np.cos(np.deg2rad(70)) <= dot <= np.cos(np.deg2rad(35))
        a, b = first[2], second[2]
        score = (bool(min(a[0], b[0])), preferred, max(a[0], b[0]), min(a[0], b[0]),
                 min(a[1], b[1]), max(a[1], b[1]))
        pairs.append((score, first[0], second[0]))
    if pairs:
        _, first, second = max(pairs, key=lambda row: row[0])
        return [first, second]
    return [observed[0][0]]


def suggest_views(scene, parent, peer_label):
    """Return up to two rotate_model cameras with observed face counts and surface areas.

    Areas estimate the exposed surface in squared mesh units. The search is bounded
    and does not create views, edit evidence, or populate scene caches.
    """
    peer = scene.peer
    if peer is None:
        raise ValueError('No peer preview supplied')
    parent, = _named_ids([parent], scene.names, 'Parent', 1)
    peer_label, = _named_ids([peer_label], peer.names, 'Peer', 1)
    selected = np.flatnonzero((scene.regions.labels == parent) & (peer.labels == peer_label))
    if not len(selected):
        raise ValueError(f'Parent label {parent} and peer label {peer_label} have no faces in the intersection')

    vertices = scene.regions._vertices
    faces = scene.f[selected]
    normals, area2 = _face_geometry(vertices, faces)
    areas = area2 / 2
    if not areas.any():
        return []
    components, totals = _components(faces, areas)
    largest = np.argmax(totals)
    totals[largest] = 0
    second = np.argmax(totals)
    has_second = totals[second] > 0
    primary = components == largest

    slots = np.full(len(scene.f), -1, dtype=np.int32)
    slots[selected] = np.arange(len(selected), dtype=np.int32)
    views = scene.views
    model_span = np.ptp(vertices, axis=0)
    observed = []
    for group in ([largest, second] if has_second else [largest]):
        keep = components == group
        target = _camera_target(vertices, faces[keep], areas[keep], normals[keep], views._center)
        for camera in _cameras(target, model_span, primary=group == largest, has_second=has_second):
            result = _observe(views, camera, slots, normals, areas, primary)
            if result is not None:
                observed.append(result)
    return _pick_views(observed)


def _wrap_observation(views, camera, faces, components):
    zoom = camera['zoom']
    for scale in dict.fromkeys((zoom, min(zoom, 8.))):
        camera = dict(camera, zoom=scale)
        screen, basis, _, _ = views._project(**camera)
        if _raster_faces(screen, views._f, views._face_ids) is not None:
            break
    else:
        return None
    # The budget check does not restrict the verification raster or its occluders.
    ids, _ = _rasterize(screen, views._f, views._face_ids, None)
    seen = np.isin(faces, np.unique(ids))
    if not seen.any():
        return None
    return camera, basis[2], int(seen.sum()), len(np.unique(components[seen]))


def suggest_wrap_views(scene, unseen, valid_directions):
    """Find unfiltered cameras for changed components missing from the wrap preview."""
    if not unseen:
        return []
    vertices, views = scene.v, scene.views
    span = np.ptp(vertices, axis=0)
    selected = list(unseen.items())[:_WRAP_TARGET_LIMIT]
    budget = _WRAP_CAMERA_LIMIT // len(selected)
    needs_pair = len(selected) == 1 and not valid_directions
    suggestions = []
    for label, (faces, components) in selected:
        triangles = scene.f[faces]
        normals, doubled = _face_geometry(vertices, triangles)
        areas = doubled / 2
        groups, slots = np.unique(components, return_inverse=True)
        totals = np.bincount(slots, weights=areas)
        if not totals.any():
            continue
        major = components == groups[np.argmax(totals)]
        target = _camera_target(vertices, triangles[major], areas[major], normals[major], views._center)
        cameras = list(_cameras(target, span, primary=True, has_second=False))
        # Try the normal and both cross-tangent obliques before the along-tangent pair.
        cameras = cameras[:1] + cameras[3:5] + cameras[1:3] + cameras[5:]
        best = None
        for camera in cameras[:budget]:
            probe = _wrap_observation(views, camera, faces, components)
            if probe is None:
                continue
            camera, direction, visible, represented = probe
            separated = any(abs(direction @ other) <= _WRAP_SEPARATION for other in valid_directions)
            hint = dict(target=int(label), camera=camera, visibleFaces=visible,
                        visibleComponents=represented)
            if needs_pair and best and abs(direction @ best[2]) <= _WRAP_SEPARATION:
                return [best[1], hint]
            score = represented, separated, visible
            if best is None or score > best[0]:
                best = score, hint, direction
            if separated and represented == len(groups):
                break
        if best is not None:
            suggestions.append(best[1])
            valid_directions = [*valid_directions, best[2]]
    return suggestions
