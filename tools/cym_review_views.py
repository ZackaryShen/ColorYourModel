"""Snapshot and reproduce the exact unfiltered cameras used for a native-face review."""

from itertools import combinations

import numpy as np

from cym_disagreement_views import _raster_faces
from cym_views import _camera, _orbit_angle, _rasterize


# Ignore single grazing hits and ensure independent directions.
_MIN_PIXELS = 9
_SEPARATION = np.cos(np.deg2rad(30)) + 1e-9


def _separated(directions):
    return any(a @ b <= _SEPARATION for a, b in combinations(directions, 2))


def _view_ids(ids):
    if (not isinstance(ids, (tuple, list)) or not 2 <= len(ids) <= 4
            or any(not isinstance(v, str) or not 1 <= len(v) <= 96 for v in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError('Choose two to four distinct current views')
    return list(ids)


def _camera_values(camera):
    if not isinstance(camera, list) or len(camera) != 4:
        raise ValueError('Invalid review camera')
    azimuth, elevation, zoom, focus = camera
    values = [azimuth, elevation, zoom]
    if focus is not None:
        if not isinstance(focus, list) or len(focus) != 3:
            raise ValueError('Expected a world-space camera focus')
        values.extend(focus)
    if (any(type(x) not in (float, int) or abs(x) > np.finfo(np.float32).max for x in values)
            or not np.isfinite(values).all() or not 0 < zoom <= 50
            or not 0 <= azimuth < 360 or not 0 <= elevation < 360):
        raise ValueError('Unsupported review camera or zoom')
    return _camera(azimuth, elevation)[2]


def _verify_recorded_cameras(ids, cameras, camera_arguments):
    """Compare the exact orbit and zoom to MCP inputs, including numeric strings in Point."""
    from cym_mcp import Point
    from pydantic import TypeAdapter

    if camera_arguments is None or any(key not in camera_arguments for key in ids):
        raise ValueError('Missing exact review cameras')
    point = TypeAdapter(Point)
    expected = []
    for key in ids:
        observed = camera_arguments[key]
        focus = observed.get('focus')
        expected.append([
            _orbit_angle(float(observed['azimuth'])), _orbit_angle(float(observed['elevation'])),
            float(observed.get('zoom', 1)),
            list(point.validate_python(focus)) if focus is not None else None,
        ])
    if expected != cameras:
        raise ValueError('Review used different camera settings')


def _current_views(scene, ids):
    renderer = scene.views
    with renderer._lock:
        revision = scene.revision
        frames = [renderer._frames.get(key) for key in ids]
        history = [renderer._history.get(key) for key in ids]
        metadata = [scene.frames.get(key) for key in ids]
        originals = renderer._labels
    cameras = []
    for view, meta in zip(history, metadata, strict=True):
        if (view is None or meta is None or meta['revision'] != revision or meta['filtered']
                or any(getattr(view, k) is not None for k in ('only', 'hide', 'clip'))):
            raise ValueError('Choose current views without filters, clips or isolation')
        cameras.append([_orbit_angle(view.azimuth), _orbit_angle(view.elevation), view.zoom,
                        None if view.focus is None else view.focus.tolist()])
    directions = [_camera_values(camera) for camera in cameras]
    return revision, originals, history, metadata, frames, cameras, directions


def _snapshot_views(scene, ids):
    snapshot = _current_views(scene, ids)
    if not _separated(snapshot[-1]):
        raise ValueError('Use directions at least 30 degrees apart')
    return snapshot


def _replay_raster(scene, camera, cached=None):
    renderer = scene.views
    screen, basis, _, _ = renderer._project(*camera)
    offered = _raster_faces(screen, renderer._f, renderer._face_ids)
    if offered is None:
        raise ValueError('Review camera exceeds the raster budget. Use a wider view.')
    if cached is not None:
        return cached.ids, cached.depth, cached.basis
    ids, depth = _rasterize(screen, renderer._f, offered, None)
    return ids, depth, basis


def _check_current(scene, ids, revision, originals, history, metadata):
    with scene.views._lock:
        if (scene.revision != revision or scene.views._labels is not originals
                or any(scene.views._history.get(key) is not view or scene.frames.get(key) is not meta
                       for key, view, meta in zip(ids, history, metadata, strict=True))):
            raise ValueError('The scene or views changed. Render fresh views and inspect again.')
