"""Review and regroup whole native reciprocal-edge pieces of a named region."""

from base64 import urlsafe_b64decode, urlsafe_b64encode
from hashlib import sha256
from io import BytesIO
from itertools import combinations
import json
import re

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from cym_disagreement_views import _raster_faces
from cym_islands import _islands
from cym_preview import name_key
from cym_semantics import _group_color
from cym_views import SIZE, _camera, _image, _rasterize


_MAX_MESH_FACES = 3_000_000
_MAX_PARENT_FACES = 250_000
_MAX_PIECES = 64
_MAX_GROUPS = 8
_MIN_PIXELS = 9
_SEPARATION = np.cos(np.deg2rad(30)) + 1e-9
_PROPOSAL = re.compile(r'i1\.([A-Za-z0-9_-]{1,1800})\.([0-9a-f]{64})')
_DIGEST = re.compile(r'[0-9a-f]{64}')


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'), sort_keys=True).encode()


def _separated(directions):
    return any(a @ b <= _SEPARATION for a, b in combinations(directions, 2))


def _view_ids(ids):
    if (not isinstance(ids, (tuple, list)) or not 2 <= len(ids) <= 4
            or any(not isinstance(v, str) or not 1 <= len(v) <= 96 for v in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError('Choose two to four distinct current views')
    return list(ids)


def _camera_values(camera):
    if not isinstance(camera, list) or len(camera) != 4:
        raise ValueError('Invalid island review camera')
    azimuth, elevation, zoom, focus = camera
    values = [azimuth, elevation, zoom]
    if focus is not None:
        if not isinstance(focus, list) or len(focus) != 3:
            raise ValueError('Expected a world-space camera focus')
        values.extend(focus)
    if (any(type(x) not in (float, int) or abs(x) > np.finfo(np.float32).max for x in values)
            or not np.isfinite(values).all() or not 0 < zoom <= 50
            or not 0 <= azimuth < 360 or not 0 <= elevation < 360):
        raise ValueError('Unsupported island review camera or zoom')
    return _camera(azimuth, elevation)[2]


def _counts_and_centers(vertices, faces, parts, sizes, area):
    # Accumulate first moments in blocks so a large parent does not allocate another mesh.
    moments = np.zeros((len(sizes), 3))
    fallback = np.zeros_like(moments)
    for start in range(0, len(faces), 65536):
        end = start + 65536
        a, b, c = vertices[faces[start:end]].transpose(1, 0, 2)
        center = (a + b + c) / 3
        weights = np.hypot.reduce(np.cross(b - a, c - a), axis=1) * .5
        piece_ids = parts[start:end]
        for axis in range(3):
            moments[:, axis] += np.bincount(piece_ids, weights=weights * center[:, axis], minlength=len(sizes))
            fallback[:, axis] += np.bincount(piece_ids, weights=center[:, axis], minlength=len(sizes))
    return np.divide(moments, area[:, None], out=fallback / sizes[:, None], where=area[:, None] > 0)


def _pieces(scene, parent):
    if type(parent) is not int or not 0 < parent < 2**32 or parent not in scene.names:
        raise ValueError('Choose a single named parent')
    labels = scene.regions.labels
    mask = labels == parent
    count = int(np.count_nonzero(mask))
    if not count:
        raise ValueError('The named parent has no native faces')
    if len(scene.f) > _MAX_MESH_FACES or count > _MAX_PARENT_FACES:
        return None, [], 'scope_budget', count
    faces, components, sizes, areas, _ = _islands(scene.regions, mask)
    if len(sizes) > _MAX_PIECES:
        return None, [], 'fragment_budget', count
    if np.count_nonzero(areas > 0) < 2:
        return None, [], 'needs_two_positive_area_pieces', count

    native = np.flatnonzero(mask)
    first = np.full(len(sizes), len(scene.f), dtype=np.intp)
    np.minimum.at(first, components, native)
    order = np.argsort(first)
    rank = np.empty_like(order, dtype=np.uint8)
    rank[order] = np.arange(1, len(order) + 1, dtype=np.uint8)
    overlay = np.zeros(len(scene.f), np.uint8)
    overlay[native] = rank[components]
    centers = _counts_and_centers(scene.regions._vertices, faces, components, sizes, areas)
    rows = [dict(id=i, faceCount=int(sizes[k]), area=float(areas[k]), centerWorld=centers[k].tolist(),
                 displayColor=_group_color(i - 1), visiblePixels=[], ready=False)
            for i, k in enumerate(order, 1)]
    return overlay, rows, None, count


def _snapshot_views(scene, ids):
    renderer = scene.views
    with renderer._lock:
        revision = scene.revision
        frames = [renderer._frames.get(key) for key in ids]
        history = [renderer._history.get(key) for key in ids]
        metadata = [scene.frames.get(key) for key in ids]
        originals = renderer._labels
    cameras = []
    for view, meta in zip(history, metadata):
        if (view is None or meta is None or meta['revision'] != revision or meta['filtered']
                or any(getattr(view, k) is not None for k in ('only', 'hide', 'clip'))):
            raise ValueError('Choose current views without filters, clips or isolation')
        cameras.append([view.azimuth % 360, view.elevation % 360, view.zoom,
                        None if view.focus is None else view.focus.tolist()])
    directions = [_camera_values(camera) for camera in cameras]
    if not _separated(directions):
        raise ValueError('Use directions at least 30 degrees apart')
    return revision, originals, history, metadata, frames, cameras, directions


def _replay_raster(scene, camera, cached=None):
    renderer = scene.views
    screen, basis, _, _ = renderer._project(*camera)
    offered = _raster_faces(screen, renderer._f, renderer._face_ids)
    if offered is None:
        raise ValueError('Island review camera exceeds the raster budget. Use a wider view.')
    if cached is not None:
        return cached.ids, cached.depth, cached.basis
    ids, depth = _rasterize(screen, renderer._f, offered, None)
    return ids, depth, basis


def _shown(ids, overlay, count):
    colors = np.zeros(ids.shape, np.uint8)
    hit = ids >= 0
    colors[hit] = overlay[ids[hit]]
    return colors, np.bincount(colors.ravel(), minlength=count + 1)[1:].tolist()


def _mark(jpeg, colors, rows):
    """Put numbered leader lines on actual hit pixels, never on inferred projections."""
    with Image.open(BytesIO(jpeg)) as photo:
        annotated = photo.convert('RGB')
    painter = ImageDraw.Draw(annotated)
    font = ImageFont.load_default(size=14)
    used = []
    # Draw the small islands first so a large foreground cannot hide their legend numbers.
    hits = np.flatnonzero(colors)
    order = np.argsort(colors.ravel()[hits], kind='stable')
    hits = hits[order]
    points_by_id = np.split(hits, np.flatnonzero(np.diff(colors.ravel()[hits])) + 1) if len(hits) else []
    for points in sorted(points_by_id, key=len):
        y, x = np.divmod(points, colors.shape[1])
        row = rows[int(colors[y[0], x[0]]) - 1]
        nearest = np.argmin((x - x.mean()) ** 2 + (y - y.mean()) ** 2)
        px, py = int(x[nearest]), int(y[nearest])
        width = 13 + 8 * len(str(row['id']))
        height = 24
        def free(left, top):
            right, bottom = left + width, top + height
            if any(left < x1 + 2 and right > x0 - 2 and top < y1 + 2 and bottom > y0 - 2
                   for x0, y0, x1, y1 in used):
                return None
            return left, top, right, bottom

        card = None
        for distance in (15, 29, 48, 72, 105, 150):
            for dx, dy in ((1, -1), (-1, -1), (1, 1), (-1, 1), (1, 0), (-1, 0), (0, -1), (0, 1)):
                left = max(2, min(colors.shape[1] - width - 2, px + dx * distance - width // 2))
                top = max(2, min(colors.shape[0] - height - 2, py + dy * distance - height // 2))
                card = free(left, top)
                if card is not None:
                    break
            if card is not None:
                break
        if card is None:
            card = next(box for y0 in range(2, colors.shape[0] - height, height + 2)
                        for x0 in range(2, colors.shape[1] - width, width + 2)
                        if (box := free(x0, y0)) is not None)
        used.append(card)
        left, top, right, bottom = card
        dot = (px - 2, py - 2, px + 2, py + 2)
        painter.line(((px, py), ((left + right) / 2, (top + bottom) / 2)), fill='#182431', width=3)
        painter.line(((px, py), ((left + right) / 2, (top + bottom) / 2)), fill=row['displayColor'], width=1)
        painter.ellipse(dot, fill=row['displayColor'], outline='#182431')
        painter.rounded_rectangle(card, radius=4, fill='#182431', outline=row['displayColor'], width=2)
        painter.text(((left + right) / 2, (top + bottom) / 2), str(row['id']), '#ffffff', font=font, anchor='mm')
    output = BytesIO()
    annotated.save(output, format='JPEG', quality=92, subsampling=0)
    return output.getvalue()


def _ready(rows, directions):
    for row in rows:
        visible = [d for d, p in zip(directions, row['visiblePixels']) if p >= _MIN_PIXELS]
        row['ready'] = row['area'] > 0 and _separated(visible)


def _next_label(scene):
    return max(int(scene.regions.labels.max()), *scene.names) + 1


def _table_digest(parent_name, next_label, rows):
    return sha256(_json([parent_name, next_label, rows])).hexdigest()


def _proposal(scene, parent, overlay, cameras, digest):
    payload = _json([cameras, digest])
    h = sha256(_json([scene.fingerprint, scene.revision, parent, scene.names[parent]]))
    h.update(np.ascontiguousarray(scene.regions.labels, dtype='<u4').data)
    h.update(overlay.data)
    h.update(payload)
    return 'i1.' + urlsafe_b64encode(payload).decode().rstrip('=') + '.' + h.hexdigest()


def _decode(proposal):
    match = _PROPOSAL.fullmatch(proposal) if isinstance(proposal, str) else None
    if match is None:
        raise ValueError('Stale or invalid island proposal')
    encoded = match[1]
    try:
        payload = urlsafe_b64decode(encoded + '=' * (-len(encoded) % 4))
        cameras, digest = json.loads(payload)
        if (not isinstance(cameras, list) or not 2 <= len(cameras) <= 4
                or not isinstance(digest, str) or not _DIGEST.fullmatch(digest) or _json([cameras, digest]) != payload):
            raise ValueError('Invalid island proposal payload')
        directions = [_camera_values(camera) for camera in cameras]
        if not _separated(directions):
            raise ValueError('Insufficient review directions')
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError('Stale or invalid island proposal') from error
    return cameras, directions, digest


def inspect_named_pieces(scene, label, view_ids):
    """Display the native pieces in fresh unfiltered cameras and authorize ready IDs."""
    scene._island_review = None
    ids = _view_ids(view_ids)
    revision, originals, history, metadata, frames, cameras, directions = _snapshot_views(scene, ids)
    overlay, rows, reason, count = _pieces(scene, label)
    next_label = _next_label(scene)
    if next_label >= 2**32:
        reason = 'label_budget'
    data = dict(parent=label, parentName=scene.names[label], parentFaceCount=count, revision=revision,
                views=ids, pieces=rows, proposal=None, reason=reason, ready=False, nextLabel=next_label)
    if reason is not None:
        return data, []
    colors = {0: '#bbc2c9', **{r['id']: r['displayColor'] for r in rows}}
    pictures = []
    for frame, camera in zip(frames, cameras):
        raster, depth, basis = _replay_raster(scene, camera, frame)
        shown, measurements = _shown(raster, overlay, len(rows))
        for row, count in zip(rows, measurements):
            row['visiblePixels'].append(count)
        pictures.append(_mark(_image(raster, depth, scene.views._normals, basis, overlay, 'labels', colors),
                              shown, rows))
    with scene.views._lock:
        if (scene.revision != revision or scene.views._labels is not originals
                or any(scene.views._history.get(key) is not view or scene.frames.get(key) is not meta
                       for key, view, meta in zip(ids, history, metadata))):
            raise ValueError('The scene or views changed. Render fresh views and inspect again.')
    _ready(rows, directions)
    if any(row['ready'] for row in rows):
        proposal = _proposal(scene, label, overlay, cameras, _table_digest(scene.names[label], next_label, rows))
        # Keep only the numbers for replay. No native-face mask comes from a caller.
        scene._island_review = (revision, label, proposal, tuple(tuple(r['visiblePixels']) for r in rows))
        data.update(proposal=proposal, ready=True)
    else:
        data['reason'] = 'insufficient_visible_support'
    return data, pictures


def _groups(groups, *, normalize=lambda x: x):
    if not isinstance(groups, list) or not 1 <= len(groups) <= _MAX_GROUPS:
        raise ValueError('Choose one to eight named groups of visible pieces')
    normalized, selected, names = [], set(), set()
    for group in groups:
        if not isinstance(group, dict) or group.keys() != {'name', 'pieces'}:
            raise ValueError('Each group must contain only name and pieces')
        name, pieces = group['name'], group['pieces']
        if (not isinstance(name, str) or not 1 <= len(name) <= 96 or name.strip() != name
                or name == '?' or name_key(name) in names):
            raise ValueError('Give each group a distinct, trimmed name')
        if not isinstance(pieces, list) or not 1 <= len(pieces) <= _MAX_PIECES:
            raise ValueError('Choose one or more visible piece numbers per group')
        pieces = [normalize(i) for i in pieces]
        if (any(type(i) is not int or not 1 <= i <= _MAX_PIECES for i in pieces)
                or len(set(pieces)) != len(pieces) or selected.intersection(pieces)):
            raise ValueError('Each piece number must occur once')
        selected.update(pieces)
        names.add(name_key(name))
        normalized.append(dict(name=name, pieces=pieces))
    return normalized


def accept_named_pieces(scene, proposal, groups):
    saved = getattr(scene, '_island_review', None)
    if not saved or saved[0] != scene.revision or saved[2] != proposal:
        raise ValueError('Inspect pieces in current views before splitting')
    return scene.modify('island_split', parent=saved[1], proposal=proposal, groups=_groups(groups))


def partition_named_pieces(scene, *, parent, proposal, groups):
    """Recompute the native pieces and visibility before replaying a split."""
    groups = _groups(groups)
    cameras, directions, digest = _decode(proposal)
    overlay, rows, reason, _ = _pieces(scene, parent)
    if reason is not None:
        raise ValueError(f'Cannot split named pieces: {reason}')
    if proposal != _proposal(scene, parent, overlay, cameras, digest):
        raise ValueError('Stale or tampered island proposal')
    saved = getattr(scene, '_island_review', None)
    if saved is not None and saved[:3] == (scene.revision, parent, proposal):
        for row, sampled in zip(rows, saved[3]):
            row['visiblePixels'] = list(sampled)
    else:
        for camera in cameras:
            image_ids, _, _ = _replay_raster(scene, camera)
            _, samples = _shown(image_ids, overlay, len(rows))
            for row, count in zip(rows, samples):
                row['visiblePixels'].append(count)
    _ready(rows, directions)
    first = _next_label(scene)
    if _table_digest(scene.names[parent], first, rows) != digest:
        raise ValueError('Island visibility differs from the original review')

    chosen = {i for group in groups for i in group['pieces']}
    allowed = {r['id'] for r in rows if r['ready']}
    occupied = {name_key(n) for n in scene.names.values()}
    if not chosen <= allowed:
        raise ValueError('Select only pieces visible in two independent reviewed directions')
    if any(name_key(group['name']) in occupied for group in groups):
        raise ValueError('Each destination must be a new distinct name')
    if not any(r['id'] not in chosen and r['area'] > 0 for r in rows):
        raise ValueError('The named parent must retain a positive-area piece')

    labels = scene.regions.labels
    if first + len(groups) > 2**32:
        raise ValueError('No sequential label IDs available')
    mapping = np.zeros(len(rows) + 1, dtype=np.uint32)
    splits = []
    for target, group in enumerate(groups, first):
        mapping[group['pieces']] = target
        splits.append(dict(**group, label=target, parent=parent,
                           faces=sum(rows[i - 1]['faceCount'] for i in group['pieces'])))
    moved = mapping[overlay]
    selected = moved != 0
    if not np.all(labels[selected] == parent):
        raise ValueError('The island proposal crosses the named parent')
    labels[selected] = moved[selected]
    scene.names.update({row['label']: row['name'] for row in splits})
    return dict(parent=parent, proposal=proposal, splits=splits)


def verify_review(views, args, data, result):
    from cym_mcp import parse_index

    ids = _view_ids(args.get('view_ids'))
    parent = parse_index(args.get('label', args.get('parent')))
    cameras, directions, digest = _decode(data.get('proposal'))
    revision = data.get('revision')
    rows = data.get('pieces')
    image_count = sum(b.get('type') == 'image' and bool(b.get('data')) for b in result.get('content', ()))
    if (data.get('views') != ids or data.get('ready') is not True or type(parent) is not int
            or parent != data.get('parent') or type(revision) is not int or revision < 0
            or len(cameras) != len(ids) or image_count != len(ids)
            or not isinstance(rows, list) or not 2 <= len(rows) <= _MAX_PIECES
            or any(k not in views or views[k][0] != revision or not np.allclose(views[k][1], look)
                   for k, look in zip(ids, directions))):
        raise ValueError('Stale or incomplete island review')
    checked = {}
    positive = set()
    total = 0
    for expected, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise ValueError('Invalid island evidence row')
        count, pixels = row.get('faceCount'), row.get('visiblePixels')
        area = row.get('area')
        if (type(row.get('id')) is not int or row['id'] != expected or type(count) is not int or count <= 0
                or type(area) not in (float, int) or not np.isfinite(area) or area < 0
                or not isinstance(pixels, list) or len(pixels) != len(ids)
                or any(type(n) is not int or not 0 <= n <= SIZE * SIZE for n in pixels)):
            raise ValueError('Invalid island evidence counts')
        ready = area > 0 and _separated([look for look, n in zip(directions, pixels) if n >= _MIN_PIXELS])
        if row.get('ready') is not ready:
            raise ValueError('Invalid island visibility proof')
        if ready:
            checked[expected] = count
        if area > 0:
            positive.add(expected)
        total += count
    first = data.get('nextLabel')
    if (not checked or type(data.get('parentFaceCount')) is not int or total != data['parentFaceCount']
            or type(first) is not int or not parent < first < 2**32
            or not isinstance(data.get('parentName'), str) or _table_digest(data['parentName'], first, rows) != digest
            or any(sum(row['visiblePixels'][i] for row in rows) > SIZE * SIZE for i in range(len(ids)))):
        raise ValueError('Tampered island review')
    return data['proposal'], revision, parent, checked, total, first, positive


def verify_edit(receipt, args, data):
    from cym_mcp import parse_index

    groups = _groups(args.get('groups'), normalize=parse_index)
    if not receipt:
        raise ValueError('Missing current island review proof')
    proposal, revision, parent, choices, total, first, positive = receipt
    requested_parent = parse_index(args.get('label', args.get('parent', parent)))
    chosen = [i for row in groups for i in row['pieces']]
    if (proposal != args.get('proposal') or proposal != data.get('proposal') or requested_parent != parent
            or revision + 1 != data.get('revision') or data.get('parent') != parent
            or any(i not in choices for i in chosen)):
        raise ValueError('Stale or unreviewed island edit')
    changed = sum(choices[i] for i in chosen)
    splits = data.get('splits')
    if (changed >= total or positive.issubset(chosen) or type(data.get('changedFaces')) is not int
            or data['changedFaces'] != changed or not isinstance(splits, list) or len(splits) != len(groups)):
        raise ValueError('Inconsistent island edit claims')
    for expected, (observed, requested) in enumerate(zip(splits, groups), first):
        if not isinstance(observed, dict):
            raise ValueError('Invalid island split result')
        label = observed.get('label')
        if (type(label) is not int or label != expected or label >= 2**32
                or observed != dict(**requested, parent=parent, label=label,
                                    faces=sum(choices[i] for i in requested['pieces']))):
            raise ValueError('An island split does not match the reviewed pieces')
    return dict(operation='island_split', parameters=dict(parent=parent, proposal=proposal, groups=groups))
