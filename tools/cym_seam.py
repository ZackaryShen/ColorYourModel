"""One-ring cleanup of a surface competition boundary."""
import numpy as np


# Treat visible creases as barriers; this pass only regularizes gentle surfaces.
_MAX_FOLD = np.deg2rad(35.0)
_MIN_COSINE = np.cos(_MAX_FOLD)
_FACE_BLOCK = 250_000


def _incident_counts(native_faces, vertices):
    """Count the complete native fans, including faces outside the parent."""
    counts = np.zeros(len(vertices), dtype=np.int64)
    for start in range(0, len(native_faces), _FACE_BLOCK):
        block = native_faces[start:start + _FACE_BLOCK].ravel()
        indices = np.searchsorted(vertices, block)
        in_range = indices < len(vertices)
        indices, block = indices[in_range], block[in_range]
        matches = indices[vertices[indices] == block]
        counts += np.bincount(matches, minlength=len(vertices))
    return counts


def _regular_fan(face, corner, count, faces, neighbors, normals, owners, old, new, tip):
    """Require a closed, gentle fan with a single sector of each owner."""
    vertex = faces[face, corner]
    first = face
    previous = old
    transitions = 0
    for visited in range(1, count + 1):
        adjacent = neighbors[face, corner]
        if adjacent < 0 or normals[face] @ normals[adjacent] <= _MIN_COSINE:
            return False
        face = adjacent
        if face == first:
            return visited == count and transitions + int(previous != old) == 2
        owner = owners[face]
        if owner != new and (tip or owner != old):
            return False
        transitions += int(owner != previous)
        previous = owner
        corner = int(np.argmax(faces[face] == vertex))
    return False


def smooth_assignment(vertices, native_faces, faces, parents, a, b, normals,
                      owners, seed_faces, abstain):
    """Return a cleaned copy of the selected owners and its changed face count.

    The paired slots a/b already exclude degenerate edges, nonmanifold or
    inconsistently oriented incidences, and incidences outside the selection.
    """
    owners = owners.copy()
    supported = (owners > 0) & (owners != abstain)
    left, right = a // 3, b // 3
    allowed = (parents[left] == parents[right]) & supported[left] & supported[right]
    boundary = allowed & (owners[left] != owners[right])
    candidates = np.unique(np.r_[left[boundary], right[boundary]])
    candidates = candidates[~np.isin(candidates, seed_faces)]
    if not len(candidates):
        return owners, 0

    neighbors = np.full(faces.shape, -1, dtype=np.int32)
    neighbors.flat[a[allowed]] = right[allowed]
    neighbors.flat[b[allowed]] = left[allowed]
    candidates = candidates[(neighbors[candidates] >= 0).all(axis=1)]
    if not len(candidates):
        return owners, 0
    vertices_in_band, fan_indices = np.unique(faces[candidates], return_inverse=True)
    counts = _incident_counts(native_faces, vertices_in_band)[fan_indices].reshape(-1, 3)
    changed = 0

    for face, fan_counts in zip(candidates, counts):
        adjacent = neighbors[face]
        around = owners[adjacent]
        old = owners[face]
        keep = around == old
        if np.count_nonzero(keep) != 1:
            continue
        shared = int(np.argmax(keep))
        tip = (shared + 2) % 3
        new = around[tip]
        if around[(shared + 1) % 3] != new:
            continue

        cosine = normals[adjacent] @ normals[face]
        if np.any(cosine <= _MIN_COSINE):
            continue
        xyz = vertices[faces[face]]
        length = np.linalg.norm(xyz[[1, 2, 0]] - xyz, axis=1)
        fold = np.arccos(np.clip(cosine, -1.0, 1.0))
        discounted = length * (1 - (fold / _MAX_FOLD)**2)
        # Require strict shortening; favor retaining crease-aligned edges.
        if length[shared] >= (1 - 1e-12) * length[~keep].sum():
            continue
        if discounted[shared] >= (1 - 1e-12) * discounted[~keep].sum():
            continue

        if all(_regular_fan(face, corner, count, faces, neighbors, normals, owners,
                            old, new, corner == tip)
               for corner, count in enumerate(fan_counts)):
            owners[face] = new
            changed += 1
    return owners, changed
