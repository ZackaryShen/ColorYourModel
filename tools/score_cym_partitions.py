#!/usr/bin/env python3
"""Score native CYM previews against one explicit, independently labeled part layer."""

import argparse
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from cym_partition_metrics import score_layers
from cym_preview import read_layers
from cym_scene import load_mesh, mesh_fingerprint


def _truth(path, face_count, fingerprint):
    with np.load(path, allow_pickle=False) as archive:
        if 'part_ids' not in archive:
            raise ValueError('Expected a truth NPZ with part_ids in native face order')
        labels = archive['part_ids']
        if labels.shape != (face_count,) or labels.dtype.kind not in 'iu':
            raise ValueError('part_ids must contain one integer per native mesh face')
        known = archive['known_mask'] if 'known_mask' in archive else labels > 0
        verified = 'meshSha256' in archive
        if verified:
            key = archive['meshSha256']
            if key.shape != () or key.item() != fingerprint:
                raise ValueError('Truth meshSha256 does not match the native mesh and baseline')
    return labels, known, verified


def score_previews(mesh, truth, preview, *, second_preview=None):
    """Score each preview independently using the same truth and native face order."""
    v, f, base = load_mesh(mesh)
    fingerprint = mesh_fingerprint(v, f, base)
    scene = SimpleNamespace(f=f, fingerprint=fingerprint)
    labels, known, truth_verified = _truth(truth, len(f), fingerprint)
    result = {}
    previews = {'primary': preview}
    if second_preview is not None:
        previews['second'] = second_preview
    for key, path in previews.items():
        predicted, names, groups, digest = read_layers(path, scene)
        group_layers = {'paintGroups': [row['members'] for row in groups]} if groups else None
        metrics = score_layers(v, f, {'part': (labels, known)}, predicted, names,
                               primary_layer='part', group_layers=group_layers)
        result[key] = dict(previewSha256=digest, **metrics)
    return dict(meshSha256=fingerprint, truthFingerprintVerified=truth_verified, predictions=result)


def main():
    cli = argparse.ArgumentParser(
        description=__doc__,
        epilog=('Truth NPZ needs native-order integer part_ids. Optional known_mask supplies explicit '
                'known faces. Otherwise only positive labels count. Optional scalar meshSha256 '
                'binds the truth to this mesh. A second preview is scored independently.'))
    cli.add_argument('mesh', type=Path, help='Native white mesh directory (v, f, labels) or mesh JSON')
    cli.add_argument('truth', type=Path, help='Independent truth NPZ in the same native face order')
    cli.add_argument('preview', type=Path, help='Submitted CYM preview.json bound to the native mesh')
    cli.add_argument('--second-preview', type=Path, help='Optional second valid preview of the same mesh')
    args = cli.parse_args()
    try:
        report = score_previews(args.mesh, args.truth, args.preview, second_preview=args.second_preview)
    except (OSError, KeyError, TypeError, ValueError) as error:
        cli.exit(2, f'{cli.prog}: {error}\n')
    print(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False))


if __name__ == '__main__':
    main()
