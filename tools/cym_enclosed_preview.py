"""Display the current camera's share of a whole-plate enclosed-island proposal."""

from uuid import uuid4

import numpy as np

from cym_enclosed import enclosed


_COLORS = {0: '#d8dce3', 1: '#7e8692', 2: '#458ce9', 3: '#fff13b'}


class EnclosedPreview:
    def __init__(self, scene):
        self.scene = scene
        self._pending = None

    def preview(self, view_id, donor, targets, max_faces=24):
        self._pending = None
        scene = self.scene
        frame = scene.frames.get(view_id)
        if not frame or frame['revision'] != scene.revision or frame['filtered']:
            raise ValueError('Use a current, unfiltered view without only, hide or clip')
        try:
            targets = tuple(targets)
        except TypeError as error:
            raise ValueError('Expected a sequence of target labels') from error
        selection, stats = enclosed(scene.regions, scene.names, donor, targets, max_faces)

        labels = scene.regions.labels
        highlight = np.zeros(labels.shape, dtype=np.uint8)
        highlight[labels == donor] = 1
        highlight[np.isin(labels, targets)] = 2
        for faces in selection.values():
            highlight[faces] = 3
        jpeg, visible = scene.views.render_variant(view_id, highlight, _COLORS)
        visible_mask = np.zeros(labels.shape, dtype=bool)
        visible_mask[visible] = True
        for key, row in stats['byTarget'].items():
            row['visibleFaces'] = int(np.count_nonzero(visible_mask[selection.get(key, [])]))

        shown = int(np.count_nonzero(highlight[visible] == 3))
        donor, targets, max_faces = int(donor), tuple(map(int, targets)), int(max_faces)
        token = None
        if shown:
            token = uuid4().hex
            self._pending = (token, scene.revision, donor, targets, max_faces)
        return dict(stats, preview=token, revision=scene.revision, donor=donor,
                    targets=list(targets), maxFaces=max_faces, visibleFaces=shown,
                    hiddenFaces=stats['selectedFaces'] - shown, changeScope='allSelectedFaces'), jpeg

    def apply(self, preview):
        if not self._pending or self._pending[:2] != (preview, self.scene.revision):
            raise ValueError('Inspect a fresh enclosed preview showing candidates at this revision')
        _, _, donor, targets, max_faces = self._pending
        result = self.scene.modify('enclosed', donor=donor, targets=targets, max_faces=max_faces)
        self._pending = None
        return result
