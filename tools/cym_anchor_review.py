"""Use sparse image correspondences as read-only evidence, including on opaque photos."""

from io import BytesIO

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps
from scipy.ndimage import binary_dilation, binary_erosion

from cym_anchor_camera import (
    observe_anchor_camera,
    project_landmarks,
    render_anchor_camera,
    solve_landmarks,
    verify_landmark_visibility,
)
from cym_photo_evidence import summarize_regions
from cym_photo_review import _report_rows
from cym_reference_colors import extract_colors
from cym_reference_landmarks import _edge_alignment, _geometry_edges, _photo_fields, supported_edges
from cym_views import SIZE


def _photo(path):
    with Image.open(path) as source:
        im = ImageOps.exif_transpose(source)
        shape = tuple(max(1, round(n * SIZE / max(im.size))) for n in im.size)
        return im.convert("RGBA").resize(shape, Image.Resampling.LANCZOS)


def _flat(photo):
    backdrop = Image.new("RGBA", photo.size, (244, 246, 249, 255))
    backdrop.alpha_composite(photo)
    return backdrop.convert("RGB")


def _jpeg(im):
    out = BytesIO()
    im.convert("RGB").save(out, "JPEG", quality=94, subsampling=0)
    return out.getvalue()


def _board(image, points=()):
    result = image.convert("RGB")
    pen = ImageDraw.Draw(result, "RGBA")
    font = ImageFont.load_default(size=13)
    w, h = result.size
    for limit, vertical in ((w, True), (h, False)):
        for c in range(50, limit, 50):
            line = [(c, 0), (c, h)] if vertical else [(0, c), (w, c)]
            pen.line(line, (12, 70, 144, 99 if c % 100 == 0 else 49))
            coords = [(c + 2, 3), (c + 2, h - 17)] if vertical else [(2, c + 1), (w - 26, c + 1)]
            for x, y in coords:
                pen.text(
                    (max(1, min(x, w - 26)), max(1, min(y, h - 16))),
                    str(c),
                    font=font,
                    fill="white",
                    stroke_width=2,
                    stroke_fill="#163755",
                )
    for i, (x, y) in enumerate(points):
        pen.ellipse((x - 4, y - 4, x + 4, y + 4), outline="#ff295f", width=2)
        pen.text((x + 6, y - 6), str(i + 1), font=font, fill="white", stroke_width=2, stroke_fill="#a3153f")
    return _jpeg(result)


def _geometry(v, f, photo, candidate):
    ids, depth = render_anchor_camera(v, f, photo, candidate)
    where = ids >= 0
    projection = project_landmarks(v, candidate)
    # Convert reciprocal depth to local pixel units for discontinuity tests.
    if candidate["camera"]["projection"] == "perspective" and where.any():
        scale = candidate["camera"]["focalPx"] / float(np.median(depth[where]))
        projection[:, 2] *= scale
        depth = depth.astype(float) * scale
    faces, reverse = np.unique(ids[where], return_inverse=True)
    tri = projection[f[faces]]
    a, b, c = tri.transpose(1, 0, 2)
    n = np.cross(b - a, c - a)
    n /= np.maximum(1.0e-14, np.linalg.norm(n, axis=1, keepdims=True))
    n *= np.where(n[:, 2:] < 0, -1.0, 1.0)
    normals = np.zeros(ids.shape + (3,), np.float32)
    normals[where] = n[reverse]
    return where, depth, normals


def _edge_review(v, f, photo, candidate, photo_xy):
    where, depth, normals = _geometry(v, f, photo, candidate)
    # Alpha restricts *where* we look. It is not an independent silhouette match.
    test = photo.copy()
    test.putalpha(Image.fromarray(np.where(where, np.asarray(photo)[:, :, 3], 0).astype(np.uint8)))
    fields = _photo_fields(test)
    info = dict(interiorEdgesSupported=False)
    lines = where & ~binary_erosion(where)
    if fields is not None:
        interior = fields["interior"]
        r = fields["radius"]
        for x, y in photo_xy:
            # No credit for re-detecting the features just used to fit the camera.
            interior[max(0, y - 3 * r) : y + 3 * r + 1, max(0, x - 3 * r) : x + 3 * r + 1] = False
        jump, fold = _geometry_edges(depth, normals, interior, r)
        edges = [_edge_alignment(e, fields) for e in (jump, fold)]
        info.update(depth=edges[0], crease=edges[1], interiorEdgesSupported=supported_edges(edges))
        lines |= np.logical_or.reduce([d > 0 for d in (*jump, *fold)])
    base = _flat(photo)
    tint = np.asarray(base).copy()
    tint[binary_dilation(lines)] = [0, 200, 240]
    light = np.clip(normals[where] @ np.array([-0.4, -0.4, 0.82]), 0.0, 1.0)
    solid = np.full(normals.shape, 248, np.uint8)
    solid[where] = (0.53 + 0.47 * light[:, None]) * [229.0, 231.0, 234.0]
    margin = max(2, int(np.ceil(max(candidate["errorsPx"][i] for i in candidate["inliers"]))) + 1)
    mask = binary_erosion(where, iterations=margin)
    test.putalpha(Image.fromarray(np.where(mask, np.asarray(test)[:, :, 3], 0).astype(np.uint8)))
    return info, [_jpeg(Image.fromarray(solid)), _jpeg(Image.blend(base, Image.fromarray(tint), 0.82))], test


def _palette(scene, view_id, masked, candidate):
    colors, strength, palette = extract_colors(masked)
    if len(palette) < 2:
        return dict(colorStatus="no_contrast"), []
    labels = scene.regions.labels
    obs = observe_anchor_camera(scene.v, scene.f, masked, candidate, colors, strength, labels)
    if np.count_nonzero(np.bincount(obs.colors)[1:]) < 2:
        return dict(colorStatus="insufficient_support"), []
    rows = summarize_regions(scene.v, scene.f, labels, scene.names, obs)
    display = {0: "#8f9baf"}
    display.update({r["id"]: "#%02x%02x%02x" % tuple(r["rgb"]) for r in palette})
    jpeg, _ = scene.views.render_variant(view_id, obs.colors, display)
    return dict(
        colorStatus="observations",
        palette=palette,
        leaves=_report_rows(rows),
        supportedPixels=int(obs.samples.sum()),
        omittedLeaves=max(0, len(rows) - 48),
    ), [jpeg]


def review_pose(scene, index, view_id, pairs=None):
    frame = scene.frames.get(view_id)
    if not frame or frame["revision"] != scene.revision or frame["filtered"]:
        raise ValueError("Use a current model view without clipping or hiding any surfaces")
    if type(index) is not int or not 0 <= index < len(scene.references):
        raise ValueError("Unknown reference")
    photo = _photo(scene.references[index])
    meta = dict(
        reference=index,
        view=view_id,
        revision=scene.revision,
        photoSize=list(photo.size),
        modelSize=[SIZE, SIZE],
    )

    def boards(matches=()):
        jpeg, _ = scene.views.render_variant(view_id, np.zeros(len(scene.f), np.uint8), {0: "#ede6df"})
        model = Image.open(BytesIO(jpeg))
        return [
            _board(_flat(photo), [row[:2] for row in matches]),
            _board(model, [row[2:] for row in matches]),
        ]

    if pairs is None:
        return dict(meta, status="grid", step=50, order="photoXY then modelXY, origin top left"), boards()
    if not 6 <= len(pairs) <= 12 or any(
        len(p) != 4 or any(type(x) is not int or not 0 <= x < m for x, m in zip(p, (*photo.size, SIZE, SIZE)))
        for p in pairs
    ):
        raise ValueError("Use 6–12 in-frame [photoX,photoY,modelX,modelY] integer points")
    xy = np.asarray(pairs)[:, :2]
    hits = [scene.views.pick(view_id, x, y) for _, _, x, y in pairs]
    missing = [i + 1 for i, hit in enumerate(hits) if hit is None]
    if missing:
        return dict(meta, status="abstain", reason="model_background", missesOneBased=missing), boards(pairs)
    world = np.asarray([p["point"] for p in hits])
    faces = [p["face"] for p in hits]
    fit = solve_landmarks(world, xy + 0.5, photo.size)
    candidate = fit.get("candidate")
    if not candidate:
        return dict(meta, status=fit["status"], reason=fit["reason"]), boards(pairs)
    visible = verify_landmark_visibility(scene.v, scene.f, world, faces, candidate, size=photo.size)
    meta.update(
        inliersOneBased=[i + 1 for i in candidate["inliers"]],
        rmsePx=candidate["rmsePx"],
        projection=candidate["camera"]["projection"],
    )
    if visible["status"] != "ok":
        failures = {str(i["index"] + 1): i["reason"] for i in visible["checks"] if i["reason"] != "visible"}
        return dict(meta, status="abstain", reason=visible["reason"], failedOneBased=failures), boards(pairs)
    try:
        evidence, images, masked = _edge_review(scene.v, scene.f, photo, candidate, xy)
    except ValueError as exc:
        if "budget" not in str(exc):
            raise
        return dict(meta, status="abstain", reason="projection_budget"), boards(pairs)
    ok = evidence["interiorEdgesSupported"]
    meta.update(
        evidence,
        order="fitted white geometry, then photo with cyan geometric edges",
        status="supported" if ok else "abstain",
        reason="visible_points_and_inner_edges" if ok else "insufficient_inner_edges",
    )
    if ok:
        meta.update(camera=candidate["camera"], labels=[hits[i]["label"] for i in candidate["inliers"]])
        observations, extra = _palette(scene, view_id, masked, candidate)
        meta.update(observations)
        if extra:
            images.extend(extra)
            meta["order"] += ", then observed colors on the source view (blue-grey unknown)"
    return meta, images
