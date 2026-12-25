"""Partial semantic proposals over CYM labels. Keep unknown faces editable."""
from colorsys import hsv_to_rgb

import numpy as np

from cym_preview import name_key
from cym_regions import _label, _plane, _unit_plane


_PALETTE = ('#d89320', '#2479d3', '#da526b', '#1ca48b', '#9666db', '#e97131',
            '#369fb5', '#a1b343', '#bf539e', '#765d47', '#435ca7', '#d2b884',
            '#965631', '#287252', '#d15c91', '#644497', '#a28b32', '#7c303d',
            '#5a89a8', '#415631', '#b32d2d', '#424b69', '#ff9484', '#2f444e')


def _group_color(index):
    if index < len(_PALETTE):
        return _PALETTE[index]
    # Preserve familiar colors for the first 24. Spread further hues by the golden angle.
    hue = (index * .61803398875) % 1
    saturation, value = ((.65, .96), (.88, .68), (.45, .86))[index % 3]
    return '#%02x%02x%02x' % tuple(round(255 * x) for x in hsv_to_rgb(hue, saturation, value))


def named_colors(labels, names):
    colors = dict.fromkeys(np.unique(labels).tolist(), '#bec6cf')
    colors.update({k: _group_color(i) for i, k in enumerate(names)})
    return colors


def claim(regions, names, groups, planes=()):
    """Assign only explicitly selected parents inside all supplied half-spaces."""
    if not groups or len(groups) > 64 or len(planes) > 12:
        raise ValueError('Choose 1-64 groups and at most 12 planes')
    labels = regions.labels
    unique, inverse = np.unique(labels, return_inverse=True)
    available = set(unique.tolist()) - {0}
    targets = {name: key for key, name in names.items()}
    used = set()
    mapping = {}
    new_names = dict(names)
    next_id = int(unique[-1]) + 1
    for name, ids in groups.items():
        if not name.strip() or name.strip() != name or len(name) > 96 or not ids:
            raise ValueError('Each group needs a short name and at least one parent')
        selected = {_label(x) for x in ids}
        if not selected <= available or selected & used or len(selected) != len(ids):
            raise ValueError('Each parent must be a distinct, existing positive ID')
        if selected & names.keys():
            raise ValueError('Parent already named. Add new parents to that name or undo first.')
        used.update(selected)
        target = targets.get(name)
        if target is None:
            if planes:
                if next_id >= 2**32:
                    raise ValueError('No sequential label IDs available')
                target = next_id
                next_id += 1
            else:
                target = int(ids[0])
        new_names[target] = name
        mapping.update(dict.fromkeys(selected, target))

    moved = np.array([mapping.get(k, 0) for k in unique], np.uint32)[inverse]
    if planes:
        centers, _ = regions._geometry()
        for plane in planes:
            n, d = _unit_plane(_plane(plane))
            moved[np.einsum('ij,j->i', centers, n) > d] = 0
    selected = moved != 0
    if set(np.unique(moved[selected])) != set(mapping.values()):
        raise ValueError('A group is empty inside the requested planes')
    labels[selected] = moved[selected]
    return new_names, int(selected.sum())


def refine(regions, names, parent, planes, inside, outside):
    """Divide a named parent into two named, nonempty sets on the same mesh."""
    parent = _label(parent)
    if parent not in names or not planes or inside == outside:
        raise ValueError('Need a named parent, cutting planes and two distinct names')
    if not outside.strip() or outside.strip() != outside or len(outside) > 96:
        raise ValueError('Invalid outside name')
    remaining = names.copy()
    del remaining[parent]
    # The inside may join an existing group. The outside may do the same.
    result, count = claim(regions, remaining, {inside: [parent]}, planes)
    rest = regions.labels == parent
    if not rest.any():
        raise ValueError('Cut must leave some of the named parent outside')
    dest = next((k for k, name in result.items() if name == outside), parent)
    regions.labels[rest] = dest
    result[dest] = outside
    # Preserve legend positions when a parent's residual keeps its label.
    ordered = {k: result[k] for k in names if k in result}
    ordered.update(result)
    return ordered, count


def outline(regions, names, parents, name, faces):
    """Move a visible detail into a new or existing group, preserving parent residuals."""
    if not name.strip() or name.strip() != name or len(name) > 96 or not faces:
        raise ValueError('Need a name and a visible selection within the chosen parents')
    labels = regions.labels
    ids = np.asarray(faces)
    if (ids.ndim != 1 or ids.dtype.kind not in 'iu' or ids.min() < 0 or ids.max() >= len(labels)
            or len(np.unique(ids)) != len(ids) or 0 in parents
            or set(np.unique(labels[ids])) != set(parents)):
        raise ValueError('Each specified parent must contribute visible faces')
    dest = next((key for key, value in names.items() if value == name), int(labels.max()) + 1)
    if dest in parents or dest >= 2**32:
        raise ValueError('Need a distinct destination label')
    labels[ids] = dest
    if not set(parents) <= set(np.unique(labels)):
        raise ValueError('Use whole-region grouping for a complete parent')
    return {**names, dest: name}, dest


def partition(regions, names, parents, seeds, crease=8.0, smooth=False):
    """Resolve surface competition into named labels while retaining abstentions."""
    from cym_surface import compete

    if len(seeds) < 2 or any(not key.strip() or key.strip() != key or len(key) > 96
                             for key in seeds):
        raise ValueError('Use at least two short competing names, including ? if uncertain')
    assignment, stats = compete(regions, parents, seeds, crease, smooth=smooth)
    labels = regions.labels
    available = {name: label for label, name in names.items()}
    next_id = int(labels.max()) + 1
    mapping = [0]
    for name in seeds:
        if name == '?':
            mapping.append(0)
            continue
        if name not in available:
            if next_id >= 2**32:
                raise ValueError('No sequential label IDs available')
            available[name] = next_id
            next_id += 1
        mapping.append(available[name])
    targets = np.asarray(mapping, dtype=np.uint32)[assignment]
    move = (targets > 0) & (targets != labels)
    if not move.any():
        raise ValueError('The sampled groups already match the surface partition')
    labels[move] = targets[move]
    remaining = set(np.unique(labels))
    return {k: name for name, k in available.items() if k in remaining}, stats


def rename(current, names):
    """Apply a simultaneous name-only update to existing semantic groups."""
    if not names or any(not isinstance(name, str) or not name.strip() or name.strip() != name
                        or name == '?' or len(name) > 96 for name in names):
        raise ValueError('Expected nonempty, trimmed names of at most 96 characters')
    updates = {_label(key): name for name, key in names.items()}
    if len(updates) != len(names) or not updates.keys() <= current.keys():
        raise ValueError('Each existing named ID can be changed once')
    result = {**current, **updates}
    if len({name_key(n) for n in result.values()}) != len(result):
        raise ValueError('The updated names must be distinct')
    if current == result:
        raise ValueError('All of these names are already current')
    return result
