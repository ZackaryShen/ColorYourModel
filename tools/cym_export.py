"""Turn a submitted preview into a separate, color-neutral CYM 3MF for review."""
import argparse
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import numpy as np

from cym_scene import Scene


def project_labels(labels, names):
    """The native writer assigns names to consecutive IDs starting at one."""
    if not names:
        return labels, []
    keys = [int(k) for k in names]
    present, inverse = np.unique(labels, return_inverse=True)
    if (len(set(keys)) != len(keys) or 0 in keys or not set(keys) <= set(present)
            or not all(isinstance(name, str) and name.strip() for name in names.values())):
        raise ValueError('Invalid named regions')
    if set(keys) == set(range(1, len(keys) + 1)):
        by_id = dict(zip(keys, names.values()))
        return labels, [by_id[i] for i in range(1, len(keys) + 1)]
    # Remap bijectively only in the exported copy, preserving every unknown region.
    ordered = list(keys) + sorted(set(present) - set(keys) - {0})
    mapping = {key: i for i, key in enumerate(ordered, 1)}
    translated = np.array([mapping.get(k, 0) for k in present], np.uint32)[inverse]
    return translated, list(names.values())


def export_preview(native, mesh, preview, output):
    if output.suffix.lower() != '.3mf' or output.exists():
        raise ValueError('Choose a new 3MF path')
    candidate = json.loads(preview.read_text(encoding='utf-8'))
    scene = Scene(mesh)
    if scene.fingerprint != candidate['meshSha256']:
        raise ValueError('Submission is from a different mesh or baseline')
    labels = np.asarray(candidate['labels'])
    if (labels.dtype.kind not in 'iu' or labels.shape != scene.base.shape
            or labels.min() < 0 or labels.max() >= 2**32):
        raise ValueError('Invalid preview labels')
    labels, ordered = project_labels(labels, candidate['names'])
    with TemporaryDirectory(dir=output.parent.resolve()) as folder:
        root = Path(folder)
        geometry = mesh.resolve()
        if mesh.is_dir():
            geometry = root/'geometry.json'
            geometry.write_text(json.dumps(dict(vertices=scene.v.tolist(), faces=scene.f.tolist())))
        label_path, project = root/'labels.json', root/'preview.3mf'
        label_path.write_text(json.dumps(labels.tolist()))
        request = root/'export.json'
        request.write_text(json.dumps([dict(geometry=str(geometry), labels=str(label_path),
                                            names=ordered, project=str(project))]))
        env = dict(os.environ, CYM_OPERATOR_TRIALS=str(request))
        result = subprocess.run([str(native.resolve(strict=True)), '--exact',
                                 'commands::segment::reset_tests::operator_reference_projects',
                                 '--ignored'], cwd=root, env=env, capture_output=True,
                                timeout=300, text=True)
        if result.returncode or '1 passed; 0 failed' not in result.stdout:
            raise RuntimeError(f'CYM native export or readback failed: {result.stdout[-600:]}')
        os.link(project, output)


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    for argument in ('native', 'mesh', 'preview', 'output'):
        cli.add_argument(argument, type=Path)
    export_preview(**vars(cli.parse_args()))
