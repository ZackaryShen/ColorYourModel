"""Visible color observations in native face order. No hidden surface completion or painting."""
from dataclasses import dataclass

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from cym_patch import native_manifold_edges
from cym_reference_fit import project_fit, render_fit


@dataclass(frozen=True)
class Observations:
    colors: np.ndarray    # Palette index, zero where no observation survives.
    samples: np.ndarray   # Direct pixels only. Subpixel interpolation adds no votes.


def _ballots(ids, labels, strength, count):
    """Reject pixels with weak color evidence and native triangles split across colors."""
    visible = ids >= 0
    total = np.bincount(ids[visible], minlength=count).astype(np.int32)
    known = visible & (labels > 0) & (strength >= .32)
    out = Observations(np.zeros(count, np.uint16), np.zeros(count, np.int32))
    if not known.any():
        return out, total
    keys = (ids[known].astype(np.int64) << 16) | labels[known].astype(np.int64)
    bins, votes = np.unique(keys, return_counts=True)
    faces = bins >> 16
    # More than half of all visible samples and at least 90% color agreement.
    cast = np.bincount(ids[known], minlength=count)
    keep = (votes * 2 > total[faces]) & (votes * 10 >= 9 * cast[faces])
    out.colors[faces[keep]] = bins[keep] & 65535
    out.samples[faces[keep]] = votes[keep]
    return out, total


def _projected_area(screen, f):
    area = np.empty(len(f), dtype=np.float32)
    for start in range(0, len(f), 65536):
        chunk = slice(start, start + 65536)
        a, b, c = screen[f[chunk], :2].transpose(1, 0, 2)
        u, v = b - a, c - a
        area[chunk] = abs(u[:, 0] * v[:, 1] - u[:, 1] * v[:, 0]) * .5
    return area


def _subpixel(screen, f, ids, depth, out, totals, labels, strength, parents):
    """Fill only gaps smaller than a pixel next to the same visible tangent surface."""
    h, w = ids.shape
    projected = _projected_area(screen, f)
    # Remove partially occluded anchors before any face can borrow their support.
    hidden = totals + 1 < .60 * projected
    out.colors[hidden] = 0
    out.samples[hidden] = 0
    tiny = (totals == 0) & (projected > 1.e-8) & (projected <= 1.)
    for start in range(0, len(f), 65536):
        chunk = slice(start, start + 65536)
        possible = np.flatnonzero(tiny[chunk])
        if not len(possible):
            continue
        triangles = screen[f[chunk]]
        normals = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
        tri = triangles[possible]
        c = tri.mean(1)
        inside = ((c[:, 0] >= 0) & (c[:, 0] < w) & (c[:, 1] >= 0) & (c[:, 1] < h)
                  & (np.ptp(tri[:, :, :2], axis=1).max(axis=1) <= 3.))
        idx = possible[inside]
        x, y = c[inside, :2].astype(int).T
        own = ids[y, x]
        good = ((own >= 0) & (strength[y, x] >= .32) & (labels[y, x] > 0)
                & (parents[own] == parents[start + idx]) & (out.colors[own] == labels[y, x]))
        if not np.any(good):
            continue
        idx, x, y, own = idx[good], x[good], y[good], own[good]
        tri = screen[f[own]]
        normal = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        normal /= np.maximum(1.e-12, np.linalg.norm(normal, axis=1))[:, None]
        center = triangles[idx].mean(1)
        offset = center - np.column_stack((x + .5, y + .5, depth[y, x]))
        tangent_error = abs(np.einsum('ij,ij->i', offset, normal))
        # A quarter pixel of normal distance allows rounding on curved shells.
        similar = ((tangent_error <= .25) & (abs(offset[:, 2]) <= 1.25)
                   & (np.einsum('ij,ij->i', normals[idx], normal)
                      >= np.cos(np.deg2rad(30)) * np.linalg.norm(normals[idx], axis=1)))
        out.colors[start + idx[similar]] = labels[y[similar], x[similar]]


def _supported_components(f, parents, out):
    """Require six actual pixel votes inside each manifold color patch and parent."""
    chosen = np.flatnonzero(out.colors)
    if not len(chosen):
        return
    a, b = native_manifold_edges(f)
    a //= 3
    b //= 3
    valid = ((out.colors[a] > 0) & (out.colors[a] == out.colors[b]) & (parents[a] == parents[b]))
    ordinal = np.full(len(f), -1, np.int32)
    ordinal[chosen] = np.arange(len(chosen), dtype=np.int32)
    i, j = ordinal[a[valid]], ordinal[b[valid]]
    graph = coo_matrix((np.ones(len(i), np.uint8), (i, j)), shape=(len(chosen),) * 2)
    _, component = connected_components(graph.tocsr(), directed=False)
    pixels = np.bincount(component, weights=out.samples[chosen])
    remove = chosen[pixels[component] < 6]
    out.colors[remove] = 0
    out.samples[remove] = 0


def observe_camera(v, f, image, candidate, labels, strength, parents):
    """Map one camera to a conservative visible subset of each CYM leaf."""
    shape = (image.height, image.width)
    if (labels.shape != shape or labels.dtype.kind not in 'iu' or labels.min() < 0
            or labels.max() > 65535 or strength.shape != shape or strength.dtype.kind != 'f'
            or not np.isfinite(strength).all() or strength.min() < 0 or strength.max() > 1
            or parents.shape != (len(f),) or parents.dtype.kind not in 'iu'):
        raise ValueError('Invalid reference masks or native partition labels')
    ids, depth = render_fit(v, f, image, candidate)
    out, totals = _ballots(ids, labels, strength, len(f))
    if out.colors.any():
        screen = project_fit(v, image, candidate)
        _subpixel(screen, f, ids, depth, out, totals, labels, strength, parents)
        _supported_components(f, parents, out)
    return out


def common_observations(observations):
    """Competing cameras for a single image must agree. Do not count it twice."""
    if not observations:
        raise ValueError('Missing camera observations')
    first = observations[0]
    colors = first.colors.copy()
    samples = first.samples.copy()
    for row in observations[1:]:
        if row.colors.shape != colors.shape or row.samples.shape != samples.shape:
            raise ValueError('Incompatible camera observations')
        colors[colors != row.colors] = 0
        np.minimum(samples, row.samples, out=samples)
    samples[colors == 0] = 0
    return Observations(colors, samples)


def _areas(v, f):
    out = np.empty(len(f))
    for start in range(0, len(f), 65536):
        chunk = slice(start, start + 65536)
        a, b, c = v[f[chunk]].astype(float).transpose(1, 0, 2)
        out[chunk] = .5 * np.linalg.norm(np.cross(b - a, c - a), axis=1)
    return out


def summarize_regions(v, f, parents, names, obs):
    """Measure native surface area per leaf. Dark regions are not semantic names."""
    area = _areas(v, f)
    stride = 1 + int(obs.colors.max())
    parent_ids, inverse = np.unique(parents, return_inverse=True)
    bins, idx = np.unique(inverse.ravel().astype(np.int64) * stride + obs.colors, return_inverse=True)
    totals = np.bincount(inverse.ravel(), weights=area)
    sizes = np.bincount(idx.ravel(), weights=area)
    samples = np.bincount(idx.ravel(), weights=obs.samples)
    rows = {}
    for key, value, count in zip(bins, sizes, samples):
        parent, color = divmod(int(key), stride)
        label = int(parent_ids[parent])
        if label not in names or not color or not value or not count:
            continue
        row = rows.setdefault(label, dict(label=label, name=names[label],
                                           observedAreaFraction=0., evidence=[]))
        fraction = float(value / totals[parent])
        row['observedAreaFraction'] += fraction
        row['evidence'].append(dict(color=color, pixels=int(count), areaFraction=fraction))
    for row in rows.values():
        row['evidence'].sort(key=lambda item: -item['areaFraction'])
    return list(rows.values())
