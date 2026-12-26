"""Auditable geometry evidence for an optional foot sidewall or sole candidate.

The helper never changes labels. It verifies a supplied native mask and emits
camera hints, so callers can keep the existing leaf and parent selections.
"""

from hashlib import sha256
from math import atan2, degrees

import numpy as np
from cym_patch import native_manifold_edges
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

_MAX_FACES = 1_500_000
_MAX_CANDIDATE = 120_000


def _face_digest(ids):
    return sha256(np.asarray(ids, dtype="<u4").tobytes()).hexdigest()


def _camera(normal):
    normal = np.asarray(normal, dtype=float)
    normal /= max(np.linalg.norm(normal), 1.0e-12)
    return {
        "azimuth": round(degrees(atan2(normal[0], -normal[1])) % 360.0, 2),
        "elevation": round(
            degrees(atan2(normal[2], np.hypot(normal[0], normal[1]))), 2
        ),
        "zoom": 1.0,
    }


def _inputs(vertices, faces, labels, parent, candidate):
    vertices, faces, labels = map(np.asarray, (vertices, faces, labels))
    if (
        vertices.ndim != 2
        or vertices.shape[1] != 3
        or vertices.dtype.kind not in "fiu"
        or not np.isfinite(vertices).all()
        or faces.ndim != 2
        or faces.shape[1] != 3
        or faces.dtype.kind not in "iu"
        or len(faces) > _MAX_FACES
        or (faces.size and (faces.min() < 0 or faces.max() >= len(vertices)))
        or labels.shape != (len(faces),)
        or labels.dtype.kind not in "iu"
    ):
        raise ValueError(
            "Expected finite native vertices, faces and one label per face"
        )
    if type(parent) is not int or parent <= 0:
        raise ValueError("Expected a positive parent label")
    candidate = np.unique(np.asarray(candidate, dtype=np.int64))
    if (
        candidate.ndim != 1
        or not len(candidate)
        or len(candidate) > _MAX_CANDIDATE
        or candidate[0] < 0
        or candidate[-1] >= len(faces)
        or not np.all(labels[candidate] == parent)
    ):
        raise ValueError(
            "Candidate must contain native faces from the requested parent"
        )
    return (
        vertices.astype(float, copy=False),
        faces.astype(np.uint32, copy=False),
        labels,
        candidate,
    )


def propose_foot_candidate(vertices, faces, labels, *, parent, candidate):
    """Describe one optional native foot mask without modifying ``labels``.

    ``candidate`` is a caller-selected native face mask, commonly a sidewall
    band found by a section detector. The returned facts are independently
    checkable by :func:`verify_foot_evidence`.
    """
    vertices, faces, labels, candidate = _inputs(
        vertices, faces, labels, parent, candidate
    )
    points = vertices[faces[candidate]].mean(axis=1)
    cross = np.cross(
        vertices[faces[candidate, 1]] - vertices[faces[candidate, 0]],
        vertices[faces[candidate, 2]] - vertices[faces[candidate, 0]],
    )
    areas = np.linalg.norm(cross, axis=1) * 0.5
    if not np.any(areas > 0):
        raise ValueError("Candidate has no nondegenerate native face")
    normals = cross / np.maximum(2.0 * areas[:, None], 1.0e-12)
    normal = np.average(normals, axis=0, weights=areas)
    if np.linalg.norm(normal) < 1.0e-8:
        _, _, vh = np.linalg.svd(
            points - np.average(points, axis=0, weights=areas), full_matrices=False
        )
        normal = vh[-1]
    normal /= np.linalg.norm(normal)
    center = np.average(points, axis=0, weights=areas)
    side = native_manifold_edges(faces)
    left, right = side[0] // 3, side[1] // 3
    inside = np.zeros(len(faces), dtype=bool)
    inside[candidate] = True
    crossing = inside[left] != inside[right]
    border = np.where(inside[left[crossing]], left[crossing], right[crossing])
    outside = np.where(inside[left[crossing]], right[crossing], left[crossing])
    outside_parent = (
        np.unique(labels[outside]) if len(outside) else np.empty(0, dtype=labels.dtype)
    )
    if len(outside_parent) != 1 or int(outside_parent[0]) == parent:
        raise ValueError("Candidate needs one named adjacent support label")
    local = np.flatnonzero(inside)
    local_index = np.full(len(faces), -1, dtype=np.int64)
    local_index[local] = np.arange(len(local))
    own = ~crossing & inside[left] & inside[right]
    graph = coo_matrix(
        (
            np.ones(np.count_nonzero(own), dtype=bool),
            (local_index[left[own]], local_index[right[own]]),
        ),
        shape=(len(local), len(local)),
    ).tocsr()
    component_count, components = connected_components(graph, directed=False)
    component_sizes = np.bincount(components)
    views = [_camera(normal), _camera(-normal)]
    return {
        "method": "native_foot_sidewall",
        "parent": int(parent),
        "nativeIds": candidate.astype("<u4").tolist(),
        "faceIndexSha256": _face_digest(candidate),
        "faceCount": len(candidate),
        "area": float(areas.sum()),
        "centerWorld": center.tolist(),
        "normalWorld": normal.tolist(),
        "supportLabel": int(outside_parent[0]),
        "boundaryEdges": len(border),
        "supportContactFaces": len(np.unique(outside)),
        "componentCount": int(component_count),
        "largestComponentFraction": float(component_sizes.max() / len(local)),
        "suggestedViews": views,
        "evidence": {
            "nativeManifoldBoundary": True,
            "singleAdjacentSupport": True,
            "allCandidateFacesInParent": True,
        },
    }


def verify_foot_evidence(vertices, faces, labels, ids, facts):
    """Recompute and validate an optional candidate's immutable geometry facts."""
    if not isinstance(facts, dict) or facts.get("method") != "native_foot_sidewall":
        raise ValueError("Unknown foot geometry evidence")
    candidate = np.asarray(ids, dtype=np.int64)
    recalculated = propose_foot_candidate(
        vertices, faces, labels, parent=int(facts["parent"]), candidate=candidate
    )
    for key in (
        "parent",
        "faceCount",
        "faceIndexSha256",
        "supportLabel",
        "boundaryEdges",
        "componentCount",
    ):
        if recalculated[key] != facts.get(key):
            raise ValueError(f"Foot geometry evidence changed: {key}")
    for key in ("area", "largestComponentFraction"):
        if not np.isclose(recalculated[key], facts.get(key), rtol=1.0e-6, atol=1.0e-8):
            raise ValueError(f"Foot geometry evidence changed: {key}")
    return True
