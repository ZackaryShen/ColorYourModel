"""Read-only repeated-shape evidence for indexed shells or caller-supplied leaves."""

from dataclasses import dataclass
from functools import cached_property
from itertools import combinations, permutations, product

import numpy as np
from scipy.spatial import cKDTree

from cym_regions import _label
from cym_scene import shell_ids


# The work limits apply before connected components, scoring and alignment.
MAX_FACES = 250_000
MAX_VERTICES = 750_000
MAX_CANDIDATES = 128
MAX_PART_FACES = 24_000
MAX_PAIRS = 240
MAX_FACE_COMPARISONS = 400_000
MAX_REFINEMENT_TESTS = 30_000_000
MIN_FACES = 4
MIN_SCENE_AREA_FRACTION = .00003
EXACT_TOLERANCE = 2e-4          # relative to the surface RMS radius
NEAR_AREA_FRACTION = .025
NEAR_AXIS_FRACTION = .065        # normalized world units, before pose verification
NEAR_MEDIAN = .002
NEAR_P95 = .008
NEAR_MAX = .025
SURFACE_SAMPLES = 160
PUBLISH_LIMIT = 20

_SIGNS = np.array(list(product((-1, 1), repeat=3)), dtype=float)
_PERMUTATIONS = np.array(list(permutations(range(3))))


@dataclass
class _Part:
    label: int
    triangles: np.ndarray
    weights: np.ndarray
    center: np.ndarray
    radius: float
    axes: np.ndarray
    frame: np.ndarray
    bounds: tuple

    @cached_property
    def area(self):
        return float(self.weights.sum())

    @cached_property
    def face_centers(self):
        return self.triangles.mean(axis=1)

    @cached_property
    def tree(self):
        return cKDTree(self.face_centers)

    @cached_property
    def triangle_bounds(self):
        return self.triangles.min(axis=1), self.triangles.max(axis=1)

    @cached_property
    def edge_lengths(self):
        edges = self.triangles - self.triangles[:, (1, 2, 0)]
        return np.sort(np.linalg.norm(edges, axis=2), axis=1)

    @cached_property
    def samples(self):
        # Stratify by triangle area, then use a fixed low-discrepancy sequence
        # inside the selected triangles. Extremal vertices protect thin tips.
        positions = np.arange(SURFACE_SAMPLES) + .5
        cumulative_weights = np.cumsum(self.weights)
        indices = np.searchsorted(
            cumulative_weights, cumulative_weights[-1] * positions / len(positions)
        )
        u = np.sqrt((positions * .618033988749895) % 1)
        v = (positions * .414213562373095) % 1
        barycentric = np.column_stack((1 - u, u * (1 - v), u * v))
        interior = np.einsum('ni,nij->nj', barycentric, self.triangles[indices])
        vertices = self.triangles.reshape(-1, 3)
        directions = np.array(list(product((-1., 0., 1.), repeat=3)))
        support = vertices[np.argmax((vertices @ self.frame) @ directions.T, axis=0)]
        return np.concatenate((interior, support))


def _describe(label, triangles, weights):
    center = np.average(triangles.mean(axis=1), axis=0, weights=weights)
    shifted = triangles - center
    axes, frame = _principal_axes(shifted, weights)
    radius = float(np.linalg.norm(axes))
    if not radius:
        return None
    bounds = (triangles.min(axis=(0, 1)), triangles.max(axis=(0, 1)))
    return _Part(int(label), shifted, weights, center, radius, axes, frame, bounds)


def _principal_axes(shifted, weights):
    summed = shifted.sum(axis=1)
    moment = (np.einsum('n,ni,nj->ij', weights, summed, summed)
              + np.einsum('n,nki,nkj->ij', weights, shifted, shifted))
    eigenvalues, frame = np.linalg.eigh(moment / (12 * weights.sum()))
    return np.sqrt(np.maximum(eigenvalues, 0)), frame


def _pca_alignments(first, second):
    alignments = [(first.frame * signs) @ second.frame.T for signs in _SIGNS]
    return sorted(alignments, key=lambda basis: np.linalg.det(basis) < 0)


def _frame(triangle):
    first_edge, second_edge = triangle[1:] - triangle[0]
    first = first_edge / np.linalg.norm(first_edge)
    normal = np.cross(first, second_edge)
    normal /= np.linalg.norm(normal)
    return np.stack((first, np.cross(normal, first), normal))


def _anchor_alignments(first, second, tolerance):
    # A matching nondegenerate triangle fixes a pose even when PCA has a
    # repeated eigenvalue. Prefer a rare large triangle to bound symmetries.
    major = np.argsort(-first.weights, kind='stable')[:12]
    matches = []
    for index in major:
        candidates = np.flatnonzero(
            np.max(abs(second.edge_lengths - first.edge_lengths[index]), axis=1) < tolerance
        )
        if len(candidates):
            matches.append((len(candidates), index, candidates))
    if not matches:
        return
    _, index, candidates = min(matches, key=lambda match: match[0])
    source = first.triangles[index]
    source_frame = _frame(source)
    source_edges = np.linalg.norm(source - source[(1, 2, 0), :], axis=1)
    tried = 0
    for candidate in candidates[:12]:
        for order in _PERMUTATIONS:
            target = second.triangles[candidate, order]
            if (abs(np.linalg.norm(target - target[(1, 2, 0), :], axis=1)
                    - source_edges).max() >= tolerance):
                continue
            target_frame = _frame(target)
            for normal in (1, -1):
                yield source_frame.T @ (target_frame * np.array([1, 1, normal])[:, None])
                tried += 1
                if tried == 48:
                    return


def _triangles_match(first, second, basis, tolerance, selection=None):
    triangles = (first.triangles if selection is None else first.triangles[selection]) @ basis
    closest = second.tree.query(triangles.mean(axis=1), distance_upper_bound=tolerance)[1]
    if np.any(closest == len(second.triangles)):
        return False
    if selection is None and len(np.unique(closest)) != len(closest):
        return False
    delta = triangles[:, :, None, :] - second.triangles[closest, None, :, :]
    distances = np.einsum('nijk,nijk->nij', delta, delta)
    return (np.max(np.min(distances, axis=1)) <= tolerance ** 2
            and np.max(np.min(distances, axis=2)) <= tolerance ** 2)


def _point_surface_distance(points, part):
    # Searching a subset of triangles gives an upper bound on true distance.
    # A missed nearest triangle can only make this verification conservative.
    count = min(len(part.triangles), 12)
    indices = part.tree.query(points, k=list(range(1, count + 1)))[1]
    return np.sqrt(_triangle_distance2(points, part.triangles[indices]).min(axis=1))


def _triangle_distance2(points, triangles):
    v0, v1, v2 = triangles.transpose(2, 0, 1, 3)
    edge0, edge1 = v1 - v0, v2 - v0
    relative = points[:, None, :] - v0
    dot = lambda first, second: np.sum(first * second, axis=-1)
    normal = np.cross(edge0, edge1)
    area2 = dot(normal, normal)
    signed = dot(relative, normal)
    w1 = dot(np.cross(relative, edge1), normal)
    w2 = dot(np.cross(edge0, relative), normal)
    inside = (w1 >= 0) & (w2 >= 0) & (w1 + w2 <= area2)
    with np.errstate(divide='ignore', invalid='ignore'):
        distance2 = np.where(inside & (area2 > 0), signed ** 2 / area2, np.inf)
        for start, end in ((v0, v1), (v1, v2), (v2, v0)):
            edge = end - start
            relative = points[:, None, :] - start
            ratio = np.clip(dot(edge, relative) / dot(edge, edge), 0, 1)
            offset = relative - ratio[:, :, None] * edge
            distance2 = np.fmin(distance2, dot(offset, offset))
    return distance2


def _refine_distances(points, part, upper, radius, budget, *, reject_above=None):
    lower, higher = part.triangle_bounds
    unresolved = np.flatnonzero(upper > radius * NEAR_MEDIAN / 2)
    for index in unresolved[np.argsort(-upper[unresolved])]:
        if budget[0] < len(lower):
            budget[1] = True
            break
        budget[0] -= len(lower)
        point = points[index]
        delta = np.maximum(np.maximum(lower - point, point - higher), 0)
        cutoff = min(upper[index], reject_above) if reject_above is not None else upper[index]
        possible = np.einsum('ni,ni->n', delta, delta) < cutoff ** 2
        if possible.any():
            distances = _triangle_distance2(point[None], part.triangles[possible][None])
            upper[index] = min(upper[index], float(np.sqrt(distances.min())))
        if reject_above is not None and upper[index] > reject_above:
            return False
    return True


def _bounds_allow(points, part, tolerance):
    lower, higher = part.bounds
    return (np.all(points.min(axis=0) >= lower - part.center - tolerance)
            and np.all(points.max(axis=0) <= higher - part.center + tolerance))


def _near_score(forward, backward, radius):
    distances = np.stack((forward, backward)) / radius
    if distances.max() > NEAR_MAX or np.max(np.median(distances, axis=1)) > NEAR_MEDIAN:
        return None
    p95 = float(np.max(np.quantile(distances, .95, axis=1)))
    return p95 if p95 <= NEAR_P95 else None


def _near_alignments(first, second, pca, scene_axes):
    identity = np.eye(3)
    for frame in (identity, scene_axes):
        for signs in _SIGNS:
            pca.append((frame * signs) @ frame.T)
    chosen = []
    for basis in pca:
        if not any(np.max(abs(basis - other)) < 1e-3 for other in chosen):
            chosen.append(basis)
    return chosen


def _relation(first, second, scene_axes, exact_budget, refine_budget):
    radius = max(first.radius, second.radius)
    tolerance = radius * EXACT_TOLERANCE
    pca = _pca_alignments(first, second)
    size = len(first.triangles)
    if size == len(second.triangles) and abs(first.area / second.area - 1) <= .002:
        subset = np.linspace(0, size - 1, min(size, 24), dtype=int)
        bases = iter(pca)
        reflected = None
        for candidate_set in (bases, _anchor_alignments(first, second, tolerance)):
            for basis in candidate_set:
                if not _triangles_match(first, second, basis, tolerance, subset):
                    continue
                if exact_budget[0] < size:
                    exact_budget[1] = True
                    break
                exact_budget[0] -= size
                if _triangles_match(first, second, basis, tolerance):
                    if np.linalg.det(basis) > 0:
                        return ('rigid', 0.)
                    reflected = ('reflection', 0.)
            if reflected:
                return reflected
    # Re-tessellated flat panels and nearly circular parts can have different
    # centroid grids. Refine the best coarse poses against actual triangles.
    approximations = []
    tolerance = NEAR_MAX * radius
    best = None
    for basis in _near_alignments(first, second, pca, scene_axes):
        source, target = first.samples @ basis, second.samples @ basis.T
        if not (_bounds_allow(source, second, tolerance)
                and _bounds_allow(target, first, tolerance)):
            continue
        forward = _point_surface_distance(source, second)
        backward = _point_surface_distance(target, first)
        score = _near_score(forward, backward, radius)
        if score is not None and (best is None or score < best):
            best = score
        if best is not None and best < 1e-4:
            break
        combined = np.r_[forward, backward] / radius
        approximations.append((float(np.median(combined)), float(np.quantile(combined, .9)),
                               source, target, forward, backward))
    approximations.sort(key=lambda row: row[:2])
    if best is None:
        for _, _, source, target, forward, backward in approximations[:3]:
            if not _refine_distances(source, second, forward, radius, refine_budget,
                                     reject_above=tolerance):
                continue
            if not _refine_distances(target, first, backward, radius, refine_budget,
                                     reject_above=tolerance):
                continue
            score = _near_score(forward, backward, radius)
            if score is not None and (best is None or score < best):
                best = score
    return ('near', best) if best is not None else None

def _complete_families(pairs):
    families = []
    labels = sorted(set(value for edge in pairs for value in edge))
    for label in labels:
        for family in families:
            if all((member, label) in pairs for member in family):
                family.append(label)
                break
        else:
            families.append([label])
    return [family for family in families if len(family) >= 2]


def _world_value(value):
    return float(f'{value:.9g}')


def _placement(part, parts):
    # AABB distance supplies context only. Intersecting boxes are often
    # occlusion, shared mounting volume or near misses, not surface contact.
    options = []
    minimum, maximum = part.bounds
    for other in parts:
        if other.label == part.label:
            continue
        low, high = other.bounds
        gap = np.linalg.norm(np.maximum(np.maximum(low - maximum, minimum - high), 0))
        distance = np.linalg.norm(part.center - other.center)
        options.append((gap, distance, other.label))
    near = sorted(options)[:3]
    return dict(label=part.label, center=[_world_value(value) for value in part.center],
                nearbyBoxes=[[label, _world_value(gap)] for gap, _, label in near
                             if gap <= part.radius * .25])


def _placement_bands(items):
    # Only summarize actual coordinate tiers. Require a resolved gap and at
    # least two members per tier. Singleton positions remain in member rows.
    coordinates = np.stack([part.center for part in items])
    threshold = np.median([part.radius for part in items]) * .16
    for axis in np.argsort(-np.ptp(coordinates, axis=0)):
        order = coordinates[:, axis].argsort(kind='stable')
        levels = coordinates[order, axis]
        breaks = np.flatnonzero(np.diff(levels) > threshold) + 1
        bands = np.split(order, breaks)
        if len(bands) > 1 and all(
                len(band) > 1 and np.ptp(coordinates[band, axis]) < threshold for band in bands):
            return dict(worldAxis='XYZ'[axis],
                        members=[sorted(items[i].label for i in band) for band in bands])
    return None


def structure_evidence(vertices, faces, leaf_labels=None, leaf_ids=None, *, limit=PUBLISH_LIMIT):
    """Find repeated geometry without changing labels or using their names.

    Omit leaf data to use the same indexed shell IDs as CYM propose_parts.
    With leaf_labels and leaf_ids, score the whole existing leaves indicated
    by the caller. A leaf is never split. Report near matches independently.
    """
    if (leaf_labels is None) != (leaf_ids is None):
        raise ValueError('Supply both the leaf labels and the selected leaf IDs')
    if not 1 <= limit <= PUBLISH_LIMIT:
        raise ValueError(f'Limit must be in [1, {PUBLISH_LIMIT}]')
    source = 'indexedShells' if leaf_labels is None else 'existingLeaves'
    result = dict(source=source, families=[], approximateFamilies=[], approximatePairs=[])
    if len(faces) > MAX_FACES or len(vertices) > MAX_VERTICES:
        if leaf_labels is None:
            return {**result, 'status': 'mesh_budget_exceeded'}
        from cym_large_structure import large_structure
        coarse = large_structure(vertices, faces, leaf_labels, leaf_ids, limit=limit, reason='meshBudget')
        result['majorSurfacesPct'] = [[item['label'], round(100 * item['sceneAreaFraction'], 3)]
                                      for item in coarse['largeLeaves']]
        return {**result, 'status': coarse['status'], 'coarse': coarse}
    if leaf_labels is None:
        labels = shell_ids(vertices, faces)
        wanted = None
    else:
        labels = np.asarray(leaf_labels)
        if (labels.shape != (len(faces),) or labels.dtype.kind not in 'iu'
                or (len(labels) and (labels.min() < 0 or labels.max() > 2**32 - 1))):
            raise ValueError('Expected one uint32 leaf label per native triangle')
        wanted = np.unique(np.fromiter((_label(label) for label in leaf_ids), dtype=np.uint32))
        if np.any(wanted <= 0):
            raise ValueError('Leaf IDs must be positive')
    triangles = np.asarray(vertices)[faces].astype(float)
    weights = np.linalg.norm(np.cross(triangles[:, 1] - triangles[:, 0],
                                      triangles[:, 2] - triangles[:, 0]), axis=1) / 2
    total_area = weights.sum()
    if not total_area:
        return {**result, 'status': 'empty_surface'}
    present, inverse, counts = np.unique(labels, return_inverse=True, return_counts=True)
    areas = np.bincount(inverse, weights=weights)
    allowed = ((counts >= MIN_FACES) & (counts <= MAX_PART_FACES)
               & (areas >= total_area * MIN_SCENE_AREA_FRACTION))
    if wanted is not None:
        if not np.isin(wanted, present).all():
            raise ValueError('Selected leaf IDs are absent from the mesh')
        allowed &= np.isin(present, wanted)
        oversized = present[(counts > MAX_PART_FACES) & np.isin(present, wanted)]
        if len(oversized):
            from cym_large_structure import large_structure
            result['coarse'] = large_structure(vertices, faces, labels, wanted, limit=limit,
                                               oversized_ids=oversized, reason='partBudget')
    ranking = np.argsort(-areas, kind='stable')
    if wanted is not None:
        result['majorSurfacesPct'] = [[int(present[i]), round(float(100 * areas[i] / total_area), 3)]
                                      for i in ranking[:24] if np.any(wanted == present[i])]
    eligible = ranking[allowed[ranking]]
    selected = eligible[:MAX_CANDIDATES]
    order = np.argsort(inverse, kind='stable')
    offsets = np.r_[0, np.cumsum(counts)]
    parts = {}
    for index in selected:
        ids = order[offsets[index]:offsets[index + 1]]
        ids = ids[weights[ids] > 0]
        part = _describe(present[index], triangles[ids], weights[ids])
        if part is not None:
            parts[part.label] = part

    pending = []
    for a, b in combinations(sorted(parts), 2):
        first, second = parts[a], parts[b]
        area_fraction = abs(first.area - second.area) / max(first.area, second.area)
        if area_fraction > NEAR_AREA_FRACTION:
            continue
        axis_fraction = abs(first.axes - second.axes).max() / max(first.radius, second.radius)
        if axis_fraction <= NEAR_AXIS_FRACTION:
            pending.append((area_fraction + axis_fraction, a, b))
    # Compare highest shape-agreement candidates first. Record any truncated work.
    pending.sort()
    exact_budget = [MAX_FACE_COMPARISONS, False]
    refine_budget = [MAX_REFINEMENT_TESTS, False]
    scene_frame = np.eye(3)
    if pending:
        scene_center = np.average(triangles.mean(axis=1), axis=0, weights=weights)
        _, scene_frame = _principal_axes(triangles - scene_center, weights)
    strict = {}
    near = {}
    for _, a, b in pending[:MAX_PAIRS]:
        first, second = parts[a], parts[b]
        relation = _relation(first, second, scene_frame, exact_budget, refine_budget)
        if relation is None:
            continue
        kind, score = relation
        if kind == 'near':
            near[a, b] = score
        else:
            strict[a, b] = kind

    families = _complete_families(strict)
    families.sort(key=lambda ids: -sum(parts[label].area for label in ids))
    for ids in families[:limit]:
        items = [parts[label] for label in ids]
        size = sum(part.area for part in items)
        placement = _placement_bands(items)
        result['families'].append(dict(
            members=[_placement(part, parts.values()) for part in items],
            match='includesReflection' if any(
                strict[edge] == 'reflection' for edge in combinations(ids, 2)) else 'rigid',
            sceneAreaFraction=round(size / total_area, 6),
            **({'placementBands': placement} if placement else {}),
        ))
    similar = _complete_families(strict.keys() | near.keys())
    similar = [ids for ids in similar if any(edge in near for edge in combinations(ids, 2))]
    similar.sort(key=lambda ids: -sum(parts[label].area for label in ids))
    represented_pairs = set()
    for ids in similar[:limit]:
        items = [parts[label] for label in ids]
        edges = near.keys() & set(combinations(ids, 2))
        represented_pairs.update(edges)
        placement = _placement_bands(items)
        result['approximateFamilies'].append(dict(
            members=[_placement(part, parts.values()) for part in items],
            sceneAreaFraction=round(sum(part.area for part in items) / total_area, 6),
            worstP95RelativeRadius=round(max(near[edge] for edge in edges), 5),
            **({'placementBands': placement} if placement else {}),
        ))
    individual = sorted(near.keys() - represented_pairs, key=lambda edge: near[edge])
    result.update(status='ok',
                  approximatePairs=[dict(labels=list(edge), p95RelativeRadius=round(near[edge], 5))
                                    for edge in individual[:limit]],
                  candidateCount=len(parts), comparedPairs=min(len(pending), MAX_PAIRS),
                  sourceCount=len(present) if wanted is None else len(wanted),
                  eligibleCount=len(eligible),
                  omitted=dict(
                      candidateParts=len(eligible) - len(selected),
                      candidatePairs=max(0, len(pending) - MAX_PAIRS),
                      exactWorkLimit=exact_budget[1],
                      refinementWorkLimit=refine_budget[1],
                      families=max(0, len(families) - limit),
                      approximateFamilies=max(0, len(similar) - limit),
                      approximatePairs=max(0, len(individual) - limit),
                  ))
    return result


def prompt_structure(evidence, *, limit=8):
    """Compress ranked evidence for a model prompt, without exposing preview names."""
    if not 1 <= limit <= PUBLISH_LIMIT:
        raise ValueError(f'Limit must be in [1, {PUBLISH_LIMIT}]')
    approximate = evidence['approximateFamilies']
    approximate_members = [{part['label'] for part in row['members']} for row in approximate]
    candidates = [(row['sceneAreaFraction'], row['match'], row) for row in evidence['families']
                  if not any({part['label'] for part in row['members']} <= group
                             for group in approximate_members)]
    candidates.extend((row['sceneAreaFraction'], 'sampledNear', row) for row in approximate)
    candidates.sort(key=lambda candidate: -candidate[0])
    rows = []
    for fraction, kind, candidate in candidates[:limit]:
        parts = candidate['members']
        row = dict(match=kind, labels=[part['label'] for part in parts],
                   areaFraction=fraction, centers=[part['center'] for part in parts])
        if kind == 'sampledNear':
            row['worstP95RelativeRadius'] = candidate['worstP95RelativeRadius']
        bands = candidate.get('placementBands')
        if bands is not None:
            row['coordinateBands'] = bands
        rows.append(row)
    result = dict(source=evidence['source'], status=evidence['status'], families=rows,
                  checked={key: evidence[key] for key in ('sourceCount', 'candidateCount',
                           'comparedPairs') if key in evidence},
                  omittedFamilies=max(0, len(candidates) - limit),
                  coverageLimits={key: value for key, value in evidence.get('omitted', {}).items() if value})
    if 'coarse' in evidence:
        coarse = evidence['coarse']
        fields = ('label', 'faceCount', 'area', 'sceneAreaFraction', 'centroid', 'aabb', 'rmsRadius',
                  'positionSpectrum', 'normalSpectrum', 'shapeFingerprint')
        result.update(
            largeLeaves=[{key: leaf[key] for key in fields} for leaf in coarse['largeLeaves'][:limit]],
            coarsePairs=coarse['coarsePairs'][:limit],
            coarseMode={key: coarse[key] for key in ('mode', 'reason', 'status', 'scanFaces', 'sourceCount',
                                                     'candidateCount', 'comparedPairs') if key in coarse},
        )
        omissions = dict(coarse.get('omitted', {}))
        omissions['inventoryLeaves'] = omissions.get('inventoryLeaves', 0) + max(0, len(coarse['largeLeaves']) - limit)
        omissions['coarsePairs'] = omissions.get('coarsePairs', 0) + max(0, len(coarse['coarsePairs']) - limit)
        result['coverageLimits'].update({key: value for key, value in omissions.items() if value})
    return result
