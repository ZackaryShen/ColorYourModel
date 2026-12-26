"""Optional, disjoint paint selections over unchanged native leaf labels."""
import unicodedata

import numpy as np


def validate_groups(groups, names):
    """Validate both the on-disk and proposed groups, returning independent copies."""
    if not isinstance(groups, list) or len(groups) > 256:
        raise ValueError('Expected up to 256 paint groups')
    used, titles, result = set(), set(), []
    for row in groups:
        if not isinstance(row, dict) or set(row) != {'name', 'members'}:
            raise ValueError('Expected a paint group name and member IDs')
        name, members = row['name'], row['members']
        if (not isinstance(name, str) or not name.strip() or name.strip() != name or len(name) > 96
                or any(unicodedata.category(c) in ('Cc', 'Cs') for c in name)):
            raise ValueError('Use a trimmed paint group name of 1-96 printable characters')
        normalized = ' '.join(name.casefold().split())
        if normalized in titles:
            raise ValueError('Use different names for different paint groups')
        titles.add(normalized)
        if not isinstance(members, list) or len(members) < 2 or len(used) + len(members) > 8192:
            raise ValueError('Use at least two leaves per group and at most 8192 overall')
        for key in members:
            if type(key) is not int or key <= 0 or key not in names:
                raise ValueError(f'Paint group {name}: need an existing named leaf, received {key!r}')
            if key in used:
                raise ValueError(f'Leaf {key} can occur in only one paint group')
            used.add(key)
        result.append(dict(name=name, members=members.copy()))
    return result


def grouped_colors(labels, names, groups):
    """Use one display color per parent. Raster picking keeps the real leaf IDs."""
    from cym_semantics import _group_color

    colors = dict.fromkeys(np.unique(labels).tolist(), '#bec6cf')
    legend = {}
    for i, group in enumerate(groups):
        color = _group_color(i)
        for label in group['members']:
            colors[label] = color
            legend[label] = [group['name'], color]
    for i, label in enumerate((k for k in names if k not in legend), len(groups)):
        colors[label] = _group_color(i)
        legend[label] = [names[label], colors[label]]
    return colors, legend


def full_frame(params):
    """Default framing fits both extrema of all projected vertices inside the frame."""
    return (params.get('zoom', 1) == 1 and params.get('focus') is None
            and all(params.get(key) is None for key in ('only', 'hide', 'clip')))


def verify_group_views(frames, groups, organize_only):
    """Require whole-model evidence for the exact final membership, including abstentions."""
    looks = []
    # Match the minimum angular baseline used to inspect silhouette constraints.
    cosine = np.cos(np.deg2rad(30)) + 1e-9
    for frame in frames:
        if (frame.get('mode') != 'grouped' or frame.get('filtered') is not False
                or frame.get('paintGroups') != groups or not frame.get('content_bounds')
                or frame.get('autoFit') is not True):
            continue
        v = np.asarray(frame['camera']['toward_camera'], dtype=float)
        if v.shape == (3,) and np.isclose(v @ v, 1):
            looks.append(v)
    paired = any(a @ b <= cosine for i, a in enumerate(looks) for b in looks[:i])
    if not looks or (organize_only and not paired):
        raise ValueError('Inspect two unfiltered grouped views >=30 degrees apart, zoom=1, no focus'
                         if organize_only else 'Inspect an unfiltered grouped view, zoom=1, no focus')


def verify_group_edit(tool, args, data, revision):
    """Bind the reversible edit to the actual successful MCP call and its result."""
    if data.get('revision') != revision or data.get('changedFaces') != 0:
        raise ValueError('Paint group revision or leaf coverage changed')
    if tool == 'revert_preview':
        if args != {'action': 'undo'}:
            raise ValueError('Only undo is allowed in a paint group review')
        return dict(operation='undo', parameters={})
    from cym_mcp import parse_index
    rows = [dict(name=name, members=[parse_index(key) for key in ids])
            for name, ids in args['groups'].items()]
    if rows != data.get('paintGroups'):
        raise ValueError('Paint group membership differs from requested edit')
    return dict(operation='paint_groups', parameters=dict(groups=rows))


def preserved_parts(scene, previous):
    """Recover whole physical parts from a verified refinement on the same native mesh."""
    from cym_preview import read_layers
    original, parents, _, digest = read_layers(previous, scene)
    current = scene.regions.labels
    pairs = np.unique((original.astype(np.uint64) << 32) | current)
    by_parent, owner = {}, {}
    for pair in pairs.tolist():
        old, new = pair >> 32, pair & 0xffffffff
        if new in owner:
            raise ValueError('Refinement joins faces from different source parts')
        owner[new] = old
        by_parent.setdefault(old, []).append(new)
    groups = []
    for old, leaves in by_parent.items():
        if old not in leaves or (old in parents and scene.names.get(old) != parents[old]['name']):
            raise ValueError('Refinement removed or renamed the original base')
        if len(leaves) <= 1:
            continue
        if old not in parents:
            from cym_local_surfaces import recovered_details
            if recovered_details(scene, original, parents, old, [key for key in leaves if key != old]):
                continue
        if old not in parents or any(key not in scene.names for key in leaves):
            raise ValueError('Only named leaves can form a whole part')
        groups.append(dict(name=parents[old]['name'], members=leaves))
    return validate_groups(groups, scene.names), digest
