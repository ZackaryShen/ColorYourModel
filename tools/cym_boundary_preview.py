"""Inspect and authorize one local boundary or subdivided strip repair at a time."""
from itertools import combinations
import re
from uuid import uuid4

import numpy as np

from cym_preview import name_key
from cym_semantics import named_colors


_SIDE = r'(?:(left|right) )?'
_FOOTWEAR = r'(shoe|boot|sandal|sneaker|loafer|slipper)'
_SHOE = re.compile(_SIDE + r'(?:[a-z]+ )*?' + _FOOTWEAR)
_SOLE = re.compile(_SIDE + r'(?:[a-z]+ )*?(?:' + _FOOTWEAR + r' )?(?:sole|outsole)')
_FOOT = re.compile(_SIDE + r'(?:bare )?foot(?: skin)?')
_STRAP = re.compile(_SIDE + r'(?:' + _FOOTWEAR + r' )?strap')
_SIDE_WORDS = {'left': 'left', 'l': 'left', 'lhs': 'left',
               'right': 'right', 'r': 'right', 'rhs': 'right'}
_SOLE_WORDS = {'sole', 'soles', 'outsole', 'outsoles'}


def _part_words(name):
    separated = re.sub(r'(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])', ' ', name)
    return re.findall(r'[^\W_]+', separated.casefold())


def _part_key(name):
    words = _part_words(name)
    if any(word in _SIDE_WORDS and (i or word != _SIDE_WORDS[word])
           for i, word in enumerate(words)):
        raise ValueError('Use one full anatomical side at the beginning of each part name')
    return ' '.join(words)


def _matching_sides(first, second):
    return first is None or second is None or first == second


def _has_existing_sole(names, footwear, side):
    for label, name in names.items():
        words = set(_part_words(name))
        if label == footwear or not words & _SOLE_WORDS:
            continue
        sides = {_SIDE_WORDS[word] for word in words & _SIDE_WORDS.keys()}
        if side is None or not sides or side in sides:
            return True
    return False


def _footwear_seam(vertices, faces, donor, changed_faces):
    from cym_patch import native_edge_keys, native_manifold_edges

    a, b = native_manifold_edges(faces)
    left, right = a // 3, b // 3
    changed = np.zeros(len(faces), dtype=bool)
    changed[changed_faces] = True
    seam = donor[left] & donor[right] & (changed[left] != changed[right])
    keys = native_edge_keys(left[seam], right[seam])
    order = np.argsort(keys)
    edge = a[seam][order, None]
    endpoints = faces[edge // 3, (edge + np.arange(2)) % 3]
    return keys[order], vertices[endpoints]


def _visible_seam_edges(frame, seam):
    from cym_patch import native_edge_keys

    keys, points = seam
    if not len(keys):
        return 0
    ids = frame.ids
    screen = ((points - frame.origin) @ frame.basis[:2].T) * frame.scale
    screen += np.array(ids.shape[::-1]) / 2
    hits = []
    for a, b, offset in ((ids[:-1], ids[1:], (.5, 1.)), (ids[:, :-1], ids[:, 1:], (1., .5))):
        y, x = np.where((a >= 0) & (b >= 0) & (a != b))
        pairs = native_edge_keys(a[y, x], b[y, x])
        indices = np.minimum(np.searchsorted(keys, pairs), len(keys) - 1)
        found = keys[indices] == pairs
        edge = indices[found]
        start, end = screen[edge].transpose(1, 0, 2)
        delta = end - start
        crossing = np.column_stack((x[found], y[found])) + offset
        advance = np.einsum('ij,ij->i', crossing - start, delta)
        length_squared = np.einsum('ij,ij->i', delta, delta)
        t = np.divide(advance, length_squared, out=np.zeros_like(advance), where=length_squared > 0)
        nearest = start + np.clip(t[:, None], 0., 1.) * delta
        # Allow one pixel of raster rounding at the native edge, excluding distant silhouettes.
        hits.append(edge[np.linalg.norm(crossing - nearest, axis=1) <= 1.])
    return len(np.unique(np.concatenate(hits)))


def _directions(scene, view_ids):
    if not 1 <= len(view_ids) <= 4 or len(set(view_ids)) != len(view_ids):
        raise ValueError('Use distinct current views')
    directions = []
    for view_id in view_ids:
        frame = scene.frames.get(view_id)
        if not frame or frame['revision'] != scene.revision or frame['filtered']:
            raise ValueError('Use current unfiltered views without only, hide or clip')
        directions.append(np.asarray(frame['camera']['toward_camera']))
    return directions


class BoundaryPreview:
    def __init__(self, scene):
        self.scene = scene
        self.pending = None

    def _show(self, view_ids, selection, stats, op, params, components=None,
              new_name=None, *, seam_edges=None):
        scene = self.scene
        directions = _directions(scene, view_ids)
        labels = scene.regions.labels
        proposed = labels.copy()
        changed = np.zeros(len(labels), dtype=bool)
        for target, faces in selection.items():
            proposed[faces] = target
            changed[faces] = True
        names = scene.names
        if new_name:
            names = {**names, **new_name}
        colors = named_colors(labels, names)
        if new_name:
            colors.update(dict.fromkeys(new_name, '#00dcf0'))
        views, pictures, valid = [], [], []
        observed = np.zeros_like(changed)
        for view_id, direction in zip(view_ids, directions):
            jpeg, visible = scene.views.render_variant(view_id, proposed, colors)
            shown = int(changed[visible].sum())
            observed[visible] = True
            camera = dict(viewId=view_id, visibleFaces=shown)
            if seam_edges is not None:
                frame, _ = scene.views._get_frame(view_id)
                camera['visibleSeamEdges'] = _visible_seam_edges(frame, seam_edges) if shown else 0
            if shown and camera.get('visibleSeamEdges', True):
                valid.append(direction)
            views.append(camera)
            pictures.append(jpeg)
        separated = any(abs(a @ b) <= np.cos(np.deg2rad(20)) + 1e-12
                        for a, b in combinations(valid, 2))
        token = None
        unseen = []
        if op == 'wrap':
            hidden = {}
            for target in params['targets']:
                row = stats['byTarget'][target]
                row.update(visibleFaces=0, changedComponents=0, unseenComponents=0)
                if target in components:
                    faces, parts = components[target]
                    seen = observed[faces]
                    seen_parts = np.unique(parts[seen])
                    count = len(np.unique(parts))
                    missing = count - len(seen_parts)
                    row.update(visibleFaces=int(seen.sum()), changedComponents=count,
                               unseenComponents=missing)
                    if missing:
                        unseen.append(target)
                        keep = ~np.isin(parts, seen_parts)
                        hidden[target] = faces[keep], parts[keep]
            stats['unseenTargets'] = unseen
            if hidden:
                from cym_disagreement_views import suggest_wrap_views

                suggestions = suggest_wrap_views(scene, hidden, valid)
                if suggestions:
                    stats['suggestedViews'] = suggestions
        if valid and not unseen and (len(view_ids) == 1 or separated):
            token = uuid4().hex
            self.pending = (token, scene.revision, op, params)
        total, visible = int(changed.sum()), int((observed & changed).sum())
        legend = {t: [names[t], colors[t]] for t in selection}
        return dict(stats, preview=token, revision=scene.revision, selectedFaces=total,
                    visibleFaces=visible, hiddenFaces=total-visible, cameras=views,
                    updatedLegend=legend), pictures

    def groove(self, view_ids, parent, path, side, name):
        from cym_groove import propose_groove
        self.pending = None
        if len(view_ids) < 2:
            raise ValueError('Inspect the wall from two or more directions')
        _directions(self.scene, view_ids)
        names = self.scene.names
        target = next((i for i, n in names.items() if name_key(n) == name_key(name)),
                      int(self.scene.regions.labels.max()) + 1)
        if (not name or name.strip() != name or name == '?' or len(name) > 96
                or target == parent or target >= 2**32 or names.get(target, name) != name):
            raise ValueError('Use a distinct new name or the exact name of another group')
        faces, stats = propose_groove(self.scene, view_ids[0], parent, path, side,
                                      corroborating=view_ids[1:])
        params = dict(parents=[parent], name=name, faces=faces)
        return self._show(view_ids, {target: faces}, stats, 'outline', params,
                          new_name={target: name})

    def wrap(self, view_ids, donor, targets):
        self.pending = None
        if len(view_ids) < 2:
            raise ValueError('Inspect relief from at least two directions')
        _directions(self.scene, view_ids)
        params = dict(donor=donor, targets=list(targets))
        components = {}
        selection, stats = self.scene.propose_boundary('wrap', components=components, **params)
        return self._show(view_ids, selection, stats, 'wrap', params, components)

    def subdivision(self, view_ids, targets=None):
        self.pending = None
        if len(view_ids) < 2:
            raise ValueError('Inspect the whole-plate proposal from two or more directions')
        _directions(self.scene, view_ids)
        params = dict(targets=list(targets) if targets is not None else None)
        selection, stats = self.scene.propose_boundary('subdivision', **params)
        return self._show(view_ids, selection, stats, 'subdivision', params)

    def relief_refit(self, view_ids, donor, target):
        from cym_detail_repair import propose_relief_refit
        self.pending = None
        faces, stats = propose_relief_refit(self.scene, donor, target, view_ids)
        params = dict(parents=[donor], name=self.scene.names[target], faces=faces)
        return self._show(view_ids, {target: faces}, stats, 'outline', params)

    def retrace(self, donor, target, outlines):
        from cym_detail_repair import propose_detail
        self.pending = None
        faces, stats = propose_detail(self.scene, donor, target, outlines)
        params = dict(parents=[donor], name=self.scene.names[target], faces=faces)
        return self._show(list(outlines), {target: faces}, stats, 'outline', params)

    def footwear(self, view_ids, footwear, foot=None, strap=None, name=None):
        self.pending = None
        if len(view_ids) < 2:
            raise ValueError('Inspect the footwear from two or more directions')
        _directions(self.scene, view_ids)
        scene = self.scene
        labels, names = scene.regions.labels, scene.names
        ids = [label for label in (footwear, foot, strap) if label is not None]
        if (len(set(ids)) != len(ids)
                or any(label == 0 or label not in names or not np.any(labels == label) for label in ids)):
            raise ValueError('Use distinct current named footwear, foot and strap IDs')
        footwear_name = names[footwear]
        key = _part_key(footwear_name)
        sole = _SOLE.fullmatch(key)
        shoe = _SHOE.fullmatch(key) or sole
        if not shoe or (foot is None and sole):
            raise ValueError('Choose a whole named shoe for a split, or a named sandal or sole for repair')
        side, kind = shoe.groups()
        if not sole and _has_existing_sole(names, footwear, side):
            raise ValueError('An existing sole already covers this footwear')
        if strap is not None:
            strap_match = _STRAP.fullmatch(_part_key(names[strap]))
            if (not strap_match or not _matching_sides(side, strap_match[1])
                    or (kind is not None and strap_match[2] not in (None, kind))):
                raise ValueError('Choose the strap of this footwear')
        if foot is None:
            if kind == 'sandal':
                raise ValueError('Choose a solid shoe for splitting or supply the sandal’s foot ID')
            dest = int(labels.max()) + 1
            name = footwear_name + ' sole' if name is None else name
            new_key = name_key(name)
            match = _SOLE.fullmatch(_part_key(name))
            if (len(name) > 96 or not re.fullmatch(r'[A-Za-z]+(?: [A-Za-z]+)*', name)
                    or not match or match[1] != side or match[2] not in (None, kind)
                    or dest >= 2**32 or any(name_key(n) == new_key for n in names.values())):
                raise ValueError('Use a distinct new sole name matching this footwear side')
        else:
            if name is not None:
                raise ValueError('Omit name when repairing an existing footwear label')
            donor_match = _FOOT.fullmatch(_part_key(names[foot]))
            if (not (sole or kind == 'sandal') or not donor_match
                    or not _matching_sides(side, donor_match[1])
                    or (strap is not None and not _matching_sides(strap_match[1], donor_match[1]))):
                raise ValueError('Choose the named same-side foot and its sandal or sole')
            dest, name = footwear, footwear_name
        from cym_footwear import propose_footwear

        faces, stats = propose_footwear(scene, footwear, foot, strap)
        parent = footwear if foot is None else foot
        donor = labels == parent
        if (faces.ndim != 1 or faces.dtype.kind not in 'iu' or not faces.size
                or faces.min() < 0 or faces.max() >= len(labels)
                or len(np.unique(faces)) != len(faces) or not np.all(donor[faces])
                or faces.size == np.count_nonzero(donor)):
            raise ValueError('A supported sole rim must transfer part of the selected donor only')
        params = dict(parents=[parent], name=name, faces=faces.tolist())
        return self._show(view_ids, {dest: faces}, stats, 'outline', params,
                          new_name={dest: name} if foot is None else None,
                          seam_edges=_footwear_seam(scene.v, scene.f, donor, faces))

    def seam(self, view_id, left, right, box, seeds_left, seeds_right, allow_unassigned):
        self.pending = None
        _directions(self.scene, [view_id])
        x0, y0, x1, y1 = box
        if not (x0 < x1 and y0 < y1):
            raise ValueError('Use ordered [xmin, ymin, xmax, ymax] in pixels')
        faces = self.scene.views.outline_faces(view_id, [(x0, y0), (x1, y0), (x1, y1), (x0, y1)])
        params = dict(left=left, right=right, faces=faces, seeds_left=list(seeds_left),
                      seeds_right=list(seeds_right), allow_unassigned=allow_unassigned)
        selection, stats = self.scene.propose_boundary('seam', **params)
        stats['windowFaces'] = stats.pop('selectedFaces')
        return self._show([view_id], selection, stats, 'seam', params)

    def apply(self, preview):
        if not self.pending or self.pending[:2] != (preview, self.scene.revision):
            raise ValueError('Inspect a fresh nonempty boundary proposal at this revision')
        _, _, operation, params = self.pending
        self.pending = None
        return self.scene.modify(operation, **params)
