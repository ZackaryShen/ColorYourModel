"""In-memory CYM preview transaction. No file names come from the model."""
from functools import cached_property
import hashlib
import json
from copy import deepcopy
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image, ImageOps
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from cym_preview import name_key, read_layers


def load_mesh(path):
    if path.is_dir():
        v, f, labels = (np.fromfile(path/key, dtype) for key, dtype in
                        [('v', '<f4'), ('f', '<u4'), ('labels', '<u4')])
        v, f = v.reshape(-1, 3), f.reshape(-1, 3)
    else:
        data = json.loads(path.read_text(encoding='utf-8'))
        v, f, labels = (np.asarray(data[k]) for k in ('vertices', 'faces', 'labels'))
    if (v.ndim != 2 or v.shape[1] != 3 or f.ndim != 2 or f.shape[1] != 3
            or not len(f) or not len(v) or labels.shape != (len(f),)
            or f.dtype.kind not in 'iu' or labels.dtype.kind not in 'iu'
            or v.dtype.kind not in 'fiu' or not np.isfinite(v).all()
            or abs(v.astype(float)).max() > np.finfo(np.float32).max
            or f.min() < 0 or f.max() >= len(v) or labels.min() < 0
            or labels.max() >= 2**32-1):
        raise ValueError('Invalid native triangle mesh or label count')
    return v.astype('<f4', copy=False), f.astype('<u4', copy=False), labels.astype('<u4', copy=False)


def mesh_fingerprint(vertices, faces, base_labels):
    """Hash native mesh shapes and C-order bytes, including the input labels."""
    h = hashlib.sha256()
    for array in (vertices, faces, base_labels):
        h.update(str(array.shape).encode())
        h.update(memoryview(np.ascontiguousarray(array)).cast('B'))
    return h.hexdigest()


def shell_ids(v, f):
    # Preserve indexed seams. Two coincident but separate objects can touch.
    edges = coo_matrix((np.ones(f.size, np.uint8), (f.ravel(), np.roll(f, 1, 1).ravel())),
                       shape=(len(v), len(v)))
    _, ids = connected_components(edges, directed=False)
    return (np.unique(ids[f[:, 0]], return_inverse=True)[1] + 1).astype(np.uint32)


def reference_band(v, f, labels, references):
    if not references:
        raise ValueError('Rim fitting requires at least one reference')
    script = Path(__file__).resolve().with_name('cym_reference_band.ts')
    repo = script.parents[1]
    vite = repo/'node_modules/vite-node/vite-node.mjs'
    node = shutil.which('node')
    if not node or not vite.exists():
        raise RuntimeError('Install Node and run npm ci for OpenSCAD fitting')
    with TemporaryDirectory() as directory:
        root = Path(directory)
        for key, values in [('v', v), ('f', f), ('labels', labels)]:
            values.tofile(root/key)
        sizes = []
        for i, file in enumerate(references):
            with Image.open(file) as original:
                image = ImageOps.exif_transpose(original)
                image.thumbnail((1600, 1600))
                sizes.append(image.size)
                (root/f'{i}.rgba').write_bytes(image.convert('RGBA').tobytes())
        (root/'sizes.json').write_text(json.dumps(sizes))
        subprocess.run([node, str(vite), str(script), directory], cwd=repo,
                       capture_output=True, check=True, timeout=90)
        match = json.loads((root/'result.json').read_text())
    if not match or not match['band'] or not match['body']:
        raise ValueError('No consistent circular rim and photo band')
    next_labels = np.zeros(len(f), np.uint32)
    for i, key in enumerate(('body', 'band'), 1):
        indices = np.asarray(match[key])
        if (indices.dtype.kind not in 'iu' or indices.min() < 0 or indices.max() >= len(f)
                or np.any(next_labels[indices])):
            raise ValueError('Invalid rim selection')
        next_labels[indices] = i
    return next_labels, match['depth']


class Scene:
    def __init__(self, mesh, references=(), output=None, assembly=None, prior=None, peer=None, keep_parts=None):
        from cym_regions import Regions
        from cym_views import Views

        self.v, self.f, self.base = load_mesh(mesh)
        self.regions = Regions(self.v, self.f, self.base.copy())
        self.views = Views(self.v, self.f, self.regions.labels, history_size=24)
        self.references, self.output = references, output
        self.assembly = assembly
        self.revision = 0
        self.history = []
        self.exported = False
        self.frames = {}
        self.steps = []
        self.colors = {}
        self.names = {}
        self.paint_groups = []
        self.prior_digest = None
        if prior is not None:
            labels, names, self.paint_groups, self.prior_digest = read_layers(prior, self)
            if not names:
                raise ValueError('Prior preview must contain at least one named region')
            self.names = {k: row['name'] for k, row in names.items()}
            self.regions.labels[:] = labels
            self.views.set_labels(labels)
        self.kept_parts, self.parts_digest = [], None
        self._keep_parts_path = None
        if keep_parts:
            from cym_paint_groups import preserved_parts
            if not prior or self.paint_groups or peer:
                raise ValueError('Whole-part grouping requires ungrouped refined leaves')
            self.kept_parts, self.parts_digest = preserved_parts(self, keep_parts)
            self._keep_parts_path = Path(keep_parts).resolve()
            self.paint_groups = deepcopy(self.kept_parts)
        self.peer = None
        if peer is not None:
            from cym_peer import Peer
            if not self.prior_digest:
                raise ValueError('Comparing alternatives requires a prior preview')
            self.peer = Peer(self, peer)
            if self.peer.digest == self.prior_digest:
                raise ValueError('Use a different peer preview')

    @cached_property
    def recovered_scope_source(self):
        """Reuse only the pinned whole-part source. Never accept a path from a tool call."""
        if self._keep_parts_path is None:
            return None
        from cym_recovered_scopes import load_recovered_scope_source
        return load_recovered_scope_source(self, self._keep_parts_path, expected_sha256=self.parts_digest)

    @cached_property
    def materials(self):
        from cym_material_review import MaterialReview
        return MaterialReview(self)

    @cached_property
    def shells(self):
        return shell_ids(self.v, self.f)

    @cached_property
    def fingerprint(self):
        return mesh_fingerprint(self.v, self.f, self.base)

    def render(self, azimuth, elevation, **params):
        named = params.get('mode') == 'named'
        gaps = params.get('mode') == 'gaps'
        grouped = params.get('mode') == 'grouped'
        if grouped:
            if not self.names:
                raise ValueError('Name at least one leaf before inspecting paint groups')
            from cym_paint_groups import full_frame, grouped_colors
            colors, legend = grouped_colors(self.regions.labels, self.names, self.paint_groups)
            params.update(mode='labels', colors=colors)
        if gaps:
            if not self.names:
                raise ValueError('Name at least one group before inspecting gaps')
            params.update(mode='labels', colors={
                key: '#c7cfd9' if key in self.names else '#485360' if key == 0 else '#f02c95'
                for key in np.unique(self.regions.labels).tolist()
            })
        if named:
            if not self.names:
                raise ValueError('No named groups yet. Inspect labels or claim regions first.')
            from cym_semantics import named_colors
            params.update(mode='labels', colors=named_colors(self.regions.labels, self.names))
        jpeg, meta = self.views.render(azimuth, elevation, **params)
        if grouped:
            params['mode'] = 'grouped'
            meta.update(legend=legend, paintGroups=deepcopy(self.paint_groups), autoFit=full_frame(params))
        if named:
            params['mode'] = 'named'
            meta['legend'] = {label: [name, params['colors'][label]] for label, name in self.names.items()}
        if gaps:
            params['mode'] = 'gaps'
        meta.update(revision=self.revision, mode=params.get('mode', 'solid'),
                    filtered=any(params.get(k) is not None for k in ('only', 'hide', 'clip')))
        if meta['content_bounds'] is not None:
            self.frames[meta['view_id']] = meta
            if len(self.frames) > 24:
                del self.frames[next(iter(self.frames))]
        return jpeg, meta

    @cached_property
    def subdivision_links(self):
        from cym_subdivision_links import subdivision_links
        return subdivision_links(self.v, self.f)

    def propose_boundary(self, operation, **params):
        if operation == 'wrap':
            from cym_wrap import wrap_relief
            return wrap_relief(self.regions, self.names, subdivision=self.subdivision_links, **params)
        if operation == 'subdivision':
            from cym_subdivision import subdivision_fill
            return subdivision_fill(self.regions, self.names, self.subdivision_links, **params)
        if operation == 'seam':
            from cym_snap import snap_seam
            return snap_seam(self.regions, self.names, subdivision=self.subdivision_links, **params)
        raise ValueError('Unknown boundary operation')

    def modify(self, operation, **params):
        if self.exported:
            raise ValueError('Preview already submitted')
        labels = self.regions.labels
        prev, names, colors = labels.copy(), self.names.copy(), self.colors.copy()
        old_groups = self.paint_groups
        try:
            if operation == 'undo':
                if not self.history:
                    raise ValueError('Nothing to undo')
                labels[:], self.names, self.colors, self.paint_groups = self.history.pop()
                result = {}
            elif operation == 'shells':
                labels[:] = self.shells
                self.names = {}
                result = {'parts': int(labels.max())}
            elif operation == 'rim':
                updated, depth = reference_band(self.v, self.f, self.base, self.references)
                labels[:] = updated
                self.names = {1: 'body', 2: 'rim band'}
                result = {'depth': depth, 'bandFaces': int(np.count_nonzero(labels == 2))}
            elif operation == 'motorcycle':
                from cym_motorcycle import motorcycle

                updated, result = motorcycle(self.v, self.f, self.base, self.references,
                                             assembly=self.assembly, **params)
                if result['status'] != 'preview':
                    raise ValueError(result['reason'])
                labels[:] = updated
                self.names = {region['label']: region['name'] for region in result['regions']}
                self.colors = {region['label']: region['color'] for region in result['regions']}
            elif operation == 'patch':
                result = self.materials.apply(**params)
                params = dict(params, seed=result['seed'], angle=result['angle'])
            elif operation == 'absorb':
                from cym_fragments import absorb
                result = absorb(self.regions, self.names, **params)
            elif operation in ('subdivision', 'seam', 'wrap'):
                selection, result = self.propose_boundary(operation, **params)
                if not selection:
                    raise ValueError('No supported boundary change')
                for target, faces in selection.items():
                    labels[faces] = target
            elif operation == 'enclosed':
                from cym_enclosed import enclosed
                donor = params['donor']
                targets = tuple(params['targets'])
                max_faces = params.get('max_faces', 24)
                selection, result = enclosed(self.regions, self.names, donor, targets, max_faces)
                if not selection:
                    raise ValueError('No enclosed islands to apply')
                for target, faces in selection.items():
                    labels[faces] = target
                params = dict(donor=int(donor), targets=list(map(int, targets)), max_faces=int(max_faces))
            elif operation == 'terraces':
                from cym_relief_review import partition_terraces
                result = partition_terraces(self, **params)
                params = deepcopy(params)
            elif operation == 'color_cuts':
                from cym_color_review import partition_colors
                result = partition_colors(self, **params)
                params = deepcopy(params)
            elif operation == 'island_split':
                from cym_island_review import partition_named_pieces
                result = partition_named_pieces(self, **params)
                params = deepcopy(params)
            elif operation == 'piece_row_split':
                from cym_piece_row_review import partition_piece_row
                result = partition_piece_row(self, **params)
                params = deepcopy(params)
            elif operation == 'gap_assign':
                from cym_gap_review import apply_gap_assignment
                result = apply_gap_assignment(self, **params)
                params = deepcopy(params)
            elif operation == 'panel_cuts':
                from cym_panel_review import partition_panels
                result = partition_panels(self, **params)
                params = deepcopy(params)
            elif operation == 'tube_extension':
                from cym_tube_review import apply_tube_extension
                result = apply_tube_extension(self, **params)
                params = deepcopy(params)
            elif operation == 'surface_detail':
                from cym_detail_review import partition_detail
                result = partition_detail(self, **params)
                params = deepcopy(params)
            elif operation == 'contact_seam':
                from cym_contact_review import apply_contact_seam
                result = apply_contact_seam(self, **params)
                params = deepcopy(params)
            elif operation == 'paint_groups':
                from cym_paint_groups import validate_groups
                self.paint_groups = validate_groups(params['groups'], self.names)
                membership = {frozenset(g['members']) for g in self.paint_groups}
                if any(frozenset(row['members']) not in membership for row in self.kept_parts):
                    raise ValueError('Keep all fixed whole parts intact in this layer')
                params = deepcopy(params)
                result = dict(paintGroups=deepcopy(self.paint_groups))
            elif operation == 'rename':
                from cym_semantics import rename
                self.names = rename(self.names, **params)
                result = dict(names=self.names)
            elif operation == 'surface':
                from cym_semantics import partition
                self.names, stats = partition(self.regions, self.names, **params)
                result = dict(names=self.names, **stats)
            elif operation == 'intersection':
                from cym_semantics import outline
                if self.peer is None:
                    raise ValueError('No peer preview supplied')
                faces = self.peer.selection(self.regions, self.names, params['parents'], params['alternatives'])
                self.names, target = outline(self.regions, self.names, params['parents'],
                                             params['name'], faces.tolist())
                result = dict(label=target, selectedFaces=len(faces))
            elif operation == 'contact':
                from cym_contact import contact_faces
                from cym_semantics import outline
                geometry = {k: v for k, v in params.items() if k != 'name'}
                faces, result = contact_faces(self.v, self.f, labels, **geometry)
                self.names, result['label'] = outline(self.regions, self.names, params['parents'],
                                                      params['name'], faces.tolist())
            elif operation == 'outline':
                from cym_semantics import outline
                self.names, target = outline(self.regions, self.names, **params)
                result = dict(label=target, selectedFaces=len(params['faces']))
            elif operation == 'refine':
                from cym_semantics import refine
                self.names, count = refine(self.regions, self.names, **params)
                result = dict(names=self.names, insideFaces=count)
            elif operation == 'claim':
                from cym_semantics import claim
                self.names, count = claim(self.regions, self.names, **params)
                result = dict(names=self.names, selectedFaces=count)
            elif operation == 'group':
                groups = params['groups']
                remap, names_by_id = {}, {}
                for i, (name, members) in enumerate(groups.items(), 1):
                    if not name.strip() or not members:
                        raise ValueError('Expected nonempty material/part names and members')
                    for member in members:
                        if member in remap:
                            raise ValueError('Duplicate assignment')
                        remap[member] = i
                    names_by_id[i] = name
                ids, index = np.unique(labels, return_inverse=True)
                if set(remap) != set(ids) - {0}:
                    raise ValueError('Assign each positive label exactly once')
                labels[:] = np.array([remap.get(k, 0) for k in ids], np.uint32)[index]
                self.names = names_by_id
                result = {'groups': self.names}
            elif operation == 'reset':
                labels[:] = self.base
                self.names = {}
                result = {}
            elif operation in ('split', 'merge'):
                result = getattr(self.regions, operation)(**params)
                self.names = {k: n for k, n in self.names.items() if np.any(labels == k)}
            else:
                raise ValueError('Unknown preview operation')
            if len({name_key(n) for n in self.names.values()}) != len(self.names):
                raise ValueError('Names must be distinct ignoring case and whitespace')
        except Exception:
            labels[:] = prev
            self.names, self.colors, self.paint_groups = names, colors, old_groups
            raise
        if operation != 'undo':
            if old_groups and operation not in ('rename', 'paint_groups'):
                # Label IDs can be reused by a subsequent cut. Undo restores both layers.
                self.paint_groups = []
                result['paintGroupsCleared'] = True
            if operation not in ('patch', 'motorcycle', 'rename', 'paint_groups', 'enclosed', 'seam', 'subdivision', 'wrap'):
                self.colors = {}
            self.history.append((prev, names, colors, old_groups))
            self.history = self.history[-4:]
        self.views.set_labels(labels)
        if 'materials' in self.__dict__:
            self.materials.invalidate()
        self.frames.clear()
        self.revision += 1
        self.steps.append({'operation': operation, 'parameters': params})
        from cym_receipts import bind_edit
        reply = dict(result, revision=self.revision, changedFaces=int(np.count_nonzero(prev != labels)))
        return bind_edit(reply, self.steps[-1])

    def submit(self, revision, rationale, *, organize_only=False):
        if self.output is None:
            raise ValueError('No output authorized at startup')
        if self.exported or revision != self.revision or not rationale.strip():
            raise ValueError('Need the current revision, an explanation, and an unused output')
        if self.paint_groups or organize_only:
            from cym_paint_groups import verify_group_views
            verify_group_views(self.frames.values(), self.paint_groups, organize_only)
        elif not any(frame['mode'] in ('labels', 'named') for frame in self.frames.values()):
            raise ValueError('Inspect the current preview before submitting')
        report = dict(meshSha256=self.fingerprint, revision=revision, steps=self.steps,
                      names=self.names, rationale=rationale, labels=self.regions.labels.tolist())
        if self.paint_groups:
            report['paintGroups'] = self.paint_groups
        if self.parts_digest:
            report['keepPartsSha256'] = self.parts_digest
        if self.prior_digest:
            report['priorSha256'] = self.prior_digest
        if self.peer is not None:
            report['peerSha256'] = self.peer.digest
        # Same filesystem, atomic publication, no replacement even on a race.
        with TemporaryDirectory(dir=self.output.parent) as tmp:
            path = Path(tmp) / 'preview'
            with path.open('x', encoding='utf-8') as file:
                json.dump(report, file, ensure_ascii=False, allow_nan=False)
            os.link(path, self.output)
        self.exported = True
        from cym_receipts import current_call
        result = {'submitted': True, 'revision': revision, 'faceCount': len(self.f)}
        if current_call.get():
            with self.output.open('rb') as src:
                result['previewSha256'] = hashlib.file_digest(src, 'sha256').hexdigest()
        return result
