"""Find small donor-label islands enclosed by one named region on the native mesh."""

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from cym_patch import native_edge_keys, native_manifold_edges
from cym_regions import _integer, _label
from cym_surface import _block_outside_edges, _face_geometry


_MAX_ISLAND_FRACTION = .0025
_MAX_TARGET_FRACTION = .01
_MAX_DONOR_FRACTION = .01
# Reject near-reversed surfaces and holes with a perimeter to area ratio far
# above that of a compact patch. A circle scores 1; a 14:1 rectangle scores ~5.
_MIN_NORMAL_COSINE = -np.sqrt(.5)
_MAX_COMPACTNESS = 5.


def _disk_boundary(vertices, faces, starts, ends, area):
    following = dict(zip(starts, ends))
    if len(following) != len(starts) or following.keys() != set(ends):
        return False
    origin = next(iter(following))
    tip = following[origin]
    length = 1
    while tip != origin and length < len(following):
        tip = following[tip]
        length += 1
    if length != len(following) or tip != origin:
        return False
    # A single boundary loop around a disk has Euler characteristic one.
    if len(np.unique(faces)) - (3 * len(faces) + length) // 2 + len(faces) != 1:
        return False
    perimeter = np.hypot.reduce(vertices[ends] - vertices[starts], axis=1).sum()
    return perimeter / np.sqrt(area) <= np.sqrt(4 * np.pi * _MAX_COMPACTNESS)


def enclosed(regions, names, donor, targets, max_faces=24) -> tuple[dict[int, list[int]], dict]:
    """Propose sorted native faces without editing the labels.

    Each island is at most 0.25% of its target area. Admit smallest islands
    first, up to 1% per target and 1% of the donor for the whole operation.
    """
    donor = _label(donor)
    max_faces = _integer(max_faces, 'maximum island face count')
    if not 1 <= max_faces <= 64:
        raise ValueError('Maximum island face count must be in [1, 64]')
    try:
        targets = [_label(target) for target in targets]
    except TypeError as error:
        raise ValueError('Expected a sequence of target labels') from error
    ids = [donor, *targets]
    if not targets or len(set(ids)) != len(ids) or any(
        not label or not isinstance(names.get(label), str) or not names[label].strip() for label in ids
    ):
        raise ValueError('Use distinct positive named donor and target labels')

    mask = np.isin(regions.labels, np.asarray(ids, dtype=np.uint32))
    native_ids = np.flatnonzero(mask)
    labels = regions.labels[mask]
    if set(np.unique(labels).tolist()) != set(ids):
        raise ValueError('Each label must have native faces')
    vertices = regions._vertices
    faces = regions._faces[mask]
    normals, area2 = _face_geometry(vertices, faces)
    areas = area2 / 2
    if not np.isfinite(areas.sum()):
        raise ValueError('Island area is outside the supported numerical range')

    a, b = native_manifold_edges(faces)
    left, right = a // 3, b // 3
    valid = ((areas[left] > 0) & (areas[right] > 0)
             & (np.einsum('ij,ij->i', normals[left], normals[right]) >= _MIN_NORMAL_COSINE))
    a, b = a[valid], b[valid]
    keys = native_edge_keys(faces[a // 3, a % 3], faces[a // 3, (a % 3 + 1) % 3])
    allowed = ~_block_outside_edges(regions._faces, mask, keys)
    a, b = a[allowed], b[allowed]
    neighbors = np.full(faces.size, -1, dtype=np.intp)
    neighbors[a], neighbors[b] = b // 3, a // 3
    neighbors = neighbors.reshape(-1, 3)

    left, right = a // 3, b // 3
    same_label = labels[left] == labels[right]
    graph = coo_matrix((np.ones(np.count_nonzero(same_label), np.uint8),
                        (left[same_label], right[same_label])), shape=(len(faces), len(faces))).tocsr()
    count, components = connected_components(graph, directed=False)
    component_sizes = np.bincount(components, minlength=count)
    component_areas = np.bincount(components, weights=areas, minlength=count)
    donor_faces = np.flatnonzero(labels == donor)
    largest_donor = component_areas[components[donor_faces]].max()
    donor_area = float(areas[donor_faces].sum())
    _, label_slots = np.unique(labels, return_inverse=True)
    label_areas = dict(zip(sorted(ids), np.bincount(label_slots, weights=areas).tolist()))

    small = ((component_sizes <= max_faces) & (component_areas > 0)
             & (component_areas < largest_donor))
    small_donor = donor_faces[small[components[donor_faces]]]
    order = small_donor[np.argsort(components[small_donor], kind='stable')]
    candidates = []
    cuts = np.r_[0, np.flatnonzero(np.diff(components[order])) + 1, len(order)]
    for start, stop in zip(cuts[:-1], cuts[1:]):
        island = order[start:stop]
        if not len(island):
            continue
        area = float(component_areas[components[island[0]]])
        adjacent = neighbors[island]
        if np.any(adjacent < 0):
            continue
        rows, slots = np.nonzero(labels[adjacent] != donor)
        if len(rows) < 3:
            continue
        rim = adjacent[rows, slots]
        target = int(labels[rim[0]])
        if (not np.all(components[rim] == components[rim[0]])
                or area > _MAX_ISLAND_FRACTION * label_areas[target]):
            continue
        starts = faces[island[rows], slots]
        ends = faces[island[rows], (slots + 1) % 3]
        if _disk_boundary(vertices, faces[island], starts, ends, area):
            candidates.append((area, int(native_ids[island[0]]), target, island))

    result = {}
    by_target = {}
    selected_area = 0.
    for area, _, target, island in sorted(candidates):
        stats = by_target.setdefault(target, dict(eligibleIslands=0, budgetSkippedIslands=0,
                                                   selectedIslands=0, selectedFaces=0, selectedArea=0.))
        stats['eligibleIslands'] += 1
        if (selected_area + area > _MAX_DONOR_FRACTION * donor_area
                or stats['selectedArea'] + area > _MAX_TARGET_FRACTION * label_areas[target]):
            stats['budgetSkippedIslands'] += 1
            continue
        result.setdefault(target, []).extend(native_ids[island].tolist())
        selected_area += area
        stats['selectedIslands'] += 1
        stats['selectedFaces'] += len(island)
        stats['selectedArea'] += area
    return {key: sorted(result[key]) for key in sorted(result)}, dict(
        eligibleIslands=len(candidates),
        budgetSkippedIslands=sum(row['budgetSkippedIslands'] for row in by_target.values()),
        selectedIslands=sum(row['selectedIslands'] for row in by_target.values()),
        selectedFaces=sum(row['selectedFaces'] for row in by_target.values()),
        selectedArea=selected_area,
        byTarget=by_target,
    )
