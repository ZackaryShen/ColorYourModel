"""Build a conservative pre-cut envelope from native samples and reviewed cameras."""

import numpy as np
from cym_contact import _intersect_silhouettes
from cym_contact_seams import _seeds
from cym_solid import _finite_number, _point
from cym_surface import _face_geometry
from cym_views import SIZE, _camera
from scipy.spatial import ConvexHull, HalfspaceIntersection

# Support lines approximate a rounded expansion of the observed triangle footprints.
_ANGLES = np.arange(12) * np.pi / 6
_DIRECTIONS = np.column_stack((np.cos(_ANGLES), np.sin(_ANGLES)))
_MAX_NEGATIVE_WALLS = 8


def _cameras(records, count):
    if not isinstance(records, (list, tuple)) or len(records) != count:
        raise ValueError("Use one camera per checked view")
    cameras = []
    for record in records:
        if not isinstance(record, (list, tuple)) or len(record) != 4:
            raise ValueError(
                "A camera needs azimuth, elevation, zoom and optional focus"
            )
        azimuth, elevation, zoom = map(_finite_number, record[:3])
        focus = record[3]
        if focus is not None:
            try:
                focus = _point(focus).tolist()
            except ValueError as error:
                raise ValueError("Camera focus must be a world XYZ point") from error
        if zoom <= 0:
            raise ValueError("Camera zoom must be positive")
        cameras.append((azimuth % 360, elevation % 360, zoom, focus))
    axes = np.array(
        [_camera(azimuth, elevation)[2] for azimuth, elevation, _, _ in cameras]
    )
    if np.min(np.abs(axes @ axes.T)) > np.cos(np.pi / 6) + 1e-12:
        raise ValueError("Choose at least two camera directions 30–150 degrees apart")
    return cameras


def _profile(positive, negative, padding):
    # Keep halfspaces well conditioned even when the model units or focus change.
    center = positive.mean(axis=0)
    samples = (positive - center) / padding
    outside = (negative - center) / padding
    directions = _DIRECTIONS
    limits = (samples @ directions.T).max(axis=0) + 1.0

    # A negative can cap only a well separated direction. Keep the full padding
    # around every positive triangle even if a background ray crosses the target.
    away = outside.mean(axis=1)
    length = np.linalg.norm(away, axis=1)
    offered = length > 1.0
    away = away[offered] / length[offered, None]
    nearest = np.einsum("ijk,ik->ij", outside[offered], away).min(axis=1)
    support = (samples @ away.T).max(axis=0)
    gap = nearest - support
    walls = np.flatnonzero(gap >= 1.25)
    walls = walls[np.argsort(gap[walls], kind="stable")[:_MAX_NEGATIVE_WALLS]]
    directions = np.r_[directions, away[walls]]
    limits = np.r_[limits, support[walls] + np.minimum(1.10, gap[walls] - 0.25)]
    intersections = HalfspaceIntersection(
        np.column_stack((directions, -limits)), np.zeros(2)
    ).intersections
    points = intersections[ConvexHull(intersections).vertices]
    return (points * padding + center).tolist()


def build_contact_envelope(scene, cameras, observations):
    """Return numeric OpenSCAD extrusions and the mask of complete native triangles.

    The caller supplies already verified visible positive and negative native face IDs
    in camera order. Near or occluded negatives remain constraints of the later cut.
    """
    vertices, faces = scene.v.astype(float, copy=False), scene.f
    _, positive, negative = _seeds(observations, len(faces))
    cameras = _cameras(cameras, len(observations))
    _, area2 = _face_geometry(vertices, faces[np.r_[positive, negative]])
    if np.any(area2 <= 0):
        raise ValueError("Contact observations must be on positive-area triangles")
    targets = vertices[np.unique(faces[positive])]
    exclusions = vertices[faces[negative]]
    # Median opposing distance tolerates a close contact point and an unrelated far sample.
    # The positive diameter caps the influence of negatives from further-away objects.
    center = targets.mean(axis=0)
    extent = 2 * np.linalg.norm(targets - center, axis=1).max()
    opposing = np.linalg.norm(exclusions.mean(axis=1) - center, axis=1)
    padding = float(np.clip(0.8 * np.median(opposing), extent, 4 * extent))
    if not np.isfinite(padding) or padding <= 0:
        raise ValueError("Contact observations do not provide a finite geometric span")

    cutters = []
    for camera in cameras:
        _, view_basis, origin, scale = scene.views._project(*camera)
        # The raster's third axis points toward the camera. An extrusion uses its opposite.
        basis = view_basis.copy()
        basis[2] *= -1
        projected = (targets - origin) @ basis[:2].T
        negative_projected = (exclusions - origin) @ basis[:2].T
        depth = (vertices - origin) @ basis[2]
        cutters.append(
            {
                "origin": origin.tolist(),
                "basis": basis.tolist(),
                "span": [float(depth.min() - padding), float(depth.max() + padding)],
                "profile": _profile(projected, negative_projected, padding),
                "pixels_per_unit": scale,
                "center_pixel": [SIZE / 2, SIZE / 2],
            }
        )
    return cutters, _intersect_silhouettes(vertices, faces, cutters, positive.tolist())
