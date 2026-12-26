"""Read-only scope choices over existing named leaves and native mesh faces."""

import itertools
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
from math import atan2, degrees, isfinite
from uuid import uuid4

import numpy as np
from cym_assembly_geometry import propose_assembly_groups
from cym_recovered_scopes import load_recovered_scope_source
from cym_regions import _integer, _label
from cym_review_views import _check_current
from cym_surface import _face_geometry
from cym_views import _camera

__all__ = ["inspect_selection_scopes", "load_recovered_scope_source", "preview_selection_scope"]

_CONTEXT = "#bcc6d1"
_HIGHLIGHT = "#ff9254"


@dataclass(frozen=True)
class _ScopeReview:
    proposal: str
    revision: int
    leaf: int
    labels: np.ndarray
    names: dict
    groups: tuple
    exported: bool
    scopes: tuple[dict, ...]


def _group_sources(scene):
    # A geometry edit retires the paint layer, but Scene keeps the original
    # provenance records so that the organizer can still validate its input.
    assembly = list(scene.paint_groups)
    live = {frozenset(row["members"]) for row in assembly}
    original = getattr(scene, "kept_parts", ()) or ()
    if getattr(scene, "parts_digest", None):
        original = [row for row in original if frozenset(row["members"]) in live]
    layers = (
        ("original", original),
        ("assembly", assembly),
        ("family", getattr(scene, "paint_families", ()) or ()),
    )
    return tuple(
        (kind, row["name"], tuple(sorted(row["members"])))
        for kind, rows in layers
        for row in rows
    )


def _scope_members(values, names, counts, *, minimum=2):
    if not isinstance(values, (tuple, list)):
        return ()
    try:
        members = tuple(sorted(map(_label, values)))
    except ValueError:
        return ()
    if (
        len(members) < minimum
        or len(set(members)) != len(members)
        or any(key <= 0 or key not in names or key not in counts for key in members)
    ):
        return ()
    return members


def _face_ids(labels, members):
    return np.flatnonzero(np.isin(labels, members)).astype(np.uint32)


def _face_digest(indices):
    return sha256(indices.astype("<u4", copy=False).tobytes()).hexdigest()


def _overlaps(members, prior):
    records = []
    keys = set(members)
    for kind, name, saved in prior:
        other = set(saved)
        common = keys & other
        if common and keys != other:
            relation = (
                "within" if keys < other else "contains" if keys > other else "crossing"
            )
            records.append(
                {
                    "kind": kind,
                    "name": name,
                    "members": list(saved),
                    "sharedMembers": sorted(common),
                    "relation": relation,
                }
            )
    return records


def _camera_hint(direction):
    x, y, z = direction
    return {
        "azimuth": round(degrees(atan2(x, -y)) % 360, 2) % 360,
        "elevation": round(degrees(atan2(z, np.hypot(x, y))), 2),
    }


def _hint_list(hints):
    cameras = []
    for hint in hints:
        if not isinstance(hint, dict):
            continue
        azimuth, elevation = hint.get("azimuth"), hint.get("elevation")
        if (
            type(azimuth) not in (float, int)
            or type(elevation) not in (float, int)
            or not -36_000 <= azimuth <= 36_000
            or not -90 <= elevation <= 90
            or not isfinite(azimuth)
            or not isfinite(elevation)
        ):
            continue
        camera = {"azimuth": float(azimuth % 360), "elevation": float(elevation)}
        if camera not in cameras:
            cameras.append(camera)
        if len(cameras) == 4:
            break
    return cameras


def _cameras(scene, labels, members, indices):
    # Estimate a direction from each member without letting dense tessellation
    # drown out the other members. These are hints, not visibility guarantees.
    index_labels = labels[indices]
    order = np.argsort(index_labels, kind="stable")
    sorted_labels = index_labels[order]
    boundaries = np.r_[
        0, np.flatnonzero(sorted_labels[:-1] != sorted_labels[1:]) + 1, len(order)
    ]
    per_member = min(256, max(1, 4096 // len(members)))
    sampled = [
        order[np.linspace(start, end - 1, min(per_member, end - start), dtype=np.intp)]
        for start, end in itertools.pairwise(boundaries)
    ]
    faces = scene.f[indices[np.concatenate(sampled)]]
    referred, inverse = np.unique(faces, return_inverse=True)
    normals, areas = _face_geometry(
        scene.v[referred].astype(float), inverse.reshape(-1, 3)
    )
    if not np.any(areas > 0):
        return []
    outward = areas @ normals
    if np.linalg.norm(outward) < 0.12 * areas.sum():
        _, axes = np.linalg.eigh((normals * areas[:, None]).T @ normals)
        outward = axes[:, -1]
    outward /= np.linalg.norm(outward)
    basis = np.eye(3)[np.argmin(np.abs(outward))]
    tangent = np.cross(outward, basis)
    tangent /= np.linalg.norm(tangent)
    return [
        _camera_hint(outward),
        _camera_hint(outward + 0.73 * tangent),
        _camera_hint(-outward),
    ]


def _assert_current(scene, revision, labels, names, groups, exported):
    if (
        scene.revision != revision
        or scene.exported != exported
        or scene.views._labels is not labels
        or scene.names != names
        or _group_sources(scene) != groups
        or not np.array_equal(scene.regions.labels, labels)
    ):
        raise ValueError("The selection scopes are stale. Inspect this leaf again.")


def inspect_selection_scopes(scene, leaf, *, assembly_candidates=None, recovered_source=None):
    """List reversible selections that contain one currently named leaf.

    Pass the first result from `propose_assembly_groups` or a provider taking
    the current labels and named IDs. Equal member sets share one scope.
    Pass a pinned recovered_source to include independently supported details.
    IDs are valid only for this scene's newest returned proposal.
    """
    leaf = _label(leaf)
    renderer = scene.views
    latest = object()
    with renderer._lock:
        scene._selection_scopes_review = latest
        revision, labels, names = scene.revision, renderer._labels, dict(scene.names)
        groups, exported = _group_sources(scene), scene.exported
    keys, amounts = np.unique(labels, return_counts=True)
    counts = dict(zip(keys.tolist(), amounts.tolist(), strict=True))
    if leaf <= 0 or leaf not in names or leaf not in counts:
        raise ValueError("Choose an existing named leaf with native faces")

    catalog = {(leaf,): {"kind": "leaf", "name": names[leaf], "sources": []}}
    saved = []
    for kind, name, values in groups:
        members = _scope_members(values, names, counts)
        if not members:
            continue
        saved.append((kind, name, members))
        if leaf in members:
            row = catalog.setdefault(
                members, {"kind": kind, "name": name, "sources": []}
            )
            source = {"kind": kind, "name": name}
            if source not in row["sources"]:
                row["sources"].append(source)

    if recovered_source is not None:
        for support, members, details in recovered_source.candidates(scene, labels, names):
            if leaf not in members:
                continue
            row = catalog.setdefault(
                members,
                {"kind": "backed_detail", "name": f"{names[support]} with recovered details", "sources": []},
            )
            row["sources"].append({
                "kind": "backed_detail", "backingLabel": support, "recoveredMembers": list(details),
                "sourceSha256": recovered_source.digest,
            })

    if assembly_candidates is None:
        assembly_candidates, _ = propose_assembly_groups(
            scene.v, scene.f, labels, named=tuple(names)
        )
    elif callable(assembly_candidates):
        assembly_candidates = assembly_candidates(labels, tuple(names))
    for candidate in assembly_candidates:
        if not isinstance(candidate, dict):
            continue
        members = _scope_members(candidate.get("members"), names, counts)
        if leaf not in members:
            continue
        method = candidate.get("method")
        if not isinstance(method, str) or not method:
            continue
        row = catalog.setdefault(
            members, {"kind": "geometry", "name": "Geometric selection", "sources": []}
        )
        source = {"kind": "geometry", "method": method}
        if source not in row["sources"]:
            row["sources"].append(source)
        supplied = candidate.get("cameras")
        if isinstance(supplied, (tuple, list)):
            row["cameras"] = _hint_list([*row.get("cameras", []), *supplied])

    scopes = []
    for index, (members, row) in enumerate(catalog.items(), 1):
        indices = _face_ids(labels, members)
        cameras = row.pop("cameras", []) or _cameras(scene, labels, members, indices)
        scopes.append(
            dict(
                row,
                id=index,
                members=list(members),
                faceCount=len(indices),
                faceIndexSha256=_face_digest(indices),
                cameras=cameras,
                overlaps=_overlaps(members, saved),
            )
        )
    proposal = uuid4().hex
    with renderer._lock:
        if scene._selection_scopes_review is not latest:
            raise ValueError("A newer leaf inspection replaced these selection scopes")
        _assert_current(scene, revision, labels, names, groups, exported)
        scene._selection_scopes_review = _ScopeReview(
            proposal, revision, leaf, labels, names, groups, exported, tuple(scopes)
        )
    return {
        "revision": revision,
        "leaf": leaf,
        "proposal": proposal,
        "scopes": deepcopy(scopes),
    }


def _fallback_cameras(scene, view, labels, native, hidden, scope):
    if not hidden:
        return []
    hidden_native = native[np.isin(labels[native], hidden)]
    preferred = _cameras(scene, labels, hidden, hidden_native)
    facing = _camera(view.azimuth, view.elevation)[2]
    suggestions = [*preferred, *scope["cameras"], _camera_hint(-facing)]
    result = []
    directions = [facing]
    # Restore whole-model framing at the same orbit if focus or zoom hid the target.
    if view.focus is not None or view.zoom != 1:
        result.append(
            {
                "azimuth": float(view.azimuth % 360),
                "elevation": float((view.elevation + 180) % 360 - 180),
                "zoom": 1.0,
            }
        )
    for camera in suggestions:
        direction = _camera(camera["azimuth"], camera["elevation"])[2]
        if any(direction @ other > 0.96 for other in directions):
            continue
        directions.append(direction)
        result.append({**camera, "zoom": 1.0})
        if len(result) == 4:
            break
    return result


def preview_selection_scope(scene, proposal, scope_id, view_id):
    """Highlight exactly one scope against the current unfiltered view's context."""
    scope_id = _integer(scope_id, "scope ID")
    renderer = scene.views
    with renderer._lock:
        review = getattr(scene, "_selection_scopes_review", None)
        if (
            not isinstance(review, _ScopeReview)
            or not isinstance(proposal, str)
            or proposal != review.proposal
        ):
            raise ValueError("Choose a scope from the current selection proposal")
        _assert_current(
            scene,
            review.revision,
            review.labels,
            review.names,
            review.groups,
            review.exported,
        )
        if not 1 <= scope_id <= len(review.scopes):
            raise ValueError("Choose a listed selection scope ID")
        if not isinstance(view_id, str) or not view_id:
            raise ValueError("Choose a current unfiltered native view")
        view, meta = renderer._history.get(view_id), scene.frames.get(view_id)
        if (
            view is None
            or meta is None
            or meta.get("revision") != review.revision
            or meta.get("filtered") is not False
            or any(getattr(view, key) is not None for key in ("only", "hide", "clip"))
        ):
            raise ValueError(
                "Choose a current view without filters, clips or isolation"
            )

    scope = review.scopes[scope_id - 1]
    native = _face_ids(review.labels, scope["members"])
    if _face_digest(native) != scope["faceIndexSha256"]:
        raise ValueError("The selected native faces changed. Inspect this leaf again.")
    overlay = np.zeros(len(review.labels), dtype=np.uint8)
    overlay[native] = 1
    try:
        jpeg, visible = renderer.render_variant(
            view_id, overlay, {0: _CONTEXT, 1: _HIGHLIGHT}
        )
        pixels = renderer.variant_pixels(view_id, overlay)
    except KeyError as error:
        raise ValueError(
            "This view is no longer current. Render a new view."
        ) from error
    shown = visible[overlay[visible] != 0]
    visible_members = np.unique(review.labels[shown]).tolist()
    hidden_members = sorted(set(scope["members"]) - set(visible_members))
    status = (
        "not_visible"
        if not visible_members
        else "partial"
        if hidden_members
        else "visible"
    )
    fallback = _fallback_cameras(
        scene, view, review.labels, native, hidden_members, scope
    )
    _check_current(scene, [view_id], review.revision, review.labels, [view], [meta])
    with renderer._lock:
        if getattr(scene, "_selection_scopes_review", None) is not review:
            raise ValueError("Choose a scope from the current selection proposal")
        _assert_current(
            scene,
            review.revision,
            review.labels,
            review.names,
            review.groups,
            review.exported,
        )
    return {
        "revision": review.revision,
        "leaf": review.leaf,
        "proposal": proposal,
        "viewId": view_id,
        "scope": deepcopy(scope),
        "visibleFaceCount": len(shown),
        "visiblePixels": int(pixels[1]),
        "status": status,
        "visibleMembers": visible_members,
        "hiddenMembers": hidden_members,
        "fallbackCameras": fallback,
        "highlightColor": _HIGHLIGHT,
    }, jpeg
