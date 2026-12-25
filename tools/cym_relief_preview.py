"""Verify a local depth fit before extracting its visible triangles from one named parent."""
from uuid import uuid4

import numpy as np

from cym_views import SIZE


class ReliefPreview:
    def __init__(self, scene):
        self.scene = scene
        self._pending = None

    def preview(self, view_id, parent, boxes, polarity='raised', method='surface'):
        self._pending = None
        scene = self.scene
        frame = scene.frames.get(view_id)
        if not frame or frame['filtered']:
            raise ValueError('Use a current, unfiltered close-up without only, hide or clip')
        if parent not in scene.names or not 1 <= len(boxes) <= 8:
            raise ValueError('Use a named parent and 1-8 boxes')
        if any(not (0 <= x0 < x1 < SIZE and 0 <= y0 < y1 < SIZE) for x0, y0, x1, y1 in boxes):
            raise ValueError('Use ordered boxes within the image bounds')

        faces, reports = scene.views.relief_faces(view_id, parent, boxes, polarity, method)
        highlight = np.zeros(len(scene.f), np.uint8)
        highlight[faces] = 1
        jpeg, _ = scene.views.render_variant(view_id, highlight, {0: '#bfc6ce', 1: '#00d7ea'})
        token = None
        if 0 < len(faces) < np.count_nonzero(scene.regions.labels == parent):
            token = uuid4().hex
            self._pending = (token, scene.revision, parent, faces.tolist())
        return dict(preview=token, parent=parent, selectedFaces=len(faces), fits=reports), jpeg

    def apply(self, preview, name):
        if not self._pending or self._pending[:2] != (preview, self.scene.revision):
            raise ValueError('Inspect a fresh nonempty relief candidate at this revision')
        _, _, parent, faces = self._pending
        result = self.scene.modify('outline', parents=[parent], name=name, faces=faces)
        self._pending = None
        return result
