"""Run an explicit sequence of character passes and verify each preview locally."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
from time import monotonic

import numpy as np

from cym_astra import digest, run
from cym_character import STAGES, character_task
from cym_character_evidence import audit_events, backend_failure_in_events
from cym_peer import Peer
from cym_preview import unique_fields, read_layers
from cym_scene import Scene
from score_cym_astra import audit_trace


def _file(path):
    return {'file': str(path), 'sha256': digest(path)}


def _read(path):
    return json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=unique_fields)


def _write_manifest(directory, manifest):
    temporary = directory / '.batch.json.tmp'
    temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(directory / 'batch.json')


def _plan(stages, prior, peer):
    stages = list(stages)
    if not stages or any(stage not in STAGES for stage in stages) or len(set(stages)) != len(stages):
        raise ValueError('List one or more distinct character stages explicitly')
    if ('compare' in stages) != (peer is not None):
        raise ValueError('Supply --peer exactly when the plan includes compare')

    has_prior = prior is not None
    for stage in stages:
        if (stage == 'base') == has_prior:
            raise ValueError('Use base without --prior; all review stages require a verified prior')
        has_prior = True
    return stages


def _check_files(inputs):
    for item in inputs:
        if _file(Path(item['file'])) != item:
            raise ValueError(f"Input changed during batch: {item['file']}")


def _snapshot_references(paths, directory):
    if not paths:
        return [], []
    folder = directory / 'references'
    folder.mkdir(mode=0o700)
    paths_and_sources = [(path, _file(path)) for path in paths]
    snapshots, mapping = [], []
    for i, (path, source) in enumerate(paths_and_sources, 1):
        copy = folder / f'{i:02d}{path.suffix}'
        shutil.copyfile(path, copy)
        snapshot = _file(copy)
        if snapshot['sha256'] != source['sha256']:
            raise ValueError(f'Reference changed while copying: {path}')
        snapshots.append(copy)
        mapping.append({'source': source, 'snapshot': snapshot})
    return snapshots, mapping


def _audit_stage(directory, scene, trace, reference_count, inputs, *, compare, required_color_review=None):
    request = _read(directory / 'request.json')
    for field in ('inputs', 'prior', 'peer', 'keepParts', 'groupLayer'):
        if request.get(field) != inputs.get(field):
            raise ValueError(f'Request input mismatch: {field}')
    for field in ('editReceipts', 'prompt', 'model'):
        if field in inputs and request.get(field) != inputs[field]:
            raise ValueError(f'Request provenance mismatch: {field}')
    if request.get('deferRenames', False) is not compare:
        raise ValueError('Request mode mismatch: deferRenames')
    fusion = inputs.get('fusionReview', False)
    if request.get('fusionReview', False) is not fusion or (fusion and not compare):
        raise ValueError('Request mode mismatch: fusionReview')
    if _read(directory / 'trace.json') != trace:
        raise ValueError('Returned trace differs from the saved trace')

    output = directory / 'preview.json'
    raw = output.read_bytes()
    output_snapshot = {'file': str(output), 'sha256': hashlib.sha256(raw).hexdigest()}
    preview = json.loads(raw, object_pairs_hook=unique_fields)
    for field in ('prior', 'peer', 'keepParts'):
        if preview.get(f'{field}Sha256') != inputs.get(field, {}).get('sha256'):
            raise ValueError(f'Output digest mismatch: {field}')
    if trace.get('timedOut'):
        raise ValueError('Stage timed out')
    try:
        audit_trace(trace, preview, reference_count)
    except ValueError:
        if reason := backend_failure_in_events(directory / 'events.jsonl'):
            raise ValueError(reason) from None
        raise
    organizing = inputs.get('organizeOnly', False)
    if request.get('organizeOnly', False) is not organizing:
        raise ValueError('Request mode mismatch: organizeOnly')
    audit_events(directory / 'events.jsonl', trace, preview, reference_count, compare=compare,
                 organize_only=organizing, receipts=request.get('editReceipts'),
                 preview_digest=output_snapshot['sha256'], required_color_review=required_color_review)

    labels, names, groups, output_digest = read_layers(output, scene)
    if output_digest != output_snapshot['sha256']:
        raise ValueError('Preview changed during local verification')
    if compare and any(step['operation'] == 'rename' for step in preview['steps']):
        raise ValueError('Compare stage must defer standalone rename steps')
    if fusion:
        from cym_peer_evidence import verify_peer_evidence
        verify_peer_evidence(scene, directory, trace, preview)
    else:
        from cym_row_scopes import remember_accepted_row
        for step in preview['steps']:
            edit = scene.modify(step['operation'], **step['parameters'])
            remember_accepted_row(scene, edit)
    if (scene.revision != preview['revision'] or not np.array_equal(scene.regions.labels, labels)
            or scene.paint_groups != groups or scene.names != {key: item['name'] for key, item in names.items()}):
        raise ValueError('Replayed preview differs in revision, native-face labels, paint groups or names')
    if not names:
        raise ValueError('Character stage did not produce any named regions')
    return output_snapshot


def run_batch(mesh, directory, stages, *, references=(), prior=None, peer=None, runner=run):
    """Return the batch manifest or raise with the failed stage and manifest path."""
    stages = _plan(stages, prior, peer)
    mesh = Path(mesh).resolve(strict=True)
    directory = Path(directory).resolve()
    references = [Path(ref).resolve(strict=True) for ref in references]
    prior = Path(prior).resolve(strict=True) if prior is not None else None
    peer = Path(peer).resolve(strict=True) if peer is not None else None
    fixed_paths = [mesh / key for key in ('v', 'f', 'labels')] if mesh.is_dir() else [mesh]
    fixed_inputs = [_file(path) for path in fixed_paths]
    initial_scene = Scene(mesh, references, prior=prior)
    prior_input = {'file': str(prior), 'sha256': initial_scene.prior_digest} if prior else None
    peer_input = {'file': str(peer), 'sha256': Peer(initial_scene, peer).digest} if peer else None
    if stages[0] == 'compare' and prior_input['sha256'] == peer_input['sha256']:
        raise ValueError('Use a different peer preview')

    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    rows = [{'stage': stage, 'directory': str(directory / f'{i:02d}-{stage}'), 'status': 'pending'}
            for i, stage in enumerate(stages, 1)]
    manifest = {'mesh': str(mesh), 'stages': rows, 'status': 'running'}
    try:
        references, reference_mapping = _snapshot_references(references, directory)
    except (OSError, ValueError) as error:
        manifest.update(status='failed', error=str(error))
        _write_manifest(directory, manifest)
        raise RuntimeError(f'{error}. See {directory / "batch.json"}') from error
    manifest['references'] = reference_mapping
    fixed_inputs.extend(item['snapshot'] for item in reference_mapping)
    del initial_scene
    for row in rows:
        stage = row['stage']
        folder = Path(row['directory'])
        compare = stage == 'compare'
        stage_peer = peer if compare else None
        inputs = {'inputs': fixed_inputs}
        if prior_input:
            inputs['prior'] = prior_input
        if stage_peer:
            inputs['peer'] = peer_input
        watched = fixed_inputs + [item for item in (prior_input, peer_input if stage_peer else None) if item]
        row.update(status='running', inputs=inputs, requests=0)
        _write_manifest(directory, manifest)
        started = monotonic()
        trace = None
        try:
            _check_files(watched)
            scene = Scene(mesh, references, prior=prior, peer=stage_peer)
            task = character_task(stage, prior)
            row['requests'] = 1
            _write_manifest(directory, manifest)
            options = dict(prior=prior, peer=stage_peer)
            if compare:
                options['defer_renames'] = True
            trace = runner(mesh, references, folder, task, **options)
            _check_files(watched)
            output = _audit_stage(folder, scene, trace, len(references), inputs, compare=compare)
            _check_files(watched)
            row['output'] = output
        except Exception as error:
            try:
                row['output'] = _file(folder / 'preview.json')
            except OSError:
                pass
            if trace is None and (folder / 'trace.json').is_file():
                try:
                    trace = _read(folder / 'trace.json')
                except (ValueError, OSError):
                    pass
            row.update(status='failed', error=str(error))
            manifest.update(status='failed', failedStage=stage)
            raise RuntimeError(f'{stage} failed: {error}. See {directory / "batch.json"}') from error
        finally:
            row.update(elapsed=monotonic() - started)
            if isinstance(trace, dict) and isinstance(trace.get('calls'), list):
                row['calls'] = len(trace['calls'])
            _write_manifest(directory, manifest)

        row['status'] = 'passed'
        prior_input = row['output']
        prior = Path(prior_input['file'])
        _write_manifest(directory, manifest)
    manifest['status'] = 'passed'
    _write_manifest(directory, manifest)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mesh', type=Path)
    parser.add_argument('directory', type=Path, help='A new private directory for the batch')
    parser.add_argument('--stages', nargs='+', choices=STAGES, required=True)
    parser.add_argument('--reference', type=Path, action='append', default=[])
    parser.add_argument('--prior', type=Path)
    parser.add_argument('--peer', type=Path)
    args = parser.parse_args()
    try:
        manifest = run_batch(args.mesh, args.directory, args.stages, references=args.reference,
                             prior=args.prior, peer=args.peer)
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(2, f'{error}\n')
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
