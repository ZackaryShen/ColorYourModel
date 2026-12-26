"""Versioned CYM CLI exchange, separate from the historical Rust test fixtures."""
import json
import os
from pathlib import Path
import subprocess

import numpy as np

from cym_paint_groups import validate_groups
from cym_preview import unique_fields


OPERATIONS = ('prepare-white', 'export-review', 'readback-review')


def is_cli(path):
    # The old native argument accepts arbitrary Rust test executable names.
    return Path(path).name.casefold() in ('cym-native', 'cym-native.exe')


def _json(text):
    data = json.loads(text, object_pairs_hook=unique_fields)
    if not isinstance(data, dict):
        raise RuntimeError('Expected an object from cym-native')
    return data


def _file(root, name):
    path = root / name
    if root.is_symlink() or path.is_symlink() or not path.is_file():
        raise RuntimeError(f'Missing regular file from cym-native: {name}')
    return path


def _invoke(native, root, args, timeout):
    env = {k: v for k, v in os.environ.items() if not k.startswith('CYM_')}
    try:
        result = subprocess.run([str(native.resolve(strict=True)), *map(str, args)], cwd=root, env=env,
                                capture_output=True, encoding='utf-8', errors='replace', timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(f'cym-native {args[0]} timed out after {timeout:g} seconds') from error
    if result.returncode:
        raise RuntimeError(f'cym-native {args[0]} failed: {result.stderr[-600:]}')
    data = _json(result.stdout)
    if type(data.get('protocolVersion')) is not int or data['protocolVersion'] != 1:
        raise RuntimeError('Unsupported cym-native protocol')
    return data


def _probe(native, root):
    meta = _invoke(native, root, ['--protocol'], 30)
    if (not isinstance(meta.get('operations'), list)
            or any(op not in meta['operations'] for op in OPERATIONS)):
        raise RuntimeError('Build cym-native with white import and project readback support')


def _counts(data):
    counts = data.get('vertexCount'), data.get('faceCount')
    if (type(data.get('formatVersion')) is not int or data['formatVersion'] != 1
            or any(type(count) is not int or count <= 0 for count in counts)):
        raise RuntimeError('Invalid native output header')
    return counts


def _operation(native, destination, operation, args, timeout):
    data = _invoke(native, destination.parent, [operation, *args, '--out', destination], timeout)
    if (data.get('operation') != operation or destination.is_symlink() or not destination.is_dir()):
        raise RuntimeError('Unexpected native output directory or operation')
    _counts(data)
    return data


def prepare_white(native, source, plate, directory, timeout=300):
    _probe(native, directory.parent)
    meta = _operation(native, directory, 'prepare-white', ['--input', source, '--plate', plate], timeout)
    header = _json(_file(directory, 'white.json').read_bytes())
    if (_counts(header) != _counts(meta) or header.get('partitionMode') != meta.get('partitionMode')):
        raise RuntimeError('Inconsistent native white mesh header')
    return header


def fuse_white(native, source, directory, timeout=600):
    """Require explicit geometry voting support only when that operation was requested."""
    protocol = _invoke(native, directory.parent, ['--protocol'], 30)
    flags = protocol.get('capabilities')
    if (not isinstance(flags, dict) or flags.get('fuseWhite') is not True
            or not isinstance(protocol.get('operations'), list) or 'fuse-white' not in protocol['operations']):
        raise RuntimeError('Build cym-native with fuse-white support before reviewing geometry votes')
    receipt = _operation(native, directory, 'fuse-white', ['--input', source], timeout)
    metrics = _json(_file(directory, 'metrics.json').read_bytes())
    if (receipt.get('partitionMode') != 'q0' or metrics.get('partitionMode') != 'q0'
            or _counts(receipt) != (metrics.get('inputVertexCount'), metrics.get('inputFaceCount'))
            or type(receipt.get('regionCount')) is not int
            or receipt['regionCount'] != metrics.get('regionCount')):
        raise RuntimeError('Inconsistent native fusion report')
    return metrics


def _selections(report, counts, names, groups, families, labels):
    if report.get('engineeringState') != 'restored' or _counts(report) != counts:
        raise RuntimeError('Unrestored or inconsistent engineering project')
    ids, amounts = np.unique(labels, return_counts=True)
    sizes = dict(zip(ids.tolist(), amounts.tolist()))
    membership = []
    for key, expected in [('paintGroups', groups), ('paintFamilies', families)]:
        observed = validate_groups(report.get(key), set(sizes))
        canonical = lambda rows: {row['name']: sorted(row['members']) for row in rows}
        if canonical(observed) != canonical(expected):
            raise RuntimeError(f'Native {key} differ from the exported selections')
        membership.append({k: row['name'] for row in expected for k in row['members']})
    segments = report.get('segments')
    if not isinstance(segments, list) or len(segments) != len(sizes):
        raise RuntimeError('Missing native segments')
    for row in segments:
        key = row.get('id') if isinstance(row, dict) else None
        if (type(key) is not int or key not in sizes or type(row.get('faceCount')) is not int
                or sizes.pop(key) != row['faceCount']
                or (0 < key <= len(names) and row.get('name') != names[key - 1])
                or row.get('paintGroup') != membership[0].get(key)
                or row.get('paintFamily') != membership[1].get(key)):
            raise RuntimeError('Native segment differs from the exported selection')


def _compare_buffers(folder, vertices, faces, labels):
    for key, values, dtype in [('v', vertices, '<f4'), ('f', faces, '<u4'), ('labels', labels, '<u4')]:
        path = _file(folder, key)
        if path.stat().st_size != values.size * 4:
            raise RuntimeError(f'Unexpected native buffer size for {key}')
        with path.open('rb') as stream:
            for start in range(0, len(values), 65536):
                block = values[start:start+65536]
                raw = np.fromfile(stream, dtype=dtype, count=block.size).reshape(block.shape)
                if key == 'v':
                    # Same vertex tolerance as CYM's operator project regression tests.
                    matches = np.all(np.abs(block - raw) < .0001)
                else:
                    matches = np.array_equal(block, raw)
                if not matches:
                    raise RuntimeError(f'CYM readback differs from expected {key}')


def write_and_verify(native, root, geometry, label_file, vertices, faces, labels, names,
                     groups, families, timeout):
    """Verify the exported 3MF a second time via a fresh process before publication."""
    _probe(native, root)
    metadata = root / 'selections.json'
    metadata.write_text(json.dumps(dict(names=names, paintGroups=groups, paintFamilies=families)),
                        encoding='utf-8')
    output, verify = root / 'output', root / 'verify'
    counts = len(vertices), len(faces)
    args = ['--geometry', geometry, '--labels', label_file, '--metadata', metadata]
    for folder, operation in [(output, 'export-review'), (verify, 'readback-review')]:
        if folder == verify:
            project = _file(output, 'project.3mf')
            args = ['--input', project, '--plate', '0']
        receipt = _operation(native, folder, operation, args, timeout)
        if _counts(receipt) != counts:
            raise RuntimeError('Incorrect native counts for ' + operation)
        _selections(_json(_file(folder, 'readback.json').read_bytes()), counts, names,
                    groups, families, labels)
    _compare_buffers(verify, vertices, faces, labels)
    return project
