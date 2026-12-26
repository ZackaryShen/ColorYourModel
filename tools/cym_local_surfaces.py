"""Parent-scoped geometry for optional fittings and observed relief."""

import numpy as np
from cym_disagreement_views import _raster_faces
from cym_review_views import _replay_raster
from cym_views import SIZE, _rasterize


class NoSharedRelief(ValueError):
    """The cameras do not support the same raised detail."""


def local_request(feature, boxes, parent, views):
    """Canonicalize the evidence query before it is bound to the proof."""
    if feature is None and boxes is None:
        return {}
    if feature == "domes" and parent is None and boxes is None and views is None:
        return {"feature": feature}
    if type(parent) is not int or parent <= 0:
        raise ValueError("Choose one named parent for a local review")
    if feature in ("fittings", "domes") and boxes is None:
        return {"feature": feature}
    if (
        feature not in ("relief", "plaque")
        or not isinstance(boxes, list)
        or not views
        or len(boxes) != len(views)
    ):
        raise ValueError("Relief and plaque reviews need one pixel box in each current view")
    for box in boxes:
        if (
            not isinstance(box, (tuple, list))
            or len(box) != 4
            or any(type(x) is not int or x < 0 or x >= SIZE for x in box)
            or box[0] >= box[2]
            or box[1] >= box[3]
        ):
            raise ValueError("Use inclusive [left, top, right, bottom] pixel coordinates")
    return {"feature": feature, "boxes": [list(box) for box in boxes]}


def _suggested_views(scene, facts):
    views = []
    center = facts["centerWorld"]
    for item in facts["cameras"]:
        if isinstance(item, dict):
            width = facts["evidence"]["apertureWidthWorld"]
            span = float(np.ptp(scene.v, axis=0).max())
            zoom = float(np.clip(0.34 * span / width, 1.0, 4.0))
            views.append({**item, "zoom": zoom, "focus": center})
        else:
            az, el, zoom, focus = item
            views.append({"azimuth": az, "elevation": el, "zoom": zoom, "focus": focus})
    return views


def reviewable_views(scene, cameras):
    """Preserve the viewing direction and target when widening expensive close-ups."""
    from cym_views import _orbit_angle

    result = []
    r = scene.views
    for shot in cameras:
        shot = dict(shot)
        for key in ("azimuth", "elevation"):
            if _orbit_angle(shot[key]) == 0:
                shot[key] = 0.0
        zoom = shot["zoom"]
        for scale in dict.fromkeys(min(z, zoom) for z in (zoom, 2, 1.5, 1, 0.75, 0.5, 0.35)):
            camera = {**shot, "zoom": scale}
            screen, *_ = r._project(**camera)
            offered = _raster_faces(screen, r._f, r._face_ids)
            if offered is not None and len(offered):
                result.append(camera)
                break
    return result


def _domes(scene, labels, names, parent, *, detail_version=None):
    from cym_dome_topology import dome_topology_for
    from cym_domed_geometry import propose_domed_candidates

    rows, stats = propose_domed_candidates(
        scene.v,
        scene.f,
        labels,
        parent=parent,
        repair_boundaries=detail_version == 3 and parent in names,
        topology_index=dome_topology_for(scene),
    )
    if parent in names:
        return rows, stats
    # A residual region can span unrelated objects. Only recover entire
    # closed details backed by a single known part, never its partial faces.
    recovered = []
    for ids, facts in rows:
        evidence = facts["evidence"]
        support = evidence["adjacentParents"]
        if (
            evidence["entireBaseBordersAdjacentParent"]
            and evidence["nativeRimClosed"]
            and len(support) == 1
            and support[0] in names
        ):
            recovered.append((ids, dict(facts, backingLabel=support[0])))
    return recovered, {**stats, "candidates": len(recovered), "residual": True}


def recovered_details(scene, original, names, parent, children):
    """Check every promotion against the unmodified source before keeping it standalone."""
    return (
        _exact_recovered_details(
            scene, original, names, parent, children, scene.regions.labels, scene.names
        )
        is not None
    )


def recovered_detail_backings(scene, original, names, parent, children, current, current_names):
    """Return the unique original support for each exact recovered native leaf."""
    matched = _exact_recovered_details(scene, original, names, parent, children, current, current_names)
    if matched is None:
        return None
    backings = {}
    for child, facts in matched.items():
        supports = {row.get("backingLabel") for row in facts}
        if len(supports) != 1 or None in supports:
            return None
        backings[child] = supports.pop()
    return backings


def _exact_recovered_details(scene, original, names, parent, children, current, current_names):
    if parent <= 0 or parent in current_names or not all(child in current_names for child in children):
        return None
    approved, _ = _domes(scene, original, names, parent)
    if len(children) > len(approved):
        return None
    matched = {}
    for child in children:
        ids = np.flatnonzero(current == child)
        facts = [
            facts
            for candidate, facts in approved
            if np.array_equal(ids, candidate)
        ]
        if not facts:
            return None
        matched[child] = facts
    return matched


def _dome_survey(scene, *, detail_version):
    # Cap repeated whole-mesh adjacency scans. Scoped queries remain available.
    labels, counts = np.unique(scene.regions.labels, return_counts=True)
    eligible = [int(labels[i]) for i in np.argsort(-counts, kind="stable") if labels[i] and counts[i] >= 22]
    groups, skipped = {}, []
    for parent in eligible[:32]:
        local, stats = fitting_options(scene, parent, "domes", detail_version=detail_version)
        groups.update(local)
        if stats.get("status") != "ok":
            skipped.append(parent)
    return groups, {"skippedParents": skipped + eligible[32:], "screened": min(len(eligible), 32)}


def _fits(scene, parent, detail_version):
    from cym_fit_geometry import propose_fit_candidates

    return propose_fit_candidates(
        scene.v, scene.f, scene.regions.labels, parent=parent,
        complete=detail_version is not None, refine=detail_version == 3,
    )


def fitting_options(scene, parent, feature, *, detail_version=None):
    args = (scene.v, scene.f, scene.regions.labels)
    if feature == "domes":
        if parent is None:
            return _dome_survey(scene, detail_version=detail_version)
        candidates, stats = _domes(scene, scene.regions.labels, scene.names, parent, detail_version=detail_version)
    else:
        from cym_socket_geometry import propose_socket_candidates

        caps, raised = _fits(scene, parent, detail_version)
        holes, recessed = propose_socket_candidates(*args, parent=parent)
        candidates = caps + holes
        stats = {"positive": raised, "negative": recessed}
    rows = []
    for ids, facts in candidates:
        row = {k: v for k, v in facts.items() if k not in ("cameras", "constraint", "nativeDigest")}
        row.setdefault("family", "fit")
        row.update(id=len(rows) + 1, faceCount=len(ids), suggestedViews=_suggested_views(scene, facts))
        rows.append((ids, row))
    return {parent: rows} if rows else {}, stats


def verify_fits(scene, parent, rows, overlay, chosen, feature, *, detail_version=None):
    """Only requested positive fits compile a fixed OpenSCAD template."""
    selected = [(key, r) for key, r in enumerate(rows, 2) if r["id"] in chosen and r["family"] != "socket"]
    if not selected:
        return
    if feature == "domes":
        from cym_domed_geometry import validate_domed_constraint as validate

        caps, _ = _domes(scene, scene.regions.labels, scene.names, parent, detail_version=detail_version)
    else:
        from cym_fit_geometry import validate_fit_constraint as validate

        caps, _ = _fits(scene, parent, detail_version)
    for key, row in selected:
        if row["id"] > len(caps):
            raise ValueError("Fit candidate changed during validation")
        ids, facts = caps[row["id"] - 1]
        if not np.array_equal(np.sort(ids), np.flatnonzero(overlay == key)):
            raise ValueError("Selected geometry differs from the regenerated fit")
        if not validate(scene.v, scene.f, ids, facts):
            raise ValueError("The fit failed its three-dimensional constraint")


def _detail_samples(scene, camera, box):
    from cym_relief_geometry import RELIEF_SAMPLE_SCALE

    r = scene.views
    screen, _, _, pixels_per_unit = r._project(*camera)
    scale = RELIEF_SAMPLE_SCALE
    x, y, right, bottom = box
    screen[:, :2] -= [x, y]
    screen[:, :2] *= scale
    size = (scale * (right - x + 1), scale * (bottom - y + 1))
    # Cull at the higher sampling rate; a thin facet may miss every base sample.
    offered = _raster_faces(screen, r._f, r._face_ids, viewport=size)
    if offered is None:
        raise ValueError("Relief close-up exceeds the raster budget. Use a wider view.")
    return _rasterize(screen, r._f, offered, None, viewport=size)[0], pixels_per_unit


def relief_options(scene, parent, cameras, boxes, frames, *, plaque=False, complete=False):
    from cym_plaque_geometry import PlaqueView, propose_plaque_candidate
    from cym_relief_geometry import ReliefView, propose_relief_candidate

    views = []
    rasters = []
    for i, (camera, box) in enumerate(zip(cameras, boxes, strict=True)):
        ids, depth, basis = _replay_raster(scene, camera, None if frames is None else frames[i])
        high, scale = _detail_samples(scene, camera, box)
        view = ReliefView(ids, depth, high, tuple(box), basis[2])
        views.append(PlaqueView(view, basis, scale) if plaque else view)
        rasters.append((ids, depth, basis))
    mask = scene.regions.labels == parent
    propose = propose_plaque_candidate if plaque else propose_relief_candidate
    candidate = propose(scene.f, views, allowed_faces=mask)
    if not len(candidate.face_ids):
        raise NoSharedRelief("No shared raised detail. Check the boxes and leave some smooth surface around it.")
    enclosed = 0
    if complete and plaque:
        from dataclasses import replace

        from cym_detail_holes import enclosed_detail_faces
        from cym_relief_geometry import _indexed_boundary

        extra = enclosed_detail_faces(scene.v, scene.f, scene.regions.labels, parent, candidate.face_ids)
        if len(extra):
            filled = np.union1d(candidate.face_ids, extra)
            boundary, sizes = _indexed_boundary(scene.f[filled])
            candidate = replace(
                candidate, face_ids=filled, boundary_edges=boundary, component_sizes=sizes,
                uncertain_face_ids=np.setdiff1d(candidate.uncertain_face_ids, extra),
            )
            enclosed = len(extra)
    evidence = {
        "components": len(candidate.component_sizes),
        "largestComponent": max(candidate.component_sizes),
        "unresolvedFaces": len(candidate.uncertain_face_ids),
        "boundaryEdges": len(candidate.boundary_edges),
        **({"enclosedFaces": enclosed} if enclosed else {}),
    }
    row = {
        "id": 1,
        "method": "raised_plaque" if plaque else "raised_relief",
        "family": "plaque" if plaque else "relief",
        "evidence": evidence,
        "faceCount": len(candidate.face_ids),
    }
    return [(candidate.face_ids, row)], rasters
