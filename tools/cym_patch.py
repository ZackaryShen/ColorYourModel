"""Extract a preview patch on a labeled triangle mesh in native face order."""

from operator import index

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components


def native_edge_keys(start, end):
    return ((np.minimum(start, end).astype(np.uint64) << 32)
            | np.maximum(start, end).astype(np.uint64))


def native_manifold_edges(faces):
    """Return paired flat face-edge slots with exactly two opposite incidences."""
    edge_start = faces.ravel()
    edge_end = faces[:, [1, 2, 0]].ravel()
    keys = native_edge_keys(edge_start, edge_end)
    order = np.argsort(keys, kind='stable')
    ordered = keys[order]
    offsets = np.r_[0, np.flatnonzero(ordered[1:] != ordered[:-1]) + 1, len(ordered)]
    pairs = offsets[:-1][np.diff(offsets) == 2]
    a, b = order[pairs], order[pairs + 1]
    paired = (a // 3 != b // 3) & (edge_start[a] == edge_end[b]) & (edge_start[a] != edge_end[a])
    return a[paired], b[paired]


def patch_faces(v, f, labels, seed, angle, first, end):
    """Return sorted uint32 face IDs reachable from seed inside [first, end).

    A crossing requires matching labels, exactly two incident faces in the
    entire mesh, opposite traversal of the shared indexed edge, and a normal
    angle within the inclusive degree limit. Label zero is a valid label.
    A degenerate seed is invalid. Degenerate neighbors cannot be crossed.
    """
    vertices, faces, labels = np.asarray(v), np.asarray(f), np.asarray(labels)
    max_id = np.iinfo(np.uint32).max
    if (vertices.ndim != 2 or vertices.shape[1] != 3 or not len(vertices)
            or len(vertices) > max_id or vertices.dtype.kind not in 'fiu'
            or not np.isfinite(vertices).all()):
        raise ValueError('Expected finite world-space XYZ vertices')
    if (faces.ndim != 2 or faces.shape[1] != 3 or not len(faces) or len(faces) > max_id
            or faces.dtype.kind not in 'iu' or faces.min() < 0 or faces.max() >= len(vertices)):
        raise ValueError('Expected valid native triangle indices')
    if (labels.shape != (len(faces),) or labels.dtype.kind not in 'iu'
            or labels.min() < 0 or labels.max() > max_id):
        raise ValueError('Expected one uint32 material label per native face')
    try:
        if any(isinstance(value, (bool, np.bool_)) for value in (seed, first, end)):
            raise TypeError
        seed, first, end = map(index, (seed, first, end))
    except TypeError as error:
        raise ValueError('Expected integer seed and face range') from error
    if not 0 <= first <= seed < end <= len(faces):
        raise ValueError('Seed must lie in the native face range')
    if (not isinstance(angle, (int, float, np.integer, np.floating))
            or isinstance(angle, (bool, np.bool_)) or not 0 <= angle <= 180):
        raise ValueError('Fold angle must be between 0 and 180 degrees')

    same = labels[first:end] == labels[seed]
    triangles = vertices[faces[first:end][same]].astype(np.float64)
    with np.errstate(over='ignore', invalid='ignore'):
        sides = triangles[:, 1:] - triangles[:, :1]
        scale = np.max(np.abs(sides), axis=2, keepdims=True)
        sides /= np.where(scale > 0, scale, 1)
        normals = np.cross(sides[:, 0], sides[:, 1])
    length = np.linalg.norm(normals, axis=1)
    valid = np.isfinite(length) & (length > 0)
    normal_by_face = np.zeros((end - first, 3), np.float64)
    normal_by_face[np.flatnonzero(same)[valid]] = normals[valid] / length[valid, None]
    if not np.any(normal_by_face[seed - first]):
        raise ValueError('Seed is a degenerate triangle')

    # Count every incidence before the material and range filter. A third face
    # from outside the requested part still makes the indexed edge ambiguous.
    a, b = native_manifold_edges(faces)
    left, right = a // 3, b // 3
    allowed = ((left >= first) & (left < end) & (right >= first) & (right < end)
               & (labels[left] == labels[seed]) & (labels[right] == labels[seed]))
    left, right = left[allowed] - first, right[allowed] - first

    normal_a, normal_b = normal_by_face[left], normal_by_face[right]
    sine = np.linalg.norm(np.cross(normal_a, normal_b), axis=1)
    cosine = np.einsum('ij,ij->i', normal_a, normal_b)
    open_edge = (np.any(normal_a, axis=1) & np.any(normal_b, axis=1)
                 & (np.arctan2(sine, cosine) <= np.deg2rad(angle) + 8 * np.finfo(float).eps))
    graph = coo_matrix((np.ones(np.count_nonzero(open_edge), dtype=np.uint8),
                        (left[open_edge], right[open_edge])), shape=(end - first, end - first)).tocsr()
    _, components = connected_components(graph, directed=False)
    return (np.flatnonzero(components == components[seed - first]) + first).astype(np.uint32)
