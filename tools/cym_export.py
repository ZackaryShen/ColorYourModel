"""Turn a submitted preview into a separate, color-neutral CYM 3MF for review."""
import argparse
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import numpy as np

from cym_scene import Scene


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
    names = candidate['names']
    # The CYM operator exporter takes consecutive names starting at one.
    ordered = [names.get(str(i), '') for i in range(1, len(names) + 1)]
    if not all(ordered):
        ordered = []
    with TemporaryDirectory(dir=output.parent.resolve()) as folder:
        root = Path(folder)
        geometry = mesh.resolve()
        if mesh.is_dir():
            geometry = root/'geometry.json'
            geometry.write_text(json.dumps(dict(vertices=scene.v.tolist(), faces=scene.f.tolist())))
        label_path, project = root/'labels.json', root/'preview.3mf'
        label_path.write_text(json.dumps(candidate['labels']))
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
