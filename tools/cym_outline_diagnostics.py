"""Describe rejected projected seed triangles without changing the submitted cut."""

import numpy as np


class SilhouetteCutters(list):
    """The numeric cutter list serializes exactly as before."""

    def __init__(self, views, picks):
        super().__init__()
        self._diagnostics = (views, picks)

    def take_diagnostics(self):
        # Saved edit receipts contain neither live camera handles nor pick provenance.
        result, self._diagnostics = self._diagnostics, None
        return result


def _nearest_boundary(points, polygon):
    endpoints = np.roll(polygon, -1, axis=0)
    edges = endpoints - polygon
    p = points[:, None, :] - polygon
    position = np.einsum('...i,...i->...', p, edges) / np.einsum('ij,ij->i', edges, edges)
    closest = polygon + np.clip(position, 0., 1.)[..., None] * edges
    lengths = np.linalg.norm(closest - points[:, None, :], axis=-1)
    neighbor = lengths.argmin(axis=1)
    distances = lengths[np.arange(len(points)), neighbor]
    x, y = points.T[:, :, None]
    dx, dy = edges.T
    side = (x - polygon[:, 0]) * dy - (y - polygon[:, 1]) * dx
    parity = np.count_nonzero(((polygon[:, 1] > y) != (endpoints[:, 1] > y)) & ((side < 0) == (dy > 0)), axis=1)
    outside = (parity % 2 == 0) & (distances > 1e-8)
    return outside, distances, closest[np.arange(len(points)), neighbor]


def _has_proper_crossing(triangle, polygon):
    end = np.roll(polygon, -1, axis=0)
    x, y = polygon.T
    dx, dy = (end - polygon).T
    for first, last in zip(triangle, np.roll(triangle, -1, axis=0)):
        tx, ty = last - first
        a = (first[0] - x) * dy - (first[1] - y) * dx
        b = (last[0] - x) * dy - (last[1] - y) * dx
        u = (x - first[0]) * ty - (y - first[1]) * tx
        w = (end[:, 0] - first[0]) * ty - (end[:, 1] - first[1]) * tx
        if np.any((a * b < 0) & (u * w < 0)):
            return True
    return False


def _pick_sources(diagnostics, face):
    if diagnostics is None:
        return ''
    sources = diagnostics[1].get(face, ())
    if not sources:
        return ''
    shown = ', '.join(f'view {i} at [{x}, {y}]' for i, x, y in sources[:3])
    omitted = len(sources) - 3
    tail = f' (+{omitted} picks)' if omitted > 0 else ''
    return f' picked in {shown}{tail}'


def outline_error(ordinal, cut, ring, samples, lost, diagnostics):
    scale, center = cut['pixels_per_unit'], cut['center_pixel']
    triangles = samples[..., :2] * scale + center
    boundary = ring * scale + center
    polygon = np.asarray(cut['profile']) * scale + center
    bounds = np.stack((polygon.min(axis=0), polygon.max(axis=0))).round(1).tolist()
    corners = dict(zip(lost, triangles.round(1).tolist()))
    suffix = ''
    if diagnostics is not None:
        view, azimuth, elevation = diagnostics[0][ordinal - 1]
        angles = f' (azimuth {azimuth:g}°, elevation {elevation:g}°)' if azimuth is not None and elevation is not None else ''
        suffix = f' View {ordinal} {view!r}{angles}.'
    details = []
    for face, plane_triangle, points in zip(lost, samples, triangles):
        outside, distances, near = _nearest_boundary(points, boundary)
        source = _pick_sources(diagnostics, face)
        if outside.any():
            candidates = np.flatnonzero(outside)
            closest = candidates[distances[candidates].argmin()]
            detail = (f'{len(candidates)}/3 corners outside by {distances[closest]:.2f}–{distances[outside].max():.2f} px'
                      f'; nearest corner {points[closest].round(2).tolist()} to contour {near[closest].round(2).tolist()}')
        elif _has_proper_crossing(points, boundary):
            detail = 'corners are inside but a triangle edge crosses a concave portion of the contour'
        elif ((plane_triangle[:, 2] < cut['span'][0]) | (plane_triangle[:, 2] > cut['span'][1])).any():
            detail = 'a corner is outside the extrusion depth range'
        else:
            detail = 'strict containment rejected the triangle near the contour; check the displayed corners'
        details.append(f'face {face}{source}: {detail}')
    return ValueError(f'Outline {ordinal} clips sampled triangles {lost}. '
                      f'Projected corners (pixels): {corners}. Outline bounds (pixels): {bounds}.{suffix} '
                      + ' | '.join(details)
                      + '. Projection does not verify visibility. Keep every confirmed target sample. Trace its full '
                      'triangle if it belongs in this view, or render a clearer direction when occluded. '
                      'Replace a pick only after identifying it as the wrong surface.')
