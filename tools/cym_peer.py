"""Read a named peer preview and select its intersections on the native mesh."""

from collections import OrderedDict
from pathlib import Path

import numpy as np
from cym_patch import native_manifold_edges
from cym_preview import load_named_preview
from cym_regions import _integer, _label
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

_VIEW_COS = np.cos(np.deg2rad(20)) + 1e-12
_COMPONENT_PIXELS = 9
_MAX_COMPONENT_ROWS = 24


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


class _ComponentReview:
    """Track pixel support separately for each native component of each label pair."""

    def __init__(self, scene, faces, edges, parents):
        current, peer = scene.regions.labels, scene.peer.labels
        _, areas = scene.regions._geometry()
        slots = np.full(len(scene.f), -1, dtype=np.int32)
        slots[faces] = np.arange(len(faces), dtype=np.int32)
        self.remainders = []
        for parent in parents:
            inside = current == parent
            kept = inside & (slots < 0)
            kept_area = areas[kept].sum()
            if kept_area <= 0:
                raise ValueError(f'Parent label {parent} must retain positive-area faces')
            selected_area = areas[inside & (slots >= 0)].sum()
            total = kept_area + selected_area
            self.remainders.append({
                'parent': int(parent), 'parentArea': float(total),
                'parentFraction': float(selected_area / total),
                'remainderFraction': float(kept_area / total), 'remainderArea': float(kept_area),
                'remainderFaceCount': int(np.count_nonzero(kept)),
            })
        a, b = edges
        connected = ((slots[a] >= 0) & (slots[b] >= 0) & (current[a] == current[b])
                     & (peer[a] == peer[b]) & (areas[a] > 0) & (areas[b] > 0))
        a, b = slots[a[connected]], slots[b[connected]]
        graph = coo_matrix((np.ones(len(a), dtype=np.uint8), (a, b)),
                           shape=(len(faces), len(faces))).tocsr()
        count, self.components = connected_components(graph, directed=False)
        _, on_each = np.unique(self.components, return_index=True)
        self.parents = current[faces[on_each]]
        self.alternatives = peer[faces[on_each]]
        self.counts = np.bincount(self.components, minlength=count)
        self.confirmed = np.zeros(count, dtype=bool)
        self.directions = {}
        self.faces = faces

    def observe(self, raster, direction, *, admitted):
        hits = np.bincount(raster[raster >= 0], minlength=int(self.faces[-1]) + 1)
        pixels = np.bincount(self.components, weights=hits[self.faces], minlength=len(self.counts))
        if admitted:
            for component in np.flatnonzero((pixels >= _COMPONENT_PIXELS) & ~self.confirmed):
                seen = self.directions.setdefault(component, [])
                if any(abs(direction @ old) <= _VIEW_COS for old in seen):
                    self.confirmed[component] = True
                    del self.directions[component]
                elif not any(direction @ old > .99999 for old in seen):
                    seen.append(direction)
        pending = np.flatnonzero(~self.confirmed)
        rows = [{'parent': int(self.parents[i]), 'alternative': int(self.alternatives[i]),
                 'component': int(i) + 1, 'faces': int(self.counts[i]), 'visiblePixels': int(pixels[i])}
                for i in pending[:_MAX_COMPONENT_ROWS]]
        return {'needsAnotherView': rows, 'pendingComponents': len(pending), 'parentRemainders': self.remainders,
                    'componentCount': len(self.counts), 'viewCountsAsEvidence': admitted,
                    'minPixelsPerView': _COMPONENT_PIXELS, 'ready': not len(pending)}


class Inspection:
    """Compare on the active camera and authorize only intersections seen in 3D."""

    def __init__(self, scene, *, strict=False):
        self.scene = scene
        self.strict = strict
        self._evidence = {}
        self._components = OrderedDict()
        self._native_edges = None
        self._revision = scene.revision

    def _key(self, parents, alternatives):
        if self._revision != self.scene.revision:
            self._evidence.clear()
            self._components.clear()
            self._revision = self.scene.revision
        return tuple(sorted(parents)), tuple(sorted(alternatives))

    def _observations(self, parents, alternatives):
        return self._evidence.setdefault(self._key(parents, alternatives), {})

    def _strict_observe(self, view_id, frame, parents, alternatives, faces, direction):
        key = self._key(parents, alternatives)
        if key not in self._components:
            if self._native_edges is None:
                self._native_edges = tuple(slots // 3 for slots in native_manifold_edges(self.scene.f))
            self._components[key] = _ComponentReview(self.scene, faces, self._native_edges, parents)
            if len(self._components) > 8:
                self._components.popitem(last=False)
        self._components.move_to_end(key)
        raster, _ = self.scene.views._get_frame(view_id)
        return self._components[key].observe(
            raster.ids, direction, admitted=frame.get('filtered') is False,
        )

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
        direction = np.asarray(frame['camera']['toward_camera'])
        if self.strict:
            return dict(selectedFaces=len(faces), visibleFaces=len(shown), **self._strict_observe(
                view_id, frame, parents, alternatives, faces, direction)), jpeg
        evidence = self._observations(parents, alternatives)
        # Like joint fitting, parallel and opposing orthographic axes cannot confirm depth.
        pending = []
        observed = _pairs(scene.regions.labels, peer.labels, shown)
        for pair, count in _pairs(scene.regions.labels, peer.labels, faces).items():
            seen = evidence.setdefault(pair, [])
            if seen is None:
                continue
            if pair in observed:
                if any(abs(direction @ old) <= _VIEW_COS for old in seen):
                    evidence[pair] = None  # At least two independent views.
                    continue
                if not any(direction @ old > .99999 for old in seen):
                    seen.append(direction)
            pending.append({'parent': pair[0], 'alternative': pair[1], 'faces': count})
        return {'selectedFaces': len(faces), 'visibleFaces': len(shown),
                    'needsAnotherView': pending, 'ready': not pending}, jpeg

    def apply(self, parents, alternatives, name):
        if self.strict:
            if len(parents) != 1 or name in self.scene.names.values():
                raise ValueError('Choose one current parent and a new name for the peer detail')
            state = self._components.get(self._key(parents, alternatives))
            if state is None or not state.confirmed.all():
                raise ValueError('Inspect each cyan component in two current unfiltered views '
                                 '20-160 degrees apart with at least 9 visible pixels each')
        else:
            evidence = self._observations(parents, alternatives)
            if not evidence or any(views is not None for views in evidence.values()):
                raise ValueError('Inspect each cyan intersection from two current angles 20-160 degrees apart')
        # On production meshes, require a measurable 3D boundary before a
        # semantic name can turn an anonymous vote into a new paint region.
        # The helper is imported lazily to keep the peer reader lightweight.
        from cym_fusion_peer import fusion_boundary_evidence
        boundary = fusion_boundary_evidence(self.scene, parents, alternatives)
        if not boundary['ok']:
            raise ValueError('Fusion candidate lacks 3D boundary evidence: '
                             + str(boundary))
        result = self.scene.modify('intersection', parents=parents, alternatives=alternatives, name=name)
        result['boundaryEvidence'] = boundary
        return result
