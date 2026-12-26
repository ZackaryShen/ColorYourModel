"""Read-only summaries of connected components in current preview labels."""

from itertools import islice

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from cym_patch import native_edge_keys, native_manifold_edges
from cym_regions import Regions, _FACE_BLOCK_SIZE, _integer, _label
from cym_residual import _camera
from cym_surface import _block_outside_edges, _face_geometry


_SECONDARY_AREA_THRESHOLD = .10
_SMALL_ISLAND_MAX_FACES = 3
_MAX_NAMED_LABELS = 64


def _islands(regions, mask):
    """Label the selected native faces once, with connections confined to each label."""
    faces = regions._faces[mask]
    labels = regions.labels[mask]
    area2 = _face_geometry(regions._vertices, faces)[1]
    a, b = native_manifold_edges(faces)
    left, right = a // 3, b // 3
    keep = ((labels[left] == labels[right]) & (area2[left] > 0) & (area2[right] > 0))
    a, b = a[keep], b[keep]
    keys = native_edge_keys(faces[a // 3, a % 3], faces[a // 3, (a % 3 + 1) % 3])
    allowed = ~_block_outside_edges(regions._faces, mask, keys)
    left, right = a[allowed] // 3, b[allowed] // 3
    graph = coo_matrix((np.ones(len(left), dtype=np.uint8), (left, right)),
                       shape=(len(faces), len(faces))).tocsr()
    count, components = connected_components(graph, directed=False)
    sizes = np.bincount(components, minlength=count)
    areas = np.bincount(components, weights=area2 / 2, minlength=count)
    if not np.isfinite(areas.sum()):
        raise ValueError('Island area is outside the supported numerical range')
    owners = np.empty(count, dtype=labels.dtype)
    owners[components] = labels  # Every face in a component has the same label.
    return faces, components, sizes, areas, owners


def _selected_bounds(vertices, faces, components, selected, count):
    slots = np.full(count, -1, dtype=np.intp)
    slots[selected] = np.arange(len(selected))
    lower = np.full((len(selected), 3), np.inf)
    upper = np.full_like(lower, -np.inf)
    for start in range(0, len(faces), _FACE_BLOCK_SIZE):
        block = slice(start, start + _FACE_BLOCK_SIZE)
        face_slots = slots[components[block]]
        keep = face_slots >= 0
        triangles = vertices[faces[block][keep]]
        np.minimum.at(lower, face_slots[keep], triangles.min(axis=1))
        np.maximum.at(upper, face_slots[keep], triangles.max(axis=1))
    return [dict(min=lo.tolist(), max=hi.tolist(), size=(hi - lo).tolist())
            for lo, hi in zip(lower, upper)]


def inspect_islands(regions: Regions, label: int, limit: int = 6) -> dict:
    """Rank a positive label's native islands by area, with world bounds and cameras.

    Every face is counted. Degenerate faces are reported as zero-area islands.
    Area fractions are relative to the whole label and are zero for zero total area.
    """
    label = _label(label)
    if not label:
        raise ValueError('Island inspection requires a positive label')
    limit = _integer(limit, 'limit')
    if not 1 <= limit <= 30:
        raise ValueError('Limit must be in [1, 30]')
    mask = regions.labels == label
    if not mask.any():
        raise ValueError(f'Label {label} has no faces')
    faces, components, sizes, areas, _ = _islands(regions, mask)
    ranking = np.argsort(-areas, kind='stable')
    selected, tail = ranking[:limit], ranking[limit:]
    total_area = float(areas.sum())
    vertices = regions._vertices
    bounds = _selected_bounds(vertices, faces, components, selected, len(areas))
    model_size = vertices.max(axis=0) - vertices.min(axis=0)
    rows = []
    for index, extent in zip(selected, bounds):
        area = float(areas[index])
        rows.append(dict(face_count=int(sizes[index]), area=area,
                         area_fraction=area / total_area if total_area else 0.,
                         bounds=extent, **_camera(extent, model_size)))
    tail_area = float(areas[tail].sum())
    remainder = dict(island_count=len(tail), face_count=int(sizes[tail].sum()), area=tail_area,
                     area_fraction=tail_area / total_area if total_area else 0.)
    return dict(label=label, face_count=len(faces), area=total_area,
                island_count=len(areas), islands=rows, tail=remainder)


def inspect_named_islands(regions: Regions, names: dict[int, str]) -> dict:
    """Flag named labels with large secondary islands or small residual components.

    Inspect up to 64 names together. A long row can occupy significant area
    even when every element falls below the individual 10% threshold.
    """
    selected = dict(islice(names.items(), _MAX_NAMED_LABELS))
    mask = np.isin(regions.labels, np.array(list(selected), dtype=np.uint32))
    rows = []
    inspected = 0
    if mask.any():
        _, _, sizes, areas, owners = _islands(regions, mask)
        order = np.lexsort((-areas, owners))
        ordered_labels = owners[order]
        breaks = np.flatnonzero(ordered_labels[1:] != ordered_labels[:-1]) + 1
        groups = np.split(order, breaks)
        inspected = len(groups)
        for group in groups:
            if len(group) < 2:
                continue
            label = int(owners[group[0]])
            area = float(areas[group].sum())
            secondary = float(areas[group[1]]) / area if area else 0.
            remainder = float(areas[group[1:]].sum()) / area if area else 0.
            residual = group[1:][sizes[group[1:]] <= _SMALL_ISLAND_MAX_FACES]
            if remainder < _SECONDARY_AREA_THRESHOLD and not len(residual):
                continue
            rows.append(dict(label=label, name=selected[label], island_count=len(group),
                             face_count=int(sizes[group].sum()), area=area,
                             secondary_area_fraction=secondary,
                             remaining_area_fraction=remainder,
                             small_islands=dict(island_count=len(residual),
                                                face_count=int(sizes[residual].sum()),
                                                area=float(areas[residual].sum()))))
    return dict(named_label_count=len(names), inspected_label_count=inspected,
                secondary_area_threshold=_SECONDARY_AREA_THRESHOLD,
                small_island_max_faces=_SMALL_ISLAND_MAX_FACES, regions=rows)
