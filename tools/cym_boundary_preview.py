"""Inspect and authorize one local boundary or subdivided strip repair at a time."""
from itertools import combinations
from uuid import uuid4

import numpy as np

from cym_semantics import named_colors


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

    def _show(self, view_ids, selection, stats, op, params, components=None, new_name=None):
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
            if shown:
                valid.append(direction)
            views.append(dict(viewId=view_id, visibleFaces=shown))
            pictures.append(jpeg)
        separated = any(abs(a @ b) <= np.cos(np.deg2rad(20)) + 1e-12
                        for a, b in combinations(valid, 2))
        token = None
        unseen = []
        if op == 'wrap':
            for target in params['targets']:
                row = stats['byTarget'][target]
                row.update(visibleFaces=0, changedComponents=0, unseenComponents=0)
                if target in components:
                    faces, parts = components[target]
                    seen = observed[faces]
                    count = len(np.unique(parts))
                    missing = count - len(np.unique(parts[seen]))
                    row.update(visibleFaces=int(seen.sum()), changedComponents=count,
                               unseenComponents=missing)
                    if missing:
                        unseen.append(target)
            stats['unseenTargets'] = unseen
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
        from cym_preview import name_key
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

    def retrace(self, donor, target, outlines):
        from cym_detail_repair import propose_detail
        self.pending = None
        faces, stats = propose_detail(self.scene, donor, target, outlines)
        params = dict(parents=[donor], name=self.scene.names[target], faces=faces)
        return self._show(list(outlines), {target: faces}, stats, 'outline', params)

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
