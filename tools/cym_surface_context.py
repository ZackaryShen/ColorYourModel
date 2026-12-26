"""Measure a candidate's footprint and the retained parent for paint review."""

import numpy as np
from cym_patch import native_manifold_edges
from cym_regions import _label
from cym_surface import _face_geometry
from cym_views import _rasterize
from scipy.ndimage import distance_transform_edt
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import ConvexHull, QhullError

_SIZE = 192
_MAX_PARENT_FACES = 36_000
_MAX_PROJECTED_BOX_PIXELS = 2_000_000
_MAX_HULL_CORNERS = 512
_MAX_PEER_SEARCH = 32
_MAX_LISTED_PEERS = 8
_RIM_BAND_FRACTION = 0.18


def _frame(points, normal):
    """Principal tangent uses the minimum-area footprint rectangle on modest hulls."""
    side = np.cross(normal, np.eye(3)[abs(normal).argmin()])
    side /= np.linalg.norm(side)
    plane = np.column_stack((side, np.cross(normal, side)))
    xy = (points - points.mean(axis=0)) @ plane
    try:
        hull = xy[ConvexHull(xy).vertices]
    except QhullError:
        return None
    if len(hull) > _MAX_HULL_CORNERS:
        direction = np.linalg.eigh(xy.T @ xy)[1][:, -1]
    else:
        edges = np.roll(hull, -1, axis=0) - hull
        directions = edges / np.linalg.norm(edges, axis=1)[:, None]
        across = np.c_[-directions[:, 1], directions[:, 0]]
        along_span = np.ptp(hull @ directions.T, axis=0)
        cross_span = np.ptp(hull @ across.T, axis=0)
        best = int(np.argmin(along_span * cross_span))
        direction = directions[best] if along_span[best] >= cross_span[best] else across[best]
    u = plane @ direction
    return np.column_stack((u, np.cross(normal, u), normal))


def _projection(points, faces, selected, projected_normals, spans, candidate_width):
    magnification = (_SIZE - 10) / max(spans[:2])
    origin = 0.5 * (points.min(axis=0) + points.max(axis=0))
    screen = (points - origin) * magnification
    if not np.isfinite(screen).all() or np.max(abs(screen)) > np.finfo(np.float32).max:
        return {"status": "projection_range"}
    screen = screen.astype(np.float32)
    screen[:, :2] += _SIZE / 2
    source = screen[faces, :2]
    lo = np.clip(np.ceil(source.min(axis=1) - 0.5), 0, _SIZE)
    hi = np.clip(np.floor(source.max(axis=1) - 0.5) + 1, 0, _SIZE)
    if np.prod(np.maximum(hi - lo, 0), axis=1).sum() > _MAX_PROJECTED_BOX_PIXELS:
        return {"status": "pixel_budget"}
    active = np.arange(len(faces), dtype=np.int32)
    candidates = np.flatnonzero(selected).astype(np.int32)
    front, _ = _rasterize(screen, faces, active, None, viewport=(_SIZE, _SIZE))
    mask, _ = _rasterize(screen, faces, candidates, None, viewport=(_SIZE, _SIZE))
    screen[:, 2] *= -1
    back, _ = _rasterize(screen, faces, active, None, viewport=(_SIZE, _SIZE))

    frontmost = front >= 0
    footprint = mask >= 0
    footprint_pixels = int(footprint.sum())
    parent_pixels = int(frontmost.sum())
    if not footprint_pixels or not parent_pixels:
        return {"status": "under_resolved"}
    candidate_front = frontmost & selected[front]
    remainder = frontmost & ~selected[front]
    remainder_count = int(remainder.sum())
    back_remainder = (back >= 0) & ~selected[back] & footprint
    opposite = back_remainder & (projected_normals[back] <= -0.75)
    width_pixels = candidate_width * magnification
    distance = distance_transform_edt(~footprint)
    far = int(np.count_nonzero(remainder & (distance > _RIM_BAND_FRACTION * width_pixels)))
    return {
        "status": "ok" if width_pixels >= 6 else "undersampled",
        "rasterSize": _SIZE,
        "candidateMinorPixels": width_pixels,
        "candidateFootprintFraction": footprint_pixels / parent_pixels,
        "candidateOwnedFrontFraction": int(candidate_front.sum()) / parent_pixels,
        "candidateUnoccludedInParentFraction": int(candidate_front.sum()) / footprint_pixels,
        "rimBandInCandidateWidths": _RIM_BAND_FRACTION,
        "frontRemainderBeyondRimFraction": far / parent_pixels,
        "peripheralShareOfFrontRemainder": 1.0 - far / remainder_count if remainder_count else None,
        "rearRemainderCoverageOfCandidate": int(back_remainder.sum()) / footprint_pixels,
        "oppositeFacingRemainderCoverageOfCandidate": int(opposite.sum()) / footprint_pixels,
    }


def _planar_peers(vertices, faces, normals, area, selected, normal, center, width, length):
    first, second = native_manifold_edges(faces)
    a, b = first // 3, second // 3
    flat = (~selected[a]) & (~selected[b]) & (np.einsum("ij,ij->i", normals[a], normals[b]) > 0.996)
    _, components = connected_components(
        coo_matrix((np.ones(flat.sum()), (a[flat], b[flat])), shape=(len(faces), len(faces))),
        directed=False,
    )
    weights = np.bincount(components[~selected], weights=area[~selected], minlength=components.max() + 1)
    reference_area = float(area[selected].sum())
    ratio = weights / reference_area
    comparable = np.flatnonzero((ratio >= 0.70) & (ratio <= 1.0 / 0.70))
    candidates = comparable[np.argsort(abs(np.log(ratio[comparable])), kind="stable")[:_MAX_PEER_SEARCH]]
    peers = []
    for component in candidates:
        ids = np.flatnonzero((components == component) & ~selected)
        direction = np.average(normals[ids], axis=0, weights=area[ids])
        norm = np.linalg.norm(direction)
        if norm < 0.98:
            continue
        direction /= norm
        points = vertices[np.unique(faces[ids])]
        frame = _frame(points, direction)
        if frame is None:
            continue
        major, minor, depth = np.ptp((points - points.mean(axis=0)) @ frame, axis=0)
        if minor <= 0 or depth > 0.09 * minor:
            continue
        long_ratio, short_ratio = major / length, minor / width
        if not (0.72 <= long_ratio <= 1.0 / 0.72 and 0.72 <= short_ratio <= 1.0 / 0.72):
            continue
        peer_center = np.average(vertices[faces[ids]].mean(axis=1), axis=0, weights=area[ids])
        displacement = peer_center - center
        agreement = float(direction @ normal)
        separation = float(np.linalg.norm(displacement) / width)
        if agreement >= 0.995 and separation < 0.12 and abs(displacement @ normal) < 0.025 * width:
            continue
        peers.append(
            {
                "faceCount": len(ids),
                "areaRelativeToCandidate": float(ratio[component]),
                "majorSpanRelativeToCandidate": float(long_ratio),
                "minorSpanRelativeToCandidate": float(short_ratio),
                "normalAgreement": agreement,
                "centerSeparationInCandidateWidths": separation,
            }
        )
    return peers[:_MAX_LISTED_PEERS]


def describe_surface_context(
    vertices, faces, labels, *, parent, native, normal, require_compact_planar=False
):
    """Describe candidate and remainder; optional prefilter bounds generic panel discovery work."""
    v, f, labels, native = map(np.asarray, (vertices, faces, labels, native))
    parent = _label(parent)
    if (
        not parent
        or v.ndim != 2
        or v.shape[1] != 3
        or v.dtype.kind not in "fiu"
        or f.ndim != 2
        or f.shape[1] != 3
        or f.dtype.kind not in "iu"
        or labels.shape != (len(f),)
        or labels.dtype.kind not in "iu"
        or native.ndim != 1
        or native.dtype.kind not in "iu"
        or not len(native)
        or native.min() < 0
        or native.max() >= len(f)
        or len(np.unique(native)) != len(native)
        or np.any(labels[native] != parent)
    ):
        raise ValueError("Expected distinct native candidate faces inside one positive parent")
    n = np.asarray(normal, dtype=float)
    if n.shape != (3,) or not np.isfinite(n).all():
        raise ValueError("Expected a finite world-space facing direction")
    direction_length = np.linalg.norm(n)
    if not 0 < direction_length < np.inf:
        raise ValueError("Expected a finite world-space facing direction")
    n = n / direction_length
    candidate_ids = np.unique(f[native])
    if candidate_ids[0] < 0 or candidate_ids[-1] >= len(v) or not np.isfinite(v[candidate_ids]).all():
        raise ValueError("Expected finite, indexed native parent geometry")
    candidate = v[candidate_ids].astype(float, copy=False)
    frame = _frame(candidate, n)
    if frame is None:
        return {"status": "no_area"}
    origin = candidate.mean(axis=0)
    length, width, depth = np.ptp((candidate - origin) @ frame, axis=0)
    if not width > 1e-12 * length or not length > 0:
        return {"status": "no_area"}
    if require_compact_planar and (width < 0.08 * length or depth > 0.10 * width):
        return {"status": "not_compact_planar"}
    owner = np.flatnonzero(labels == parent)
    if len(owner) > _MAX_PARENT_FACES:
        return {"status": "parent_face_budget"}
    point_ids, inverse = np.unique(f[owner], return_inverse=True)
    if point_ids[0] < 0 or point_ids[-1] >= len(v) or not np.isfinite(v[point_ids]).all():
        raise ValueError("Expected finite, indexed native parent geometry")
    points = v[point_ids].astype(float, copy=False)
    local_faces = inverse.reshape(-1, 3)
    selected = np.zeros(len(owner), dtype=bool)
    selected[np.searchsorted(owner, native)] = True
    world = (points - origin) @ frame
    spans = np.ptp(world, axis=0)
    normals, area = _face_geometry(points, local_faces)
    weight = area[selected].sum()
    if not weight > 0:
        return {"status": "no_area"}
    center = np.average(points[local_faces[selected]].mean(axis=1), axis=0, weights=area[selected])
    peers = (
        _planar_peers(points, local_faces, normals, area, selected, n, center, width, length)
        if depth <= 0.09 * width
        else []
    )
    return {
        "status": "ok",
        "footprint": {
            "majorSpanWorld": float(length),
            "minorSpanWorld": float(width),
            "widthToLength": float(width / length),
            "majorSpanRelativeToParent": float(length / spans[0]),
            "minorSpanRelativeToParent": float(width / spans[1]),
            "candidateDepthToWidth": float(depth / width),
            "parentDepthToCandidateWidth": float(spans[2] / width),
            "areaRelativeToParent": float(weight / area.sum()),
        },
        "projection": _projection(world, local_faces, selected, normals @ n, spans, width),
        "similarPlanarPeers": peers,
    }
