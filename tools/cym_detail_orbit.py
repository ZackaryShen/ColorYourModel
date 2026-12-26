"""Propose a close-up orbit from visible parent samples. No selection authority."""

import numpy as np
from cym_fit_geometry import _camera as orbit
from cym_local_surfaces import local_request, reviewable_views
from cym_review_views import _check_current, _current_views, _replay_raster
from cym_surface import _face_geometry
from cym_views import SIZE, _camera
from scipy import ndimage


def _patch(scene, faces, visible, direction, radii, points, span_world):
    """Find a connected cluster of similar native normals near the seed."""
    normals, _ = _face_geometry(scene.v, scene.f[faces[visible]])
    normals *= np.sign(normals @ direction)[:, None]
    near = radii < 0.22
    sample = normals[near]
    # Bound the consensus search even when the input is heavily tessellated.
    probes = sample[:: max(1, int(np.ceil(len(sample) / 48)))]
    weights = (1 - radii[near] / 0.33).clip(min=0)
    similar = probes @ sample.T >= np.cos(np.deg2rad(15))
    consensus = similar[np.argmax(similar @ weights)]
    if consensus.sum() < 8:
        raise ValueError("Center the box on a coherent face of the detail")
    axis = np.average(sample[consensus], axis=0, weights=weights[consensus])
    axis /= np.linalg.norm(axis)
    # A steep sidewall can disappear between two samples. Do not bridge
    # to a parallel backing when it lies outside the seed's depth band.
    heights = (points - points[near].mean(axis=0)) @ axis
    core = heights[near][consensus]
    level = np.median(core)
    band = max(0.025 * min(span_world), 3 * np.median(abs(core - level)))
    smooth = np.zeros_like(visible)
    smooth[visible] = (normals @ axis >= np.cos(np.deg2rad(15))) & (abs(heights - level) < band)
    groups = ndimage.label(smooth)[0][visible]
    support = np.bincount(groups[near], weights=weights)
    support[0] = 0
    if not support.any():
        raise ValueError("No visible patch near the center")
    active = groups == np.argmax(support)
    # On a shallow view, the seed normals can bias the first depth band.
    # Refit only on a contiguous surface retaining most of the same samples.
    for _ in range(2):
        delta = points - points[active].mean(axis=0)
        samples = delta[active]
        normal = np.linalg.eigh(samples.T @ samples)[1][:, 0]
        distance = abs(delta @ normal)
        band = max(0.025 * min(span_world), 1.25 * np.quantile(distance[active], 0.98))
        smooth[visible] = (abs(normals @ normal) >= np.cos(np.deg2rad(15))) & (distance < band)
        groups = ndimage.label(smooth)[0][visible]
        overlap = np.bincount(groups[active])
        overlap[0] = 0
        if overlap.max() <= 0.7 * active.sum():
            break
        updated = groups == np.argmax(overlap)
        if np.array_equal(active, updated):
            break
        active = updated
    return active


def _surface(scene, parent, labels, camera, frame, box):
    ids, depth, basis = _replay_raster(scene, camera, frame)
    _, _, origin, scale = scene.views._project(*camera)
    x0, y0, x1, y1 = box
    span = np.array([x1 - x0 + 1, y1 - y0 + 1])
    # Bound the sample grid regardless of image area. Use pixel centers.
    dx, dy = np.ceil(span / 128).astype(int)
    y, x = np.mgrid[y0 : y1 + 1 : dy, x0 : x1 + 1 : dx]
    faces = ids[y, x]
    visible = (faces >= 0) & (labels[faces] == parent)
    x, y = x[visible], y[visible]
    uv = np.column_stack((x, y)) + 0.5
    radii = np.linalg.norm((uv - [x0, y0]) / span - 0.5, axis=1)
    if (radii < 0.22).sum() < 20:
        raise ValueError("Center a wider box on the visible surface of the named parent")
    points = np.c_[uv - SIZE / 2, depth[y, x]] @ basis / scale + origin
    active = _patch(scene, faces, visible, basis[2], radii, points, span / scale)
    if active.sum() < 20 or np.any(np.ptp(uv[active], axis=0) < 4):
        raise ValueError("Too little visible surface. Center the detail in a less oblique view")
    center = points[active].mean(axis=0)
    delta = points[active] - center
    eigenvalues, axes = np.linalg.eigh(delta.T @ delta)
    normal = axes[:, 0]
    if eigenvalues[0] >= 0.25 * eigenvalues[1] or abs(normal @ basis[2]) < 0.25:
        raise ValueError("No stable front surface. Center the detail in a less oblique view")
    normal *= np.sign(normal @ basis[2])
    tangent = axes[:, -1]
    tangent *= 1 if tangent[np.argmax(abs(tangent))] > 0 else -1
    extent = np.quantile(delta @ axes[:, 1:], [0.002, 0.998], axis=0)
    shift = axes[:, 1:] @ extent.mean(axis=0)
    return center + shift, normal, np.cross(normal, tangent), delta - shift


def _shots(scene, center, normal, short_axis, delta):
    views = []
    # Opposite offsets span 38 degrees. Keep the long edges in view, with
    # enough clearance to inspect the shoulder on either side of a step.
    for tilt in (0, 19, -19):
        direction = normal + short_axis * np.tan(np.deg2rad(tilt))
        az, el, _, focus = orbit(direction, 1, center)
        basis = _camera(az, el)
        xy = delta @ basis[:2].T
        low, high = np.quantile(xy, [0.001, 0.999], axis=0)
        width = high - low
        scale = scene.views._project(az, el, 1, focus)[3]
        if min(width) <= 0:
            raise ValueError("The seed projects to a line. Choose a wider view")
        # Sample some surrounding support beyond the shoulder on every side.
        margin = 0.65 * min(width)
        zoom = min(
            10.0, 0.625 * SIZE / (scale * max(width)), 0.9 * SIZE / (scale * (max(width) + 2 * margin))
        )
        proposed = {"azimuth": az, "elevation": el, "zoom": float(zoom), "focus": focus}
        cameras = reviewable_views(scene, [proposed])
        if not cameras:
            raise ValueError("No affordable orbit. Try a wider box on a visible surface")
        shot = cameras[0]
        bounds = np.r_[low - margin, high + margin] * scale * shot["zoom"] + SIZE / 2
        box = np.clip(np.rint(bounds), 0, SIZE - 1).astype(int)
        if min(box[2:] - box[:2]) < 8:
            raise ValueError("Too little visible detail for an orbit")
        views.append({"camera": shot, "box": box.tolist()})
    return views


def plan_detail_views(scene, label, view_id, box):
    """Reproject a search rectangle onto three suggested camera planes."""
    local_request("plaque", [box], label, [view_id])
    if label not in scene.names or not isinstance(view_id, str) or not 1 <= len(view_id) <= 96:
        raise ValueError("Choose a named parent and a current unfiltered view")
    rev, labels, history, meta, frames, cameras, _ = _current_views(scene, [view_id])
    surface = _surface(scene, label, labels, cameras[0], frames[0], box)
    views = _shots(scene, *surface)
    _check_current(scene, [view_id], rev, labels, history, meta)
    return {"parent": label, "revision": rev, "seed": view_id, "views": views}
