"""Export fitted silhouette volumes from a CYM preview for inspection in OpenSCAD.

The files visualize the constraints before CYM's parent, seed and crease tests.
A volume can therefore contain geometry outside the final paint region.
"""
import argparse
import json
from pathlib import Path

import numpy as np


def _numbers(value, shape):
    array = np.asarray(value, dtype=float)
    if array.shape != shape or not np.isfinite(array).all():
        raise ValueError('Invalid or nonfinite extrusion data')
    return array


def _extrusion(cut):
    lo, hi = _numbers(cut['span'], (2,))
    profile = cut['profile']
    if not 3 <= len(profile) <= 32 or hi <= lo or not np.isfinite(hi - lo):
        raise ValueError('Invalid extrusion size')
    points = _numbers(profile, (len(profile), 2))
    matrix = np.eye(4)
    matrix[:3, :3] = _numbers(cut['basis'], (3, 3)).T
    matrix[:3, 3] = _numbers(cut['origin'], (3,))
    # Emit only constant templates and numbers. Names and metadata are untrusted.
    return (f'  multmatrix({json.dumps(matrix.tolist())}) translate([0,0,{float(lo)}])\n'
            f'    linear_extrude(height={float(hi - lo)}) polygon({json.dumps(points.tolist())});')


def scad(steps, *, allow_empty=False):
    """Select one surviving volume with the OpenSCAD variable part (one-based)."""
    stack = []
    for step in steps:
        if step['operation'] == 'undo':
            if not stack:
                raise ValueError('Invalid undo history')
            stack.pop()
        else:
            stack.append(step)
    replacements = {'reset', 'shells', 'rim', 'motorcycle'}
    start = max((i + 1 for i, step in enumerate(stack) if step['operation'] in replacements), default=0)
    lines = ['// CYM search volumes only. Set part to zero to show all.', 'part = 1;']
    count = 0
    for step in stack[start:]:
        if step['operation'] != 'contact_seam' and (
            step['operation'] != 'contact' or step['parameters'].get('kind') != 'silhouettes'
        ):
            continue
        cuts = step['parameters']['cutters']
        if not 2 <= len(cuts) <= 4:
            raise ValueError('Invalid extrusion count')
        count += 1
        lines.append(f'if (part == 0 || part == {count}) intersection() {{')
        lines.extend(map(_extrusion, cuts))
        lines.append('}')
    if not count:
        if allow_empty:
            return None
        raise ValueError('No active silhouette constraints')
    return '\n'.join(lines) + '\n'


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('preview', type=Path)
    cli.add_argument('destination', type=Path)
    args = cli.parse_args()
    source = scad(json.loads(args.preview.read_bytes())['steps'])
    with args.destination.open('x', encoding='utf-8') as output:
        output.write(source)
