"""Read-only fold evidence for small trims of reviewed visual candidates."""

from dataclasses import dataclass
from io import BytesIO
from itertools import combinations

import numpy as np
from PIL import Image, ImageDraw
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree

from cym_patch import native_manifold_edges
from cym_surface import _face_geometry


_MAX_NATIVE_FACES = 250_000
_MAX_NATIVE_VERTICES = 750_000
_MAX_ACTIVE_EDGES = 100_000
_EDGE_BLOCK = 2048
_COPLANAR_ANGLE = .001
_HINGE_NEIGHBORS = 32

# A review candidate is a small, spatially local change backed by two nearby
# prominence cutoffs. Limits are expressed as area fractions or world distances.
_LOWER_FOLD_ANGLE = 25.
_HIGHER_FOLD_ANGLE = 35.
_MAX_TRIM_FRACTION = .05
_MAX_TRIM_FACES = 1024
_MAX_RELATIVE_DISPUTE = .25
_MIN_SUPPORTED_FRACTION = .80
_STRONG_SINGLE_ANGLE = 60.
_MAX_BAND_PIXELS = 2.5
_MAX_BAND_RADIUS_FRACTION = .12
_MIN_CONTOUR_CONTACT_RATIO = .25
_MIN_DETOUR_RATIO = np.sqrt(2.)
_REVIEW_VIEWS = 6
_MIN_REVIEW_PIXELS = 4
_REVIEW_SIZE = 256
_MAX_DIRECTION_DOT = np.cos(np.deg2rad(30.))
_REVIEW_COLORS = {0: '#c1c8d1', 1: '#579de5', 2: '#fc6821'}


class _BudgetExceeded(ValueError):
    pass


@dataclass
class _FoldNetwork:
    faces: np.ndarray
    a: np.ndarray
    b: np.ndarray
    area: np.ndarray
    lengths: np.ndarray
    angle: np.ndarray
    prominence: np.ndarray
    valid: np.ndarray
    line_supported: np.ndarray
    edge_vertices: np.ndarray

    def islands(self, scores, limit, domain=None):
        """Return one-based components of an eligible mask, with zero outside."""
        if domain is None:
            domain = self.area > 0
        eligible = np.flatnonzero(domain)
        location = np.full(len(self.faces), -1, dtype=np.int32)
        location[eligible] = np.arange(len(eligible), dtype=np.int32)
        edges = domain[self.a] & domain[self.b] & self.valid & (scores <= limit)
        local_a, local_b = location[self.a[edges]], location[self.b[edges]]
        graph = coo_matrix((np.ones(len(local_a), dtype=np.uint8), (local_a, local_b)),
                           shape=(len(eligible), len(eligible)))
        _, pieces = connected_components(graph, directed=False)
        result = np.zeros(len(self.faces), dtype=np.int32)
        result[eligible] = pieces + 1
        return result


def _facet_hinges(vertices, faces, normals, area2, a, b, endpoints, lengths, raw, winding):
    links = (raw < _COPLANAR_ANGLE) & winding
    graph = coo_matrix((np.ones(links.sum(), dtype=np.uint8), (a[links], b[links])),
                       shape=(len(faces), len(faces)))
    _, facets = connected_components(graph, directed=False)
    left, right = facets[a], facets[b]
    active = winding & (left != right) & (raw >= 12.)
    if np.count_nonzero(active) > _MAX_ACTIVE_EDGES:
        raise _BudgetExceeded('active_edge_budget_exceeded')
    score = raw.copy()
    supported = np.zeros(len(raw), dtype=bool)
    if not active.any():
        return score, supported

    pairs = np.sort(np.column_stack((left[active], right[active])), axis=1)
    pair, inverse = np.unique(pairs, axis=0, return_inverse=True)
    size = int(facets.max()) + 1
    areas = np.bincount(facets, weights=area2 / 2, minlength=size)
    typical = np.stack([np.bincount(facets, weights=axis * area2, minlength=size)
                        for axis in normals.T], axis=1)
    norms = np.linalg.norm(typical, axis=1)
    np.divide(typical, norms[:, None], out=typical, where=norms[:, None] > 0)
    first, second = pair.T
    axis = np.cross(typical[first], typical[second])
    norm = np.linalg.norm(axis, axis=1)
    np.divide(axis, norm[:, None], out=axis, where=norm[:, None] > 0)
    angle = np.degrees(np.arccos(np.einsum('ij,ij->i', typical[first], typical[second]).clip(-1, 1)))

    segments = vertices[endpoints[active]]
    hinge_mid = segments.mean(axis=1)
    hinge_lengths = np.bincount(inverse, weights=lengths[active])
    centers = np.stack([np.bincount(inverse, weights=coord * lengths[active])
                        for coord in hinge_mid.T], axis=1) / hinge_lengths[:, None]
    # Surface area divided by the shared crease length measures the scale of
    # the neighboring facets regardless of how many triangles tile each plane.
    widths = np.maximum((areas[first] + areas[second]) / hinge_lengths,
                        .08 * hinge_lengths)
    tree = cKDTree(centers)
    score_by_hinge = angle.copy()
    for start in range(0, len(pair), _EDGE_BLOCK):
        ids = np.arange(start, min(start + _EDGE_BLOCK, len(pair)))
        k = min(len(pair), _HINGE_NEIGHBORS)
        peers = tree.query(centers[ids], k=np.arange(1, k + 1))[1]
        peers_pair = pair[peers]
        common_facet = (peers_pair == first[ids, None, None]).any(axis=2)
        common_facet |= (peers_pair == second[ids, None, None]).any(axis=2)
        delta = centers[peers] - centers[ids, None]
        proj = np.einsum('ijk,ik->ij', delta, axis[ids])
        offset = np.linalg.norm(delta - proj[:, :, None] * axis[ids, None], axis=2)
        parallel = abs(np.einsum('ijk,ik->ij', axis[peers], axis[ids]))
        width = widths[ids, None]
        comparable = (common_facet & (parallel >= .72) & (peers != ids[:, None])
                      & (offset >= .18 * width) & (offset <= 3. * width))
        slope = np.clip(width / widths[peers], .5, 1.8)
        rival = np.where(comparable, angle[peers] * slope, 0).max(axis=1)
        score_by_hinge[ids] = angle[ids] - np.minimum(.65 * angle[ids], .84 * rival)
    score[active] = score_by_hinge[inverse]
    supported[active] = hinge_lengths[inverse] >= .35 * widths[inverse]
    return score, supported


def _fold_network(vertices, faces):
    """Measure native folds and the prominence of the physical facet hinges."""
    vertices = np.asarray(vertices, dtype=float)
    faces = np.asarray(faces)
    normals, area2 = _face_geometry(vertices, faces)
    native_a, native_b = native_manifold_edges(faces)
    a, a_slot = np.divmod(native_a, 3)
    b, b_slot = np.divmod(native_b, 3)
    a0, a1 = faces[a, a_slot], faces[a, (a_slot + 1) % 3]
    b1 = faces[b, (b_slot + 1) % 3]
    endpoints = np.column_stack((a0, a1))
    lengths = np.linalg.norm(vertices[a1] - vertices[a0], axis=1)
    valid = (lengths > 0) & (area2[a] > 0) & (area2[b] > 0)
    raw = np.degrees(np.arccos(np.einsum('ij,ij->i', normals[a], normals[b]).clip(-1, 1)))
    # Invalid winding at an otherwise indexed edge is not a crease witness.
    winding = valid & (a0 == b1) & (raw < 175.)
    raw[~winding] = 0
    prominence, supported = _facet_hinges(vertices, faces, normals, area2, a, b,
                                         endpoints, lengths, raw, winding)
    return _FoldNetwork(faces, a, b, area2 / 2, lengths, raw, prominence, valid, supported,
                        endpoints)


def _picked(net, scores, threshold, seeds, domain):
    labels = net.islands(scores, threshold, domain)
    if not np.all(domain[seeds]):
        raise ValueError('Every seed must be inside the current parent and visual envelope')
    return np.isin(labels, np.unique(labels[seeds]))


def _distance_to_segments(points, segments):
    start, stop = segments.transpose(1, 0, 2)
    tangent = stop - start
    squared = np.einsum('ij,ij->i', tangent, tangent)
    largest = 0.
    for index in range(0, len(points), 128):
        offsets = points[index:index + 128, None, :] - start
        along = (np.einsum('ijk,jk->ij', offsets, tangent) / squared).clip(0, 1)
        delta = offsets - along[:, :, None] * tangent
        distance = np.sqrt(np.einsum('ijk,ijk->ij', delta, delta).min(axis=1))
        largest = max(largest, float(distance.max()))
    return largest


def _fragment_distance(vertices, net, removed, exterior, replacement):
    """Compare each connected fragment's vertices with its own old rim."""
    a, b = net.a, net.b
    previous_edge = net.valid & ((removed[a] & exterior[b]) | (removed[b] & exterior[a]))
    if not previous_edge.any():
        return None, 0., False
    pieces = net.islands(net.angle, 180., removed)
    owners = np.where(removed[a[previous_edge]], a[previous_edge], b[previous_edge])
    rim_owner = pieces[owners]
    rim_segments = net.edge_vertices[previous_edge]
    ids = np.flatnonzero(removed)
    piece_ids = pieces[ids]
    replacement_owner = pieces[np.where(removed[a[replacement]], a[replacement], b[replacement])]
    replacement_segments = vertices[net.edge_vertices[replacement]]
    new_length = net.lengths[replacement]
    connected = np.unique(piece_ids)
    largest = 0.
    for label in connected:
        rim = rim_owner == label
        same_replacement = replacement_owner == label
        if not rim.any() or not same_replacement.any():
            return None, 0., False
        points = vertices[np.unique(net.faces[ids[piece_ids == label]])]
        # Include the physical replacement's mean point so a single triangle
        # does not get a zero distance merely because its corners lie on the rim.
        replacement_mid = np.average(replacement_segments[same_replacement].mean(axis=1),
                                     axis=0, weights=new_length[same_replacement])
        points = np.vstack((points, replacement_mid))
        largest = max(largest, _distance_to_segments(points, vertices[rim_segments[rim]]))
    return largest, float(net.lengths[previous_edge].sum()), len(connected) == 1


def analyze_fold_trim(vertices, faces, parent, candidate, seeds, *, world_pixel):
    """Evaluate a thin fold-bounded spill in an existing visual candidate.

    Inputs are the original editable parent mask, a reviewed multi-view mask,
    its native seed faces and the coarsest world distance per pixel. Return
    JSON-ready evidence with native face IDs only for a review candidate.
    """
    if len(faces) > _MAX_NATIVE_FACES or len(vertices) > _MAX_NATIVE_VERTICES:
        return dict(status='mesh_budget_exceeded')
    parent, candidate = np.asarray(parent), np.asarray(candidate)
    seeds = np.asarray(seeds)
    if (parent.dtype != bool or candidate.dtype != bool
            or parent.shape != (len(faces),) or candidate.shape != (len(faces),)
            or np.any(candidate & ~parent)):
        raise ValueError('Expected boolean parent and candidate masks in native face order')
    if (seeds.ndim != 1 or seeds.dtype.kind not in 'iu' or not len(seeds)
            or seeds.min() < 0 or seeds.max() >= len(faces) or not candidate[seeds].all()):
        raise ValueError('Pick face seeds in the original candidate')
    if not np.isfinite(world_pixel) or world_pixel <= 0:
        raise ValueError('Expected positive world units per pixel')
    try:
        net = _fold_network(vertices, faces)
    except _BudgetExceeded as error:
        return dict(status=str(error))
    seeds = np.unique(seeds)
    if not (net.area[seeds] > 0).all():
        raise ValueError('Pick nondegenerate seed faces')
    if not np.array_equal(candidate, _picked(net, net.angle, 180., seeds, candidate)):
        return dict(status='unseeded_candidate_component')
    cautious = _picked(net, net.prominence, _HIGHER_FOLD_ANGLE, seeds, candidate)
    stronger = _picked(net, net.prominence, _LOWER_FOLD_ANGLE, seeds, candidate)
    removed = candidate & ~cautious
    if not removed.any():
        return dict(status='no_supported_fragment')
    total_area = float(net.area[candidate].sum())
    removed_area = float(net.area[removed].sum())
    fraction = removed_area / total_area
    discrepancy = float(net.area[cautious & ~stronger].sum()) / total_area
    report = dict(removedArea=removed_area, removedAreaFraction=fraction,
                  disputedAreaFraction=discrepancy, removedCount=int(np.count_nonzero(removed)))
    if fraction > _MAX_TRIM_FRACTION or report['removedCount'] > _MAX_TRIM_FACES:
        return dict(status='change_too_large', **report)
    if discrepancy > fraction * _MAX_RELATIVE_DISPUTE:
        return dict(status='unstable_fold_threshold', **report)

    shared = net.valid & ((removed[net.a] & cautious[net.b]) | (removed[net.b] & cautious[net.a]))
    line = net.lengths[shared].sum()
    if not line:
        return dict(status='no_shared_fold', **report)
    # A single strong hinge may be shorter than one indexed continuation.
    # Require actual contact to the old contour independently in either case.
    supported = shared & (net.line_supported | (net.angle >= _STRONG_SINGLE_ANGLE))
    supported_fraction = float(net.lengths[supported].sum() / line)
    report['supportedFoldFraction'] = supported_fraction
    if supported_fraction < _MIN_SUPPORTED_FRACTION:
        return dict(status='weak_fold_support', **report)
    vertices = np.asarray(vertices, dtype=float)
    distance, previous_line, single = _fragment_distance(vertices, net, removed,
                                                          parent & ~candidate, shared)
    radius_band = float(_MAX_BAND_RADIUS_FRACTION * np.sqrt(total_area / np.pi))
    bandwidth = min(_MAX_BAND_PIXELS * world_pixel, radius_band)
    # Cutting across a corner can move farther than pixel quantization alone.
    # Admit only one connected sliver whose old route is at least the detour
    # of two equal perpendicular sides, and still respect the physical cap.
    long_detour = single and previous_line >= _MIN_DETOUR_RATIO * line
    review_band = radius_band if long_detour else bandwidth
    report.update(boundaryBandwidth=bandwidth, boundaryDistance=distance,
                  reviewBandwidth=review_band,
                  oldContourContactLength=previous_line, newFoldLength=float(line))
    if distance is None or not np.isfinite(distance):
        report['boundaryDistance'] = None
        return dict(status='no_adjacent_editable_contour', **report)
    if distance > review_band or previous_line < _MIN_CONTOUR_CONTACT_RATIO * line:
        return dict(status='too_far_from_old_contour', **report)
    sample = vertices[net.faces[removed]]
    return dict(status='review_candidate', **report, removeFaces=np.flatnonzero(removed).tolist(),
                worldBounds=[sample.min(axis=(0, 1)).tolist(),
                             sample.max(axis=(0, 1)).tolist()])


def _separated(first, second):
    a = first['camera']['toward_camera']
    b = second['camera']['toward_camera']
    return abs(np.dot(a, b)) <= _MAX_DIRECTION_DOT + 1e-12


def _last_contact(scene):
    if scene.exported or not scene.steps or not scene.history:
        raise ValueError('Inspect the latest silhouette split before submitting')
    step = scene.steps[-1]
    parameters = step['parameters']
    cutters = parameters.get('cutters', ())
    if (step['operation'] != 'contact' or parameters.get('kind') != 'silhouettes'
            or not 2 <= len(cutters) <= 4):
        raise ValueError('The latest edit must be split_silhouettes')
    before = scene.history[-1][0]
    current = scene.regions.labels.copy()
    parents = parameters['parents']
    parent = np.isin(before, parents)
    changed = before != current
    destinations = np.unique(current[changed])
    if (len(destinations) != 1 or destinations[0] == 0 or np.any(changed & ~parent)
            or set(np.unique(before[changed]).tolist()) != set(parents)
            or scene.names.get(int(destinations[0])) != parameters['name']):
        raise ValueError('The latest split does not match the current editable scope')
    return parameters, parent, changed, int(destinations[0])


def _review_angles(scene, faces, bounds):
    lo, hi = np.asarray(bounds)
    focus = (lo + hi) / 2
    triangles = scene.v[scene.f[faces]].astype(float)
    normals = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    normal = normals.sum(axis=0)
    if np.linalg.norm(normal) < .1 * np.linalg.norm(normals, axis=1).max():
        normal = normals[np.argmax(np.linalg.norm(normals, axis=1))]
    normal /= np.linalg.norm(normal)
    if normal @ (focus - (scene.v.min(axis=0) + scene.v.max(axis=0)) / 2) < 0:
        normal = -normal
    tangent = np.cross(normal, np.eye(3)[np.argmin(abs(normal))])
    tangent /= np.linalg.norm(tangent)
    zoom = float(np.clip(.16 * np.ptp(scene.v, axis=0).max() / (hi - lo).max(), 1, 50))
    return [
        dict(azimuth=float(np.degrees(np.arctan2(x, -y)) % 360),
             elevation=float(np.degrees(np.arctan2(z, np.hypot(x, y)))),
             focus=focus.tolist(), zoom=zoom)
        for x, y, z in (np.sqrt(.75) * normal + sign * .5 * tangent for sign in (-1, 1))
    ]


def _visible_review_views(views, frames, category, target_count):
    observed = []
    for metadata in frames:
        try:
            frame, _ = views._get_frame(metadata['view_id'])
        except KeyError:
            continue
        highlight = (frame.ids >= 0) & (category[frame.ids] == 2)
        ys, xs = np.nonzero(highlight)
        if len(xs) < _MIN_REVIEW_PIXELS:
            continue
        visible = np.unique(frame.ids[highlight])
        width = int(max(np.ptp(xs), np.ptp(ys)) + 1)
        side = min(len(frame.ids), max(96, 3 * width))
        left = int(np.clip((xs.min() + xs.max() - side) // 2, 0, len(frame.ids) - side))
        top = int(np.clip((ys.min() + ys.max() - side) // 2, 0, len(frame.ids) - side))
        context = frame.ids[top:top + side, left:left + side]
        if not np.any((context >= 0) & (category[context] == 1)):
            continue
        observed.append((metadata, visible, len(xs), (left, top, left + side, top + side)))
    pairs = [
        (first, second) for first, second in combinations(observed, 2)
        if _separated(first[0], second[0]) and np.union1d(first[1], second[1]).size == target_count
    ]
    if not pairs:
        return None
    return max(pairs, key=lambda pair: min(row[2] for row in pair))


def _review_sheet(views, pair, category):
    sheet = Image.new('RGB', (2 * _REVIEW_SIZE, _REVIEW_SIZE + 24), '#253342')
    draw = ImageDraw.Draw(sheet)
    details = []
    for index, (frame, visible, pixels, crop) in enumerate(pair, 1):
        try:
            jpeg, _ = views.render_variant(frame['view_id'], category, _REVIEW_COLORS)
        except KeyError as error:
            raise ValueError('A review view expired. Render two fresh views.') from error
        offset = (index - 1) * _REVIEW_SIZE
        with Image.open(BytesIO(jpeg)) as source:
            tile = source.crop(crop).resize((_REVIEW_SIZE, _REVIEW_SIZE), Image.Resampling.LANCZOS)
            sheet.paste(tile, (offset, 24))
        draw.text((offset + 8, 5), f'View {index}', fill='#ffffff')
        details.append(dict(view_id=frame['view_id'], visibleFaces=len(visible),
                            highlightedPixels=pixels))
    output = BytesIO()
    sheet.save(output, format='JPEG', quality=87, subsampling=0)
    return output.getvalue(), details


def inspect_last_trim(scene):
    """Reconstruct and display a proposed trim of the current silhouette cut."""
    revision = scene.revision
    parameters, parent, candidate, destination = _last_contact(scene)
    frames = [frame for frame in reversed(tuple(scene.frames.values()))
              if frame['revision'] == revision and not frame['filtered']][:_REVIEW_VIEWS]
    if not any(_separated(first, second) for first, second in combinations(frames, 2)):
        raise ValueError('Render two fresh unfiltered views 30–150 degrees apart after the split')
    world_pixel = max(1 / view['pixels_per_unit'] for view in parameters['cutters'])
    evidence = analyze_fold_trim(scene.v, scene.f, parent, candidate, parameters['seeds'],
                                 world_pixel=world_pixel)
    result = dict(revision=revision, label=destination, **evidence)
    image = None
    if result['status'] == 'review_candidate':
        faces = result.pop('removeFaces')
        category = candidate.astype(np.uint8)
        category[faces] = 2
        pair = _visible_review_views(scene.views, frames, category, len(faces))
        if pair is None:
            result.update(status='need_visible_views',
                          cameraHints=_review_angles(scene, faces, result['worldBounds']))
        else:
            image, reviewed = _review_sheet(scene.views, pair, category)
            result.update(views=reviewed,
                          legend={'orange': 'suggested trim', 'blue': 'retained candidate'})
    if scene.revision != revision:
        raise ValueError('The split changed during review. Render two fresh views.')
    return result, image
