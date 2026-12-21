"""Persist experimental figure hypotheses against an immutable indexed mesh."""

import base64
import hashlib
import json
import os
import tempfile
import zlib
from copy import deepcopy
from pathlib import Path

import numpy as np


def _digest(array, dtype):
    normalized = np.ascontiguousarray(array, dtype=dtype)
    digest = hashlib.sha256()
    digest.update(repr(normalized.shape).encode('ascii'))
    digest.update(memoryview(normalized).cast('B'))
    return digest.hexdigest()


def _json_copy(value):
    return json.loads(json.dumps(value, allow_nan=False))


class FigureGraph:
    """Each hypothesis records a candidate, its complement, and observations."""

    def __init__(self, v, f, labels):
        self._v = np.asarray(v)
        self._f = np.asarray(f)
        self._labels = np.asarray(labels)
        if (self._v.ndim != 2 or self._v.shape[1] != 3 or
                self._v.dtype.kind not in 'iuf' or not np.isfinite(self._v).all()):
            raise ValueError('Expected finite three-dimensional vertices')
        if (self._f.ndim != 2 or self._f.shape[1] != 3 or not self._f.size or
                self._f.dtype.kind not in 'iu' or self._f.min() < 0 or
                self._f.max() >= len(self._v)):
            raise ValueError('Expected valid triangular face indices')
        if (self._labels.shape != (len(self._f),) or self._labels.dtype.kind not in 'iu' or
                self._labels.min() < 0):
            raise ValueError('Expected one nonnegative integer label per face')
        self._v = self._v.astype('<f8', copy=True)
        self._f = self._f.copy()
        self._labels = self._labels.copy()
        self._data = {
            'schema_version': 1,
            'mesh': {
                'vertices': len(self._v),
                'faces': len(self._f),
                'vertices_sha256': _digest(self._v, '<f8'),
                'faces_sha256': _digest(self._f, '<u8'),
                'labels_sha256': _digest(self._labels, '<u8'),
            },
            'nodes': {},
            'hypotheses': {},
        }
        self._mesh_key = json.dumps(self._data['mesh'], sort_keys=True)

    @classmethod
    def open(cls, v, f, labels, previous_path=None):
        graph = cls(v, f, labels)
        if previous_path is None:
            return graph
        previous = json.loads(Path(previous_path).read_text(encoding='utf-8'))
        if not isinstance(previous, dict) or previous.get('schema_version') != graph._data['schema_version']:
            raise ValueError('Unsupported figure graph version')
        if previous.get('mesh') != graph._data['mesh']:
            raise ValueError('Figure graph mesh or labels have changed')
        graph._data = previous
        try:
            graph._validate_history()
        except (AttributeError, KeyError, TypeError, zlib.error) as error:
            raise ValueError('Invalid figure graph history') from error
        return graph

    def _subset(self, parent_label, selected):
        selected = np.asarray(selected)
        if selected.shape != self._labels.shape or selected.dtype != np.bool_:
            raise ValueError('Expected a boolean mask over all mesh faces')
        if not isinstance(parent_label, (int, np.integer)) or isinstance(parent_label, bool):
            raise ValueError('Expected an integer parent label')
        parent = self._labels == parent_label
        if not selected.any() or (selected & ~parent).any() or np.array_equal(selected, parent):
            raise ValueError('Candidate must be a nonempty proper subset of its parent')
        return int(parent_label), parent, selected

    def _identity(self, label, indices):
        raw = indices.astype('<u8', copy=False).tobytes()
        digest = hashlib.sha256(raw).hexdigest()
        node_key = hashlib.sha256(f'{self._mesh_key}:{label}:{digest}'.encode('ascii'))
        return node_key.hexdigest(), digest, raw

    def _region(self, label, indices):
        node_id, digest, raw = self._identity(label, indices)
        if node_id in self._data['nodes']:
            return node_id, self._data['nodes'][node_id]
        triangles = self._v[self._f[indices]]
        a, b, c = triangles.transpose(1, 0, 2)
        weights = np.linalg.norm(np.cross(b-a, c-a), axis=1) / 2
        area = weights.sum()
        centers = triangles.mean(1)
        center = np.average(centers, axis=0, weights=weights) if area else centers.mean(0)
        return node_id, {
            'label': label,
            'center': center.tolist(),
            'bbox': [triangles.min((0, 1)).tolist(), triangles.max((0, 1)).tolist()],
            'area': float(area),
            'faces': {
                'count': len(indices),
                'encoding': 'uint64-le+zlib+base64',
                'sha256': digest,
                'data': base64.b64encode(zlib.compress(raw)).decode('ascii'),
            },
        }

    def face_indices(self, node_id):
        """Decode sorted global face indices and verify their identity."""
        node = self._data['nodes'][node_id]
        faces = node['faces']
        count = faces['count']
        if faces['encoding'] != 'uint64-le+zlib+base64' or not 0 < count <= len(self._f):
            raise ValueError('Invalid figure graph face encoding')
        compressed = base64.b64decode(faces['data'], validate=True)
        decoder = zlib.decompressobj()
        raw = decoder.decompress(compressed, count * 8 + 1)
        if len(raw) != count * 8 or not decoder.eof or decoder.unused_data:
            raise ValueError('Invalid figure graph face data')
        indices = np.frombuffer(raw, dtype='<u8')
        if indices[-1] >= len(self._f) or (indices[1:] <= indices[:-1]).any():
            raise ValueError('Invalid figure graph face indices')
        label = node['label']
        expected_id, digest, _ = self._identity(label, indices)
        if expected_id != node_id or digest != faces['sha256']:
            raise ValueError('Figure graph face checksum mismatch')
        if not np.all(self._labels[indices] == label):
            raise ValueError('Figure graph face labels differ')
        return indices.astype(np.intp)

    def _validate_history(self):
        nodes = self._data['nodes']
        for node_id in nodes:
            self.face_indices(node_id)
        for candidate, hypothesis in self._data['hypotheses'].items():
            label = nodes[candidate]['label']
            parent_id, _, _ = self._identity(label, np.flatnonzero(self._labels == label))
            selected = self.face_indices(candidate)
            remainder = np.flatnonzero(self._labels == label)
            remainder = np.setdiff1d(remainder, selected, assume_unique=True)
            remainder_id, _, _ = self._identity(label, remainder)
            if (not len(remainder) or hypothesis['parent'] != parent_id or
                    hypothesis['remainder'] != remainder_id or
                    parent_id not in nodes or remainder_id not in nodes):
                raise ValueError('Invalid figure graph containment')
            seen = set()
            for observation in hypothesis['observations']:
                evidence_id = observation['evidence']['id']
                if not isinstance(evidence_id, str) or not evidence_id or evidence_id in seen:
                    raise ValueError('Invalid figure graph observation ID')
                seen.add(evidence_id)
                for neighbor in observation['neighbors']:
                    neighbor_label = neighbor['label']
                    neighbor_id, _, _ = self._identity(
                        neighbor_label, np.flatnonzero(self._labels == neighbor_label))
                    if (neighbor_label == label or neighbor['node'] != neighbor_id or
                            neighbor_id not in nodes):
                        raise ValueError('Invalid figure graph adjacency')

        active = self._data.get('active_splits', {})
        if not isinstance(active, dict):
            raise ValueError('Invalid active figure splits')
        for key, split in active.items():
            label = int(key)
            if str(label) != key or not np.any(self._labels == label):
                raise ValueError('Invalid active figure split label')
            if split is not None:
                self._split_observation(label, split['candidate'], split['evidence_id'])

    def _split_observation(self, label, candidate, evidence_id):
        hypothesis = self._data['hypotheses'].get(candidate)
        if hypothesis is not None and self._data['nodes'][candidate]['label'] == label:
            for observation in hypothesis['observations']:
                if observation['evidence']['id'] == evidence_id:
                    return observation
        raise ValueError('Active figure split must name a recorded observation of its parent')

    def set_active_split(self, parent_label, candidate=None, evidence_id=None):
        """Select this round's observation, or explicitly record no candidate."""
        if (not isinstance(parent_label, (int, np.integer)) or isinstance(parent_label, bool) or
                not np.any(self._labels == parent_label)):
            raise ValueError('Expected an existing integer parent label')
        if candidate is None and evidence_id is None:
            split = None
        else:
            if not isinstance(candidate, str) or not isinstance(evidence_id, str):
                raise ValueError('Expected candidate and evidence IDs for an active split')
            self._split_observation(int(parent_label), candidate, evidence_id)
            split = {'candidate': candidate, 'evidence_id': evidence_id}
        self._data.setdefault('active_splits', {})[str(int(parent_label))] = split

    def reserved_parents(self):
        """An old or vetoed cut still prevents borrowing the parent's surface."""
        return ({int(key) for key in self._data.get('active_splits', {})}
                | {self._data['nodes'][node]['label'] for node in self._data['hypotheses']})

    def unsplit_parents(self):
        """Only parents attempted without a cut, never a vetoed or historical split."""
        split_labels = {self._data['nodes'][candidate]['label']
                        for candidate in self._data['hypotheses']}
        return [int(key) for key, active in self._data.get('active_splits', {}).items()
                if active is None and int(key) not in split_labels]

    def terminal_splits(self):
        """Expose current distal wrist/ankle cuts, or historical cuts on legacy parents."""
        active = self._data.get('active_splits', {})
        for candidate, hypothesis in self._data['hypotheses'].items():
            label = self._data['nodes'][candidate]['label']
            key = str(label)
            if key in active:
                split = active[key]
                if split is None or split['candidate'] != candidate:
                    continue
                latest = self._split_observation(label, candidate, split['evidence_id'])
            else:
                latest = hypothesis['observations'][-1]
            evidence = latest['evidence']
            joint = (evidence.get('expected') or {}).get('joint')
            if joint not in ('wrist', 'ankle'):
                continue
            body = evidence['proposal']['body']
            if body not in (('arm', 'hand') if joint == 'wrist' else ('leg', 'foot')):
                raise ValueError('Inconsistent joint and proposed body')
            distal = candidate if body in ('hand', 'foot') else hypothesis['remainder']
            yield (label, candidate, distal, self.face_indices(distal), deepcopy(latest))

    def withhold_support(self, label, candidate, evidence_id, reason):
        """Keep the observation for inspection without using it to support future cuts."""
        observation = self._split_observation(label, candidate, evidence_id)
        observation['withheld'] = reason

    def split_history(self, parent_label):
        """Return candidate nodes with usable evidence, in recording order."""
        return tuple(
            (candidate, tuple(deepcopy(entry['evidence']) for entry in hypothesis['observations']
                              if not entry.get('withheld')))
            for candidate, hypothesis in self._data['hypotheses'].items()
            if self._data['nodes'][candidate]['label'] == parent_label
        )

    def history(self, parent_label, selected):
        """Return copies of previously recorded evidence for this exact face set."""
        label, _, selected = self._subset(parent_label, selected)
        candidate, _, _ = self._identity(label, np.flatnonzero(selected))
        hypothesis = self._data['hypotheses'].get(candidate)
        if hypothesis is None:
            return []
        return [deepcopy(entry['evidence']) for entry in hypothesis['observations']
                if not entry.get('withheld')]

    def observe(self, parent_label, selected, joints, evidence):
        """Record one observation of a split and return the candidate node ID."""
        label, parent, selected = self._subset(parent_label, selected)
        indices = np.flatnonzero(selected)
        evidence = _json_copy(evidence)
        if not isinstance(evidence, dict):
            raise ValueError('Expected an evidence object')
        evidence_id = evidence.get('id')
        if not isinstance(evidence_id, str) or not evidence_id:
            raise ValueError('Expected a nonempty observation evidence ID')
        candidate, _, _ = self._identity(label, indices)
        hypothesis = self._data['hypotheses'].get(candidate)
        if hypothesis and any(entry['evidence']['id'] == evidence_id
                              for entry in hypothesis['observations']):
            return candidate

        joints = _json_copy(joints)
        if not isinstance(joints, dict) or not isinstance(joints.get('neighbors'), list):
            raise ValueError('Expected a joints object with a neighbor list')
        neighbors = []
        pending_nodes = dict([self._region(label, indices)])
        for entry in joints['neighbors']:
            neighbor_label = entry.get('label') if isinstance(entry, dict) else None
            if type(neighbor_label) is not int or neighbor_label == label:
                raise ValueError('Expected a different integer neighbor label')
            neighbor_faces = np.flatnonzero(self._labels == neighbor_label)
            if not len(neighbor_faces):
                raise ValueError(f'Unknown neighbor label {neighbor_label}')
            neighbor_id, node = self._region(neighbor_label, neighbor_faces)
            pending_nodes[neighbor_id] = node
            neighbors.append({**entry, 'node': neighbor_id})

        parent_id, parent_node = self._region(label, np.flatnonzero(parent))
        remainder_id, remainder_node = self._region(label, np.flatnonzero(parent & ~selected))
        observation = {'joints': joints, 'neighbors': neighbors, 'evidence': evidence}
        self._data['nodes'].update(pending_nodes)
        self._data['nodes'][parent_id] = parent_node
        self._data['nodes'][remainder_id] = remainder_node
        if hypothesis is None:
            hypothesis = {'parent': parent_id, 'remainder': remainder_id, 'observations': []}
            self._data['hypotheses'][candidate] = hypothesis
        hypothesis['observations'].append(observation)
        return candidate

    def save(self, path):
        """Replace a graph file atomically after serialization succeeds."""
        path = Path(path)
        with tempfile.NamedTemporaryFile(
                mode='w', encoding='utf-8', dir=path.parent, prefix='.figure-graph-',
                delete=False) as file:
            temporary = Path(file.name)
            try:
                json.dump(self._data, file, ensure_ascii=False, allow_nan=False, indent=2)
                file.write('\n')
                file.flush()
                os.fsync(file.fileno())
                file.close()
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
