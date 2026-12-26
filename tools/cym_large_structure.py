"""Bounded, read-only surface measurements for large named native leaves."""

from hashlib import blake2b
from itertools import combinations
from math import fsum

import numpy as np

from cym_regions import _label


FACE_BLOCK = 32_768
MAX_SCAN_FACES = 5_000_000
MAX_SCAN_VERTICES = 10_000_000
MAX_NAMED_LEAVES = 4096
MAX_SHAPE_CANDIDATES = 32
MAX_PUBLISH_LIMIT = 20
# Match the exact route's minimum evidence before proposing a pair.
MIN_PAIR_FACES = 4
MIN_PAIR_AREA_FRACTION = .00003

_SYMMETRIC = ((0, 0), (0, 1), (0, 2), (1, 1), (1, 2), (2, 2))
# Six-point degree-four triangle quadrature. The weighted radial fourth
# moment is an integral over the continuous flat surface, independent of
# how that same plane is triangulated.
_RADIAL_RULE = tuple(
    (np.roll([coordinate, coordinate, 1 - 2 * coordinate], shift), weight)
    for coordinate, weight in ((.445948490915965, .223381589678011),
                               (.091576213509771, .109951743655322))
    for shift in range(3)
)


def _matching_rows(labels, target):
    indices = np.searchsorted(target, labels)
    found = (indices < len(target)) & (target[np.minimum(indices, len(target) - 1)] == labels)
    return found, indices[found]


def _normals(triangles):
    return np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])


def _inventory(vertices, faces, labels, target):
    count = len(target)
    areas = np.zeros(count)
    centers = np.zeros((count, 3))
    anchors = np.zeros((count, 3))
    densities = np.zeros(count, np.int64)
    lower = np.full((count, 3), np.inf)
    upper = np.full((count, 3), -np.inf)
    totals = []
    for start in range(0, len(faces), FACE_BLOCK):
        current = slice(start, start + FACE_BLOCK)
        triangles = vertices[faces[current]].astype(float)
        if not np.isfinite(triangles).all():
            raise ValueError('Expected finite native XYZ vertices')
        weights = np.linalg.norm(_normals(triangles), axis=1) / 2
        totals.append(float(weights.sum()))
        mask, index = _matching_rows(labels[current], target)
        if not len(index):
            continue
        triangles, weights = triangles[mask], weights[mask]
        incoming, first = np.unique(index, return_index=True)
        missing = densities[incoming] == 0
        anchors[incoming[missing]] = triangles[first[missing], 0]
        densities += np.bincount(index, minlength=count)
        areas += np.bincount(index, weights=weights, minlength=count)
        np.minimum.at(lower, index, triangles.min(axis=1))
        np.maximum.at(upper, index, triangles.max(axis=1))
        first = (triangles - anchors[index, None, :]).mean(axis=1) * weights[:, None]
        for axis in range(3):
            centers[:, axis] += np.bincount(index, weights=first[:, axis], minlength=count)
    np.divide(centers, areas[:, None], out=centers, where=areas[:, None] > 0)
    return areas, centers, anchors, densities, lower, upper, fsum(totals)


def _tensor(rows):
    tensor = np.zeros((len(rows), 3, 3))
    i, j = np.triu_indices(3)
    tensor[:, i, j] = tensor[:, j, i] = rows
    return tensor


def _moments(vertices, faces, labels, target, anchors, centers, areas):
    count = len(target)
    moment = np.zeros((count, 6))
    directions = np.zeros((count, 6))
    fourth = np.zeros(count)
    for start in range(0, len(faces), FACE_BLOCK):
        current = slice(start, start + FACE_BLOCK)
        selected, index = _matching_rows(labels[current], target)
        if not len(index):
            continue
        world = vertices[faces[current][selected]].astype(float)
        normals = _normals(world)
        magnitude = np.linalg.norm(normals, axis=1)
        positive = magnitude > 0
        index, magnitude = index[positive], magnitude[positive]
        points = (world[positive] - anchors[index, None, :]) - centers[index, None, :]
        normals = normals[positive] / magnitude[:, None]
        weights = magnitude / 2
        sums = points.sum(axis=1)
        for column, (i, j) in enumerate(_SYMMETRIC):
            products = (sums[:, i] * sums[:, j] + (points[:, :, i] * points[:, :, j]).sum(axis=1)) / 12
            moment[:, column] += np.bincount(index, weights=weights * products, minlength=count)
            directions[:, column] += np.bincount(index, weights=weights * normals[:, i] * normals[:, j], minlength=count)
        radial_fourth = np.zeros(len(index))
        for barycentric, coefficient in _RADIAL_RULE:
            sample = np.einsum('i,nij->nj', barycentric, points)
            square = np.einsum('ij,ij->i', sample, sample)
            radial_fourth += coefficient * square ** 2
        fourth += np.bincount(index, weights=weights * radial_fourth, minlength=count)
    return _tensor(moment / areas[:, None]), _tensor(directions / areas[:, None]), fourth / areas


def _fingerprint(values):
    # Coarse diagnostic token. Quantization boundaries do not gate pairing.
    quantized = np.rint(values * 100_000).astype('<i8')
    return blake2b(quantized.tobytes(), digest_size=8).hexdigest()


def _relative_delta(a, b):
    return abs(a - b) / max(a, b)


def _pairs(profiles, candidates, oversized, limit):
    compared, matches = 0, []
    for a, b in combinations(sorted(candidates), 2):
        if oversized and a not in oversized and b not in oversized:
            continue
        first, second = profiles[a], profiles[b]
        compared += 1
        shape = float(np.max(np.abs(first['positionSpectrum'] - second['positionSpectrum'])))
        normal = float(np.max(np.abs(first['normalSpectrum'] - second['normalSpectrum'])))
        alignment = float(np.max(np.abs(first['positionNormalAlignment'] - second['positionNormalAlignment'])))
        radial = _relative_delta(first['radialFourth'], second['radialFourth'])
        surface = _relative_delta(first['surfaceAreaOverRmsSquared'], second['surfaceAreaOverRmsSquared'])
        ratio = second['rmsRadius'] / first['rmsRadius']
        # Independent conservative gates in normalized coordinates. Passing
        # them only warrants visual review, not a registration claim.
        if not (.25 <= ratio <= 4. and shape <= .018 and normal <= .035 and alignment <= .02
                and radial <= .04 and surface <= .035):
            continue
        score = shape + normal + alignment + radial + surface
        matches.append((score, a, b, dict(
            labels=[a, b], evidence='surfaceMomentCandidate', parity='undetermined',
            secondToFirstRmsRatio=ratio, similarSize=.975 <= ratio <= 1.025,
            centers=[first['centroid'], second['centroid']],
            sceneAreaFraction=first['sceneAreaFraction'] + second['sceneAreaFraction'],
            covarianceSpectrumMaxDelta=shape, normalSpectrumMaxDelta=normal,
            positionNormalAlignmentMaxDelta=alignment,
            normalizedRadialFourthRelativeDelta=radial, normalizedAreaRelativeDelta=surface,
        )))
    matches.sort(key=lambda pair: pair[:3])
    return [match[3] for match in matches[:limit]], compared, max(0, len(matches) - limit)


def large_structure(vertices, faces, leaf_labels, leaf_ids, *, limit, oversized_ids=(), reason):
    """Measure named leaves without registration, connectivity or label edits."""
    if (isinstance(limit, (bool, np.bool_)) or not isinstance(limit, (int, np.integer))
            or not 1 <= limit <= MAX_PUBLISH_LIMIT):
        raise ValueError(f'Large structure limit must be an integer in [1, {MAX_PUBLISH_LIMIT}]')
    result = dict(mode='boundedSurfaceMoments', reason=reason, status='coarse_only', largeLeaves=[], coarsePairs=[])
    if len(faces) > MAX_SCAN_FACES or len(vertices) > MAX_SCAN_VERTICES:
        return {**result, 'status': 'large_mesh_scan_budget_exceeded'}
    vertices, faces, labels = np.asarray(vertices), np.asarray(faces), np.asarray(leaf_labels)
    if (vertices.ndim != 2 or vertices.shape[1] != 3 or vertices.dtype.kind not in 'fiu'
            or faces.ndim != 2 or faces.shape[1] != 3 or faces.dtype.kind not in 'iu'
            or (len(faces) and (faces.min() < 0 or faces.max() >= len(vertices)))):
        raise ValueError('Expected valid native triangles and XYZ vertices')
    if (labels.shape != (len(faces),) or labels.dtype.kind not in 'iu'
            or (len(labels) and (labels.min() < 0 or labels.max() > 2**32 - 1))):
        raise ValueError('Expected one uint32 leaf label per native triangle')
    declared = set()
    for value in leaf_ids:
        label = _label(value)
        if not label:
            raise ValueError('Leaf IDs must be positive')
        declared.add(label)
        if len(declared) > MAX_NAMED_LEAVES:
            return {**result, 'status': 'large_leaf_inventory_budget_exceeded'}
    if not declared:
        return {**result, 'status': 'no_named_leaves', 'scanFaces': 0,
                'sourceCount': 0, 'candidateCount': 0, 'comparedPairs': 0}
    target = np.array(sorted(declared), dtype=np.uint32)
    areas, centers, anchors, densities, lower, upper, total = _inventory(vertices, faces, labels, target)
    if not np.all(densities):
        raise ValueError('Selected leaf IDs are absent from the mesh')
    if not total:
        return {**result, 'status': 'empty_surface', 'scanFaces': len(faces), 'sourceCount': len(target)}
    # Ignore accumulation roundoff when ordering geometrically equal-area leaves.
    stable_area = np.array([float(f'{area:.12g}') for area in areas])
    ranking = np.lexsort((target, -stable_area))
    visible = ranking[areas[ranking] > 0][:limit]
    eligible = ranking[(areas[ranking] >= total * MIN_PAIR_AREA_FRACTION) & (densities[ranking] >= MIN_PAIR_FACES)]
    candidates = eligible[:MAX_SHAPE_CANDIDATES]
    oversized = set(map(int, oversized_ids))
    if oversized and len(candidates) and not oversized.intersection(target[candidates]):
        oversize_eligible = [i for i in eligible if int(target[i]) in oversized]
        if oversize_eligible:
            candidates = np.r_[candidates[:-1], oversize_eligible[0]]
    selected = np.union1d(visible, candidates)
    profiles = {}
    if len(selected):
        covariance, normals, fourth = _moments(vertices, faces, labels, target[selected], anchors[selected],
                                               centers[selected], areas[selected])
        for row, index in enumerate(selected):
            eigen = np.maximum(np.linalg.eigvalsh(covariance[row]), 0.)
            radius_squared = eigen.sum()
            if not radius_squared:
                continue
            position = eigen / radius_squared
            normal = np.clip(np.linalg.eigvalsh(normals[row]), 0., 1.)
            normalized_covariance = covariance[row] / radius_squared
            product = normalized_covariance @ normals[row]
            alignment = np.array([np.trace(product), np.trace(normalized_covariance @ product)])
            radial_fourth = float(fourth[row] / radius_squared ** 2)
            normalized_area = float(areas[index] / radius_squared)
            identifier = int(target[index])
            profiles[identifier] = dict(
                label=identifier, area=float(areas[index]), sceneAreaFraction=float(areas[index] / total),
                faceCount=int(densities[index]), centroid=(centers[index] + anchors[index]).tolist(),
                aabb=[lower[index].tolist(), upper[index].tolist()], surfaceCovariance=covariance[row].tolist(),
                rmsRadius=float(np.sqrt(radius_squared)), positionSpectrum=position, normalSpectrum=normal,
                positionNormalAlignment=alignment,
                surfaceAreaOverRmsSquared=normalized_area, radialFourth=radial_fourth,
                shapeFingerprint=_fingerprint(np.r_[position, normal, alignment, radial_fourth, normalized_area]),
            )
    candidate_ids = [int(i) for i in target[candidates] if int(i) in profiles]
    pairs, compared, omitted_pairs = _pairs(profiles, candidate_ids, oversized, limit)
    leaves = []
    for identifier in target[visible]:
        if int(identifier) in profiles:
            leaf = profiles[int(identifier)]
            leaves.append({**leaf, 'positionSpectrum': leaf['positionSpectrum'].tolist(),
                           'normalSpectrum': leaf['normalSpectrum'].tolist(),
                           'positionNormalAlignment': leaf['positionNormalAlignment'].tolist()})
    return {**result, 'scanFaces': len(faces), 'sourceCount': len(target), 'candidateCount': len(candidate_ids),
            'comparedPairs': compared, 'largeLeaves': leaves, 'coarsePairs': pairs,
            'omitted': dict(zeroAreaLeaves=int((areas == 0).sum()),
                            inventoryLeaves=int((areas > 0).sum()) - len(leaves),
                            coarseCandidateParts=len(eligible) - len(candidate_ids), coarsePairs=omitted_pairs)}
