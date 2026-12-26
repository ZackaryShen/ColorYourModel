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
        known = archive.get('known_mask', labels > 0)
        verified = 'meshSha256' in archive
        if verified:
            key = archive['meshSha256']
            if key.shape != () or key.item() != fingerprint:
                raise ValueError('Truth meshSha256 does not match the native mesh and baseline')
    return labels, known, verified


def _geometry_baseline(directory, v, f, base, truth):
    """Include the desktop fusion vote only when the indexed white source is identical."""
    other_v, other_f, predicted = load_mesh(directory)
    if not np.all(base == 1) or not np.array_equal(f, other_f) or not np.array_equal(
            v.view('<u4'), other_v.view('<u4')):
        raise ValueError('Geometry baseline must preserve every white mesh vertex and native face in order')
    receipt = json.loads((directory / 'metrics.json').read_text(encoding='utf-8'))
    params = {'cutThreshold': 2, 'minRegionFaces': 0, 'dihedralDeg': 5, 'eyeSets': 0, 'mergePolicy': 'standard'}
    ids = [int(i) for i in np.unique(predicted) if i > 0]
    if (not isinstance(receipt, dict) or not np.all(predicted > 0)
            or receipt.get('partitionMode') != 'q0' or receipt.get('parameters') != params
            or receipt.get('inputVertexCount') != len(v) or receipt.get('inputFaceCount') != len(f)
            or receipt.get('regionCount') != len(ids) or receipt.get('movedFaces') != np.count_nonzero(base != predicted)):
        raise ValueError('Expected matching native geometry-only fusion settings and counts')
    return dict(outputSha256=mesh_fingerprint(v, f, predicted), parameters=params,
                **score_layers(v, f, {'part': truth}, predicted, ids, primary_layer='part'))


def score_previews(mesh, truth, preview, *, second_preview=None, geometry_baseline=None):
    """Score each preview independently using the same truth and native face order."""
    v, f, base = load_mesh(mesh)
    fingerprint = mesh_fingerprint(v, f, base)
    scene = SimpleNamespace(f=f, fingerprint=fingerprint)
    labels, known, truth_verified = _truth(truth, len(f), fingerprint)
    result = {}
    if geometry_baseline is not None:
        result['geometry'] = _geometry_baseline(geometry_baseline, v, f, base, (labels, known))
    previews = {'primary': preview}
    if second_preview is not None:
        previews['second'] = second_preview
    for key, path in previews.items():
        predicted, names, groups, digest = read_layers(path, scene)
        group_layers = {'paintGroups': [row['members'] for row in groups]} if groups else None
        metrics = score_layers(v, f, {'part': (labels, known)}, predicted, names,
                               primary_layer='part', group_layers=group_layers)
        result[key] = dict(previewSha256=digest, **metrics)
    return {'meshSha256': fingerprint, 'truthFingerprintVerified': truth_verified, 'predictions': result}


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
    cli.add_argument('--geometry-baseline', type=Path, help='Optional native Q0 case output on the same white mesh')
    args = cli.parse_args()
    try:
        report = score_previews(args.mesh, args.truth, args.preview, second_preview=args.second_preview,
                                geometry_baseline=args.geometry_baseline)
    except (OSError, KeyError, TypeError, ValueError) as error:
        cli.exit(2, f'{cli.prog}: {error}\n')
    print(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False))


if __name__ == '__main__':
    main()
