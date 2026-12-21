"""Render a geometric route on the visible exterior of the original mesh."""
from itertools import combinations, product
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import dijkstra

from geometry_views import rasterize
from refine_geometry import frame


SIZE = 720
SWEEP_SIZE = 200
BACKGROUND = (246, 248, 252)
CYAN = (39, 198, 209)
GOLD = (255, 188, 43)


def _surface_strip(v, f, tip, path):
    """Grow by physical distance across regular shared edges only."""
    points = v[path]
    width = float(np.ptp(v, axis=0).max()) * .012
    low = points.min(0) - 2 * width
    high = points.max(0) + 2 * width
    near = ((v >= low) & (v <= high)).all(axis=1)
    local = np.flatnonzero(near[f].any(axis=1))
    faces = f[local]
    edges = faces[:, [[0, 1], [1, 2], [2, 0]]].reshape(-1, 2)
    edges.sort(axis=1)
    keys = edges[:, 0].astype(np.int64) * len(v) + edges[:, 1]
    order = np.argsort(keys, kind='stable')
    sorted_keys = keys[order]
    _, start, counts = np.unique(sorted_keys, return_index=True, return_counts=True)

    segments = np.sort(np.column_stack((path[:-1], path[1:])), axis=1)
    keys = segments[:, 0] * len(v) + segments[:, 1]
    starts = np.searchsorted(sorted_keys, keys)
    ends = np.searchsorted(sorted_keys, keys, side='right')
    if np.any(starts == ends):
        raise ValueError('Each consecutive route vertex pair must share a mesh edge')
    route_faces = [np.unique(order[a:b] // 3) for a, b in zip(starts, ends)]
    if any(tip[local[row]].all() for row in route_faces):
        raise ValueError('The route must have a surface on the proximal side of the terminal')
    regular = ends - starts <= 2
    if not regular.any():
        raise ValueError('The route needs a nonambiguous mesh edge')
    seeds = np.unique(np.concatenate([row for row, valid in zip(route_faces, regular) if valid]))
    seeds = seeds[~tip[local[seeds]]]

    manifold = start[counts == 2]
    a, b = order[manifold] // 3, order[manifold + 1] // 3
    keep = (a != b) & ~tip[local[a]] & ~tip[local[b]]
    a, b = a[keep], b[keep]
    midpoint = v[edges[order[manifold[keep]]]].mean(axis=1)
    centers = v[faces].mean(axis=1)
    cost = np.linalg.norm(centers[a] - midpoint, axis=1)
    cost += np.linalg.norm(centers[b] - midpoint, axis=1)
    graph = coo_matrix((cost, (a, b)), shape=(len(local), len(local))).tocsr()
    distance = dijkstra(graph, directed=False, indices=seeds, min_only=True, limit=width)
    strip = np.zeros(len(f), dtype=bool)
    strip[local[distance <= width]] = True
    # A path crossing a contact edge cannot seed every incident surface.
    # Retain only the surfaces reached from an unambiguous route edge.
    return strip, [local[row] if valid else local[row[strip[local[row]]]]
                   for row, valid in zip(route_faces, regular)]


def _detail(xyz, focus, size):
    low = xyz[focus, :2].min(0)
    high = xyz[focus, :2].max(0)
    side = np.clip((high - low).max() * 1.30, 1., size)
    points = xyz * (size / side)
    points[:, :2] += size / 2 - (low + high) * (size / side / 2)
    return points


def _endpoint(ids, point, adjacent, radius):
    """Mark a nearby pixel only when a face on this endpoint's edge is visible."""
    x, y = np.floor(point[:2]).astype(int)
    left, top = max(0, x - radius), max(0, y - radius)
    right, bottom = min(ids.shape[1], x + radius + 1), min(ids.shape[0], y + radius + 1)
    if left >= right or top >= bottom:
        return None
    yy, xx = np.nonzero(np.isin(ids[top:bottom, left:right], adjacent))
    if not len(xx):
        return None
    squared = (xx + left + .5 - point[0])**2 + (yy + top + .5 - point[1])**2
    nearest = int(squared.argmin())
    if squared[nearest] <= radius**2:
        return int(xx[nearest] + left), int(yy[nearest] + top)
    return None


def _choose_views(v, f, tip, path, focus, route_faces):
    angles = list(product(range(0, 360, 30), (-15, 20, 50)))
    directions, sightings, quality, endpoints = [], [], [], []
    lengths = np.linalg.norm(np.diff(v[path], axis=0), axis=1)
    total = lengths.sum()
    face_indices = np.concatenate(route_faces)
    segment_indices = np.repeat(np.arange(len(route_faces)), [len(row) for row in route_faces])
    for angle in angles:
        xyz = _detail(frame(v, *angle, SWEEP_SIZE), focus, SWEEP_SIZE)
        ids = rasterize(xyz, f, SWEEP_SIZE)
        seen = np.zeros(len(f), dtype=bool)
        present = ids >= 0
        seen[ids[present]] = True
        edges = np.zeros(len(route_faces), dtype=bool)
        np.logical_or.at(edges, segment_indices, seen[face_indices])
        steps = np.diff(xyz[path], axis=0)
        # Relative projected length does not reward detail magnification.
        projected = lengths * np.linalg.norm(steps[:, :2], axis=1) / np.linalg.norm(steps, axis=1)
        coverage = lengths[edges].sum() / total
        terminal = min(1., np.count_nonzero(tip[ids[present]]) / (SWEEP_SIZE**2 * .025))
        endpoint = [_endpoint(ids, xyz[i], row, 3) is not None
                    for i, row in ((path[0], route_faces[0]), (path[-1], route_faces[-1]))]
        az, el = np.deg2rad(angle)
        directions.append((np.sin(az)*np.cos(el), -np.cos(az)*np.cos(el), np.sin(el)))
        sightings.append(edges)
        endpoints.append(endpoint)
        quality.append(.46*coverage + .39*projected[edges].sum()/total + .15*terminal)

    dots = np.asarray(directions) @ np.asarray(directions).T
    trios = np.asarray(list(combinations(range(len(angles)), 3)))
    a, b, c = trios.T
    # A triad must cover distinct viewing directions even when one side is occluded.
    trios = trios[np.maximum.reduce((dots[a, b], dots[b, c], dots[a, c])) <= np.cos(np.deg2rad(44))]
    scores = np.asarray(quality)[trios]
    visible_endpoints = np.asarray(endpoints)[trios]
    endpoint_coverage = visible_endpoints.any(axis=1).sum(axis=1)
    endpoint_pairs = visible_endpoints.all(axis=2).sum(axis=1)
    union = np.asarray(sightings)[trios].any(axis=1) @ (lengths / total)
    ranks = .42*union + .38*scores.mean(axis=1) + .20*scores.min(axis=1) + .04*endpoint_pairs
    best = np.lexsort((ranks, endpoint_coverage))[-1]
    return [angles[i] for i in sorted(trios[best], key=lambda i: quality[i], reverse=True)]


def _paint(xyz, f, ids, colors):
    visible = ids >= 0
    faces = ids[visible]
    a, b, c = xyz[f[faces]].transpose(1, 0, 2)
    normals = np.cross(c - a, b - a)
    normals /= np.linalg.norm(normals, axis=1, keepdims=True).clip(1e-10)
    shade = .45 + .55 * np.maximum(0, normals @ np.array([-.37, -.48, .79]))
    image = np.full((*ids.shape, 3), BACKGROUND, dtype=np.uint8)
    image[visible] = colors[faces] * shade[:, None]
    return Image.fromarray(image)


def _mark(image, ids, xyz, path, route_faces):
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=14)
    for label, index, adjacent in ((1, path[0], route_faces[0]), (2, path[-1], route_faces[-1])):
        location = _endpoint(ids, xyz[index], adjacent, 9)
        if location is None:
            continue
        x, y = location
        draw.ellipse((x-9, y-9, x+9, y+9), fill='white', outline='#142334', width=2)
        draw.text((x, y), str(label), font=font, anchor='mm', fill='#142334')


def render_corridor(v, f, tip, path, output) -> list[Path]:
    """Save views A–C with matching whole-figure and close-up cameras."""
    path = np.asarray(path, dtype=np.int64)
    if (path.ndim != 1 or len(path) < 2 or np.any((path < 0) | (path >= len(v)))
            or np.any(np.linalg.norm(np.diff(v[path], axis=0), axis=1) == 0)):
        raise ValueError('Expected at least two distinct consecutive mesh vertices')
    if tip.shape != (len(f),) or tip.dtype != bool or not tip.any():
        raise ValueError('Expected a nonempty boolean terminal face mask')

    strip, route_faces = _surface_strip(v, f, tip, path)
    focus = np.unique(np.concatenate((path, f[tip | strip].ravel())))
    angles = _choose_views(v, f, tip, path, focus, route_faces)
    colors = np.empty((len(f), 3), dtype=np.uint8)
    colors[:] = (211, 218, 228)
    colors[strip] = GOLD
    colors[tip] = CYAN
    outputs = []
    for label, angle in zip('ABC', angles):
        whole = frame(v, *angle, SIZE, margin=30)
        close = _detail(whole, focus, SIZE)
        overview = _paint(whole, f, rasterize(whole, f, SIZE), colors)
        ids = rasterize(close, f, SIZE)
        detail = _paint(close, f, ids, colors)
        _mark(detail, ids, close, path, route_faces)

        sheet = Image.new('RGB', (2*SIZE, SIZE + 28), BACKGROUND)
        sheet.paste(overview, (0, 28))
        sheet.paste(detail, (SIZE, 28))
        draw = ImageDraw.Draw(sheet)
        font = ImageFont.load_default(size=17)
        draw.text((16, 7), f'{label}  Whole figure', font=font, fill='#142334')
        draw.text((SIZE + 16, 7), 'Detail   ·   1  Seam   ·   2  Near end', font=font, fill='#142334')
        file = Path(output) / f'corridor-{label}.jpg'
        sheet.save(file, quality=93, subsampling=0)
        outputs.append(file)
    return outputs
