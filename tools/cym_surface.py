"""Compete for native mesh faces using labeled surface samples."""

from collections.abc import Mapping, Sequence

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import dijkstra

from cym_patch import native_edge_keys, native_manifold_edges
from cym_regions import Regions, _integer, _label


# Cap the parent graph; other native faces are only scanned in blocks.
_MAX_PARENT_FACES = 2_000_000
_FACE_BLOCK = 250_000
_MAX_PARTS = 64
_MAX_SEEDS = 4096


def _bounded_sequence(values, maximum, name):
    if isinstance(values, np.ndarray):
        valid = values.ndim == 1
    else:
        valid = isinstance(values, Sequence) and not isinstance(values, (str, bytes))
    if not valid or not 1 <= len(values) <= maximum:
        raise ValueError(f'Expected 1-{maximum} {name}')
    return values


def _seed_inputs(seeds, face_count):
    if not isinstance(seeds, Mapping) or not 1 <= len(seeds) <= _MAX_PARTS:
        raise ValueError(f'Expected 1-{_MAX_PARTS} named seed groups')
    owner = {}
    for code, (name, ids) in enumerate(seeds.items(), 1):
        if not isinstance(name, str) or not name or name.strip() != name:
            raise ValueError('Seed group names must be nonempty and trimmed')
        ids = _bounded_sequence(ids, _MAX_SEEDS, 'seed faces per group')
        if len(owner) + len(ids) > _MAX_SEEDS:
            raise ValueError(f'Surface competition supports at most {_MAX_SEEDS} total seed faces')
        for value in ids:
            face = _integer(value, 'seed face ID')
            if not 0 <= face < face_count:
                raise ValueError(f'Seed face {face} is outside the native face range')
            if face in owner:
                raise ValueError(f'Seed face {face} occurs more than once')
            owner[face] = code
    return np.fromiter(owner, np.int64), np.fromiter(owner.values(), np.int32)


def _face_geometry(vertices, faces):
    normals = np.empty((len(faces), 3))
    area2 = np.empty(len(faces))
    with np.errstate(over='ignore', invalid='ignore', under='ignore'):
        for start in range(0, len(faces), _FACE_BLOCK):
            block = slice(start, start + _FACE_BLOCK)
            a, b, c = vertices[faces[block]].transpose(1, 0, 2)
            normals[block] = np.cross(b - a, c - a)
            area2[block] = np.hypot.reduce(normals[block], axis=1)
    if not np.isfinite(area2).all():
        raise ValueError('Parent area is outside the supported numerical range')
    np.divide(normals, area2[:, None], out=normals, where=area2[:, None] > 0)
    return normals, area2


def _crossing_weights(vertices, faces, a, b, normals, area2, crease):
    left, edge_slot = np.divmod(a, 3)
    right = b // 3
    endpoint = faces[left, edge_slot]
    edge_end = faces[left, (edge_slot + 1) % 3]
    opposite_a = faces[left, (edge_slot + 2) % 3]
    opposite_b = faces[right, (b % 3 + 2) % 3]
    origin = vertices[endpoint]
    edge = vertices[edge_end] - origin
    length = np.hypot.reduce(edge, axis=1)
    direction = edge / length[:, None]

    # In the unfolded triangles, join centroids through the finite edge.
    offset_a = (vertices[opposite_a] - origin) / 3
    offset_b = (vertices[opposite_b] - origin) / 3
    along_a = length / 3 + np.einsum('ij,ij->i', offset_a, direction)
    along_b = length / 3 + np.einsum('ij,ij->i', offset_b, direction)
    height_a = (area2[left] / length) / 3
    height_b = (area2[right] / length) / 3
    fraction = height_a / (height_a + height_b)
    crossing = np.clip(along_a * (1 - fraction) + along_b * fraction, 0, length)
    distance = np.hypot(crossing - along_a, height_a) + np.hypot(crossing - along_b, height_b)

    cosine = np.einsum('ij,ij->i', normals[left], normals[right])
    return distance * (1 + crease * ((1 - np.clip(cosine, -1, 1)) / 2))


def _block_outside_edges(faces, parent_mask, keys):
    """Close any candidate edge with an incidence outside the parents."""
    blocked = np.zeros(len(keys), dtype=bool)
    if not len(keys) or parent_mask.all():
        return blocked
    order = np.argsort(keys)
    sorted_keys = keys[order]
    for start in range(0, len(faces), _FACE_BLOCK):
        block = slice(start, start + _FACE_BLOCK)
        outside = faces[block][~parent_mask[block]]
        outside_keys = native_edge_keys(outside.ravel(), outside[:, [1, 2, 0]].ravel())
        matches = np.searchsorted(sorted_keys, outside_keys)
        in_range = matches < len(sorted_keys)
        matches, outside_keys = matches[in_range], outside_keys[in_range]
        blocked[order[matches[sorted_keys[matches] == outside_keys]]] = True
    return blocked


def _surface_graph(vertices, native_faces, faces, parent_mask, normals, area2, crease):
    a, b = native_manifold_edges(faces)
    valid = (area2[a // 3] > 0) & (area2[b // 3] > 0)
    a, b = a[valid], b[valid]
    keys = native_edge_keys(faces[a // 3, a % 3], faces[a // 3, (a % 3 + 1) % 3])
    open_edge = ~_block_outside_edges(native_faces, parent_mask, keys)
    a, b = a[open_edge], b[open_edge]
    left, right = a // 3, b // 3

    weights = np.empty(len(a))
    with np.errstate(over='ignore', invalid='ignore', divide='ignore', under='ignore'):
        for start in range(0, len(a), _FACE_BLOCK):
            block = slice(start, start + _FACE_BLOCK)
            weights[block] = _crossing_weights(vertices, faces, a[block], b[block],
                                               normals, area2, crease)
    max_cost = np.finfo(float).max / len(area2)
    if np.any(~np.isfinite(weights) | (weights <= 0) | (weights > max_cost)):
        raise ValueError('Surface path cost is outside the supported numerical range')

    # Oppositely oriented duplicate triangles can share all three edges.
    # Keep their cheapest crossing instead of summing parallel connections.
    low, high = np.minimum(left, right), np.maximum(left, right)
    order = np.lexsort((weights, high, low))
    low, high = low[order], high[order]
    first = np.empty(len(order), dtype=bool)
    first[:1] = True
    first[1:] = (low[1:] != low[:-1]) | (high[1:] != high[:-1])
    graph = coo_matrix((weights[order[first]], (low[first], high[first])),
                       shape=(len(area2), len(area2))).tocsr()
    return graph, a, b


def compete(regions, parents, seeds, crease=8.0, smooth=False):
    """Return int32 owners in native face order and JSON-ready partition stats.

    Owners are 1-based in seed-group order, including '?' for explicit keep
    samples. Zero means outside selection or unreachable. Stats report faces
    and world area per group (sizes, areas), and zero-owner parent faces
    (untouched). Only existing positive parent labels may be traversed.

    At a 180° fold the weight is (1 + crease) times the surface distance.
    A crease of zero uses distance alone. SciPy resolves exact path cost ties.
    With smooth=True, trim single-face protrusions and report smoothedFaces.
    """
    if not isinstance(regions, Regions):
        raise ValueError('Expected a Regions mesh')
    if not isinstance(smooth, (bool, np.bool_)):
        raise ValueError('Smooth must be a boolean')
    face_count = len(regions._faces)
    parents = [_label(value) for value in _bounded_sequence(parents, face_count, 'parent labels')]
    parent_labels = set(parents)
    if 0 in parent_labels or len(parent_labels) != len(parents):
        raise ValueError('Parent labels must be positive and unique')
    if (not isinstance(crease, (int, float, np.integer, np.floating))
            or isinstance(crease, (bool, np.bool_))):
        raise ValueError('Crease must be finite and nonnegative')
    try:
        crease = float(crease)
    except OverflowError as error:
        raise ValueError('Crease must be finite and nonnegative') from error
    if not np.isfinite(crease) or crease < 0:
        raise ValueError('Crease must be finite and nonnegative')

    seed_faces, seed_codes = _seed_inputs(seeds, face_count)
    vertices, faces = regions._vertices, regions._faces
    parent_mask = np.isin(regions.labels, np.asarray(parents, dtype=np.uint32))
    if np.count_nonzero(parent_mask) > _MAX_PARENT_FACES:
        raise ValueError(f'Surface competition supports at most {_MAX_PARENT_FACES} parent faces')
    if np.any(~parent_mask[seed_faces]):
        raise ValueError('Seed faces must belong to the selected parents')
    parent_faces = np.flatnonzero(parent_mask)
    if set(np.unique(regions.labels[parent_faces]).tolist()) != parent_labels:
        raise ValueError('Every parent label must have native faces')
    selected_seeds = np.searchsorted(parent_faces, seed_faces)
    selected_faces = faces[parent_faces]

    normals, area2 = _face_geometry(vertices, selected_faces)
    if np.any(area2[selected_seeds] <= 0):
        raise ValueError('Seed faces must not be degenerate')

    graph, a, b = _surface_graph(vertices, faces, selected_faces, parent_mask, normals, area2, crease)
    _, _, source = dijkstra(graph, directed=False, indices=selected_seeds,
                            return_predecessors=True, min_only=True)
    by_source = np.zeros(len(parent_faces), dtype=np.int32)
    by_source[selected_seeds] = seed_codes
    reached = source >= 0
    by_parent = np.zeros_like(by_source)
    by_parent[reached] = by_source[source[reached]]

    if smooth:
        from cym_seam import smooth_assignment

        by_parent, changed = smooth_assignment(
            vertices, faces, selected_faces, regions.labels[parent_faces], a, b,
            normals, by_parent, selected_seeds, list(seeds).index('?') + 1 if '?' in seeds else 0,
        )

    assignment = np.zeros(face_count, dtype=np.int32)
    assignment[parent_faces] = by_parent
    sizes = np.bincount(by_parent, minlength=len(seeds) + 1).tolist()
    areas = np.bincount(by_parent, weights=area2 / 2, minlength=len(seeds) + 1)[1:]
    if not np.isfinite(areas).all():
        raise ValueError('Partition area is outside the supported numerical range')
    stats = {'sizes': dict(zip(seeds, sizes[1:])), 'areas': dict(zip(seeds, areas.tolist())),
             'untouched': sizes[0]}
    if smooth:
        stats['smoothedFaces'] = changed
    return assignment, stats
