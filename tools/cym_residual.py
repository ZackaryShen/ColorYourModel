"""Bounded surface-area summary of the current preview's unnamed labels."""

import numpy as np

from cym_regions import Regions, _FACE_BLOCK_SIZE, _integer


# Cardinal Views cameras and their visible world axes (Z up).
_CARDINAL_VIEWS = ((0, 0, (0, 2)), (90, 0, (1, 2)), (0, 90, (0, 1)))


def _visible_span(size, axes):
    width, height = (float(size[axis]) for axis in axes)
    return width * height, max(width, height)


def _camera(bounds, model_size):
    size = bounds["size"]
    azimuth, elevation, axes = max(
        _CARDINAL_VIEWS, key=lambda view: _visible_span(size, view[2])
    )
    _, target_span = _visible_span(size, axes)
    _, model_span = _visible_span(model_size, axes)
    # Fit within Views' normal margin with extra context, and cap close-ups.
    zoom = min(8., .9 * (model_span / target_span)) if target_span else 1.
    focus = [(lo + hi) / 2 for lo, hi in zip(bounds["min"], bounds["max"])]
    return dict(focus=focus, zoom=zoom, azimuth=azimuth, elevation=elevation)


def inspect_unassigned(regions: Regions, names: dict[int, str], limit: int = 8) -> dict:
    """Rank positive unnamed labels by area. Label zero is reported separately."""
    limit = _integer(limit, "limit")
    if not 1 <= limit <= 30:
        raise ValueError("Limit must be in [1, 30]")

    _, face_areas = regions._geometry()
    labels, inverse, counts = np.unique(regions.labels, return_inverse=True, return_counts=True)
    areas = np.bincount(inverse, weights=face_areas)
    label_ids = labels.tolist()
    named = np.array([label != 0 and label in names for label in label_ids])
    unnamed = np.flatnonzero((labels != 0) & ~named)
    ranking = unnamed[np.argsort(-areas[unnamed], kind="stable")]
    selected, tail = ranking[:limit], ranking[limit:]
    total_area = float(areas.sum())
    unnamed_area = float(areas[unnamed].sum())

    def stats(indices):
        area = float(areas[indices].sum())
        return dict(
            face_count=int(counts[indices].sum()),
            area=area,
            total_area_fraction=area / total_area if total_area else 0.,
        )

    rows = []
    if len(selected):
        # Map only the returned groups to bounds slots, then visit each face once.
        slots = np.full(len(labels), -1, dtype=np.intp)
        slots[selected] = np.arange(len(selected))
        lower = np.full((len(selected), 3), np.inf)
        upper = np.full_like(lower, -np.inf)
        for start in range(0, len(inverse), _FACE_BLOCK_SIZE):
            block = slice(start, start + _FACE_BLOCK_SIZE)
            face_slots = slots[inverse[block]]
            keep = face_slots >= 0
            triangles = regions._vertices[regions._faces[block][keep]]
            np.minimum.at(lower, face_slots[keep], triangles.min(axis=1))
            np.maximum.at(upper, face_slots[keep], triangles.max(axis=1))

        model_size = regions._vertices.max(axis=0) - regions._vertices.min(axis=0)
        for idx, lo, hi in zip(selected, lower, upper):
            bounds = dict(min=lo.tolist(), max=hi.tolist(), size=(hi - lo).tolist())
            values = stats(idx)
            rows.append(dict(
                label=label_ids[idx], **values, bounds=bounds,
                unnamed_area_fraction=values["area"] / unnamed_area if unnamed_area else 0.,
                **_camera(bounds, model_size),
            ))

    remainder = stats(tail)
    return dict(
        total_area=total_area,
        named_area=float(areas[named].sum()),
        unnamed=dict(label_count=len(unnamed), **stats(unnamed)),
        zero=stats(labels == 0),
        regions=rows,
        tail=dict(label_count=len(tail), **remainder,
                  unnamed_area_fraction=remainder["area"] / unnamed_area if unnamed_area else 0.),
    )
