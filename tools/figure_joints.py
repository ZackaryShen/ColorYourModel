"""Measure geometric evidence for joints across mesh partition boundaries."""

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components


def _boundary_pairs(f, selected, vertex_count):
    touched = np.zeros(vertex_count, dtype=bool)
    touched[f[selected]] = True
    incident = np.flatnonzero(touched[f].sum(axis=1) >= 2)
    edges = f[incident][:, [[0, 1], [1, 2], [2, 0]]].reshape(-1, 2).astype(np.int64)
    ordered = np.sort(edges, axis=1)
    keys = ordered[:, 0] * vertex_count + ordered[:, 1]
    order = keys.argsort()
    starts = np.r_[0, np.flatnonzero(np.diff(keys[order])) + 1, len(keys)]
    paired = starts[:-1][np.diff(starts) == 2]
    pairs = order[paired[:, None] + [0, 1]]
    faces = incident[pairs // 3]
    keep = (selected[faces[:, 0]] != selected[faces[:, 1]])
    keep &= (edges[pairs[:, 0], 0] == edges[pairs[:, 1], 1])
    keep &= ordered[pairs[:, 0], 0] != ordered[pairs[:, 0], 1]
    pair_edges = ordered[pairs[keep, 0]]
    faces = faces[keep]
    faces[~selected[faces[:, 0]]] = faces[~selected[faces[:, 0]], ::-1]
    return pair_edges, faces


def _face_geometry(v, f):
    xyz = v[f].astype(float)
    cross = np.cross(xyz[:, 1] - xyz[:, 0], xyz[:, 2] - xyz[:, 0])
    areas = np.linalg.norm(cross, axis=1)
    normals = np.divide(cross, areas[:, None], out=np.zeros_like(cross), where=areas[:, None] > 0)
    return xyz.mean(axis=1), areas, normals


def _center(positions, weights):
    return np.average(positions, axis=0, weights=weights) if weights.sum() else None


def _extent(positions, weights, center):
    return float(np.sqrt(np.average(np.sum((positions - center)**2, axis=1), weights=weights)))


def _metrics(v, edges, faces, face_centers, face_areas, face_normals, side_a, side_b):
    empty = {
        'supported': False, 'center': None, 'length': 0., 'reason': 'no_shared_manifold_edge',
        'normalAgreement': None, 'axialSeparation': None,
        'components': [], 'bestContinuation': None,
    }
    if not len(edges):
        return empty
    lengths = np.linalg.norm(v[edges[:, 1]] - v[edges[:, 0]], axis=1).astype(float)
    valid = (lengths > 0) & (face_areas[faces] > 0).all(axis=1)
    if not valid.any():
        return empty
    edges, faces, lengths = edges[valid], faces[valid], lengths[valid]
    _, indices = np.unique(edges, return_inverse=True)
    indices = indices.reshape(-1, 2)
    count = indices.max() + 1
    graph = coo_matrix((np.ones(len(indices)), indices.T), shape=(count, count))
    _, components = connected_components(graph.tocsr(), directed=False)
    groups = components[indices[:, 0]]
    totals = np.bincount(groups, weights=lengths)
    a, b = side_a, side_b
    ca = _center(face_centers[a], face_areas[a])
    cb = _center(face_centers[b], face_areas[b])
    extent_a = _extent(face_centers[a], face_areas[a], ca)
    extent_b = _extent(face_centers[b], face_areas[b], cb)
    sides = ca, cb, extent_a, extent_b

    # An isolated minor arc can be the cleanest candidate. Keep components
    # separate so a longer, unrelated contact cannot hide it in the summary.
    components = []
    for group in np.argsort(-totals, kind='stable')[:8]:
        main = groups == group
        components.append(_section_metrics(
            v[edges[main]].astype(float), lengths[main],
            face_normals[faces[main]], indices[main], sides,
        ))
    dominant = components[0]['length'] / float(lengths.sum())
    summary = dict(components[0])
    if dominant < .75:
        summary.update(supported=False, reason='fragmented_seam')
    continuation = next((item for item in components if item['continuationCandidate']), None)
    return {
        **summary, 'length': float(lengths.sum()), 'dominantLength': components[0]['length'],
        'dominantFraction': dominant, 'components': components, 'bestContinuation': continuation,
    }


def _section_metrics(coords, weights, adjacent, indices, sides):
    ca, cb, extent_a, extent_b = sides
    mids = coords.mean(axis=1)
    center = _center(mids, weights)
    offsets = coords - center
    covariance = np.einsum('nki,nkj,n->ij', offsets, offsets, weights) / (2 * weights.sum())
    values, axes = np.linalg.eigh(covariance)
    radius = float(np.sqrt(max(0., np.trace(covariance))))
    degrees = np.bincount(np.unique(indices, return_inverse=True)[1].ravel())
    closed = bool(np.all(degrees[degrees > 0] == 2))
    flatness = float(max(0., values[0]) / max(np.finfo(float).tiny, values[1]))
    roundness = float(max(0., values[1]) / max(np.finfo(float).tiny, values[2]))
    normals = np.einsum('ni,ni->n', adjacent[:, 0], adjacent[:, 1])
    agreement = float(np.clip(np.average(normals, weights=weights), -1, 1))
    # A continuation goes away from the seam on opposite sides. A tube cut
    # has its smallest boundary variance along that same separating direction.
    toward_a, toward_b = ca - center, cb - center
    na, nb = np.linalg.norm(toward_a), np.linalg.norm(toward_b)
    opposition = float(-toward_a @ toward_b / (na * nb)) if na and nb else 0.
    delta = cb - ca
    distance = np.linalg.norm(delta)
    axial = float(abs(delta @ axes[:, 0]) / distance) if distance else 0.
    neck = radius / max(np.finfo(float).tiny, min(na + extent_a, nb + extent_b))

    # Thresholds are dimensionless: reject fragmented patches, narrow slits,
    # broad diagonal boundaries and strongly folded local contacts.
    checks = (
        (len(coords) >= 3, 'insufficient_edges'),
        (roundness >= .15 and flatness <= .35, 'no_section_shape'),
        (opposition >= .45 and axial >= .65, 'no_axial_continuation'),
        (neck <= .8, 'seam_too_wide'),
        (agreement >= .45, 'abrupt_normal_change'),
    )
    reason = next((name for valid_check, name in checks if not valid_check), 'axial_section')
    supported = reason == 'axial_section'
    # An open arc may support directional continuity even with too little
    # circumferential coverage to establish a cross-section.
    continuation = supported or (
        len(coords) >= 5 and roundness >= .04 and flatness <= .35
        and opposition >= .8 and axial >= .8 and neck <= .45 and agreement >= .8
    )
    return {
        'supported': supported, 'continuationCandidate': bool(continuation),
        'center': center.tolist(), 'length': float(weights.sum()), 'edgeCount': len(coords),
        'closed': closed, 'radius': radius,
        'sectionFlatness': flatness, 'sectionRoundness': roundness,
        'normalAgreement': agreement, 'axialSeparation': opposition,
        'axisAlignment': axial, 'neckRatio': float(neck), 'reason': reason,
    }


def joint_evidence(v, f, parent, selected, labels):
    """Measure the selected-to-parent seam and indexed seams to outside labels."""
    parent = np.asarray(parent, dtype=bool)
    selected = np.asarray(selected, dtype=bool)
    labels = np.asarray(labels)
    if parent.shape != (len(f),) or selected.shape != parent.shape or labels.shape != parent.shape:
        raise ValueError('parent, selected and labels must each have one element per face')
    if np.any(selected & ~parent):
        raise ValueError('selected faces must belong to parent')
    edges, faces = _boundary_pairs(f, selected, len(v))
    internal = parent[faces[:, 1]]
    # Gather full regions only for labels that share an indexed boundary.
    neighboring_labels = labels[faces[~internal, 1]]
    known = np.unique(neighboring_labels)
    relevant = parent | np.isin(labels, known)
    ids = np.flatnonzero(relevant)
    centers, areas, normals = _face_geometry(v, f[ids])
    selected_local = selected[ids]
    faces = np.searchsorted(ids, faces)
    seam = _metrics(v, edges[internal], faces[internal], centers, areas, normals,
                    selected_local, parent[ids] & ~selected_local)
    neighbors = []
    local_labels = labels[ids]
    for label in known:
        hit = ~internal & (local_labels[faces[:, 1]] == label)
        measure = _metrics(v, edges[hit], faces[hit], centers, areas, normals,
                           selected_local, ~parent[ids] & (local_labels == label))
        relation = 'ambiguous'
        if measure['supported']:
            relation = 'continuation'
        elif measure['normalAgreement'] is not None and (
                measure['normalAgreement'] < .25 or measure['axialSeparation'] < .15):
            relation = 'contact'
        neighbors.append({'label': int(label), 'relation': relation, **measure})
    neighbors.sort(key=lambda item: (-item['length'], item['label']))
    return {'seam': seam, 'neighbors': neighbors}
