"""World-space clipping planes from OpenSCAD convex solid templates."""
from collections import Counter
from collections.abc import Mapping
from functools import lru_cache
from itertools import islice
import json
from math import isfinite
from numbers import Real
import os
from pathlib import Path
import shutil
import subprocess

import numpy as np

from cym_solid_worker import SolidWorker, SolidWorkerError


_SOLID_WORKER = SolidWorker()


def _finite_number(value):
    if not isinstance(value, Real) or isinstance(value, (bool, np.bool_)):
        raise ValueError('Solid coordinates and cylinder radius must be finite numbers')
    try:
        value = float(value)
    except OverflowError as error:
        raise ValueError('Solid coordinates and cylinder radius must be finite numbers') from error
    if not isfinite(value):
        raise ValueError('Solid coordinates and cylinder radius must be finite numbers')
    return value


def _point(values):
    if isinstance(values, (str, bytes, Mapping)):
        raise ValueError('Solid start and end must each contain three coordinates')
    try:
        x, y, z = values
    except (TypeError, ValueError) as error:
        raise ValueError('Solid start and end must each contain three coordinates') from error
    return np.array([_finite_number(x), _finite_number(y), _finite_number(z)])


def _render_off(kind, parameters=None):
    script = Path(__file__).resolve().with_name('cym_solid.mjs')
    node = shutil.which('node')
    if not node or not (script.parents[1] / 'node_modules/openscad-wasm').is_dir():
        raise RuntimeError('Install Node and run npm ci for OpenSCAD solids')
    payload = json.dumps(parameters, allow_nan=False) if parameters is not None else None
    # Boxes and cylinders already use the two cached unit templates below.
    if kind != 'profile' or os.name != 'posix' or os.environ.get('CYM_OPENSCAD_ONESHOT') == '1':
        return _render_off_oneshot(node, script, kind, payload)
    return _cached_worker_off(node, script, kind, payload)


@lru_cache(maxsize=64)
def _cached_worker_off(node, script, kind, payload):
    try:
        result = _SOLID_WORKER.render(node, script, kind, json.loads(payload) if payload is not None else None)
    except SolidWorkerError:
        return _render_off_oneshot(node, script, kind, payload)
    try:
        _read_off(result)
    except RuntimeError:
        _SOLID_WORKER.close()
        return _render_off_oneshot(node, script, kind, payload)
    return result


def _render_off_oneshot(node, script, kind, payload):
    try:
        result = subprocess.run([node, str(script), kind], capture_output=True, text=True,
                                input=payload, check=True, timeout=15)
    except subprocess.CalledProcessError as error:
        raise RuntimeError(f'OpenSCAD solid render failed: {error.stderr.strip()}') from error
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError('Unable to run OpenSCAD solid renderer') from error
    return result.stdout


def _read_off(source):
    try:
        header, *rows = source.strip().splitlines()
        magic, vertex_count, face_count, _ = header.split()
        vertex_count, face_count = int(vertex_count), int(face_count)
        if (magic != 'OFF' or vertex_count < 4 or face_count < 4
                or len(rows) != vertex_count + face_count):
            raise ValueError('Unexpected OFF header')
        vertices = np.array([line.split() for line in rows[:vertex_count]], dtype=float)
        if vertices.shape != (vertex_count, 3) or not np.isfinite(vertices).all():
            raise ValueError('Invalid OFF vertices')
        faces = []
        for row in rows[vertex_count:]:
            count, *indices = map(int, row.split())
            if count < 3 or len(set(indices)) != count or len(indices) != count:
                raise ValueError('Invalid OFF polygon')
            if min(indices) < 0 or max(indices) >= vertex_count:
                raise ValueError('Invalid OFF vertex index')
            faces.append(indices)
    except (ValueError, IndexError) as error:
        raise RuntimeError('OpenSCAD did not return a valid OFF solid') from error
    return vertices, faces


@lru_cache(maxsize=2)
def _unit_planes(kind):
    vertices, faces = _read_off(_render_off(kind))
    expected = (8, 6) if kind == 'box' else (128, 66)
    if (len(vertices), len(faces)) != expected:
        raise RuntimeError('OpenSCAD did not return the expected convex solid')
    interior = vertices.mean(axis=0)
    planes = []
    try:
        for indices in faces:
            polygon = vertices[indices]
            edges = polygon[1:] - polygon[0]
            normal = np.cross(edges[:-1], edges[1:]).sum(axis=0)
            length = np.linalg.norm(normal)
            if length == 0:
                raise ValueError('Degenerate OFF polygon')
            normal /= length
            if normal @ (interior - polygon[0]) > 0:
                normal = -normal
            offset = normal @ polygon[0]
            # The cylinder has two flat caps and planar sides in its local frame.
            if (abs(normal @ interior - offset) < 1e-9
                    or np.max(np.abs(polygon @ normal - offset)) > 1e-9
                    or np.max(vertices @ normal - offset) > 1e-9):
                raise ValueError('OFF face is not a wall of the convex solid')
            planes.append((*normal, offset))
    except (ValueError, IndexError) as error:
        raise RuntimeError('OpenSCAD did not return the expected convex solid') from error
    return np.array(planes)


def solid_planes(kind, start, end, radius) -> np.ndarray:
    """Return [nx, ny, nz, d] rows whose intersection keeps n dot p <= d.

    A cylinder uses the endpoints as cap centres. A box uses opposite corners
    of an axis-aligned box and ignores radius. All coordinates are world units.
    """
    if not isinstance(kind, str) or kind not in ('box', 'cylinder'):
        raise ValueError('Solid kind must be box or cylinder')
    start, end = _point(start), _point(end)
    with np.errstate(over='ignore'):
        delta = end - start

    if kind == 'box':
        size = abs(delta)
        if not np.isfinite(size).all() or np.any(size <= 0):
            raise ValueError('Box corners must span finite, positive extents on all three axes')
        unit = _unit_planes(kind)
        normals = unit[:, :3]
        support = np.where(normals > 0, np.maximum(start, end), np.minimum(start, end))
        offsets = np.einsum('ij,ij->i', normals, support)
    else:
        scale = np.max(abs(delta))
        radius = _finite_number(radius)
        if not isfinite(scale) or scale <= 0 or radius <= 0:
            raise ValueError('Cylinder requires distinct cap centres and a finite positive size')
        axis = delta / scale
        axis /= np.linalg.norm(axis)
        # Use the coordinate direction least aligned with the cylinder axis.
        reference = np.eye(3)[np.argmin(abs(axis))]
        x = reference - (reference @ axis) * axis
        x /= np.linalg.norm(x)
        rotation = np.column_stack((x, np.cross(axis, x), axis))
        unit = _unit_planes(kind)
        normals = unit[:, :3] @ rotation.T
        sides = unit[:, 2] == 0
        centres = np.where(unit[:, 2, None] > 0, end, start)
        with np.errstate(over='ignore', invalid='ignore'):
            offsets = np.einsum('ij,ij->i', normals, centres)
            offsets[sides] += unit[sides, 3] * radius

    if not np.isfinite(offsets).all():
        raise ValueError('Solid planes are outside the supported numerical range')
    return np.column_stack((normals, offsets))


def _segments_intersect(a, b, c, d):
    # A bounding box test also disambiguates separated collinear segments.
    if any(max(min(a[i], b[i]), min(c[i], d[i])) > min(max(a[i], b[i]), max(c[i], d[i]))
           for i in (0, 1)):
        return False

    def turn(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    return (turn(a, b, c) * turn(a, b, d) <= 0 and turn(c, d, a) * turn(c, d, b) <= 0)


def _validate_profile(points):
    if not 3 <= len(points) <= 32 or len(set(map(tuple, points))) != len(points):
        raise ValueError('Profile requires 3 to 32 distinct two-dimensional points')
    count = len(points)
    for i in range(count):
        for j in range(i + 2, count):
            if i == 0 and j == count - 1:
                continue
            if _segments_intersect(points[i], points[i + 1], points[j], points[(j + 1) % count]):
                raise ValueError('Profile boundary must be a simple polygon')
    x, y = points.T
    if (x @ np.roll(y, -1) - y @ np.roll(x, -1)) == 0:
        raise ValueError('Profile polygon must enclose an area')


def _bottom_ring(vertices, faces):
    bottom = vertices[:, 2] == vertices[:, 2].min()
    if bottom.all():
        raise RuntimeError('OpenSCAD did not return a solid extrusion')
    edges = Counter(tuple(sorted((i, j))) for face in faces if bottom[face].all()
                    for i, j in zip(face, face[1:] + face[:1]))
    adjacent = {}
    for (i, j), count in edges.items():
        if count == 1:
            adjacent.setdefault(i, []).append(j)
            adjacent.setdefault(j, []).append(i)
        elif count != 2:
            raise RuntimeError('OpenSCAD returned a non-manifold bottom face')
    if len(adjacent) < 3 or any(len(neighbors) != 2 for neighbors in adjacent.values()):
        raise RuntimeError('OpenSCAD did not return a closed profile')
    first = min(adjacent)
    ring = [first]
    previous, current = first, min(adjacent[first])
    while current != first and len(ring) < len(adjacent):
        ring.append(current)
        a, b = adjacent[current]
        previous, current = current, b if a == previous else a
    if current != first or len(ring) != len(adjacent):
        raise RuntimeError('OpenSCAD did not return a single closed profile')
    return vertices[ring, :2]


def solid_profile(profile, lo, hi) -> np.ndarray:
    """Return the actual OpenSCAD bottom boundary of an extruded simple polygon."""
    height = _finite_number(hi) - _finite_number(lo)
    if not isfinite(height) or height <= 0:
        raise ValueError('Extrusion bounds must span a finite positive height')
    try:
        if isinstance(profile, (str, bytes, Mapping)):
            raise ValueError('Invalid profile')
        pairs = []
        for point in islice(profile, 33):
            if isinstance(point, (str, bytes, Mapping)):
                raise ValueError('Invalid profile point')
            x, y = point
            pairs.append((_finite_number(x), _finite_number(y)))
    except (TypeError, ValueError) as error:
        raise ValueError('Profile requires finite two-dimensional points') from error
    if not 3 <= len(pairs) <= 32:
        raise ValueError('Profile requires 3 to 32 distinct two-dimensional points')
    points = np.array(pairs)
    origin = points.min(axis=0)
    with np.errstate(over='ignore'):
        shifted = points - origin
    scale = shifted.max()
    if not isfinite(scale) or scale <= 0:
        raise ValueError('Profile requires a finite positive extent')
    # Place the base in a unit-size frame to preserve OFF text precision.
    unit = shifted / scale
    _validate_profile(unit)
    vertices, faces = _read_off(_render_off('profile', dict(profile=unit.tolist(), height=height)))
    ring = _bottom_ring(vertices, faces)
    _validate_profile(ring)
    return ring * scale + origin
