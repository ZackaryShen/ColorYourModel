"""Turn a submitted preview into a separate, color-neutral CYM 3MF for review."""
import argparse
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import numpy as np

from cym_preview import name_key, read_layers, unique_fields
from cym_paint_groups import validate_groups
from cym_native import is_cli, write_and_verify
from cym_scene import load_mesh, mesh_fingerprint


_EXPORT_BLOCK = 16_384
# Mirror the single-plate editor readback budget in src-tauri/src/threemf/mod.rs.
_MAX_EDITOR_FACES = 3_000_000
_MAX_EDITOR_VERTICES = 3 * _MAX_EDITOR_FACES


def check_editor_budget(vertex_count, face_count):
    """Require geometry that the desktop editor can reopen as one 3MF plate."""
    if vertex_count > _MAX_EDITOR_VERTICES or face_count > _MAX_EDITOR_FACES:
        raise ValueError(f'CYM editor 3MF budget exceeded for one plate ({vertex_count:,} vertices, '
                         f'{face_count:,} faces, limits {_MAX_EDITOR_VERTICES:,} vertices and '
                         f'{_MAX_EDITOR_FACES:,} faces)')


def _remap_labels(labels, present, values):
    translated = np.empty(len(labels), dtype=np.uint32)
    for start in range(0, len(labels), _EXPORT_BLOCK):
        block = slice(start, start + _EXPORT_BLOCK)
        translated[block] = values[np.searchsorted(present, labels[block])]
    return translated


def project_labels(labels, names, *, group_unassigned=False, compact=False):
    """The native writer assigns names to consecutive IDs starting at one."""
    if not names and not group_unassigned:
        return labels, []
    if group_unassigned:
        labels = np.asarray(labels)
        if (labels.ndim != 1 or labels.dtype.kind not in 'iu'
                or (labels.size and (labels.min() < 0 or labels.max() >= 2**32))):
            raise ValueError('Invalid preview labels')
    keys = [int(k) for k in names]
    present = np.unique(labels)
    if (len(set(keys)) != len(keys) or 0 in keys or not set(keys) <= set(present)
            or not all(isinstance(name, str) and name.strip() for name in names.values())):
        raise ValueError('Invalid named regions')
    consecutive = set(keys) == set(range(1, len(keys) + 1))
    by_id = dict(zip(keys, names.values()))
    named_ids = sorted(keys) if consecutive else keys
    ordered_names = [by_id[key] for key in named_ids]
    unassigned_ids = set(present) - set(keys) - {0}
    if group_unassigned:
        used = {name_key(name) for name in ordered_names}
        if len(used) != len(ordered_names):
            raise ValueError('Conflicting names in preview')
        if unassigned_ids:
            name, suffix = '待确认', 2
            while name_key(name) in used:
                name = f'待确认 ({suffix})'
                suffix += 1
            group = len(named_ids) + 1
            mapping = {key: i for i, key in enumerate(named_ids, 1)}
            values = np.array([mapping.get(key, group) if key else 0 for key in present], dtype=np.uint32)
            translated = _remap_labels(labels, present, values)
            return translated, [*ordered_names, name]
    if consecutive and not compact:
        return labels, ordered_names
    # Remap bijectively only in the exported copy, preserving every unknown region.
    ordered = named_ids + sorted(unassigned_ids)
    mapping = {key: i for i, key in enumerate(ordered, 1)}
    translated = _remap_labels(labels, present, np.array([mapping.get(k, 0) for k in present], np.uint32))
    return translated, ordered_names


def project_layers(labels, names, groups, *, group_unassigned=False):
    projected, ordered, mapped, _ = project_selections(
        labels, names, groups, [], group_unassigned=group_unassigned)
    return projected, ordered, mapped


def project_selections(labels, names, groups, families, *, group_unassigned=False, preserve_leaves=False):
    """Both independent layers use the same dense native IDs, including sparse unknowns."""
    if not groups and not families and not preserve_leaves:
        return (*project_labels(labels, names, group_unassigned=group_unassigned), [], [])

    projected, ordered = project_labels(labels, names, compact=True)
    by_name = {name: i for i, name in enumerate(ordered, 1)}
    if len(by_name) != len(names):
        raise ValueError('Conflicting named leaves')

    def mapped(layer):
        return [dict(name=row['name'], members=sorted(by_name[names[k]] for k in row['members']))
                for row in validate_groups(layer, names)]

    assemblies, surfaces = mapped(groups), mapped(families)
    valid = set(np.unique(projected).tolist())
    if group_unassigned and (assemblies or surfaces):
        # Preserve every unknown leaf. Only the legacy flat export coalesces them.
        unknown = sorted(k for k in valid if k > len(ordered))
        if unknown:
            used = {name_key(n) for n in ordered}
            used.update(name_key(row['name']) for row in assemblies + surfaces)
            title, suffix = '待确认', 2
            while name_key(title) in used:
                title = f'待确认 ({suffix})'
                suffix += 1
            if len(unknown) == 1:
                ordered.append(title)
            else:
                for layer in (assemblies, surfaces):
                    if layer:
                        layer.append(dict(name=title, members=unknown))
    return (projected, ordered, validate_groups(assemblies, valid),
            validate_groups(surfaces, valid))


def _check_readback(path, groups, labels):
    if not path.is_file():
        raise RuntimeError('Missing paint group readback. Rebuild the native CYM writer.')
    observed = validate_groups(json.loads(path.read_bytes(), object_pairs_hook=unique_fields),
                               set(np.unique(labels)))

    def canonical(rows):
        return {row['name']: sorted(row['members']) for row in rows}

    if canonical(observed) != canonical(groups):
        raise RuntimeError('Native paint group readback differs from the exported selections')


def _write_array(stream, values):
    stream.write('[')
    for start in range(0, len(values), _EXPORT_BLOCK):
        if start:
            stream.write(',')
        block = values[start:start + _EXPORT_BLOCK].tolist()
        stream.write(json.dumps(block, allow_nan=False, separators=(',', ':'))[1:-1])
    stream.write(']')


def _native_timeout(face_count):
    # Native export and verification both visit every face. Preserve the
    # legacy budget for typical meshes and scale it for multi-million faces.
    return min(1800, max(300, 300 * face_count / 1_000_000))


def export_preview(native, mesh, preview, output, *, group_unassigned=False, family_preview=None,
                   native_topology=None):
    if output.suffix.lower() != '.3mf' or output.exists():
        raise ValueError('Choose a new 3MF path')
    vertices, faces, original_labels = load_mesh(mesh)
    if native_topology is None:
        check_editor_budget(len(vertices), len(faces))
    snapshot = SimpleNamespace(f=faces, fingerprint=mesh_fingerprint(vertices, faces, original_labels))
    del original_labels
    labels, named, groups, _ = read_layers(preview, snapshot)
    names = {key: region['name'] for key, region in named.items()}
    families = []
    if family_preview is not None:
        other, leaves, families, _ = read_layers(family_preview, snapshot)
        if leaves != named or not np.array_equal(labels, other):
            raise ValueError('Both selections must have the same leaf names and per-face IDs')
        del other
    if native_topology is not None:
        parents = np.asarray(native_topology.parents)
        vertices, faces = native_topology.vertices, native_topology.faces
        if (parents.shape != (len(faces),) or parents.dtype.kind not in 'iu' or not len(parents)
                or parents.min() < 0 or parents.max() >= len(labels)):
            raise ValueError('Expected one valid white-face parent index per native face')
        covered = np.zeros(len(labels), dtype=bool)
        covered[parents] = True
        if not covered.all():
            raise ValueError('Native face mapping must retain at least one child for every white face')
        check_editor_budget(len(vertices), len(faces))
        labels = labels[parents]
    labels, ordered, groups, families = project_selections(
        labels, names, groups, families, group_unassigned=group_unassigned,
        preserve_leaves=family_preview is not None)
    timeout = _native_timeout(len(faces))
    with TemporaryDirectory(dir=output.parent.resolve()) as folder:
        root = Path(folder)
        geometry = mesh.resolve()
        if mesh.is_dir() or native_topology is not None:
            geometry = root/'geometry.json'
            with geometry.open('w', encoding='utf-8') as stream:
                stream.write('{"vertices":')
                _write_array(stream, vertices)
                stream.write(',"faces":')
                _write_array(stream, faces)
                stream.write('}')
        label_path, project = root/'labels.json', root/'preview.3mf'
        with label_path.open('w', encoding='utf-8') as stream:
            _write_array(stream, labels)
        if is_cli(native):
            project = write_and_verify(native, root, geometry, label_path, vertices, faces,
                                       labels, ordered, groups, families, timeout)
            os.link(project, output)
            return
        del vertices, faces, snapshot
        request = root/'export.json'
        trial = dict(geometry=str(geometry), labels=str(label_path), names=ordered, project=str(project))
        readback = root/'paint-groups.json'
        if groups:
            trial.update(paintGroups=groups, paintGroupsReadback=str(readback))
        family_readback = root/'paint-families.json'
        if families:
            trial.update(paintFamilies=families, paintFamiliesReadback=str(family_readback))
        request.write_text(json.dumps([trial]))
        env = dict(os.environ, CYM_OPERATOR_TRIALS=str(request))
        try:
            result = subprocess.run([str(native.resolve(strict=True)), '--exact',
                                     'commands::segment::reset_tests::operator_reference_projects',
                                     '--ignored'], cwd=root, env=env, capture_output=True,
                                    timeout=timeout, text=True)
        except subprocess.TimeoutExpired as error:
            raise RuntimeError(f'CYM native export and readback timed out after {timeout:g} seconds') from error
        if result.returncode or '1 passed; 0 failed' not in result.stdout:
            raise RuntimeError(f'CYM native export or readback failed: {result.stdout[-600:]}')
        if groups:
            _check_readback(readback, groups, labels)
        if families:
            _check_readback(family_readback, families, labels)
        os.link(project, output)


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    for argument in ('native', 'mesh', 'preview', 'output'):
        cli.add_argument(argument, type=Path)
    cli.add_argument('--family-preview', type=Path,
                     help='A separate --families preview of the exact same named faces')
    cli.add_argument('--group-unassigned', action='store_true',
                     help='Group positive unnamed faces under 待确认 in the exported copy')
    export_preview(**vars(cli.parse_args()))
