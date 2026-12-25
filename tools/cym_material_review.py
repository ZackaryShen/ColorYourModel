"""Local material review in assembly space, always editing native face IDs."""
from functools import cached_property
import hashlib

import numpy as np

from cym_motorcycle import motorcycle_geometry
from cym_views import Views


class MaterialReview:
    def __init__(self, scene):
        self.scene = scene
        self.v, self.f, self.parts = motorcycle_geometry(scene.v, scene.f, scene.assembly)
        self.invalidate()

    def invalidate(self):
        self.__dict__.pop('views', None)
        self.pending = None
        self.cameras = {}

    @cached_property
    def views(self):
        return Views(self.v, self.f, self.scene.regions.labels)

    def render(self, azimuth, elevation, focus=None, zoom=1):
        if not self.scene.colors:
            raise ValueError('Fit motorcycle materials before reviewing them')
        if not .05 <= zoom <= 50:
            raise ValueError('Zoom must be in [0.05, 50]')
        jpeg, meta = self.views.render(azimuth, elevation, zoom=zoom, focus=focus,
                                       mode='labels', colors=self.scene.colors)
        self.cameras[meta['view_id']] = (focus, zoom, azimuth, elevation)
        if len(self.cameras) > 24:
            del self.cameras[next(iter(self.cameras))]
        meta.update(space='assembly', revision=self.scene.revision, colors=self.scene.colors,
                    names=self.scene.names)
        return jpeg, meta

    def preview(self, view_id, x, y, angle):
        from cym_patch import patch_faces

        self.pending = None
        if view_id not in self.cameras:
            raise ValueError('Use a recent material view from this revision')
        try:
            hit = self.views.pick(view_id, x, y)
        except KeyError:
            raise ValueError('Use a recent material view from this revision') from None
        if hit is None:
            raise ValueError('Choose a visible surface')
        if hit['label'] not in self.scene.colors:
            raise ValueError('Choose a face with an assigned material')
        seed = hit['face']
        part = next(p for p in self.parts if p['endFace'] > seed)
        labels = self.scene.regions.labels
        ids = patch_faces(self.v, self.f, labels, seed, angle, part['firstFace'], part['endFace'])
        triangles = self.v[self.f[ids]].astype(float)
        a, b, c = triangles.transpose(1, 0, 2)
        area = np.linalg.norm(np.cross(b-a, c-a), axis=1).sum() / 2
        pts = triangles.reshape(-1, 3)
        bounds = np.array([pts.min(0), pts.max(0)])
        # Keep a local copy for the overlay. This is never a material ID.
        overlay = labels.copy()
        marker = int(labels.max()) + 1
        overlay[ids] = marker
        highlighted = Views(self.v, self.f, overlay)
        colors = {**self.scene.colors, marker: '#00ffeb'}
        origin, zoom, az, el = self.cameras[view_id]
        image, _ = highlighted.render(az, el, mode='labels', focus=origin, zoom=zoom, colors=colors)
        token = hashlib.sha256(f'{self.scene.revision}:'.encode() + ids.astype('<u4').tobytes()).hexdigest()[:16]
        self.pending = token, ids, dict(seed=seed, angle=angle)
        info = dict(patch=token, part=part['number'], label=hit['label'], point=hit['point'],
                    bounds=bounds.tolist(), area=float(area), faces=len(ids), space='assembly')
        return image, info

    def apply(self, patch, target, rationale):
        if not self.pending or patch != self.pending[0]:
            raise ValueError('Preview a fresh patch before assigning it')
        _, ids, selection = self.pending
        labels = self.scene.regions.labels
        current = int(labels[ids[0]])
        if (not rationale.strip() or target not in self.scene.colors or current == target
                or np.count_nonzero(labels == current) == len(ids)):
            raise ValueError('Explain a local change between two distinct, retained materials')
        labels[ids] = target
        return dict(selection, previous=current, target=target)
