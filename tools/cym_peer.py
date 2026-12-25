"""Read a named peer preview and select its intersections on the native mesh."""

from pathlib import Path

import numpy as np

from cym_preview import load_named_preview
from cym_regions import _integer, _label


def _named_ids(values, names, role, maximum):
    if not isinstance(values, list) or not 1 <= len(values) <= maximum:
        raise ValueError(f'Expected 1 to {maximum} {role} labels')
    labels = [_label(value) for value in values]
    if len(set(labels)) != len(labels):
        raise ValueError(f'{role} labels must be unique')
    for label in labels:
        name = names.get(label)
        if not label or not isinstance(name, str) or not name.strip():
            raise ValueError(f'{role} label {label} must be positive and named')
    return labels


def _coverage(area, count, parent_area):
    return {'area': float(area), 'faceCount': int(count),
            'parentFraction': float(area / parent_area) if parent_area else None}


class Peer:
    def __init__(self, scene, path):
        labels, self._indices, named, self.digest = load_named_preview(Path(path), scene)
        if not named:
            raise ValueError('Peer preview must contain at least one named region')
        self._regions = scene.regions
        self._labels = np.frombuffer(labels.tobytes(), dtype=np.uint32)
        self._names = {item['label']: item['name'] for item in named}
        self._ordered_ids = list(self._names)
        self._named_indices = {label: i for i, label in enumerate(self._ordered_ids, 1)}

    @property
    def labels(self):
        return self._labels

    @property
    def names(self):
        return self._names.copy()

    def _parents(self, regions, names, parents):
        if regions is not self._regions:
            raise ValueError('The current regions must belong to the peer preview mesh')
        labels = _named_ids(parents, names, 'Parent', 16)
        for label in labels:
            if not np.any(regions.labels == label):
                raise ValueError(f'Parent label {label} has no faces')
        return labels

    def overlap(self, regions, names, parents, limit=8):
        """Report the largest named intersections and aggregate omitted and unnamed faces."""
        parents = self._parents(regions, names, parents)
        limit = _integer(limit, 'limit')
        if limit <= 0:
            raise ValueError('Limit must be positive')

        _, face_areas = regions._geometry()
        count = len(self._ordered_ids) + 1
        peer_areas = np.bincount(self._indices, weights=face_areas, minlength=count)
        rows = []
        for parent in parents:
            inside = regions.labels == parent
            groups = self._indices[inside]
            counts = np.bincount(groups, minlength=count)
            areas = np.bincount(groups, weights=face_areas[inside], minlength=count)
            parent_area = float(areas.sum())
            ranked = sorted(np.flatnonzero(counts[1:]) + 1,
                            key=lambda i: (-areas[i], -counts[i], self._ordered_ids[i - 1]))
            matches = []
            for i in ranked[:limit]:
                label = self._ordered_ids[i - 1]
                matches.append({'label': label, 'name': self._names[label],
                                **_coverage(areas[i], counts[i], parent_area),
                                'peerFraction': float(areas[i] / peer_areas[i])
                                if peer_areas[i] else None})
            tail = ranked[limit:]
            rows.append({'label': parent, 'name': names[parent], 'area': parent_area,
                         'faceCount': len(groups), 'matches': matches,
                         'unnamed': _coverage(areas[0], counts[0], parent_area),
                         'other': {**_coverage(areas[tail].sum(), counts[tail].sum(), parent_area),
                                   'regions': len(tail)}})
        return {'parents': rows}

    def selection(self, regions, names, parents, alternatives):
        """Return native face IDs where selected parents and named peer regions intersect."""
        parents = self._parents(regions, names, parents)
        alternatives = _named_ids(alternatives, self._names, 'Alternative', len(self._names))
        chosen_indices = [self._named_indices[label] for label in alternatives]
        in_peer = np.isin(self._indices, chosen_indices)
        selected = np.zeros(len(self._labels), dtype=bool)
        for parent in parents:
            in_parent = regions.labels == parent
            intersection = in_parent & in_peer
            if not intersection.any():
                raise ValueError(f'Parent label {parent} has no faces in the intersection')
            if not np.any(in_parent & ~in_peer):
                raise ValueError(f'Parent label {parent} must retain faces outside the intersection')
            selected |= intersection

        used_indices = set(np.unique(self._indices[selected]).tolist())
        missing = [label for label in alternatives if self._named_indices[label] not in used_indices]
        if missing:
            raise ValueError(f'Alternative labels have no faces in the intersection: {missing}')
        return np.flatnonzero(selected)


def _pairs(current, peer, ids):
    # Compress the actual overlaps once, even when many alternatives are supplied.
    keys = (current[ids].astype(np.uint64) << 32) | peer[ids]
    values, counts = np.unique(keys, return_counts=True)
    return {(key >> 32, key & 0xffffffff): count
            for key, count in zip(values.tolist(), counts.tolist())}


class Inspection:
    """Compare on the active camera and authorize only intersections seen in 3D."""

    def __init__(self, scene):
        self.scene = scene
        self._evidence = {}
        self._revision = scene.revision

    def _observations(self, parents, alternatives):
        if self._revision != self.scene.revision:
            self._evidence.clear()
            self._revision = self.scene.revision
        return self._evidence.setdefault((tuple(sorted(parents)), tuple(sorted(alternatives))), {})

    def inspect(self, view_id, parents, alternatives=None):
        from cym_semantics import named_colors
        scene, peer = self.scene, self.scene.peer
        frame = scene.frames.get(view_id)
        if frame is None:
            raise ValueError('Render a current model view first')
        if alternatives is None:
            result = peer.overlap(scene.regions, scene.names, parents)
            names = peer.names
            colors = named_colors(peer.labels, names)
            jpeg, _ = scene.views.render_variant(view_id, peer.labels, colors)
            result['legend'] = {k: [n, colors[k]] for k, n in names.items()}
            return result, jpeg

        faces = peer.selection(scene.regions, scene.names, parents, alternatives)
        mask = np.zeros(len(scene.f), np.uint8)
        mask[faces] = 1
        jpeg, visible = scene.views.render_variant(view_id, mask, {0: '#bfc6ce', 1: '#00d7ea'})
        shown = visible[mask[visible] != 0]
        evidence = self._observations(parents, alternatives)
        direction = np.asarray(frame['camera']['toward_camera'])
        # Like joint fitting, parallel and opposing orthographic axes cannot confirm depth.
        baseline = np.cos(np.deg2rad(20))
        pending = []
        observed = _pairs(scene.regions.labels, peer.labels, shown)
        for pair, count in _pairs(scene.regions.labels, peer.labels, faces).items():
            seen = evidence.setdefault(pair, [])
            if seen is None:
                continue
            if pair in observed:
                if any(abs(direction @ old) <= baseline + 1e-12 for old in seen):
                    evidence[pair] = None  # At least two independent views.
                    continue
                if not any(direction @ old > .99999 for old in seen):
                    seen.append(direction)
            pending.append({'parent': pair[0], 'alternative': pair[1], 'faces': count})
        return dict(selectedFaces=len(faces), visibleFaces=len(shown),
                    needsAnotherView=pending, ready=not pending), jpeg

    def apply(self, parents, alternatives, name):
        evidence = self._observations(parents, alternatives)
        if not evidence or any(views is not None for views in evidence.values()):
            raise ValueError('Inspect each cyan intersection from two current angles 20-160 degrees apart')
        return self.scene.modify('intersection', parents=parents, alternatives=alternatives, name=name)
