"""Native-triangle partition metrics for independently annotated, known surfaces."""

from collections.abc import Mapping
from operator import index

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import min_weight_full_bipartite_matching


_U32_MAX = np.iinfo(np.uint32).max
_BLOCK = 65_536


def _positive_id(value):
    try:
        if isinstance(value, (bool, np.bool_)):
            raise TypeError
        value = index(value)
    except TypeError as error:
        raise ValueError('Expected positive uint32 predicted leaf IDs') from error
    if not 0 < value <= _U32_MAX:
        raise ValueError('Expected positive uint32 predicted leaf IDs')
    return value


def _vector(values, count, role):
    values = np.asarray(values)
    if values.shape != (count,) or values.dtype.kind not in 'iu':
        raise ValueError(f'Expected one integer {role} ID per native face')
    return values


def _known(values, count):
    values = np.asarray(values)
    if (values.shape != (count,) or values.dtype.kind not in 'biu'
            or np.any((values != 0) & (values != 1))):
        raise ValueError('Expected one boolean known flag per native face')
    return values.astype(bool, copy=False)


def _mesh(vertices, faces):
    v, f = np.asarray(vertices), np.asarray(faces)
    if (v.ndim != 2 or v.shape[1] != 3 or v.dtype.kind not in 'fiu' or len(v) > _U32_MAX
            or f.ndim != 2 or f.shape[1] != 3 or f.dtype.kind not in 'iu'
            or (f.size and (f.min() < 0 or f.max() >= len(v)))
            or not np.isfinite(v).all()):
        raise ValueError('Expected finite native XYZ vertices and indexed triangles')
    return v, f.astype(np.uint32, copy=False)


def _areas(v, f):
    areas = np.empty(len(f), np.float64)
    with np.errstate(over='ignore', invalid='ignore', under='ignore'):
        for start in range(0, len(f), _BLOCK):
            subset = f[start:start+_BLOCK]
            a, b, c = v[subset].astype(np.float64).transpose(1, 0, 2)
            areas[start:start+len(subset)] = np.hypot.reduce(np.cross(b-a, c-a), axis=1)*.5
        if not np.isfinite(areas.sum()):
            raise ValueError('Native surface area is outside the finite numerical range')
    return areas


def _edges(v, f):
    """Undirected native edges with exactly two incident, distinct faces."""
    start = f.ravel()
    end = f[:, [1, 2, 0]].ravel()
    keys = (np.minimum(start, end).astype(np.uint64) << 32) | np.maximum(start, end)
    if not len(keys):
        return np.empty(0, np.int64), np.empty(0, np.int64), np.empty(0, np.float64)
    order = np.argsort(keys, kind='stable')
    ordered = keys[order]
    breaks = np.r_[0, np.flatnonzero(ordered[:-1] != ordered[1:])+1, len(ordered)]
    candidate = breaks[:-1][np.diff(breaks) == 2]
    left, right = order[candidate], order[candidate+1]
    keep = (left // 3 != right // 3) & (start[left] != end[left])
    left, right = left[keep], right[keep]
    del keys, order, ordered, breaks, candidate
    length = np.empty(len(left), np.float64)
    with np.errstate(over='ignore', invalid='ignore', under='ignore'):
        for pos in range(0, len(left), _BLOCK):
            subset = left[pos:pos+_BLOCK]
            delta = v[start[subset]].astype(np.float64) - v[end[subset]].astype(np.float64)
            length[pos:pos+len(subset)] = np.hypot.reduce(delta, axis=1)
        if not np.isfinite(length.sum()):
            raise ValueError('Native edge length is outside the finite numerical range')
    return left // 3, right // 3, length


def _named_codes(predicted, named):
    if not len(named):
        return np.zeros(len(predicted), np.int64)
    positions = np.searchsorted(named, predicted)
    np.minimum(positions, len(named)-1, out=positions)
    return np.where(named[positions] == predicted, positions+1, 0)


def _selections(named, group_layers):
    leaves = tuple(dict(kind='leaf', id=value) for value in named.tolist())
    result = [(None, leaves, np.arange(len(leaves)+1, dtype=np.int64))]
    if group_layers is None:
        return result
    if (not isinstance(group_layers, Mapping)
            or any(not isinstance(layer, str) or not layer.strip() for layer in group_layers)):
        raise ValueError('Group layers must map nonempty keys to disjoint group memberships')
    known_ids = set(named.tolist())
    for layer in sorted(group_layers):
        groups = []
        used = set()
        for members in group_layers[layer]:
            members = tuple(sorted(_positive_id(value) for value in members))
            if (len(members) < 2 or len(set(members)) != len(members)
                    or any(value not in known_ids or value in used for value in members)):
                raise ValueError('Each group needs at least two distinct, named leaves with no layer overlap')
            used.update(members)
            groups.append(members)
        flat = tuple(leaf for leaf in leaves if leaf['id'] not in used)
        flat += tuple(dict(kind='group', members=list(members)) for members in sorted(groups))
        remap = np.zeros(len(leaves)+1, dtype=np.int64)
        for j, selection in enumerate(flat, 1):
            members = [selection['id']] if selection['kind'] == 'leaf' else selection['members']
            remap[1+np.searchsorted(named, members)] = j
        result.append((layer, flat, remap))
    return result


def _ratio(numerator, denominator):
    return min(1., max(0., float(numerator/denominator))) if denominator > 0 else None


def _boundary(edges, truth, domain, prediction):
    left, right, length = edges
    eligible = domain[left] & domain[right] & (length > 0)
    left, right, length = left[eligible], right[eligible], length[eligible]
    gt = truth[left] != truth[right]
    comparable = (prediction[left] > 0) & (prediction[right] > 0)
    cuts = comparable & (prediction[left] != prediction[right])
    frontier = (prediction[left] > 0) ^ (prediction[right] > 0)
    truth_length = float(length[gt].sum())
    predicted_length = float(length[cuts].sum())
    correct = float(length[gt & cuts].sum())
    mean_length = .5*truth_length+.5*predicted_length
    return dict(precision=_ratio(correct, predicted_length), recall=_ratio(correct, truth_length),
                f1=_ratio(correct, mean_length), matchedLength=correct, truthLength=truth_length,
                predictedLength=predicted_length, namedFrontierLength=float(length[frontier].sum()),
                eligibleLength=float(length.sum()), eligibleEdges=len(length))


def _best(rows, references):
    best = np.zeros(rows.shape[0], np.float64)
    reference = [None]*len(best)
    for row in range(len(best)):
        start, stop = rows.indptr[row:row+2]
        if stop > start:
            selected = start+int(np.argmax(rows.data[start:stop]))
            best[row] = rows.data[selected]
            reference[row] = references[rows.indices[selected]]
    return best, reference


def _click(best, references, truth_ids, truth_area):
    rows = [dict(truthId=int(key), truthArea=float(area), iou=float(iou), selection=ref)
            for key, area, iou, ref in zip(truth_ids, truth_area, best, references)]
    return dict(equalPartMean=float(best.mean()) if len(best) else None,
                areaWeightedMean=_ratio(np.dot(truth_area, best), truth_area.sum()), regions=rows)


def _matching(rows, references, truth_ids):
    n_truth, n_predicted = rows.shape
    denominator = max(n_truth, n_predicted)
    pairs = []
    score_sum = 0.
    if rows.nnz:
        candidates = rows.tocoo()
        # Private dummy choices make zero-overlap rows optional. Shift all
        # edges by one common offset so sparse SciPy stores every dummy.
        offset = max(float(np.nextafter(0., 1.)), float(candidates.data.min())*.5)
        rr = np.r_[candidates.row, np.arange(n_truth)]
        cc = np.r_[candidates.col, n_predicted+np.arange(n_truth)]
        weights = np.r_[candidates.data+offset, np.full(n_truth, offset)]
        augmented = coo_matrix((weights, (rr, cc)), shape=(n_truth, n_predicted+n_truth)).tocsr()
        matched_row, matched_col = min_weight_full_bipartite_matching(augmented, maximize=True)
        matched = matched_col < n_predicted
        matched_row, matched_col = matched_row[matched], matched_col[matched]
        order = np.argsort(matched_row, kind='stable')
        matched_row, matched_col = matched_row[order], matched_col[order]
        values = np.asarray(rows[matched_row,matched_col]).ravel()
        score_sum = float(values.sum())
        pairs = [dict(truthId=int(truth_ids[row]), selection=references[col], iou=float(iou))
                 for row,col,iou in zip(matched_row,matched_col,values)]
    return dict(meanIoU=_ratio(score_sum, denominator), summedIoU=score_sum,
                truthCount=n_truth, namedCount=n_predicted, denominator=denominator, matched=pairs)


def _layer(overlap, truth_area, references):
    available = np.asarray(overlap.sum(axis=0)).ravel() > 0
    active = [ref for ref, keep in zip(references, available) if keep]
    overlap = overlap.tocsr()[:, available].tocoo()
    named_area = np.bincount(overlap.row, weights=overlap.data, minlength=len(truth_area))
    selection_area = np.bincount(overlap.col, weights=overlap.data, minlength=len(active))
    max_fragment = np.zeros(len(truth_area), np.float64)
    max_contributor = np.zeros(len(active), np.float64)
    np.maximum.at(max_fragment, overlap.row, overlap.data)
    np.maximum.at(max_contributor, overlap.col, overlap.data)
    union = np.maximum(0.,truth_area[overlap.row]-overlap.data)+selection_area[overlap.col]
    iou = np.divide(overlap.data, union)
    rows = coo_matrix((np.minimum(iou, 1.), (overlap.row, overlap.col)), shape=overlap.shape).tocsr()
    area = float(truth_area.sum())
    overcut = float(np.maximum(0., named_area-max_fragment).sum())
    mixed = float(np.maximum(0., selection_area-max_contributor).sum())
    return rows, active, dict(overcutArea=overcut, mixedArea=mixed,
                              overcutFraction=_ratio(overcut, area), mixedFraction=_ratio(mixed, area),
                              declaredNamedCount=len(references), absentNamedCount=len(references)-len(active))


def _score_one(areas, edges, truth, known, codes, selections):
    domain = known & (areas > 0)
    truth_ids, inverse = np.unique(truth[domain], return_inverse=True)
    area = areas[domain]
    truth_area = np.bincount(inverse, weights=area)
    evaluated = float(area.sum())
    source_codes = codes[domain]
    named = source_codes > 0
    named_area = float(area[named].sum())
    leaf_refs = selections[0][1]
    leaf_overlap = coo_matrix((area[named], (inverse[named], source_codes[named]-1)),
                              shape=(len(truth_ids), len(leaf_refs))).tocoo()
    leaf_overlap.sum_duplicates()
    baseline = None
    groups = {}
    for layer, refs, mapping in selections:
        if layer is None:
            overlaps = leaf_overlap
        else:
            cols = mapping[leaf_overlap.col+1]-1
            overlaps = coo_matrix((leaf_overlap.data, (leaf_overlap.row, cols)),
                                  shape=(len(truth_ids), len(refs)))
            overlaps.sum_duplicates()
        rows, active, projected = _layer(overlaps, truth_area, refs)
        projected['oneToOne'] = _matching(rows, active, truth_ids)
        projected['boundary'] = _boundary(edges, truth, domain, codes if layer is None else mapping[codes])
        if layer is None:
            base_best, base_refs = _best(rows, active)
            projected['bestClick'] = _click(base_best, base_refs, truth_ids, truth_area)
            baseline = projected
        else:
            group_columns = np.array([ref['kind'] == 'group' for ref in active], dtype=bool)
            group_refs = [ref for ref, keep in zip(active, group_columns) if keep]
            group_best, group_choices = _best(rows[:, group_columns].tocsr(), group_refs)
            improves = group_best > base_best
            best = np.where(improves, group_best, base_best)
            choices = [group if keep else leaf for keep, group, leaf in zip(improves,group_choices,base_refs)]
            projected['bestClickWithGroups'] = _click(best, choices, truth_ids, truth_area)
            groups[layer] = projected
    return dict(knownArea=evaluated, knownAreaFraction=_ratio(evaluated, areas.sum()),
                knownFaces=int(known.sum()),
                scoredFaces=int(domain.sum()), degenerateKnownFaces=int(np.count_nonzero(known & ~domain)),
                namedArea=named_area, namedCoverage=_ratio(named_area,evaluated),
                leafOnly=baseline, groupLayers=groups)


def score_layers(vertices, faces, truth_layers, predicted, named_ids, *, primary_layer=None, group_layers=None):
    """Score truth layers supplied as {name: (labels, known_mask)}.

    Optional group layers map layer names to sequences of disjoint leaf memberships.
    Unknown and zero-area triangles do not participate in the region scores.
    """
    if (not isinstance(truth_layers, Mapping) or not truth_layers
            or any(not isinstance(layer, str) or not layer.strip() for layer in truth_layers)
            or any(not isinstance(data, (tuple,list)) or len(data) != 2 for data in truth_layers.values())
            or (primary_layer is not None and primary_layer not in truth_layers)):
        raise ValueError('Supply named truth layers and a valid explicit primary layer')
    v, f = _mesh(vertices, faces)
    p = _vector(predicted, len(f), 'predicted')
    if p.size and (p.min() < 0 or p.max() > _U32_MAX):
        raise ValueError('Predicted leaf IDs must be uint32')
    named = np.array(sorted({_positive_id(key) for key in named_ids}), np.uint32)
    selections = _selections(named, group_layers)
    codes = _named_codes(p.astype(np.uint32, copy=False), named)
    layers = {key: (_vector(truth_layers[key][0], len(f), 'truth'), _known(truth_layers[key][1], len(f)))
              for key in sorted(truth_layers)}
    areas = _areas(v,f)
    adjacency = _edges(v,f)
    if primary_layer is None and len(layers) == 1:
        primary_layer = next(iter(layers))
    return dict(primaryLayer=primary_layer, meshArea=float(areas.sum()), nativeFaces=len(f),
                layers={key: _score_one(areas, adjacency, truth, known, codes, selections)
                        for key, (truth, known) in layers.items()})


def score_partition(vertices, faces, truth, known, predicted, named_ids, *, group_layers=None):
    """Score one native partition against one explicitly known truth layer."""
    report = score_layers(vertices, faces, {'partition': (truth, known)}, predicted,
                          named_ids, group_layers=group_layers)
    return report['layers']['partition']
