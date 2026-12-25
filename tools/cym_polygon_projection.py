"""Project offline image polygons onto the visible native triangles of a CYM mesh."""

import argparse
from contextlib import ExitStack, suppress
import hashlib
from io import BytesIO
import json
import math
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image, ImageDraw

from cym_preview import name_key, unique_fields
from cym_scene import load_mesh, mesh_fingerprint
from cym_views import SIZE, Views, _image, _rasterize


_GRID = 3
_VOTE_BATCH = 1_000_000
_COORDINATE_FIELDS = {'azimuth', 'elevation', 'rotate180'}
_VIEW_FIELDS = _COORDINATE_FIELDS | {'regions', 'imageSha256'}


def _json(path):
    return json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=unique_fields)


def _camera(row, index):
    if not isinstance(row, dict) or any(type(row.get(key)) not in (int, float)
                                         for key in ('azimuth', 'elevation')):
        raise ValueError(f'View {index} needs numeric azimuth and elevation')
    try:
        az, el = float(row['azimuth']), float(row['elevation'])
    except OverflowError as error:
        raise ValueError(f'View {index} angles must be finite') from error
    rotated = row.get('rotate180', False)
    if not all(map(math.isfinite, (az, el))) or type(rotated) is not bool:
        raise ValueError(f'View {index} needs finite angles and a boolean rotate180')
    return az, el, rotated


def _load_document(path, fingerprint, *, projecting):
    obj = _json(path)
    allowed = {'views', 'format', 'size'} | ({'meshSha256'} if projecting else set())
    if (not isinstance(obj, dict) or not obj.keys() <= allowed or type(obj.get('format', 1)) is not int
            or obj.get('format', 1) != 1 or type(obj.get('size', SIZE)) is not int
            or obj.get('size', SIZE) != SIZE):
        raise ValueError(f'Expected a version 1, {SIZE} × {SIZE} view manifest without existing preview state')
    if projecting and obj.get('meshSha256') != fingerprint:
        raise ValueError('View manifest meshSha256 does not match the native mesh and base labels')
    rows = obj.get('views')
    if not isinstance(rows, list) or not rows:
        raise ValueError('Expected a nonempty views array')
    names, name_index, result = {}, {}, []
    for view_index, row in enumerate(rows, 1):
        az, el, rotate = _camera(row, view_index)
        if not row.keys() <= (_VIEW_FIELDS if projecting else _COORDINATE_FIELDS):
            raise ValueError(f'Unexpected field in view {view_index}')
        image_hash = row.get('imageSha256')
        if 'imageSha256' in row and (
                not isinstance(image_hash, str) or len(image_hash) != 64
                or any(ch not in '0123456789abcdef' for ch in image_hash)):
            raise ValueError(f'Invalid imageSha256 for view {view_index}')
        polygons = []
        if projecting:
            if not isinstance(row.get('regions'), list):
                raise ValueError(f'Expected regions array for view {view_index}')
            for ordinal, region in enumerate(row['regions'], 1):
                if not isinstance(region, dict) or region.keys() != {'name', 'xy'}:
                    raise ValueError(f'Expected name and xy in view {view_index}, region {ordinal}')
                name, xy = region['name'], region['xy']
                if (not isinstance(name, str) or not name_key(name) or not isinstance(xy, list)
                        or len(xy) < 6 or len(xy) % 2
                        or any(type(x) is not int or not 0 <= x < SIZE for x in xy)):
                    raise ValueError(f'Invalid name or pixel polygon in view {view_index}, region {ordinal}')
                key = name_key(name)
                label = name_index.get(key)
                if label is None:
                    label = len(names) + 1
                    name_index[key] = label
                    names[label] = ' '.join(name.lower().split())
                polygons.append((label, xy))
        result.append((az, el, rotate, image_hash, polygons))
    return names, result


def _mask(polygons, size=SIZE):
    image = Image.new('I', (size, size), 0)
    draw = ImageDraw.Draw(image)
    for label, xy in polygons:
        draw.polygon(xy, fill=label)
    return np.asarray(image)


def _white_jpeg(views, ids, depth, basis, rotate):
    jpeg = _image(ids, depth, views._normals, basis, None, 'solid', None)
    with Image.open(BytesIO(jpeg)) as original:
        image = original.convert('RGB')
    if rotate:
        image = image.transpose(Image.Transpose.ROTATE_180)
    out = BytesIO()
    image.save(out, format='JPEG', quality=95)
    return out.getvalue()


def _visibility(views, az, el, rotated, image_hash):
    screen, basis, _, _ = views._project(az, el, 1., None)
    front, depth = _rasterize(screen, views._f, views._face_ids, None)
    if image_hash is not None:
        jpg = _white_jpeg(views, front, depth, basis, rotated)
        if hashlib.sha256(jpg).hexdigest() != image_hash:
            raise ValueError('Rendered white image does not match the supplied imageSha256')
    del depth
    screen[:, :2] *= _GRID
    extent = _GRID * SIZE
    dense, _ = _rasterize(screen, views._f, views._face_ids, None, viewport=(extent, extent))
    # Keep the pixel-center hit from the exact image supplied to the annotator.
    dense[1::_GRID, 1::_GRID] = front
    return dense[::-1, ::-1] if rotated else dense


def _tally(visible_ids, mask, step):
    if visible_ids.shape != tuple(_GRID * k for k in mask.shape):
        raise ValueError('Incompatible visibility and polygon image dimensions')
    keys = np.empty(np.count_nonzero(visible_ids >= 0), dtype=np.int64)
    write = 0
    for start in range(0, len(visible_ids), 96):
        block = visible_ids[start:start+96]
        y, x = np.nonzero(block >= 0)
        stop = write + len(x)
        keys[write:stop] = block[y, x].astype(np.int64) * step + mask[(y+start)//_GRID, x//_GRID]
        write = stop
    keys.sort()
    if not len(keys):
        return np.empty((2, 0), dtype=np.int64)
    first = np.r_[0, np.flatnonzero(keys[1:] != keys[:-1]) + 1]
    return np.vstack((keys[first], np.diff(np.r_[first, len(keys)])))


def _vote(tallies, step, faces):
    """Read sorted sparse on-disk tallies in bounded key ranges."""
    result = np.zeros(faces, dtype=np.uint32)
    top = np.zeros(faces, dtype=np.int64)
    tied = np.zeros(faces, dtype=bool)
    ranges = [(0, faces * step)]
    while ranges:
        lo, hi = ranges.pop()
        sections = []
        for tally in tallies:
            start, end = np.searchsorted(tally[0], [lo, hi])
            if start < end:
                sections.append(tally[:, start:end])
        if not sections:
            continue
        size = sum(block.shape[1] for block in sections)
        if size > _VOTE_BATCH and hi - lo > 1:
            mid = (lo + hi) // 2
            ranges.extend(((mid, hi), (lo, mid)))
            continue
        keys, inverse = np.unique(np.concatenate([block[0] for block in sections]), return_inverse=True)
        counts = np.zeros(len(keys), dtype=np.int64)
        np.add.at(counts, inverse, np.concatenate([block[1] for block in sections]))
        face, label = np.divmod(keys, step)
        first = np.r_[0, np.flatnonzero(face[1:] != face[:-1]) + 1]
        owners = face[first]
        maxima = np.maximum.reduceat(counts, first)
        winners = counts == np.repeat(maxima, np.diff(np.r_[first, len(keys)]))
        ambiguous = np.add.reduceat(winners, first, dtype=np.int64) > 1
        elected = np.maximum.reduceat(np.where(winners, label, 0), first)
        prior = top[owners]
        better, equal = maxima > prior, maxima == prior
        result[owners[better]] = np.where(ambiguous[better], 0, elected[better])
        tied[owners[better]] = ambiguous[better]
        top[owners[better]] = maxima[better]
        result[owners[equal]] = 0
        tied[owners[equal]] = True
    hidden = top == 0
    stats = dict(hiddenFaces=int(hidden.sum()), tiedFaces=int(tied.sum()),
                 blankFaces=int(((result == 0) & ~hidden & ~tied).sum()), namedFaces=int((result != 0).sum()))
    return result, stats


def _native(mesh):
    v, f, base = load_mesh(mesh)
    fingerprint = mesh_fingerprint(v, f, base)
    return v, f, fingerprint


def _write_preview(path, fingerprint, names, labels):
    with path.open('x', encoding='utf-8') as output:
        doc = json.dumps(dict(meshSha256=fingerprint, names=names), ensure_ascii=False, separators=(',', ':'))
        output.write(doc[:-1] + ',"labels":[')
        for i in range(0, len(labels), 65_536):
            if i:
                output.write(',')
            output.write(json.dumps(labels[i:i+65_536].tolist(), separators=(',', ':'))[1:-1])
        output.write(']}\n')


def _copy_exclusive(source, destination):
    """Publish on filesystems without hard links, refusing an occupied path."""
    with source.open('rb') as src:
        output = destination.open('xb')
        try:
            with output:
                shutil.copyfileobj(src, output)
        except BaseException:
            with suppress(OSError):
                destination.unlink()
            raise


def project(mesh, manifest, output):
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    v, f, fingerprint = _native(mesh)
    names, cameras = _load_document(manifest, fingerprint, projecting=True)
    step = len(names) + 1
    views = Views(v, f, np.zeros(len(f), dtype=np.uint32))
    with TemporaryDirectory(dir=output.parent) as temp:
        root = Path(temp)
        for i, (az, el, rotate, digest, polygons) in enumerate(cameras):
            ids = _visibility(views, az, el, rotate, digest)
            np.save(root/f'{i}.npy', _tally(ids, _mask(polygons), step))
            del ids
        with ExitStack() as mappings:
            tallies = []
            for i in range(len(cameras)):
                tally = np.load(root/f'{i}.npy', mmap_mode='r', allow_pickle=False)
                # Windows cannot remove an open memory-mapped file.
                mappings.callback(tally._mmap.close)
                tallies.append(tally)
            labels, stats = _vote(tallies, step, len(f))
        seen = set(np.unique(labels).tolist())
        active_names = {key: name for key, name in names.items() if key in seen}
        candidate = root/'preview.json'
        _write_preview(candidate, fingerprint, active_names, labels)
        _copy_exclusive(candidate, output)
    return dict(meshSha256=fingerprint, views=len(cameras), totalFaces=len(f), namedRegions=len(active_names),
                emptyRegions=[name for key, name in names.items() if key not in seen], **stats)


def render(mesh, cameras_path, output):
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    v, f, fingerprint = _native(mesh)
    _, cameras = _load_document(cameras_path, fingerprint, projecting=False)
    views = Views(v, f, np.zeros(len(f), dtype=np.uint32))
    rows = []
    with TemporaryDirectory(dir=output.parent) as temp:
        staging = Path(temp)
        for i, (az, el, rotate, _, _) in enumerate(cameras, 1):
            screen, basis, _, _ = views._project(az, el, 1., None)
            ids, depth = _rasterize(screen, views._f, views._face_ids, None)
            jpg = _white_jpeg(views, ids, depth, basis, rotate)
            (staging/f'view-{i:02}.jpg').write_bytes(jpg)
            rows.append(dict(azimuth=az, elevation=el, rotate180=rotate,
                             imageSha256=hashlib.sha256(jpg).hexdigest(), regions=[]))
        doc = dict(format=1, size=SIZE, meshSha256=fingerprint, views=rows)
        manifest = staging/'views.json'
        manifest.write_text(json.dumps(doc, indent=2) + '\n', encoding='utf-8')
        output.mkdir()
        published = []
        try:
            filenames = [f'view-{i:02}.jpg' for i in range(1, len(rows)+1)]
            for filename in [*filenames, manifest.name]:
                target = output/filename
                _copy_exclusive(staging/filename, target)
                published.append(target)
        except BaseException:
            for target in published:
                with suppress(OSError):
                    target.unlink()
            with suppress(OSError):
                output.rmdir()
            raise
    return dict(meshSha256=fingerprint, views=len(rows), manifest=str(output/'views.json'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest='mode', required=True)
    project_cmd = modes.add_parser('project', help='Project an ordered, mesh-bound polygon manifest')
    project_cmd.add_argument('--manifest', type=Path, required=True)
    render_cmd = modes.add_parser('render', help='Export white views and an empty polygon manifest')
    render_cmd.add_argument('--cameras', type=Path, required=True)
    for mode in (project_cmd, render_cmd):
        mode.add_argument('--mesh', type=Path, required=True, help='Native v/f/labels folder or mesh JSON')
        mode.add_argument('--output', type=Path, required=True, help='New preview file or new view directory')
    args = parser.parse_args()
    try:
        stats = (project(args.mesh, args.manifest, args.output) if args.mode == 'project'
                 else render(args.mesh, args.cameras, args.output))
    except (OSError, ValueError) as error:
        parser.exit(2, f'{parser.prog}: {error}\n')
    print(json.dumps(stats, ensure_ascii=False))


if __name__ == '__main__':
    main()
