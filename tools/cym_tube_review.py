"""Review and replay a single native donor-to-receiver tube extension."""

import json
import re
from base64 import b64decode
from copy import deepcopy
from hashlib import sha256

import numpy as np
from cym_patch import native_edge_keys, native_manifold_edges
from cym_regions import _label
from cym_review_views import (
    _MIN_PIXELS,
    _camera_values,
    _check_current,
    _replay_raster,
    _separated,
    _snapshot_views,
    _view_ids,
)
from cym_tube_connections import propose_tube_connections
from cym_tube_geometry import _components
from cym_views import SIZE, _image

_OPERATION = "tube_extension"
_CANDIDATE = re.compile(r"tube_end_extension-[0-9a-f]{20}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_VISIBILITY = ["existingReceiver", "addedDonorFaces", "remainingDonor"]
_PALETTE = {0: "#c5cdd4", 1: "#466781", 2: "#e28c20", 3: "#586351"}
_LEGEND = {role: _PALETTE[i] for i, role in enumerate(_VISIBILITY, 1)}


def _candidate(value):
    if not isinstance(value, str) or not _CANDIDATE.fullmatch(value):
        raise ValueError("Choose a listed native tube extension ID")
    return value


def _digest(value):
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def _name(scene, label):
    name = scene.names.get(label)
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Choose existing named receiver and donor parts")
    return name


def _geometry(scene, parent, labels):
    result, stats = propose_tube_connections(scene.v, scene.f, labels, parent=parent)
    return result["extensions"], stats


def _named_candidates(scene, parent, labels):
    receiver_name = _name(scene, parent)
    rows, stats = _geometry(scene, parent, labels)
    options = {}
    for indices, facts in rows:
        donor = _label(facts.get("sourceParent"))
        if donor == parent or donor not in scene.names:
            continue
        if facts.get("targetParent") != parent or facts.get("method") != "tube_end_extension":
            raise ValueError("Invalid native donor-to-receiver proposal")
        candidate = _candidate(facts.get("candidateId"))
        if candidate in options:
            raise ValueError("Duplicate tube extension ID")
        row = {
            "candidate": candidate,
            "parent": parent,
            "parentName": receiver_name,
            "donor": donor,
            "donorName": _name(scene, donor),
            "addedFaces": len(indices),
            **{
                key: facts[key]
                for key in (
                    "axisWorld",
                    "centerWorld",
                    "normalWorld",
                    "radius",
                    "profileCoverage",
                    "stability",
                    "exactNativeRim",
                )
                if key in facts
            },
        }
        options[candidate] = indices, row
    return options, stats


def _labels_snapshot(scene, labels, names, revision, parent, donor):
    if (
        scene.revision != revision
        or not np.array_equal(labels, scene.regions.labels)
        or names != (_name(scene, parent), _name(scene, donor))
    ):
        raise ValueError("The tube review is stale. Render and inspect fresh views.")


def _loops_include(keys, affected):
    """Check that every material boundary changed by the proposal forms a native loop."""
    if not len(affected):
        return False
    edges = np.column_stack((keys >> 32, keys & 0xFFFFFFFF))
    points, inverse, degree = np.unique(edges, return_inverse=True, return_counts=True)
    left, right = inverse.reshape(-1, 2).T
    groups = _components(len(points), left, right)
    changed = np.unique(groups[left[np.isin(keys, affected)]])
    return bool(len(changed) and np.all(degree[np.isin(groups, changed)] == 2))


def _closed_exchange(faces, labels, parent, donor, indices):
    """Recheck donor ownership and old/new manifold rims before any edit."""
    ids = np.asarray(indices)
    if (
        ids.ndim != 1
        or not len(ids)
        or ids.dtype.kind not in "iu"
        or ids.min() < 0
        or ids.max() >= len(faces)
        or np.any(ids[1:] <= ids[:-1])
        or not np.all(labels[ids] == donor)
    ):
        raise ValueError("Tube extension is outside the named donor")
    affected = np.zeros(len(faces), dtype=bool)
    affected[ids] = True
    old_receiver = labels == parent
    old_donor = labels == donor
    if not old_receiver.any() or not (old_donor & ~affected).any():
        raise ValueError("Both named parts must remain present after a tube extension")
    slot_a, slot_b = native_manifold_edges(faces)
    a, offset = np.divmod(slot_a, 3)
    b = slot_b // 3
    keys = native_edge_keys(faces[a, offset], faces[a, (offset + 1) % 3])
    from_added_a, from_added_b = affected[a], affected[b]
    cut = from_added_a != from_added_b
    subfaces = faces[ids]
    rim_keys, incidence = np.unique(
        native_edge_keys(subfaces.ravel(), subfaces[:, [1, 2, 0]].ravel()), return_counts=True
    )
    if np.any(incidence > 2) or not np.array_equal(np.sort(keys[cut]), rim_keys[incidence == 1]):
        raise ValueError("Tube extension reaches an open or ambiguous native edge")
    local = from_added_a & from_added_b
    components = _components(len(faces), a[local], b[local])
    if len(np.unique(components[ids])) != 1:
        raise ValueError("Tube extension must be one connected native patch")
    old_pair = (old_receiver[a] & old_donor[b]) | (old_donor[a] & old_receiver[b])
    receiver, donor_left = old_receiver | affected, old_donor & ~affected
    new_pair = (receiver[a] & donor_left[b]) | (donor_left[a] & receiver[b])
    before_edges = old_donor[a] & old_donor[b]
    old_components = _components(len(faces), a[before_edges], b[before_edges])
    remainder = donor_left & (old_components == old_components[ids[0]])
    after_edges = remainder[a] & remainder[b]
    after_components = _components(len(faces), a[after_edges], b[after_edges])
    if len(np.unique(after_components[remainder])) != 1:
        raise ValueError("Tube extension would strand a disconnected donor fragment")
    if (
        np.any(cut & ~(old_pair | new_pair))
        or not _loops_include(keys[old_pair], keys[old_pair & ~new_pair])
        or not _loops_include(keys[new_pair], keys[new_pair & ~old_pair])
    ):
        raise ValueError("Tube extension does not replace a closed native donor-receiver rim")
    return ids.astype(np.uint32, copy=False), {
        "removedRimEdges": int(np.count_nonzero(old_pair & ~new_pair)),
        "introducedRimEdges": int(np.count_nonzero(new_pair & ~old_pair)),
    }


def _directions(cameras):
    if not isinstance(cameras, list) or not 2 <= len(cameras) <= 4:
        raise ValueError("Require two to four exact review cameras")
    directions = [_camera_values(camera) for camera in cameras]
    if not _separated(directions):
        raise ValueError("Use views at least 30 degrees apart")
    return directions


def _supported(samples, directions):
    usable = [
        direction for counts, direction in zip(samples, directions, strict=True) if min(counts) >= _MIN_PIXELS
    ]
    return _separated(usable)


def _raster_digest(ids, depth):
    digest = sha256()
    digest.update(np.ascontiguousarray(ids, dtype="<i8").data)
    digest.update(np.ascontiguousarray(depth, dtype="<f8").data)
    return digest.hexdigest()


def _native_digest(indices):
    return sha256(np.ascontiguousarray(indices, dtype="<u4").data).hexdigest()


def _proposal(scene, labels, cameras, row):
    bind = [
        _OPERATION,
        1,
        scene.fingerprint,
        row["revision"],
        row["candidate"],
        row["parent"],
        row["parentName"],
        row["donor"],
        row["donorName"],
        row["parentFacesBefore"],
        row["donorFacesBefore"],
        row["addedFaces"],
        cameras,
        row["rasterSha256"],
        row["visiblePixels"],
        row["nativeMaskSha256"],
        row["removedRimEdges"],
        row["introducedRimEdges"],
    ]
    digest = sha256(json.dumps(bind, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode())
    digest.update(np.ascontiguousarray(labels, dtype="<u4").data)
    return digest.hexdigest()


def _sample(scene, parent, candidate, cameras, *, images=False, expected_donor=None):
    directions = _directions(cameras)
    revision = scene.revision
    labels = scene.regions.labels.copy()
    candidates, _ = _named_candidates(scene, parent, labels)
    if candidate not in candidates:
        raise ValueError("Unknown or stale tube extension")
    indices, row = candidates[candidate]
    donor = row["donor"]
    if expected_donor is not None and donor != expected_donor:
        raise ValueError("The tube extension donor changed")
    indices, loop_evidence = _closed_exchange(scene.f, labels, parent, donor, indices)
    row.update(loop_evidence)
    overlay = np.zeros(len(labels), dtype=np.uint8)
    overlay[labels == parent] = 1
    overlay[labels == donor] = 3
    overlay[indices] = 2
    output = []
    row.update(
        revision=revision,
        parentFacesBefore=int(np.count_nonzero(labels == parent)),
        donorFacesBefore=int(np.count_nonzero(labels == donor)),
        visiblePixels=[],
        rasterSha256=[],
        nativeMaskSha256=_native_digest(indices),
    )
    for camera in cameras:
        # Rerasterize the unfiltered view. The cached display and its metadata
        # establish which camera the client actually requested.
        ids, depth, basis = _replay_raster(scene, camera)
        covered = ids[ids >= 0]
        counts = np.bincount(overlay[covered], minlength=4)
        row["visiblePixels"].append([int(n) for n in counts[1:]])
        row["rasterSha256"].append(_raster_digest(ids, depth))
        if images:
            output.append(_image(ids, depth, scene.views._normals, basis, overlay, "labels", _PALETTE))
    _labels_snapshot(scene, labels, (row["parentName"], row["donorName"]), revision, parent, donor)
    row["ready"] = _supported(row["visiblePixels"], directions)
    row["proposal"] = _proposal(scene, labels, cameras, row)
    return indices, row, output


def inspect_tube_extensions(scene, label, view_ids=None, candidate=None):
    """List extension IDs or review one using current unfiltered camera views."""
    scene._tube_review = None
    parent = _label(label)
    if view_ids is None:
        if candidate is not None:
            raise ValueError("Render current views to review one tube extension")
        candidates, stats = _named_candidates(scene, parent, scene.regions.labels.copy())
        return {
            "revision": scene.revision,
            "parent": parent,
            "parentName": _name(scene, parent),
            "candidates": [row for _, row in candidates.values()],
            "diagnostics": stats,
        }, []
    key = _candidate(candidate)
    ids = _view_ids(view_ids)
    revision, labels, history, metadata, _, cameras, _ = _snapshot_views(scene, ids)
    _, row, rendered = _sample(scene, parent, key, cameras, images=True)
    _check_current(scene, ids, revision, labels, history, metadata)
    row.update(
        views=ids,
        cameras=cameras,
        visibilityRoles=list(_VISIBILITY),
        legend=dict(_LEGEND),
        images=[sha256(image).hexdigest() for image in rendered],
    )
    scene._tube_review = deepcopy(row)
    return row, rendered


def _parameters(review, proposal):
    if (
        not isinstance(review, dict)
        or not _digest(proposal)
        or review.get("proposal") != proposal
        or review.get("ready") is not True
    ):
        raise ValueError("Review a visible tube extension in two current views first")
    return {
        "parent": _label(review["parent"]),
        "donor": _label(review["donor"]),
        "candidate": _candidate(review["candidate"]),
        "cameras": deepcopy(review["cameras"]),
        "proposal": proposal,
    }


def accept_tube_extension(scene, proposal):
    """Apply only the latest retained two-view review receipt."""
    review = getattr(scene, "_tube_review", None)
    params = _parameters(review, proposal)
    ids = _view_ids(review["views"])
    revision, _, _, _, _, cameras, _ = _snapshot_views(scene, ids)
    if (
        revision != review["revision"]
        or cameras != review["cameras"]
        or _name(scene, params["parent"]) != review["parentName"]
        or _name(scene, params["donor"]) != review["donorName"]
    ):
        raise ValueError("The tube extension review expired")
    result = scene.modify(_OPERATION, **params)
    scene._tube_review = None
    return result


def apply_tube_extension(scene, *, parent, donor, candidate, cameras, proposal):
    """Replay exact donor-face transfers from a fresh scene without cached frames."""
    parent, donor = _label(parent), _label(donor)
    if parent == donor or not _digest(proposal):
        raise ValueError("Invalid donor or tube extension proof")
    indices, row, _ = _sample(scene, parent, _candidate(candidate), cameras, expected_donor=donor)
    if row["proposal"] != proposal or row["ready"] is not True:
        raise ValueError("Stale, tampered or unsupported tube extension proof")
    scene.regions.labels[indices] = parent
    return {
        **{
            field: row[field]
            for field in (
                "parent",
                "parentName",
                "donor",
                "donorName",
                "candidate",
                "proposal",
                "nativeMaskSha256",
                "rasterSha256",
                "removedRimEdges",
                "introducedRimEdges",
                "addedFaces",
                "parentFacesBefore",
                "donorFacesBefore",
            )
        },
        "parentFacesAfter": row["parentFacesBefore"] + len(indices),
        "donorFacesAfter": row["donorFacesBefore"] - len(indices),
    }


def verify_review(views, args, data, result):
    """Check the tool trace against its observed render calls and JPEG images."""
    from cym_mcp import parse_index

    ids = _view_ids(args.get("view_ids"))
    directions = _directions(data.get("cameras"))
    images = [
        sha256(b64decode(block["data"], validate=True)).hexdigest()
        for block in result.get("content", ())
        if block.get("type") == "image" and block.get("data")
    ]
    revision = data.get("revision")
    sizes = [data.get(key) for key in ("parentFacesBefore", "donorFacesBefore", "addedFaces")]
    if (
        type(revision) is not int
        or revision < 0
        or data.get("views") != ids
        or data.get("visibilityRoles") != _VISIBILITY
        or data.get("legend") != _LEGEND
        or data.get("parent") != parse_index(args.get("label"))
        or _candidate(data.get("candidate")) != _candidate(args.get("candidate"))
        or _label(data.get("donor")) == _label(data.get("parent"))
        or any(
            not isinstance(data.get(key), str) or not data[key].strip() for key in ("parentName", "donorName")
        )
        or any(type(n) is not int or n <= 0 for n in sizes)
        or sizes[2] >= sizes[1]
        or any(type(data.get(k)) is not int or data[k] < 1 for k in ("removedRimEdges", "introducedRimEdges"))
        or not _digest(data.get("nativeMaskSha256"))
        or not _digest(data.get("proposal"))
        or len(images) != len(ids)
        or images != data.get("images")
        or len(directions) != len(ids)
        or any(
            k not in views or views[k][0] != revision or not np.allclose(views[k][1], direction)
            for k, direction in zip(ids, directions, strict=True)
        )
    ):
        raise ValueError("Stale or incomplete tube extension review")
    rasters, samples = data.get("rasterSha256"), data.get("visiblePixels")
    if (
        not isinstance(rasters, list)
        or len(rasters) != len(ids)
        or not all(map(_digest, rasters))
        or not isinstance(samples, list)
        or len(samples) != len(ids)
        or any(
            not isinstance(counts, list)
            or len(counts) != 3
            or any(type(n) is not int or n < 0 for n in counts)
            or sum(counts) > SIZE**2
            for counts in samples
        )
        or _supported(samples, directions) is not data.get("ready")
    ):
        raise ValueError("Invalid tube extension visibility evidence")
    return deepcopy(data)


def verify_edit(receipt, args, data):
    """Bind the edit and unchanged names to one verified tube review in the audit trail."""
    params = _parameters(receipt, args.get("proposal"))
    fields = (
        "parent",
        "parentName",
        "donor",
        "donorName",
        "candidate",
        "proposal",
        "nativeMaskSha256",
        "rasterSha256",
        "removedRimEdges",
        "introducedRimEdges",
        "addedFaces",
        "parentFacesBefore",
        "donorFacesBefore",
    )
    count = receipt["addedFaces"]
    if (
        any(data.get(field) != receipt[field] for field in fields)
        or data.get("changedFaces") != count
        or data.get("revision") != receipt["revision"] + 1
        or data.get("parentFacesAfter") != receipt["parentFacesBefore"] + count
        or data.get("donorFacesAfter") != receipt["donorFacesBefore"] - count
    ):
        raise ValueError("Tube extension edit differs from the reviewed native mask")
    return {"operation": _OPERATION, "parameters": params}
