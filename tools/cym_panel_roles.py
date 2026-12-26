"""Measure whether a thin surface has a clear face and distributed mounts on its reverse."""

import numpy as np
from cym_views import _rasterize

_SIZE = 96
# Bound the sum of projected triangle boxes before rasterizing the paired depth maps.
_MAX_FOOTPRINT = 2_000_000
_MAX_FACES = 150_000
_MAX_VERTICES = 450_000


def _project(v, f, own, n):
    """Pixel coordinates in the plate frame. Depth uses fractions of the longer edge."""
    cloud = v[np.unique(f[own])]
    center = cloud.mean(axis=0)
    x = np.cross(n, np.eye(3)[np.argmin(abs(n))])
    x /= np.linalg.norm(x)
    y = np.cross(n, x)
    plane = (cloud - center) @ np.column_stack((x, y))
    a, b = np.linalg.eigh(plane.T @ plane)[1][:, 1]
    u = a * x + b * y
    basis = np.column_stack((u, np.cross(n, u), n))
    extent = (cloud - center) @ basis
    size = np.ptp(extent, axis=0)
    span = max(size[:2])
    # Thin rods and edge-on projections cannot support a broad working area.
    if span <= 0 or min(size[:2]) < span / 10:
        return None
    midrange = (extent.max(axis=0) + extent.min(axis=0)) / 2
    screen = ((v - center) @ basis - midrange) / span
    if not np.isfinite(screen).all() or np.max(abs(screen)) > 1.0e5:
        return None
    screen[:, :2] = screen[:, :2] * (_SIZE - 4) + _SIZE / 2
    boxes = np.clip(screen[f, :2], 0, _SIZE)
    budget = (np.ceil(boxes.max(axis=1)) - np.floor(boxes.min(axis=1))).prod(axis=1).sum()
    if budget > _MAX_FOOTPRINT:
        return None
    return screen.astype(np.float32)


def working_face(v, f, labels, parent, ids, normal):
    """Offer evidence, never change a label. Abstain on ambiguous contact or missing depth."""
    if len(f) > _MAX_FACES or len(v) > _MAX_VERTICES:
        return None
    own = np.flatnonzero(labels == parent)
    other = np.flatnonzero(labels != parent)
    n = np.asarray(normal, dtype=float)
    if not len(other) or not len(own) or not np.isclose(np.linalg.norm(n), 1):
        return None
    screen = _project(v, f, own, n)
    if screen is None:
        return None

    def render(indices):
        return _rasterize(screen, f, indices, None, viewport=(_SIZE, _SIZE))

    obj, face = render(ids)
    area = obj >= 0
    total = area.sum()
    if total < _SIZE**2 / 12:
        return None
    _, upper = render(own)
    if np.mean(abs(upper[area] - face[area]) < 1e-4) < 0.95:
        return None
    near, front = render(other)
    # Suppress one-pixel rim and fastener relief on the inspectable side.
    obstructed = front > upper + 1.5 / _SIZE
    if obstructed[area].mean() > 0.02:
        return None
    screen[:, 2] *= -1
    _, lower = render(own)
    thickness = float(np.median(upper[area] + lower[area]))
    # A single skin has zero thickness. A thick block is not a backed sheet.
    if not 0.002 <= thickness <= 0.075:
        return None
    _, rear = render(other)
    back = (rear > lower + 1.5 / _SIZE) & area
    if back.sum() > 0.50 * total:
        return None
    # Demand frontmost material close to the reverse plane. A silhouette alone
    # could belong to another part in the distance.
    support = back & ~obstructed & (front + lower >= -3.5 / _SIZE)
    if support.sum() < 0.02 * total:
        return None
    support &= near >= 0
    # Reject a remote silhouette behind a thin decal or a flush fastener.
    near_keys = np.unique(labels[near[support]])
    _, local = render(other[np.isin(labels[other], near_keys[near_keys > 0])])
    support &= local > lower + 1.5 / _SIZE
    # Thin foot plates need only a few raised pixels per mounting location.
    mounts, counts = np.unique(labels[near[support]], return_counts=True)
    mounts = mounts[(counts >= max(4, 0.003 * total)) & (mounts > 0)]
    if len(mounts) < 2:
        return None
    xs = np.where(support)[1][np.isin(labels[near[support]], mounts)]
    spread = np.ptp(np.quantile(xs, [0.1, 0.9])) / (_SIZE - 4)
    if spread < 0.25:
        return None
    return {
        "mounts": len(mounts),
        "mountSpread": round(float(spread), 3),
        "backSupport": round(float(support.sum() / total), 3),
        "frontObstruction": round(float(obstructed[area].mean()), 3),
        "relativeThickness": round(thickness, 4),
    }


def bend_reference(v, f, labels, names, parent, parts):
    """Find a named feature concentrated at one end of the actual bend axis."""
    from cym_partition_metrics import _areas

    if len(parts) != 2 or len(f) > _MAX_FACES:
        return None
    area = _areas(v, f)
    centers = v[f].astype(float).mean(axis=1)
    if not all(area[ids].sum() > 0 for ids in parts):
        return None
    start, end = (np.average(centers[ids], axis=0, weights=area[ids]) for ids in parts)
    delta = end - start
    if not delta @ delta > 0:
        return None
    along = (centers - start) @ delta / (delta @ delta)
    keys, codes = np.unique(labels, return_inverse=True)
    codes = codes.ravel()
    weight = np.bincount(codes, weights=area)
    mean = np.bincount(codes, weights=area * along) / np.maximum(weight, 1e-300)
    first = np.bincount(codes, weights=area * (along < 0.5)) / np.maximum(weight, 1e-300)
    # Small decorations, centered features and far-off bodies are unreliable landmarks.
    keep = (weight >= 0.02 * weight.sum()) & (np.minimum(abs(mean), abs(mean - 1)) <= 0.25)
    keep &= ((first >= 0.9) & (mean < 0.5)) | ((first <= 0.1) & (mean > 0.5))
    for i in np.argsort(-weight * keep, kind="stable"):
        if not keep[i]:
            break
        key = int(keys[i])
        if key not in names or key == parent:
            continue
        # Ignore remote objects that happen to project onto one end.
        extent = np.linalg.norm(end - start)
        target = start if mean[i] < 0.5 else end
        if np.min(np.linalg.norm(centers[labels == key] - target, axis=1)) > extent:
            continue
        return [
            {
                "anchorLabel": key,
                "anchorName": names[key],
                "alongSpan": "near" if (rank == 0) == (mean[i] < 0.5) else "opposite",
                "fractionOnNearHalf": round(float(max(first[i], 1 - first[i])), 3),
            }
            for rank in range(2)
        ]
    return None
