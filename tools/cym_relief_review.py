"""Preview thin embossed layers from the actual views before making a native-label edit."""
from hashlib import sha256
from itertools import combinations

import numpy as np

from cym_preview import name_key
from cym_semantics import _group_color
from cym_terraces import detect_subdivided_terraces, detect_terraces


def relief_candidates(scene):
    """Consider exact indexed T seams only when the closed-plate pass found nothing."""
    args = (scene.v, scene.f, scene.regions.labels)
    result = detect_terraces(*args)
    if not result['candidates'] and result['status'] in ('ok', 'mesh_budget_exceeded'):
        recovered = detect_subdivided_terraces(*args)
        if recovered['candidates'] or result['status'] != 'ok':
            result = dict(recovered, seamCheck=True)
    rows = result['candidates']
    result['candidates'] = [row for row in rows if row['parent'] in scene.names]
    if len(result['candidates']) < len(rows):
        result['unnamedParents'] = len(rows) - len(result['candidates'])
    return result


def _proposal(scene):
    labels = scene.regions.labels
    result = relief_candidates(scene)
    if not result['candidates']:
        return result
    # Tie a compact receipt to the exact split, not just a candidate ordinal.
    h = sha256(f'{scene.fingerprint}/{scene.revision}'.encode())
    h.update(labels.astype('<u4', copy=False).tobytes())
    for i, candidate in enumerate(result['candidates'], 1):
        candidate['id'] = i
        for level, layer in enumerate(candidate['layers'], 1):
            h.update(np.asarray([i, level, len(layer['faces'])], dtype='<u4').tobytes())
            h.update(np.asarray(layer['faces'], dtype='<u4').tobytes())
    result.update(proposal=h.hexdigest(), revision=scene.revision)
    return result


def _pair(looks):
    return any(x @ y <= np.cos(np.deg2rad(30)) + 1e-9 for x, y in combinations(looks, 2))


def inspect_terraces(scene, view_ids):
    """Show actual visible caps and walls, preserving depth tests and the original picks."""
    scene.terrace_review = (None, ())
    if not 2 <= len(view_ids) <= 4 or len(set(view_ids)) != len(view_ids):
        raise ValueError('Choose two to four distinct current views')
    directions = []
    for view in view_ids:
        meta = scene.frames.get(view)
        if not meta or meta['filtered'] or meta['revision'] != scene.revision:
            raise ValueError('Choose current views without filters, clips or isolation')
        directions.append(np.asarray(meta['camera']['toward_camera']))
    if not _pair(directions):
        raise ValueError('Use directions at least 30 degrees apart')
    report = _proposal(scene)
    images = []
    if not report['candidates']:
        return report, images
    color_key = np.zeros(len(scene.f), dtype=np.uint8)
    colors = {0: '#bbc2c9'}
    levels = []
    for candidate in report['candidates']:
        candidate['parentName'] = scene.names.get(candidate['parent'])
        for rank, layer in enumerate(candidate['layers'], 1):
            faces = layer.pop('faces')
            levels.append(layer)
            color_key[faces] = len(levels)
            colors[len(levels)] = _group_color(rank - 1)
            layer.update(faceCount=len(faces), color=colors[len(levels)], visibleFaces=[])
    for view in view_ids:
        try:
            jpeg, visible = scene.views.render_variant(view, color_key, colors)
        except KeyError as error:
            raise ValueError('Render the review views again') from error
        counts = np.bincount(color_key[visible], minlength=len(levels) + 1)
        images.append(jpeg)
        for layer, count in zip(levels, counts[1:]):
            layer['visibleFaces'].append(int(count))
    for candidate in report['candidates']:
        # Each raised level must be visible in two genuinely different directions.
        candidate['ready'] = all(
            _pair([v for v, n in zip(directions, layer['visibleFaces']) if n])
            for layer in candidate['layers'])
    report['views'] = view_ids
    ready = [row['id'] for row in report['candidates'] if row['ready']]
    scene.terrace_review = (report['proposal'], tuple(ready))
    return report, images


def accept_terraces(scene, proposal, candidates):
    receipt, ready = getattr(scene, 'terrace_review', (None, ()))
    if receipt != proposal or not set(candidates) <= set(ready):
        raise ValueError('Inspect each selected plate from two visible directions first')
    return scene.modify('terraces', proposal=proposal, candidates=candidates)


def partition_terraces(scene, *, proposal, candidates):
    """Replay from geometry. Tool clients can never supply native faces or code."""
    if (not isinstance(candidates, list) or not 1 <= len(candidates) <= 8
            or any(type(i) is not int or i < 1 for i in candidates)
            or len(set(candidates)) != len(candidates)):
        raise ValueError('Choose one or more distinct candidate numbers')
    report = _proposal(scene)
    if not proposal or proposal != report.get('proposal') or max(candidates) > len(report['candidates']):
        raise ValueError('Relief proposal is stale or invalid')
    labels = scene.regions.labels
    used = set(np.unique(labels).tolist())
    free = (i for i in range(1, 2**32) if i not in used)
    occupied = {name_key(n) for n in scene.names.values()}
    assignments = []
    for i in sorted(candidates):
        part = report['candidates'][i - 1]
        parent = part['parent']
        for level, layer in enumerate(part['layers'], 1):
            indices = layer['faces']
            if not np.all(labels[indices] == parent):
                raise ValueError('Relief candidate crosses a parent')
            label = next(free)
            prefix = scene.names.get(parent, 'Plate')[:62]
            title = f'{prefix} · relief {level}'
            if name_key(title) in occupied:
                title = f'{title} ({label})'
                while name_key(title) in occupied:
                    title += '+'
            labels[indices] = label
            scene.names[label] = title
            occupied.add(name_key(title))
            assignments.append(dict(candidate=i, parent=parent, label=label, name=title,
                                    height=layer['height'], faces=len(indices)))
    return dict(raised=assignments)


def verify_review(views, args, data, result):
    """Cross-check the distinct server images against earlier successful camera views."""
    ids = args['view_ids']
    count = sum(1 for b in result.get('content', ()) if b['type'] == 'image' and b.get('data'))
    if (not 2 <= len(ids) <= 4 or data['views'] != ids or len(set(ids)) != len(ids)
            or count != len(ids) or any(i not in views or views[i][0] != data['revision'] for i in ids)):
        raise ValueError('Incomplete relief review images or stale camera evidence')
    ready = {}
    for row in data['candidates']:
        layers = row['layers']
        if not layers or row['id'] in ready:
            raise ValueError('Invalid relief plate')
        for layer in layers:
            seen = layer['visibleFaces']
            if (len(seen) != len(ids)
                    or any(type(n) is not int or not 0 <= n <= layer['faceCount'] for n in seen)):
                raise ValueError('Invalid visible relief evidence')
            if not _pair([views[i][1] for i, n in zip(ids, seen) if n]):
                break
        else:
            if row.get('ready') is True:
                ready[row['id']] = sum(layer['faceCount'] for layer in layers)
    return data['proposal'], data['revision'], ready


def verify_edit(receipt, args, data):
    from cym_mcp import parse_index
    selected = [parse_index(v) for v in args['candidates']]
    if (not receipt or not selected or len(set(selected)) != len(selected)
            or not set(selected) <= set(receipt[2]) or receipt[0] != args['proposal']
            or receipt[1] + 1 != data.get('revision')
            or sum(receipt[2][i] for i in selected) != data.get('changedFaces')):
        raise ValueError('Missing or inconsistent relief review proof')
    return dict(operation='terraces', parameters=dict(proposal=receipt[0], candidates=selected))
