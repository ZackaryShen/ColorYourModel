"""Require a repeatable photo-to-surface cut and two unobstructed reviews before editing."""

from hashlib import file_digest, sha256
from itertools import combinations

import numpy as np

from cym_color_cuts import color_candidates
from cym_photo_evidence import Observations
from cym_photo_review import analyze_reference
from cym_preview import name_key
from cym_semantics import _group_color


def _image_hash(scene, index):
    if type(index) is not int or not 0 <= index < len(scene.references):
        raise ValueError('No such reference')
    with scene.references[index].open('rb') as image:
        return file_digest(image, 'sha256').hexdigest()


def _proposal(scene, index):
    labels = scene.regions.labels
    source = _image_hash(scene, index)
    key = sha256(f'{scene.fingerprint}/{scene.revision}/{index}/{source}'.encode())
    key.update(labels.astype('<u4', copy=False).tobytes())
    fingerprint = key.hexdigest()
    old, result = getattr(scene, '_photo_proposal', (None, None))
    if old == fingerprint:
        return result
    analysis = analyze_reference(scene, index)
    if _image_hash(scene, index) != source:
        raise ValueError('Reference changed while registering it')
    info = analysis.data
    result = dict(
        reference=index,
        revision=scene.revision,
        status=info['status'],
        reason=info['reason'],
        candidates=[],
        card=analysis.image,
    )
    if info['status'] == 'observations':
        obs = Observations(analysis.face_colors, analysis.samples)
        result.update(
            color_candidates(scene.v, scene.f, labels, scene.names, obs, info['palette'], analysis.scale)
        )
        result.update(palette=info['palette'], direction=info['direction'])
        if result['candidates']:
            for i, row in enumerate(result['candidates'], 1):
                row.update(id=i, name=scene.names[row['parent']])
                key.update(np.array([i, row['parent'], len(row['faces'])], '<u4').tobytes())
                key.update(row['faces'].astype('<u4', copy=False).tobytes())
            result['proposal'] = key.hexdigest()
        else:
            result.update(status='abstain', reason='no_stable_contrast_inside_a_named_leaf')
    scene._photo_proposal = (fingerprint, result)
    return result


def _two_sides(directions, samples=None):
    # Require nine visible pixels on each side to avoid accepting single grazing hits.
    seen = directions if samples is None else [v for v, pair in zip(directions, samples) if min(pair) >= 9]
    return any(a @ b <= np.cos(np.deg2rad(30)) + 1e-9 for a, b in combinations(seen, 2))


def inspect_color_cuts(scene, index, view_ids):
    scene.color_review = None
    if not 2 <= len(view_ids) <= 4 or len(set(view_ids)) != len(view_ids):
        raise ValueError('Choose two to four distinct current views')
    directions = []
    for key in view_ids:
        frame = scene.frames.get(key)
        if not frame or frame['filtered'] or frame['revision'] != scene.revision:
            raise ValueError('Choose current views without filters, clips or isolation')
        directions.append(np.asarray(frame['camera']['toward_camera']))
    if not _two_sides(directions):
        raise ValueError('Use directions at least 30 degrees apart')
    proposal = _proposal(scene, index)
    report = {k: v for k, v in proposal.items() if k not in ('card', 'candidates')}
    images = [proposal['card']] if proposal['card'] else []
    report['candidates'] = rows = []
    if not proposal['candidates']:
        return report, images
    overlay = np.zeros(len(scene.f), np.uint8)
    colors = {0: '#bec6cf'}
    for row in proposal['candidates']:
        label = row['id'] * 2
        overlay[scene.regions.labels == row['parent']] = label - 1
        overlay[row['faces']] = label
        colors[label - 1] = '#54627b'
        colors[label] = _group_color(row['id'] - 1)
        public = {k: v for k, v in row.items() if k != 'faces'}
        rows.append(dict(public, faceCount=len(row['faces']), displayColor=colors[label], visiblePixels=[]))
    for key in view_ids:
        try:
            jpeg, _ = scene.views.render_variant(key, overlay, colors)
            counts = scene.views.variant_pixels(key, overlay)
        except KeyError as error:
            raise ValueError('Re-render current views') from error
        images.append(jpeg)
        for row in rows:
            label = row['id'] * 2
            row['visiblePixels'].append([int(counts[label]), int(counts[label - 1])])
    for row in rows:
        row['ready'] = _two_sides(directions, row['visiblePixels'])
    report['views'] = list(view_ids)
    ready = tuple(row['id'] for row in rows if row['ready'])
    scene.color_review = (index, report['proposal'], ready)
    return report, images


def accept_colors(scene, index, proposal, candidates):
    receipt = getattr(scene, 'color_review', None)
    if not receipt or receipt[:2] != (index, proposal) or not set(candidates) <= set(receipt[2]):
        raise ValueError('Inspect both sides of every chosen cut in two visible directions first')
    return scene.modify('color_cuts', index=index, proposal=proposal, candidates=candidates)


def partition_colors(scene, *, index, proposal, candidates):
    """Recompute from immutable inputs during offline replay. No face list is supplied by a client."""
    if (
        not isinstance(candidates, list)
        or not 1 <= len(candidates) <= 8
        or any(type(i) is not int or i < 1 for i in candidates)
        or len(set(candidates)) != len(candidates)
    ):
        raise ValueError('Choose distinct candidate numbers')
    report = _proposal(scene, index)
    if not proposal or report.get('proposal') != proposal or max(candidates) > len(report['candidates']):
        raise ValueError('Stale or invalid reference proposal')
    labels = scene.regions.labels
    used = set(np.unique(labels).tolist())
    free = (i for i in range(1, 2**32) if i not in used)
    occupied = {name_key(name) for name in scene.names.values()}
    splits = []
    for i in sorted(candidates):
        row = report['candidates'][i - 1]
        ids, parent = row['faces'], row['parent']
        if not np.all(labels[ids] == parent) or len(ids) >= np.count_nonzero(labels == parent):
            raise ValueError('A reference split must leave a nonempty named remainder')
        label = next(free)
        title = scene.names[parent][:60] + ' · detail ' + str(label)
        while name_key(title) in occupied:
            title += '+'
        labels[ids] = label
        scene.names[label] = title
        occupied.add(name_key(title))
        splits.append(dict(candidate=i, parent=parent, label=label, name=title, faces=len(ids)))
    return dict(splits=splits)


def verify_review(views, args, data, result):
    from cym_mcp import parse_index

    ids = args['view_ids']
    pictures = sum(
        1 for block in result.get('content', ()) if block['type'] == 'image' and block.get('data')
    )
    if (
        not 2 <= len(ids) <= 4
        or data['views'] != ids
        or len(set(ids)) != len(ids)
        or pictures != len(ids) + 1
        or parse_index(args['index']) != data['reference']
        or any(key not in views or views[key][0] != data['revision'] for key in ids)
    ):
        raise ValueError('Stale or incomplete color inspection')
    ready = {}
    for i, row in enumerate(data['candidates'], 1):
        samples = row['visiblePixels']
        if (
            row['id'] != i
            or len(samples) != len(ids)
            or any(
                not isinstance(p, list) or len(p) != 2 or not all(type(n) is int and n >= 0 for n in p)
                for p in samples
            )
            or type(row['faceCount']) is not int
            or row['faceCount'] <= 0
        ):
            raise ValueError('Invalid color cut or visibility counts')
        if row['ready'] is True and _two_sides([views[v][1] for v in ids], samples):
            ready[i] = (row['parent'], row['faceCount'])
    return data['proposal'], data['revision'], data['reference'], ready


def verify_edit(receipt, args, data):
    from cym_mcp import parse_index

    index = parse_index(args['index'])
    selected = [parse_index(i) for i in args['candidates']]
    if (
        not receipt
        or not selected
        or len(set(selected)) != len(selected)
        or any(type(i) is not int or i not in receipt[3] for i in selected)
        or args['proposal'] != receipt[0]
        or index != receipt[2]
        or receipt[1] + 1 != data.get('revision')
        or sum(receipt[3][i][1] for i in selected) != data.get('changedFaces')
        or [(row['candidate'], row['parent'], row['faces']) for row in data.get('splits', [])]
        != [(i, *receipt[3][i]) for i in sorted(selected)]
    ):
        raise ValueError('Missing or inconsistent color review proof')
    return dict(
        operation='color_cuts', parameters=dict(index=index, proposal=receipt[0], candidates=selected)
    )
