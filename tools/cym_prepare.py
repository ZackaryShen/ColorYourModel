"""Export geometry-only MCP input via cym-native or the legacy Rust fixtures."""
import argparse
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from cym_astra import digest
from cym_motorcycle import record_motorcycle_assembly, motorcycle_geometry
from cym_native import is_cli, prepare_white
from cym_scene import load_mesh


def _white_arrays(folder, header, expected):
    counts = header.get('vertexCount'), header.get('faceCount')
    if (set(header) != {'partitionMode', 'formatVersion', 'vertexCount', 'faceCount'}
            or header['partitionMode'] != expected or header['formatVersion'] != 1
            or any(type(n) is not int or n <= 0 for n in counts)):
        raise RuntimeError('Rebuild the native test executable for white mesh buffers')
    if folder.is_symlink() or {p.name for p in folder.iterdir()} != {'v', 'f', 'labels'}:
        raise ValueError('Unexpected white mesh contents')
    for name, size in zip(('v', 'f', 'labels'), (12 * counts[0], 12 * counts[1], 4 * counts[1])):
        path = folder / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size != size:
            raise ValueError('Invalid white mesh buffer length')
    _, _, labels = load_mesh(folder)
    if not (labels == 1).all():
        raise ValueError('Expected a uniform white mesh')


def prepare(native, source, directory, *, plate=0, assembly=False, reference_patches=False,
            white_only=False, white_topology=False, binary_white=False):
    if ((white_topology or binary_white) and not white_only) or (white_only and (reference_patches or assembly)):
        raise ValueError('Choose one white mesh or partition mode')
    if assembly and reference_patches:
        raise ValueError('Choose either --assembly or --reference-patches')
    source = source.resolve(strict=True)
    native = native.resolve(strict=True)
    project = source.suffix.lower() == '.3mf'
    if white_topology and not project:
        raise ValueError('Source topology applies to 3MF only')
    if (not project and (assembly or plate != 0 or source.suffix.lower() != '.stl')) or plate < 0:
        raise ValueError('Expected a 3MF plate or one STL without assembly')
    if is_cli(native) and not (binary_white and white_only and white_topology == project):
        raise ValueError('cym-native needs --binary-white and --white-topology (3MF) or --white-only (STL)')
    directory = directory.resolve()
    directory.mkdir(parents=True, exist_ok=False, mode=0o700)
    source_hash = digest(source)
    with TemporaryDirectory(dir=directory) as tmp:
        root = Path(tmp)
        cases = root / 'cases.json'
        case = dict(input=str(source), plate=plate if project else None)
        if reference_patches:
            case['reference_patches'] = True
        if white_only:
            case.update(white_only=True, white_topology=white_topology)
            if binary_white:
                case['binary_white'] = True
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

        if is_cli(native):
            bridge = root / 'prepared'
            mesh = prepare_white(native, source, plate, bridge)
            white, mapping = bridge / 'white', bridge / 'native'
        else:
            export('segment::reset_tests::record_geometry_fusion_baseline')
            mesh = json.loads((root/'0.json').read_text())
            white, mapping = root / '0.white', root / '0.native'
        if white_only:
            expected = 'white_topology' if white_topology else 'white_only'
            if binary_white:
                _white_arrays(white, mesh, expected)
            elif (mesh.get('partitionMode') != expected
                    or set(mesh) != {'vertices', 'faces', 'labels', 'partitionMode'}
                    or any(type(n) is not int or n != 1 for n in mesh['labels'])):
                raise RuntimeError('Native CYM did not confirm unpainted geometry. Rebuild the test executable.')
        if reference_patches and mesh.get('partitionMode') != 'reference_partition':
            raise RuntimeError('Native CYM did not confirm reference partitioning. Rebuild the test executable.')
        if assembly:
            # The reference workflow further subdivides geometry. Keep Q0 separate.
            export('reference::source_registration_tests::record_reference_geometry_labels')
            mesh['labels'] = json.loads((root/'patches.json').read_text())
        if binary_white:
            outputs = []
        else:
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
        if white_topology:
            required = {'info.json', 'v', 'f', 'parents'}
            names = {p.name for p in mapping.iterdir()}
            if (mapping.is_symlink() or not required <= names <= required | {'worldVertices'}
                    or any(p.is_symlink() or not p.is_file() for p in mapping.iterdir())):
                raise RuntimeError('Incomplete native face correspondence')
            proof['outputs'].update({f'native/{name}': digest(mapping / name) for name in sorted(names)})
            mapping.rename(directory / 'native')
        if binary_white:
            proof['outputs'].update({f'white/{p.name}': digest(p) for p in sorted(white.iterdir())})
            white.rename(directory / 'white')
        if reference_patches or white_only:
            proof['partitionMode'] = mesh['partitionMode']
        for path in outputs:
            path.rename(directory/path.name)
        (directory/'input.json').write_text(json.dumps(proof, indent=2))
    return proof


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('native', type=Path, help='cym-native or the legacy cargo test --lib executable')
    cli.add_argument('source', type=Path)
    cli.add_argument('directory', type=Path, help='New private output directory')
    cli.add_argument('--plate', type=int, default=0, help='Zero-based 3MF plate index')
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument('--assembly', action='store_true', help='Use original motorcycle placements and reference patches')
    mode.add_argument('--reference-patches', action='store_true',
                      help='Use native reference patches for one 3MF plate or STL')
    mode.add_argument('--white-only', action='store_true', help='Native edit geometry without segmentation')
    mode.add_argument('--white-topology', action='store_true', help='Pre-paint triangles plus native ancestry')
    cli.add_argument('--binary-white', action='store_true', help='Write a white mesh as v/f/labels buffers')
    args = cli.parse_args()
    args.white_only |= args.white_topology
    print(json.dumps(prepare(**vars(args)), indent=2))
