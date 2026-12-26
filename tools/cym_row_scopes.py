"""Read-only whole-part preferences from successfully replayed native row edits."""

import json
import re
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

import numpy as np
from cym_paint_groups import validate_groups
from cym_patch import native_manifold_edges
from cym_preview import read_layers
from cym_receipts import check_edit, current_call
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

_ROW = re.compile(r"row-[0-9a-f]{20}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_RESETS = {"reset", "shells", "rim", "motorcycle"}
_MAX_CERTIFICATES = 32
_MAX_LOCAL_FACES = 100_000
_MAX_SCENE_FACES = 1_500_000


@dataclass(frozen=True)
class _AcceptedRow:
    revision: int
    row_id: str
    step_digest: str
    first_face: int
    face_count: int
    face_digest: str
    pieces: tuple[str, ...]
    support_face: int
    support_digest: str
    minimum_shared_edges: int


def _digest(indices):
    return sha256(indices.astype("<u4", copy=False).tobytes()).hexdigest()


def _step_digest(step):
    raw = json.dumps(step, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(raw.encode("utf-8")).hexdigest()


def _partition_digests(labels, native):
    current = labels[native]
    order = np.argsort(current, kind="stable")
    ordered = current[order]
    bounds = np.r_[0, np.flatnonzero(ordered[:-1] != ordered[1:]) + 1, len(native)]
    return tuple(
        sorted(
            _digest(native[order[a:b]])
            for a, b in zip(bounds[:-1], bounds[1:], strict=True)
        )
    )


def _near_edges(scene, native):
    # Include every face capable of sharing an indexed edge, including third incidences.
    referenced = np.zeros(len(scene.v), dtype=bool)
    referenced[scene.f[native]] = True
    nearby = np.flatnonzero(np.count_nonzero(referenced[scene.f], axis=1) >= 2)
    if len(nearby) > _MAX_LOCAL_FACES:
        return None
    left, right = native_manifold_edges(scene.f[nearby])
    left_faces = nearby[left // 3]
    first = scene.f[left_faces, left % 3]
    end = scene.f[left_faces, (left + 1) % 3]
    valid = np.any(scene.v[first] != scene.v[end], axis=1)
    return left_faces[valid], nearby[right[valid] // 3]


def _single_support(scene, native, members):
    labels = scene.regions.labels
    nearby = _near_edges(scene, native)
    if nearby is None:
        return None
    left, right = nearby
    inside = np.zeros(len(labels), dtype=bool)
    inside[native] = True
    across = inside[left] != inside[right]
    left, right = left[across], right[across]
    border = np.where(inside[left], left, right)
    outside = np.where(inside[left], right, left)
    support_labels = np.unique(labels[outside])
    if len(support_labels) != 1 or int(support_labels[0]) not in scene.names:
        return None
    support = np.flatnonzero(labels == support_labels[0])
    confirmed, contacts = np.unique(labels[border], return_counts=True)
    if confirmed.tolist() != sorted(members) or len(support) > _MAX_LOCAL_FACES:
        return None
    nearby = _near_edges(scene, support)
    if nearby is None:
        return None
    left, right = nearby
    same = (labels[left] == support_labels[0]) & (labels[right] == support_labels[0])
    graph = coo_matrix(
        (
            np.ones(np.count_nonzero(same), dtype=bool),
            (
                np.searchsorted(support, left[same]),
                np.searchsorted(support, right[same]),
            ),
        ),
        shape=(len(support), len(support)),
    ).tocsr()
    _, shells = connected_components(graph, directed=False)
    if len(np.unique(shells[np.searchsorted(support, outside)])) != 1:
        return None
    return support, int(contacts.min())


def remember_accepted_row(scene, edit):
    """Capture a row immediately after native Scene.modify returns its accepted edit.

    Metadata alone cannot create evidence. The existing native replay already verifies
    proposal, visibility and image hashes before committing a step and its history.
    """
    revision = scene.revision
    if (
        not isinstance(edit, dict)
        or edit.get("revision") != revision
        or not scene.history
        or revision != len(scene.steps)
        or len(scene.f) > _MAX_SCENE_FACES
    ):
        return
    step = scene.steps[-1]
    if step["operation"] != "piece_row_split":
        return
    params = step["parameters"]
    parent, row_id = params.get("parent"), params.get("row_id")
    if (
        not isinstance(row_id, str)
        or not _ROW.fullmatch(row_id)
        or params.get("arrangement") is not None
        or edit.get("rowId") != row_id
        or edit.get("parent") != parent
        or edit.get("proposal") != params.get("proposal")
        or edit.get("keptPiece") != params.get("keep")
        or not isinstance(edit.get("proposal"), str)
        or not _DIGEST.fullmatch(edit["proposal"])
        or edit.get("remainderFaces") != 0
    ):
        return
    active_call = current_call.get()
    if active_call is not None:
        tool, arguments = active_call
        if tool != "split_piece_row":
            return
        try:
            check_edit(scene.steps, revision, tool, arguments, edit, required=True)
        except ValueError:
            return
    previous, original_names, *_ = scene.history[-1]
    labels = scene.regions.labels
    native = np.flatnonzero(previous == parent)
    splits = edit.get("splits")
    if (
        parent not in original_names
        or not 3 <= len(native) <= _MAX_LOCAL_FACES
        or not isinstance(splits, list)
        or not 3 <= len(splits) <= 64
        or any(
            not isinstance(item, dict)
            or type(item.get("label")) is not int
            or type(item.get("faces")) is not int
            for item in splits
        )
    ):
        return
    members, counts = np.unique(labels[native], return_counts=True)
    recorded = {item["label"]: item["faces"] for item in splits}
    if (
        len(members) != len(splits)
        or recorded != dict(zip(members.tolist(), counts.tolist(), strict=True))
        or any(label not in scene.names for label in recorded)
        or not np.array_equal(np.flatnonzero(np.isin(labels, members)), native)
        or edit.get("changedFaces") != len(native) - recorded.get(parent, 0)
    ):
        return
    support = _single_support(scene, native, members.tolist())
    if support is None:
        return
    support_native, minimum_edges = support
    evidence = _AcceptedRow(
        revision,
        row_id,
        _step_digest(step),
        int(native[0]),
        len(native),
        _digest(native),
        _partition_digests(labels, native),
        int(support_native[0]),
        _digest(support_native),
        minimum_edges,
    )
    known = getattr(scene, "_accepted_row_scopes", ())
    if evidence not in known:
        scene._accepted_row_scopes = (*known, evidence)[-_MAX_CERTIFICATES:]


def _active_steps(steps):
    active = []
    for revision, step in enumerate(steps, 1):
        if step["operation"] == "undo":
            if active:
                active.pop()
        else:
            active.append(revision)
    latest_reset = max(
        (i for i in active if steps[i - 1]["operation"] in _RESETS), default=0
    )
    return {revision for revision in active if revision > latest_reset}


def preferred_row_scopes(scene, previous, *, groups=None):
    """Return exact current whole groups to list first in review menus.

    `previous` is the trusted native preview used as the refinement prior. `groups`
    supplies the established assembly selections, or defaults to the live scene groups.
    This function leaves all selectable leaves, groups and the replay log intact.
    """
    known = getattr(scene, "_accepted_row_scopes", ())
    if not known or previous is None:
        return []
    revision = scene.revision
    active = _active_steps(scene.steps)
    available = [
        row
        for row in known
        if row.revision in active
        and row.step_digest == _step_digest(scene.steps[row.revision - 1])
    ]
    if not available:
        return []
    if groups is None:
        groups = getattr(scene, "kept_parts", None) or scene.paint_groups
    try:
        validated = validate_groups(groups, scene.names)
        if not validated:
            return []
        original, names, _, _ = read_layers(Path(previous), scene)
    except (OSError, ValueError):
        return []
    by_members = {frozenset(item["members"]): item for item in validated}
    labels = scene.regions.labels
    found = {}
    for row in available:
        parent = int(original[row.first_face])
        if parent not in names:
            continue
        native = np.flatnonzero(original == parent)
        if len(native) != row.face_count or _digest(native) != row.face_digest:
            continue
        members = np.unique(labels[native]).tolist()
        group = by_members.get(frozenset(members))
        if (
            group is None
            or not np.array_equal(np.flatnonzero(np.isin(labels, members)), native)
            or _partition_digests(labels, native) != row.pieces
        ):
            continue
        support = int(labels[row.support_face])
        if (
            support not in scene.names
            or _digest(np.flatnonzero(labels == support)) != row.support_digest
        ):
            continue
        found[parent] = {
            "sourceParent": parent,
            "originalName": names[parent]["name"],
            "name": group["name"],
            "members": members,
            "rowId": row.row_id,
            "faceCount": row.face_count,
            "faceIndexSha256": row.face_digest,
            "evidence": {
                "method": "shared_native_row_support",
                "supportLabel": support,
                "pieceCount": len(members),
                "minimumSharedEdges": row.minimum_shared_edges,
            },
        }
    return (
        [found[parent] for parent in sorted(found)]
        if scene.revision == revision
        else []
    )
