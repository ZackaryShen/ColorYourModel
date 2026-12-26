"""Propose a color-supported cut only at a stable native surface boundary."""

from dataclasses import dataclass

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import breadth_first_order, connected_components, maximum_flow

from cym_patch import native_manifold_edges
from cym_surface import _face_geometry


# Each proposal solves two integer flows. Keep per-tool work bounded even for a
# sheet of hundreds of copies. A skipped parent is still editable in CYM.
_MAX_GRAPH = 320_000
_MAX_BATCH = 750_000
_MAX_CANDIDATES = 8
_MIN_PIXELS = 32


@dataclass
class _Surface:
    ids: np.ndarray
    area: np.ndarray
    left: np.ndarray
    right: np.ndarray
    length: np.ndarray
    angle: np.ndarray
    colors: np.ndarray
    hits: np.ndarray


def _surface(v, f, selection, obs, scale, pairs):
    ids = np.flatnonzero(selection)
    normals, area2 = _face_geometry(v, f[ids])
    a, b = pairs
    internal = selection[a // 3] & selection[b // 3]
    a, b = a[internal], b[internal]
    edge = v[f[a // 3, a % 3]] - v[f[a // 3, (a % 3 + 1) % 3]]
    length = np.linalg.norm(edge, axis=1) * scale
    i, j = np.searchsorted(ids, a // 3), np.searchsorted(ids, b // 3)
    valid = (length > 0) & (area2[i] > 0) & (area2[j] > 0)
    i, j = i[valid], j[valid]
    cosine = np.einsum('ij,ij->i', normals[i], normals[j])
    angle = np.degrees(np.arccos(np.clip(cosine, -1.0, 1.0)))
    return _Surface(
        ids, area2 * (0.5 * scale**2), i, j, length[valid], angle, obs.colors[ids], obs.samples[ids]
    )


def _cut(s, foreground, penalty, unseen_cost, *, fixed_background=None):
    """Source and sink compete across opposite manifold edges of one parent."""
    n = len(s.ids)
    # Surface area and shared edge lengths are in the fitted camera's pixel units.
    # 20 degrees is the soft transition from smooth contours to physical folds.
    edge = penalty * s.length * (0.05 + 0.95 / (1 + (s.angle / 20.0) ** 3))
    observed = np.minimum(s.area, 0.5 * s.area + 0.65 * s.hits)
    unary = np.where(s.colors == 0, -unseen_cost * s.area, np.where(foreground, observed, -observed))
    if fixed_background is not None:
        # A locked rim cannot be made cheaper by removing all its incident edges.
        incident = np.bincount(s.left, weights=edge, minlength=n) + np.bincount(s.right, weights=edge, minlength=n)
        unary[fixed_background] = -(1 + incident[fixed_background])
    pos, neg = np.flatnonzero(unary > 0), np.flatnonzero(unary < 0)
    rows = np.r_[s.left, s.right, np.full(len(pos), n), neg]
    cols = np.r_[s.right, s.left, pos, np.full(len(neg), n + 1)]
    costs = np.r_[edge, edge, unary[pos], -unary[neg]]
    if not np.isfinite(costs).all() or not len(pos) or not len(neg):
        return np.zeros(n, bool)
    # scipy's flow is int32. Leave room for reverse capacities and rounding.
    # Otherwise the cost of unseen subpixel triangles rounds to zero on dense STL meshes.
    quantum = min(2**18, (2**29) / max(1.0, np.abs(unary).sum()))
    capacities = np.clip(np.rint(costs * quantum), 0, 2**27).astype(np.int32)
    graph = coo_matrix((capacities, (rows, cols)), shape=(n + 2,) * 2).tocsr()
    graph.eliminate_zeros()
    residual = graph - maximum_flow(graph, n, n + 1).flow
    residual.eliminate_zeros()
    reached = breadth_first_order(residual, n, directed=True, return_predecessors=False)
    selected = np.zeros(n + 2, bool)
    selected[reached] = True
    return selected[:n]


def _supported(s, selected, foreground):
    """Do not inherit a detached island with no local samples of this color."""
    connected = selected[s.left] & selected[s.right]
    a, b = s.left[connected], s.right[connected]
    graph = coo_matrix((np.ones(len(a), np.uint8), (a, b)), shape=(len(s.ids),) * 2)
    _, labels = connected_components(graph.tocsr(), directed=False)
    hit = selected & foreground
    count = np.bincount(labels[hit], weights=s.hits[hit], minlength=len(s.ids))
    return selected & (count[labels] >= 6)


def _fold_islands(s, foreground, crease):
    """Require direct evidence in each connected island of an independently computed CYM fold pass."""
    flat = s.angle < crease
    graph = coo_matrix((np.ones(flat.sum(), bool), (s.left[flat], s.right[flat])), shape=(len(s.ids),) * 2)
    n, groups = connected_components(graph.tocsr(), directed=False)
    inside = np.bincount(groups, weights=s.hits * foreground, minlength=n)
    count = np.bincount(groups, weights=s.hits, minlength=n)
    return ((inside >= 6) & (inside >= 0.94 * count))[groups]


def _candidate(s, accepted):
    foreground = np.isin(s.colors, accepted)
    # A physical crease stable across two fold angles takes precedence over a
    # color-driven path across a smooth, possibly unseen surface.
    first = _fold_islands(s, foreground, 15.0)
    if first.any():
        row = _evaluate(s, accepted, foreground, first, lambda: _fold_islands(s, foreground, 30.0))
        if row is not None:
            return dict(method='fold_islands', **row)

    # Change the ratio of the penalties. Scaling them together leaves a cut
    # across the invisible back unchanged even when visible evidence is weak.
    def solve(perimeter, unseen):
        return _supported(s, _cut(s, foreground, perimeter, unseen), foreground)

    row = _evaluate(s, accepted, foreground, solve(1.65, 0.02), lambda: solve(1.5, 0.04))
    return dict(method='surface_cut', **row) if row is not None else None


def _evaluate(s, accepted, foreground, first, check):
    total = s.area.sum()
    area = s.area[first].sum()
    if total <= 0 or min(area, total - area) < 0.01 * total:
        return None
    outline = first[s.left] != first[s.right]
    boundary = s.length[outline].sum()
    if boundary <= 0:
        return None
    folds = s.length[outline & (s.angle >= 15.0)].sum() / boundary
    hits = int(s.hits[first & foreground].sum())
    errors = int(s.hits[first & ~foreground].sum())
    opposing = int(s.hits[~foreground].sum())
    missed = int(s.hits[~first & foreground].sum())
    # Demand agreement on both sides. A shadow across a smooth surface has no seam.
    if (
        folds < 0.42
        or min(hits, opposing - errors) < _MIN_PIXELS
        or missed > hits * 0.10
        or errors > min(hits, opposing) * 0.06
    ):
        return None
    support = s.area[first & foreground].sum() / area
    if support < 0.20:
        return None
    second = check()
    stable = s.area[first & second].sum() / s.area[first | second].sum()
    if stable < 0.86:
        return None
    return dict(
        faces=s.ids[first],
        areaFraction=float(area / total),
        observedFraction=float(support),
        stability=float(stable),
        foldFraction=float(folds),
        colorIds=accepted,
        pixels=hits,
        contraryPixels=errors,
        missedPixels=missed,
        remainderPixels=opposing - errors,
    )


def _contrasts(labels, obs, palette, names):
    # Relative channel strength is insensitive to neutral exposure changes.
    rgb = np.array([[0, 0, 0]] + [c['rgb'] for c in palette], float)
    hue = rgb / np.maximum(1.0, rgb.max(axis=1, keepdims=True))
    valid = (obs.samples > 0) & (obs.colors > 0)
    radix = len(rgb)
    ids, inv = np.unique(labels[valid].astype(np.int64) * radix + obs.colors[valid], return_inverse=True)
    hist = {}
    for pair, count in zip(ids, np.bincount(inv.ravel(), weights=obs.samples[valid]), strict=True):
        parent, color = divmod(int(pair), radix)
        if parent in names:
            hist.setdefault(parent, {})[color] = int(count)
    options = []
    for parent, samples in hist.items():
        total = sum(samples.values())
        choices = []
        for color in samples:
            if palette[color - 1]['kind'] != 'chromatic':
                continue
            difference = np.linalg.norm(hue - hue[color], axis=1)
            accepted = [i for i in range(1, len(rgb)) if difference[i] < 0.36]
            pixels = sum(samples.get(i, 0) for i in accepted)
            other = total - pixels
            if min(pixels, other) < _MIN_PIXELS:
                continue
            # Require strong support on both sides before breaking ties in favour of accents.
            choices.append((min(pixels, other), pixels <= other, -color, accepted))
        if choices:
            preferred = max(choices)
            options.append((preferred[0], parent, preferred[-1]))
    return sorted(options, key=lambda row: (-row[0], row[1]))


def _local_candidate(s, rim, accepted, total_area):
    foreground = np.isin(s.colors, accepted)
    if np.any(foreground & rim) or total_area <= 0:
        return None
    collar = rim.copy()
    collar[s.left[rim[s.right]]] = True
    collar[s.right[rim[s.left]]] = True

    def solve(perimeter, unseen):
        result = _cut(s, foreground, perimeter, unseen, fixed_background=rim)
        result = _supported(s, result, foreground)
        if result[collar].any():
            return np.zeros_like(result)
        return result

    # The local path intentionally tolerates less unseen area than the full
    # solver. Cross-check the cut with a shorter reach and larger unknown cost.
    first = solve(0.70, 0.10)
    row = _evaluate(s, accepted, foreground, first, lambda: solve(0.55, 0.125))
    if row is None or row['observedFraction'] < 0.5:
        return None
    fraction = float(s.area[first].sum() / total_area)
    if not 0.01 <= fraction <= 0.5:
        return None
    row.update(method='local_surface_cut', areaFraction=fraction, graphFaces=len(s.ids))
    return row


def _large_parents(v, f, labels, obs, scale, options, budget, pairs):
    from cym_photo_patch import accent_colors, neighborhood, scaled_area

    area = None
    skipped, candidates = [], []
    for _, parent, colors in options:
        selection = labels == parent
        if (budget <= 0 or len(candidates) >= _MAX_CANDIDATES or selection.sum() <= _MAX_GRAPH
                or len(f) > 2_500_000):
            skipped.append(parent)
            continue
        accents = accent_colors(selection, obs, colors)
        seeds = selection & np.isin(obs.colors, accents)
        limit = min(_MAX_GRAPH, budget)
        if np.count_nonzero(seeds) > limit or obs.samples[seeds].sum() < _MIN_PIXELS:
            skipped.append(parent)
            continue
        if pairs is None:
            pairs = native_manifold_edges(f)
        if area is None:
            area = scaled_area(v, f, scale)
        section = neighborhood(v, f, pairs, selection, seeds, scale, area, limit)
        if section is None:
            skipped.append(parent)
            continue
        within, rim = section
        s = _surface(v, f, within, obs, scale, pairs)
        budget -= len(s.ids)
        row = _local_candidate(s, rim, accents, area[selection].sum())
        if row is not None:
            candidates.append(dict(parent=parent, **row))
    return candidates, skipped


def color_candidates(v, f, labels, names, obs, palette, scale):
    """Return at most one independently reversible cut in each named native parent."""
    if (
        not np.isfinite(scale)
        or scale <= 0
        or labels.shape != (len(f),)
        or obs.colors.shape != labels.shape
        or obs.samples.shape != labels.shape
        or obs.colors.dtype.kind not in 'iu'
        or obs.samples.dtype.kind not in 'iu'
        or np.any(obs.samples < 0)
        or np.any(obs.colors < 0)
        or np.any(obs.colors > len(palette))
        or np.any((obs.colors == 0) & (obs.samples > 0))
        or [p['id'] for p in palette] != list(range(1, len(palette) + 1))
    ):
        raise ValueError('Invalid registered photo observations')
    options = _contrasts(labels, obs, palette, names)
    pairs, vertices = None, None
    budget, candidates, skipped = _MAX_BATCH, [], []
    for _, parent, accepted in options:
        selection = labels == parent
        size = int(selection.sum())
        if size > min(_MAX_GRAPH, budget) or len(candidates) >= _MAX_CANDIDATES:
            skipped.append(parent)
            continue
        if pairs is None:
            pairs = native_manifold_edges(f)
            vertices = v.astype(float, copy=False)
        budget -= size
        mesh = _surface(vertices, f, selection, obs, scale, pairs)
        row = _candidate(mesh, accepted)
        if row is not None:
            candidates.append(dict(parent=parent, **row))
    # Preserve prior proposal IDs and digests when a full-parent cut already exists.
    if not candidates and skipped:
        pending = [opt for opt in options if opt[1] in skipped]
        candidates, skipped = _large_parents(v.astype(float, copy=False), f, labels, obs, scale,
                                             pending, budget, pairs)
    return dict(candidates=candidates, skippedBudget=skipped, contrastingParents=len(options))
