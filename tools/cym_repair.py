"""Apply the CYM single-operator completion rule to the frozen paired study.

The general scorer permits partial first previews. Hand repairs must also
resolve every unassigned face inside the frozen ROI before timing counts.
"""
import argparse
import json
from pathlib import Path

import numpy as np

from score_reference_partition import component_scores, read_json, region_iou, score as score_panel


def _completion(quality, labels):
    pending = int(np.count_nonzero(np.asarray(labels) == 0))
    return dict(quality, pendingFaces=pending,
                verified=not pending and quality['minimumPairedIoU'] >= .90)


def check_final(areas, truth, labels):
    """Use the same gate for interactive submissions and final scoring."""
    return _completion(region_iou(areas, truth, labels), labels)


def score(manifest):
    result = score_panel(manifest)
    root = manifest.parent
    operators = set()
    incomplete = False
    for case, row in zip(read_json(manifest)['cases'], result['cases'], strict=True):
        if not row.get('manualRepair'):
            incomplete = True
            continue
        repair = case['manualRepair']
        operators.add(repair['operator'])
        indices = np.asarray(read_json(root / case['roi'])) if case.get('roi') else slice(None)
        for route, measurement in row['manualRepair'].items():
            labels = np.asarray(read_json(root / repair[route]['finalLabels']))
            measurement.update(_completion(measurement, labels[indices]))
            if not measurement['verified']:
                incomplete = True
                row.pop('t0', None)
                row.pop('t1', None)
    if len(operators) > 1:
        raise ValueError('Use the same operator across the paired study')
    if incomplete:
        result['aggregate'].update(t0=None, t1=None)
        result['score'] = component_scores(**result['aggregate'], edits=result['editPasses'])
    total = result['score']['total']
    result['target90'] = None if total is None else total >= 90
    return result


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('manifest', type=Path)
    print(json.dumps(score(cli.parse_args().manifest), ensure_ascii=False, indent=2))
