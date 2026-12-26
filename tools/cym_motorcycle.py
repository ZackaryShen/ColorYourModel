"""Headless bridge to the CYM motorcycle-material preview."""

import hashlib
from io import BytesIO
import json
import mmap
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps


def mesh_digest(vertices, faces):
    digest = hashlib.sha256()
    for array, dtype in ((vertices, '<f4'), (faces, '<u4')):
        packed = np.asarray(array, dtype=dtype)
        digest.update(str(packed.shape).encode('ascii'))
        digest.update(packed.tobytes())
    return digest.hexdigest()


def record_motorcycle_assembly(native_fixture, vertices, faces, output):
    """Extract only geometry and placements from CYM's native reference fixture."""
    with Path(native_fixture).open('rb') as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
        # record_reference_fixture emits compact JSON with flat geometry arrays.
        # Select these fields before decoding so authored colors are never loaded.
        plate = data.find(b'"plate":{')
        start = data.find(b'"authoredAssembly":[')
        if plate < 0 or start < 0:
            raise ValueError('Expected a native fixture with editable geometry and assembly placements')
        pose = start + len(b'"authoredAssembly":')
        stop = data.find(b'],"originalObjects":', pose)
        if stop < 0:
            raise ValueError('Invalid authored assembly placements')
        placements = json.loads(data[pose:stop + 1])

        def native_array(key):
            header = f'"{key}":'.encode('ascii')
            begin = data.find(header + b'[', plate)
            if begin < 0:
                raise ValueError('Missing native fixture geometry')
            end = data.find(b']', begin)
            return np.asarray(json.loads(data[begin + len(header):end + 1])).reshape(-1, 3)

        digest = mesh_digest(vertices, faces)
        if digest != mesh_digest(native_array('vertices'), native_array('faces')):
            raise ValueError('Native fixture and editable mesh differ')

    # Match CYM's original object-space hypothesis. It is distinct from the
    # authored display transform, which can reproduce the print bed layout.
    evidence = {'meshSha256': digest, 'placements': [
        {'firstFace': entry['firstFace'], 'endFace': entry['endFace'], 'transform': entry['toObjectSpace']}
        for entry in placements
    ]}
    with Path(output).open('x', encoding='utf-8') as target:
        json.dump(evidence, target, ensure_ascii=False)


def motorcycle_geometry(vertices, faces, assembly):
    """Return assembled coordinates, native-order triangles and authored parts."""
    vertices = np.asarray(vertices)
    faces = np.asarray(faces)
    if (vertices.ndim != 2 or vertices.shape[1] != 3 or not len(vertices)
            or not np.isfinite(vertices).all() or faces.ndim != 2 or faces.shape[1] != 3
            or not len(faces) or faces.dtype.kind not in 'iu' or faces.min() < 0
            or faces.max() >= len(vertices) or faces.max() > np.iinfo(np.uint32).max):
        raise ValueError('Invalid native geometry')
    evidence = json.loads(Path(assembly).read_text(encoding='utf-8'))
    if set(evidence) != {'meshSha256', 'placements'} or evidence['meshSha256'] != mesh_digest(vertices, faces):
        raise ValueError('Assembly evidence must match the editable geometry')
    placements = evidence['placements']
    if not isinstance(placements, list) or not 4 <= len(placements) <= 256:
        raise ValueError('Expected four or more authored motorcycle parts')

    assembled_vertices, assembled_faces, parts = [], [], []
    native_cursor = vertex_cursor = 0
    for number, placement in enumerate(placements, 1):
        if set(placement) != {'firstFace', 'endFace', 'transform'}:
            raise ValueError('Unexpected assembly fields')
        first, end = placement['firstFace'], placement['endFace']
        transform = np.asarray(placement['transform'], dtype='<f4')
        if (type(first) is not int or type(end) is not int or first != native_cursor
                or not first < end <= len(faces) or transform.shape != (12,)
                or not np.isfinite(transform).all() or np.max(np.abs(transform)) > 1e9
                or abs(np.linalg.det(transform[:9].reshape(3, 3))) < 1e-9):
            raise ValueError('Invalid assembly transform or face range')
        indices, inverse = np.unique(faces[first:end].ravel(), return_inverse=True)
        x, y, z = vertices[indices].astype('<f4', copy=False).T
        posed = np.column_stack([
            x * transform[axis] + y * transform[axis + 3] + z * transform[axis + 6] + transform[axis + 9]
            for axis in range(3)
        ])
        if not np.isfinite(posed).all():
            raise ValueError('Invalid assembled geometry')
        assembled_vertices.append(posed)
        assembled_faces.append(inverse.reshape(-1, 3) + vertex_cursor)
        low, high = posed.min(axis=0), posed.max(axis=0)
        parts.append({'number': number, 'firstFace': first, 'endFace': end,
                      'center': ((low + high) / 2).tolist(), 'dimensions': (high - low).tolist()})
        native_cursor, vertex_cursor = end, vertex_cursor + len(posed)
    if native_cursor != len(faces) or vertex_cursor > np.iinfo(np.uint32).max:
        raise ValueError('Assembly evidence does not cover the editable mesh')
    return np.concatenate(assembled_vertices), np.concatenate(assembled_faces).astype('<u4'), parts


def motorcycle_part_view(vertices, faces, assembly, azimuth=0., elevation=8.):
    """Return JPEG bytes and visible authored-part IDs for an assembled view."""
    from scipy.ndimage import distance_transform_edt, find_objects
    from geometry_views import rasterize
    from refine_geometry import frame

    if not np.isfinite([azimuth, elevation]).all():
        raise ValueError('Assembly camera angles must be finite')
    vertices, faces, parts = motorcycle_geometry(vertices, faces, assembly)
    size = 768
    screen = frame(vertices, azimuth, elevation, size, margin=22)
    raster = rasterize(screen, faces, size)
    visible = raster >= 0
    ends = [part['endFace'] for part in parts]
    ids = np.where(visible, 1 + np.searchsorted(ends, raster, side='right'), 0)
    palette = np.array([[217, 222, 230], [149, 196, 226], [218, 170, 132], [148, 195, 168],
                        [190, 167, 218], [227, 202, 144], [139, 181, 187], [225, 161, 177]])
    triangles = screen[faces[raster[visible]]]
    normal = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    light = .60 + .40 * np.abs(normal[:, 2]) / np.maximum(np.linalg.norm(normal, axis=1), 1e-20)
    pixels = np.full((size, size, 3), [247, 249, 252], dtype=np.uint8)
    pixels[visible] = palette[(ids[visible] - 1) % len(palette)] * light[:, None]
    image = Image.fromarray(pixels)
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=17)
    for part, bound in zip(parts, find_objects(ids, max_label=len(parts))):
        part['marker'] = None
        if bound is None:
            continue
        interior = ids[bound] == part['number']
        distances = distance_transform_edt(np.pad(interior, 1))[1:-1, 1:-1]
        y, x = np.unravel_index(distances.argmax(), distances.shape)
        if distances[y, x] < 10:
            continue
        x, y = int(x + bound[1].start), int(y + bound[0].start)
        part['marker'] = [x, y]
        draw.ellipse((x - 11, y - 11, x + 11, y + 11), fill='#182536', outline='white', width=2)
        draw.text((x, y), str(part['number']), anchor='mm', font=font, fill='white')
    result = BytesIO()
    image.save(result, format='JPEG', quality=92)
    return result.getvalue(), {'parts': parts, 'azimuth': azimuth, 'elevation': elevation}


def motorcycle(vertices, faces, labels, references, *, assembly, view_types, wheel_parts):
    """Return native-order uint32 material labels and JSON-safe evidence."""
    labels = np.asarray(labels)
    if (labels.shape != (len(faces),) or labels.dtype.kind not in 'iu' or not len(labels)
            or labels.min() < 0 or labels.max() > np.iinfo(np.uint32).max):
        raise ValueError('Expected one CYM geometry label per native face')
    if (not 1 <= len(references) <= 8 or len(view_types) != len(references)
            or any(view not in ('side', 'oblique', 'back', 'unknown') for view in view_types)):
        raise ValueError('Supply each reference with its side, oblique, back or unknown view')
    vertices, faces, parts = motorcycle_geometry(vertices, faces, assembly)
    if (len(wheel_parts) != 2 or any(type(number) is not int or not 1 <= number <= len(parts)
                                     for number in wheel_parts) or wheel_parts[0] == wheel_parts[1]):
        raise ValueError('Identify two distinct authored wheel part numbers')

    script = Path(__file__).with_suffix('.ts').resolve()
    repo = script.parents[1]
    vite = repo / 'node_modules/vite-node/vite-node.mjs'
    node = shutil.which('node')
    sources = repo / 'src/components/Reference'
    modules = ('geometryPreview.ts', 'motorcycleMaterials.ts', 'motorcycleSurfaces.ts', 'referenceTires.ts')
    if not node or not all(path.is_file() for path in (script, vite, *(sources / name for name in modules))):
        raise RuntimeError('Node and repository dependencies are required for CYM motorcycle fitting')
    with TemporaryDirectory(prefix='cym-motorcycle-') as folder:
        root = Path(folder)
        for key, values in [('v', vertices), ('f', faces), ('labels', labels.astype('<u4', copy=False))]:
            values.tofile(root / key)
        images = []
        for index, (file, view) in enumerate(zip(references, view_types)):
            with Image.open(file) as source:
                image = ImageOps.exif_transpose(source)
                image.thumbnail((1600, 1600))
                images.append({'view': view, 'width': image.width, 'height': image.height})
                (root / f'{index}.rgba').write_bytes(image.convert('RGBA').tobytes())
        job = {'images': images, 'parts': parts, 'wheelParts': list(wheel_parts)}
        (root / 'job.json').write_text(json.dumps(job), encoding='utf-8')
        try:
            result = subprocess.run([node, str(vite), str(script), folder], cwd=repo,
                                    capture_output=True, text=True, timeout=90, check=False)
        except subprocess.TimeoutExpired as error:
            raise RuntimeError('CYM motorcycle preview timed out') from error
        if result.returncode:
            raise RuntimeError(f'CYM motorcycle preview failed: {result.stderr[-800:]}')
        info = json.loads((root / 'result.json').read_text(encoding='utf-8'))
        if info['status'] != 'preview':
            return np.zeros(len(faces), dtype=np.uint32), info
        output = np.fromfile(root / 'result.u32', dtype='<u4')
    if output.shape != (len(faces),) or output.max() != len(info['regions']):
        raise RuntimeError('Invalid CYM motorcycle label output')
    return output, info
