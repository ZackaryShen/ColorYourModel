"""Partition a figure label into connected patches for multiview review."""

import operator

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components, dijkstra


def _surface_graph(v, f, face_ids, parent):
    """Use opposite half-edges incident to exactly two distinct mesh faces."""
    # Sort the full mesh edge list because an edge shared by two parent faces
    # can still be non-manifold if a third incident face has a different label.
    edge_keys = np.empty((3, len(f)), dtype=np.uint64)
    for edge in range(3):
        start, end = f[:, edge], f[:, (edge + 1) % 3]
        edge_keys[edge] = np.minimum(start, end).astype(np.uint64) << 32
        edge_keys[edge] |= np.maximum(start, end).astype(np.uint64)
    keys = edge_keys.ravel()
    order = np.argsort(keys, kind='stable')
    sorted_keys = keys[order]
    changes = np.flatnonzero(sorted_keys[1:] != sorted_keys[:-1]) + 1
    bounds = np.r_[0, changes, len(keys)]
    pairs = bounds[:-1][np.diff(bounds) == 2]
    first, second = order[pairs], order[pairs + 1]
    left, right = first % len(f), second % len(f)
    opposite = f[left, first // len(f)] != f[right, second // len(f)]
    shared_edge = sorted_keys[pairs]
    edge_start = (shared_edge >> 32).astype(np.intp)
    edge_end = (shared_edge & 0xffffffff).astype(np.intp)
    keep = parent[left] & parent[right] & opposite & (left != right) & (edge_start != edge_end)
    left = np.searchsorted(face_ids, left[keep])
    right = np.searchsorted(face_ids, right[keep])
    edge_start, edge_end = edge_start[keep], edge_end[keep]

    triangles = v[f[face_ids]].astype(np.float64)
    centers = triangles.mean(axis=1)
    cross = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    double_area = np.linalg.norm(cross, axis=1)
    normals = cross / np.where(double_area > 0, double_area, 1)[:, None]

    # Unfold the two faces about their common edge to measure the crossing.
    # The 3D chord would make crossing a deep fold artificially cheap.
    edge_vector = np.asarray(v[edge_end], float) - v[edge_start]
    edge_length = np.linalg.norm(edge_vector, axis=1)
    along_edge = edge_vector / np.where(edge_length > 0, edge_length, 1)[:, None]
    along = np.einsum('ij,ij->i', centers[right] - centers[left], along_edge)
    across = (double_area[left] + double_area[right]) / (3 * np.where(edge_length > 0, edge_length, 1))
    cosine = np.einsum('ij,ij->i', normals[left], normals[right]).clip(-1, 1)
    displacement = centers[right] - centers[left]
    bend = np.einsum('ij,ij->i', normals[left] - normals[right], displacement)
    fold = 1 + (1 - cosine) * np.where(bend > 0, 3, 1)
    weight = np.hypot(along, across) * fold
    weight = np.maximum(weight, max(np.ptp(centers, axis=0).max(), 1) * np.finfo(float).eps)
    n = len(face_ids)
    graph = coo_matrix((np.r_[weight, weight], (np.r_[left, right], np.r_[right, left])),
                       shape=(n, n)).tocsr()
    return graph, centers, double_area * .5


def patches(v, f, parent, limit=12):
    """Return int32 patch IDs per face, with 0 outside the parent or on tiny islands.

    Positive IDs are connected by manifold edges within the parent label.
    Components smaller than a quarter of the nominal patch area are omitted.
    """
    return patch_layout(v, f, parent, limit)[0]


def patch_layout(v, f, parent, limit):
    """Also return neighboring patch IDs on the original manifold dual graph."""
    limit = operator.index(limit)
    result = np.zeros(len(f), dtype=np.int32)
    face_ids = np.flatnonzero(parent)
    if limit <= 0 or not len(face_ids):
        return result, {}
    graph, centers, areas = _surface_graph(v, f, face_ids, parent)
    n_components, component = connected_components(graph, directed=False)
    area_by_component = np.bincount(component, areas, minlength=n_components)
    order = np.argsort(-area_by_component, kind='stable')
    largest = area_by_component[order[0]]
    if largest == 0:
        return result, {}
    # Tiny disconnected islands should not consume the patch budget of the
    # main surface. A component earns a seed up front by relative area.
    substantial = order[area_by_component[order] >= largest / (4 * limit)]
    selected = substantial[:limit]
    sizes = np.bincount(component)
    grouped_faces = np.argsort(component, kind='stable')
    offsets = np.r_[0, np.cumsum(sizes)]

    def initial_seed(group):
        faces = grouped_faces[offsets[group]:offsets[group + 1]]
        center = np.average(centers[faces], axis=0, weights=areas[faces])
        return faces[np.argmin(np.square(centers[faces] - center).sum(axis=1))]

    active = np.isin(component, selected)
    nearest = np.full(len(face_ids), np.inf)
    seeds = [initial_seed(group) for group in selected]
    for seed in seeds:
        distance = dijkstra(graph, indices=seed)
        np.minimum(nearest, distance, out=nearest)
    # Farthest-point sampling gives each patch a useful interior witness
    # while surface distance prevents two almost-touching limbs from merging.
    active_count = int(active.sum())
    while len(seeds) < min(limit, active_count):
        seed = int(np.argmax(np.where(active, nearest, -1)))
        if nearest[seed] == 0:
            break
        seeds.append(seed)
        distance = dijkstra(graph, indices=seed)
        np.minimum(nearest, distance, out=nearest)

    _, _, sources = dijkstra(graph, indices=seeds, min_only=True, return_predecessors=True)
    seed_labels = np.zeros(len(face_ids), dtype=np.int32)
    seed_labels[seeds] = np.arange(1, len(seeds) + 1, dtype=np.int32)
    result[face_ids[active]] = seed_labels[sources[active]]
    a, b = graph.nonzero()
    ids = result[face_ids]
    cross = (ids[a] != ids[b]) & (ids[a] > 0) & (ids[b] > 0)
    neighbors = {i: set() for i in range(1, len(seeds)+1)}
    for left, right in zip(ids[a[cross]], ids[b[cross]]):
        neighbors[int(left)].add(int(right))
    return result, neighbors
