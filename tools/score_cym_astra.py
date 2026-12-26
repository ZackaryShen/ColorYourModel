"""Audit first CYM MCP previews offline. Never expose the scoring manifest to a model."""
import argparse
import json
from pathlib import Path

from cym_astra import digest
import numpy as np

from cym_character_evidence import audit_events
from cym_scene import Scene, load_mesh
from cym_views import _camera
from score_reference_partition import read_json, score

MEASURE = {'inspect_folds', 'preview_groove', 'preview_wrap', 'preview_subdivision', 'preview_retrace', 'preview_seam',
           'preview_detail_scan', 'preview_relief_refit', 'preview_footwear_rim', 'preview_enclosed', 'preview_relief', 'inspect_peer', 'inspect_islands',
           'inspect_unassigned', 'inspect_regions', 'pick_surface', 'query_adjacency', 'inspect_cross_section',
           'fit_limb', 'inspect_assembly', 'preview_patch'}
CHANGES = {'set_paint_groups', 'split_silhouettes', 'split_contact', 'split_profile',
           'apply_boundary', 'fill_enclosed', 'apply_relief', 'use_intersection', 'absorb_gaps', 'rename_regions', 'partition_surface', 'outline_detail',
           'refine_region', 'claim_regions', 'propose_parts',
           'propose_rim_band', 'propose_motorcycle', 'propose_split',
           'merge_adjacent', 'assign_materials', 'revert_preview', 'reassign_patch'}


def audit_trace(trace, preview, reference_count):
    directions = []
    inspected = measured = False
    seen = set()
    submitted = revision = retries = 0
    for call in trace['calls']:
        tool, args = call['tool'], call['arguments']
        if call['server'] != 'cym' or submitted:
            raise ValueError('Unexpected server or call after submission')
        if call['status'] != 'completed':
            retries += 1
            continue
        if tool == 'reference_image':
            seen.add(args['index'])
        if tool in MEASURE:
            measured = True
        if tool in CHANGES:
            revision += 1
            inspected = False
        if tool == 'rotate_model':
            direction = _camera(args['azimuth'], args['elevation'])[2]
            if all(direction @ prev < .99999 for prev in directions):
                directions.append(direction)
            measured |= bool(args.get('only') or args.get('hide') or args.get('clip'))
            inspected |= args.get('mode') in ('labels', 'named', 'grouped')
        if tool == 'submit_preview':
            if (args['revision'] != revision or revision != preview['revision']
                    or args['rationale'] != preview['rationale'] or len(preview['steps']) != revision):
                raise ValueError('Mismatched submission')
            submitted += 1
    if (trace['returncode'] or submitted != 1 or not inspected or not measured
            or len(directions) < 2 or seen != set(range(reference_count))):
        raise ValueError('Missing CYM exploration or submission evidence')
    return dict(directions=len(directions), failedCalls=retries, references=len(seen),
                elapsed=trace['elapsed'], calls=len(trace['calls']))


def audit_case(case, root, jobs):
    job = jobs / case['name']
    if job.resolve().parent != jobs.resolve():
        raise ValueError('Expected one job folder per case')
    case.pop('manualRepair', None)
    for key in ('geometry', 'truth', 'roi'):
        if case.get(key):
            case[key] = str((root / case[key]).resolve(strict=True))
    baseline = Path(case['geometry'])
    files = [baseline]
    if case.get('proposalMesh'):
        mesh = (root / case['proposalMesh']).resolve(strict=True)
        if digest(mesh) != case['proposalMeshSha256']:
            raise ValueError('Reference geometry input changed')
        case['proposalMesh'] = str(mesh)
        files[0] = mesh
    for ref in case['references']:
        path = (root / ref['path']).resolve(strict=True)
        if digest(path) != ref['sha256']:
            raise ValueError(f'Reference changed: {path}')
        ref['path'] = str(path)
        files.append(path)
    request = read_json(job / 'request.json')
    if 'prior' in request or 'peer' in request:
        raise ValueError('Cannot score a subsequent review as a first preview')
    if request['model'] != 'gpt-6.3-astra':
        raise ValueError('Unexpected model')
    scene = Scene(files[0])
    if files[0] != baseline:
        v, f, _ = load_mesh(baseline)
        if not np.array_equal(v, scene.v) or not np.array_equal(f, scene.f):
            raise ValueError('Reference patches must preserve baseline geometry and face order')
    if len(request['inputs']) == len(files) + 1:
        from cym_motorcycle import motorcycle_geometry
        assembly = Path(request['inputs'][-1]['file'])
        motorcycle_geometry(scene.v, scene.f, assembly)
        files.append(assembly)
    if request['inputs'] != [dict(file=str(path), sha256=digest(path)) for path in files]:
        raise ValueError('Input mismatch')
    preview = read_json(job / 'preview.json')
    if 'priorSha256' in preview or 'peerSha256' in preview:
        raise ValueError('Cannot score a subsequent review as a first preview')
    if preview['meshSha256'] != scene.fingerprint:
        raise ValueError('Preview is from another mesh or baseline')
    trace = read_json(job / 'trace.json')
    case['exploration'] = audit_trace(trace, preview, len(case['references']))
    audit_events(job / 'events.jsonl', trace, preview, len(case['references']))
    case['firstPreviewEvidence'] = str(job / 'preview.json')
    labels = job / 'labels.json'
    if labels.exists():
        if read_json(labels) != preview['labels']:
            raise ValueError('Existing labels differ from first preview')
    else:
        with labels.open('x') as stream:
            json.dump(preview['labels'], stream)
    case['fused'] = str(labels)


def evaluate(source, jobs, output, edits=None):
    document = read_json(source)
    cases = document['cases']
    if not cases or len({case['name'] for case in cases}) != len(cases):
        raise ValueError('Need a nonempty frozen panel with unique names')
    for case in cases:
        audit_case(case, source.parent, jobs.resolve())
    # Old repair timings and project hashes do not certify a new run.
    count = len(document['edits'])
    evidence = read_json(edits) if edits else [None] * count
    if len(evidence) != count:
        raise ValueError('Incomplete parameter-edit panel')
    for edit in evidence:
        if edit is not None:
            for key in ('sourceMesh', 'sourceEvidence', 'savedProject'):
                edit[key] = str((edits.parent / edit[key]).resolve(strict=True))
                if digest(Path(edit[key])) != edit[key + 'Sha256']:
                    raise ValueError(f'Changed parameter-edit input: {key}')
    with output.open('x', encoding='utf-8') as stream:
        json.dump(dict(scope='Astra MCP first submissions', cases=cases, edits=evidence),
                  stream, ensure_ascii=False, indent=2)
    return score(output)


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('source', type=Path)
    cli.add_argument('jobs', type=Path)
    cli.add_argument('output', type=Path)
    cli.add_argument('--edits', type=Path, help='Independent, verified edit measurements')
    opts = cli.parse_args()
    print(json.dumps(evaluate(opts.source, opts.jobs, opts.output, opts.edits),
                     indent=2, ensure_ascii=False))
