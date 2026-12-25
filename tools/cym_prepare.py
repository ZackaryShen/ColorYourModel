"""Export a geometry-only MCP input via CYM's native Rust test executable."""
import argparse
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from cym_astra import digest
from cym_motorcycle import record_motorcycle_assembly, motorcycle_geometry
from cym_scene import load_mesh


def prepare(native, source, directory, *, plate=0, assembly=False, reference_patches=False):
    if assembly and reference_patches:
        raise ValueError('Choose either --assembly or --reference-patches')
    source = source.resolve(strict=True)
    native = native.resolve(strict=True)
    project = source.suffix.lower() == '.3mf'
    if (not project and (assembly or plate != 0 or source.suffix.lower() != '.stl')) or plate < 0:
        raise ValueError('Expected a 3MF plate or one STL without assembly')
    directory = directory.resolve()
    directory.mkdir(parents=True, exist_ok=False, mode=0o700)
    source_hash = digest(source)
    with TemporaryDirectory(dir=directory) as tmp:
        root = Path(tmp)
        cases = root / 'cases.json'
        case = dict(input=str(source), plate=plate if project else None)
        if reference_patches:
            case['reference_patches'] = True
        cases.write_text(json.dumps([case]))
        env = {k: v for k, v in os.environ.items() if not k.startswith('CYM_')}
        env.update(CYM_FUSION_CASES=str(cases), CYM_FUSION_RESULTS=tmp)
        if assembly:
            env.update(CYM_REFERENCE_SOURCE=str(source), CYM_REFERENCE_PLATE=str(plate),
                       CYM_REFERENCE_GEOMETRY_OUTPUT=str(root/'patches.json'),
                       CYM_REFERENCE_FIXTURE=str(root/'fixture.json'))

        def export(test):
            result = subprocess.run([str(native), '--exact', 'commands::'+test, '--ignored'],
                                    env=env, cwd=tmp, capture_output=True, text=True, timeout=300)
            if result.returncode or '1 passed; 0 failed' not in result.stdout:
                raise RuntimeError(f'Native CYM export failed: {test} {result.stdout[-600:]}')

        export('segment::reset_tests::record_geometry_fusion_baseline')
        mesh = json.loads((root/'0.json').read_text())
        if reference_patches and mesh.get('partitionMode') != 'reference_partition':
            raise RuntimeError('Native CYM did not confirm reference partitioning. Rebuild the test executable.')
        if assembly:
            # The reference workflow further subdivides geometry. Keep Q0 separate.
            export('reference::source_registration_tests::record_reference_geometry_labels')
            mesh['labels'] = json.loads((root/'patches.json').read_text())
        candidate = root/'mesh.json'
        candidate.write_text(json.dumps({k: mesh[k] for k in ('vertices', 'faces', 'labels')},
                                        separators=(',', ':')))
        v, f, _ = load_mesh(candidate)
        outputs = [candidate]
        if assembly:
            export('reference::source_registration_tests::record_reference_fixture')
            placements = root/'assembly.json'
            record_motorcycle_assembly(root/'fixture.json', v, f, placements)
            motorcycle_geometry(v, f, placements)
            outputs.append(placements)
        if digest(source) != source_hash:
            raise ValueError('Input changed during extraction')
        proof = dict(sourceSha256=source_hash, nativeSha256=digest(native), plate=plate,
                     outputs={p.name: digest(p) for p in outputs})
        if reference_patches:
            proof['partitionMode'] = mesh['partitionMode']
        for path in outputs:
            path.rename(directory/path.name)
        (directory/'input.json').write_text(json.dumps(proof, indent=2))
    return proof


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('native', type=Path, help='Compiled cargo test --lib executable')
    cli.add_argument('source', type=Path)
    cli.add_argument('directory', type=Path, help='New private output directory')
    cli.add_argument('--plate', type=int, default=0, help='Zero-based 3MF plate index')
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument('--assembly', action='store_true', help='Use original motorcycle placements and reference patches')
    mode.add_argument('--reference-patches', action='store_true',
                      help='Use native reference patches for one 3MF plate or STL')
    print(json.dumps(prepare(**vars(cli.parse_args())), indent=2))
