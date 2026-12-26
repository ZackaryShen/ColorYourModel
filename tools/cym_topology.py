"""Validate the native edit mesh against unpainted source triangles before projecting labels."""
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from cym_character_run import _read
from cym_scene import load_mesh


@dataclass(frozen=True)
class NativeTopology:
    vertices: np.ndarray
    faces: np.ndarray
    parents: np.ndarray
    metrics: dict


def _array(path, dtype, width):
    if not path.is_file() or path.is_symlink() or path.stat().st_size % (width * 4):
        raise ValueError(f'Invalid native array {path.name}')
    return np.memmap(path, mode='r', dtype=dtype).reshape(-1, width)


def _length(a):
    return np.linalg.norm(a, axis=-1)


def _areas(t):
    return _length(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])) * .5


def _check_children(white, actual, tolerance):
    edge = np.roll(white, -1, axis=1) - white
    base = np.cross(edge[:, 0], -edge[:, 2])
    normal_length = _length(base)
    lengths = _length(edge)
    longest = lengths.max(axis=1)
    normal = np.divide(base, normal_length[:, None], out=np.zeros_like(base),
                       where=normal_length[:, None] > 0)
    delta = actual - white[:, 0:1]
    if np.any(np.abs(np.einsum('bvi,bi->bv', delta, normal)) > tolerance):
        raise ValueError('Expanded triangles leave the source face plane')
    if (np.any(actual < white.min(axis=1)[:, None] - tolerance)
            or np.any(actual > white.max(axis=1)[:, None] + tolerance)):
        raise ValueError('Expanded triangles lie outside the source bounds')
    # Signed distances avoid amplifying roundoff through division by very small altitudes.
    stable = normal_length > tolerance * longest
    for i in range(3):
        inward = np.cross(normal, edge[:, i])
        distances = np.einsum('bvi,bi->bv', actual - white[:, i:i+1], inward)
        if np.any(stable & (distances.min(axis=1) < -tolerance * lengths[:, i])):
            raise ValueError('Expanded triangles cross a source edge')
    # For collinear or nearly collinear triangles the AABB alone admits off-line points.
    if not stable.all():
        thin = ~stable
        lines = edge[thin][np.arange(thin.sum()), lengths[thin].argmax(axis=1)]
        deviations = _length(np.cross(delta[thin], lines[:, None]))
        if np.any(deviations.max(axis=1) > 2 * tolerance * longest[thin]):
            raise ValueError('Expanded triangles leave the source line')
    cross = np.cross(actual[:, 1] - actual[:, 0], actual[:, 2] - actual[:, 0])
    if np.any(np.einsum('bi,bi->b', cross, normal) < -tolerance * longest):
        raise ValueError('Expanded triangle orientation is reversed')
    return _length(cross) * .5


def read_topology(mesh, directory):
    """Check order, translation, enclosure and conservation on every source triangle."""
    folder = Path(directory)
    info = _read(folder / 'info.json')
    offset = np.asarray(info.get('worldOffset'), dtype=float)
    if (info.get('formatVersion') != 1 or offset.shape != (3,) or not np.isfinite(offset).all()
            or info.get('worldVertices') not in (None, 'worldVertices')):
        raise ValueError('Unsupported native topology metadata')
    v, f, _ = load_mesh(mesh)
    vertices = _array(folder / 'v', '<f4', 3)
    faces = _array(folder / 'f', '<u4', 3)
    parents = _array(folder / 'parents', '<u4', 1).ravel()
    world = _array(folder / 'worldVertices', '<f4', 3) if info.get('worldVertices') else None
    if (len(parents) != len(faces) or len(faces) < len(f) or int(parents.max()) >= len(f)
            or int(faces.max()) >= len(vertices) or not np.isfinite(vertices).all()
            or (world is not None and (world.shape != vertices.shape or not np.isfinite(world).all()))):
        raise ValueError('Invalid native topology shape or index range')
    if not np.bincount(parents, minlength=len(f)).all():
        raise ValueError('Native triangles do not cover every source face')
    # Both meshes use f32. Midpoint splits and plate centering may each round several times.
    scale = max(abs(float(v.min())), abs(float(v.max())), np.abs(offset).max(),
                abs(float(vertices.min())), abs(float(vertices.max())), np.finfo(np.float32).tiny)
    tolerance = 16 * np.finfo(np.float32).eps * float(scale)
    width = 32768
    if world is not None:
        for left in range(0, len(vertices), width):
            sl = slice(left, left + width)
            if np.any(np.abs(vertices[sl] + offset - world[sl]) > tolerance):
                raise ValueError('Inconsistent native plate translation')
    measured = np.zeros(len(f), dtype=np.float64)
    first = np.zeros((len(f), 3), dtype=np.float64)
    total = 0.
    for left in range(0, len(faces), width):
        sl = slice(left, left + width)
        indices = parents[sl]
        original = v[f[indices]].astype(float)
        child = (vertices[faces[sl]].astype(float) + offset
                 if world is None else world[faces[sl]].astype(float))
        areas = _check_children(original, child, tolerance)
        np.add.at(measured, indices, areas)
        # Offset the first moment to avoid cancellation at large world coordinates.
        np.add.at(first, indices, (child.mean(axis=1) - original.mean(axis=1)) * areas[:, None])
    for left in range(0, len(f), width):
        sl = slice(left, left + width)
        tri = v[f[sl]].astype(float)
        original = _areas(tri)
        total += float(original.sum())
        perimeter = _length(np.roll(tri, -1, axis=1) - tri).sum(axis=1)
        allowance = tolerance * (perimeter + tolerance)
        if np.any(np.abs(measured[sl] - original) > allowance):
            raise ValueError('Subdivision changed source triangle area')
        if np.any(_length(first[sl]) > allowance * perimeter):
            raise ValueError('Subdivision changed source triangle centroid')
    return NativeTopology(vertices, faces, parents,
                          dict(sourceFaces=len(f), nativeFaces=len(faces), sourceArea=total,
                               nativeArea=float(measured.sum()), coordinateTolerance=float(tolerance)))
