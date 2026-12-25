"""Select visible unnamed fragments and add their native faces to a named group."""

import numpy as np

from cym_regions import _integer, _label


def visible_unassigned(scene, view_id, polygon) -> list[int]:
    """Read positive unnamed face IDs from an unfiltered view supplied by the caller."""
    faces = scene.views.outline_faces(view_id, polygon, parents=None)
    labels, names = scene.regions.labels, scene.names
    return [face for face in faces if labels[face] > 0 and labels[face] not in names]


def absorb(regions, names, faces, target) -> dict[str, int]:
    """Move selected unnamed faces to an existing named label after validating the edit."""
    target = _label(target)
    labels = regions.labels
    name = names.get(target)
    if not target or not isinstance(name, str) or not name.strip() or not np.any(labels == target):
        raise ValueError('Target must be an existing positive named label')

    try:
        ids = [_integer(face, 'native face ID') for face in faces]
    except TypeError as error:
        raise ValueError('Expected a sequence of native face IDs') from error
    if not ids or min(ids) < 0 or max(ids) >= len(labels):
        raise ValueError('Select at least one face within the native face range')
    if len(set(ids)) != len(ids):
        raise ValueError('Selected native face IDs must be unique')

    sources = set(np.unique(labels[ids]).tolist())
    if 0 in sources or sources & names.keys():
        raise ValueError('Selected faces must have positive unnamed labels')

    labels[ids] = target
    return {'selectedFaces': len(ids), 'sourceLabels': len(sources)}
