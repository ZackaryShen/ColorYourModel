"""Conservative native one-triangle edits for already-validated domed caps."""

import numpy as np

_MAX_EDITS = 3


def _radial(vertices, origin, plane, radius):
    return np.linalg.norm((vertices - origin) @ plane, axis=2) / radius


def dome_boundary_repairs(mesh, keep, facts):
    """Find isolated interior gaps and slender leaves extending beyond the cap."""
    empty = np.empty(0, dtype=np.intp)
    evidence = facts["evidence"]
    if evidence["entireBaseBordersAdjacentParent"]:
        return empty, empty
    center = np.asarray(facts["constraint"]["originWorld"])
    frame = np.asarray(facts["constraint"]["basisWorld"])
    radius = 0.5 * evidence["apertureWidthWorld"]
    area_limit = 0.018 * mesh.area[keep].sum()
    sphere = evidence.get("sphereRadiusWorld")
    sphere_center = np.asarray(evidence["sphereCenterWorld"]) if sphere is not None else None

    a, b = mesh.a, mesh.b
    cut = keep[a] != keep[b]
    outside = np.where(keep[a[cut]], b[cut], a[cut])
    inside = np.where(keep[a[cut]], a[cut], b[cut])
    potential, count = np.unique(outside, return_counts=True)
    holes = potential[(count == 3) & (mesh.area[potential] > 0) & (mesh.area[potential] <= area_limit)]
    filled = []
    for face in holes:
        neighbors = inside[outside == face]
        normal_agreement = mesh.normals[neighbors] @ mesh.normals[face]
        if normal_agreement.min() < 0.55 or normal_agreement.mean() < 0.66:
            continue
        vertices = mesh.triangles[[face]]
        if _radial(vertices, center, frame[:, :2], radius).max() > 1.19:
            continue
        if sphere is not None:
            ratios = np.linalg.norm(vertices - sphere_center, axis=2) / sphere
            if ratios.min() < 0.73 or ratios.max() > 1.23:
                continue
        else:
            low, high = facts["constraint"]["bounds"]
            height = (vertices - center) @ frame[:, 2]
            if height.min() < low or height.max() > high:
                continue
        filled.append(face)
    if len(filled) > _MAX_EDITS:
        return empty, empty

    joined = keep[a] & keep[b]
    linked = np.r_[a[joined], b[joined]]
    degree = np.bincount(linked, minlength=len(keep))
    tips = np.flatnonzero(keep & (degree == 1) & (mesh.area <= area_limit))
    if not len(tips):
        return np.asarray(filled, dtype=np.intp), empty
    vertices = mesh.triangles[tips]
    edges = np.linalg.norm(vertices - np.roll(vertices, -1, axis=1), axis=2)
    longest = edges.max(axis=1)
    attached = np.bincount(linked, weights=np.tile(mesh.lengths[joined], 2), minlength=len(keep))
    rim = np.sort(_radial(vertices, center, frame[:, :2], radius), axis=1)
    thin = (
        (longest >= 0.80 * radius)
        & (edges.min(axis=1) <= 0.22 * longest)
        & (attached[tips] <= 0.30 * longest)
        & (rim[:, 1] <= 1.10)
    )
    if sphere is not None:
        radial = np.sort(np.linalg.norm(vertices - sphere_center, axis=2) / sphere, axis=1)
        extends = (rim[:, 2] >= 1.30) & (radial[:, 2] >= 1.48) & (radial[:, 1] <= 1.20)
    else:
        extends = rim[:, 2] >= 1.48
    trimmed = tips[thin & extends]
    if len(filled) + len(trimmed) > _MAX_EDITS:
        # Leave more extensive boundary revisions to the proposal generator.
        return empty, empty
    # If a proposed fill also supports a tip, its one-edge evidence is no longer valid.
    if filled and len(trimmed):
        new_neighbors = inside[np.isin(outside, filled)]
        trimmed = trimmed[~np.isin(trimmed, new_neighbors)]
    return np.asarray(filled, dtype=np.intp), trimmed
