"""Propose native raised-relief faces from independent orthographic close-ups."""

from dataclasses import dataclass
from itertools import combinations
from operator import index

import numpy as np
from cym_patch import native_edge_keys, native_manifold_edges
from cym_relief import relief_mask
from scipy import ndimage
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

RELIEF_SAMPLE_SCALE = 2
MIN_RELIEF_VIEW_ANGLE = 15.0
_MIN_FACE_SAMPLES = 2
_MIN_FACE_FRACTION = 0.60
_MIN_RIM_ANGLE = 3.0
_MIN_ROUGHNESS_RATIO = 2.0
# Keep the legacy local filter in the measured working window scale.
_MAX_DETECTOR_SHORT_SIDE = 360
_NEIGHBORS = np.ones((3, 3), dtype=bool)


@dataclass(frozen=True)
class ReliefView:
    """One depth-tested view and its double-resolution box crop.

    Depth increases toward the camera in units of the base raster pixels.
    Face IDs are in production face order, with -1 for the background.
    Box endpoints (x0, y0, x1, y1) are inclusive. sample_face_ids is only
    the box, depth-tested at twice the sampling in each screen dimension.
    """

    face_ids: np.ndarray
    depth: np.ndarray
    sample_face_ids: np.ndarray
    box: tuple[int, int, int, int]
    toward_camera: np.ndarray


@dataclass(frozen=True)
class ReliefCandidate:
    """Native faces for preview and the supporting geometric evidence."""

    face_ids: np.ndarray
    uncertain_face_ids: np.ndarray
    boundary_edges: np.ndarray
    component_sizes: tuple[int, ...]
    view_stats: tuple[dict, ...]
    view_pairs: tuple[dict, ...]


def _direction(vector):
    vector = np.asarray(vector, dtype=float)
    if vector.shape != (3,) or not np.isfinite(vector).all():
        raise ValueError("Expected a finite viewing direction")
    scale = np.max(np.abs(vector))
    if not scale:
        raise ValueError("Expected a nonzero viewing direction")
    vector = vector / scale
    return vector / np.linalg.norm(vector)


def _view_arrays(view, face_count):
    ids = np.asarray(view.face_ids)
    depth = np.asarray(view.depth)
    samples = np.asarray(view.sample_face_ids)
    if ids.ndim != 2 or not ids.size or depth.shape != ids.shape or depth.dtype.kind not in "fiu":
        raise ValueError("Expected matching base face ID and depth rasters")
    try:
        if any(isinstance(value, (bool, np.bool_)) for value in view.box):
            raise TypeError
        x0, y0, x1, y1 = map(index, view.box)
    except (TypeError, ValueError) as error:
        raise ValueError("Expected an inclusive integer relief box") from error
    height, width = ids.shape
    if not (0 <= x0 < x1 < width and 0 <= y0 < y1 < height):
        raise ValueError("Relief box must be inside the base raster")
    if samples.shape != (RELIEF_SAMPLE_SCALE * (y1 - y0 + 1), RELIEF_SAMPLE_SCALE * (x1 - x0 + 1)):
        raise ValueError("Expected the double-resolution face raster of the relief box")
    for raster in (ids, samples):
        if raster.dtype.kind not in "iu" or raster.min() < -1 or raster.max() >= face_count:
            raise ValueError("Relief views must use native face IDs and -1 for background")
    return ids, depth, samples, (x0, y0, x1, y1)


def _roughness(depth, allowed):
    # Compare local normals against a smoother surface in the same pixel units.
    depth = depth.astype(np.float32, copy=False)
    if not allowed.all():
        indices = ndimage.distance_transform_edt(~allowed, return_distances=False, return_indices=True)
        depth = depth[tuple(indices)]
    normals = []
    for sigma in (0.85, 6.0):
        dy, dx = np.gradient(ndimage.gaussian_filter(depth, sigma))
        vectors = np.stack([-dx, -dy, np.ones_like(dx)], axis=-1)
        normals.append(vectors / np.linalg.norm(vectors, axis=-1, keepdims=True))
    cosine = np.einsum("...a,...a->...", *normals)
    return np.degrees(np.arccos(np.clip(cosine, -1.0, 1.0)))


def _detector_raster(depth, valid, box):
    x0, y0, x1, y1 = box
    scale = min(1.0, _MAX_DETECTOR_SHORT_SIDE / min(x1 - x0 + 1, y1 - y0 + 1))
    if scale == 1.0:
        return depth, valid, box, scale

    # Sample the same camera at a smaller pixel scale. Match depth units to
    # that scale, and keep interpolation across invalid surfaces out of the fit.
    shape = tuple(int(np.ceil(size * scale)) for size in depth.shape)
    transform = {
        "matrix": np.eye(2) / scale,
        "offset": 0.5 / scale - 0.5,
        "output_shape": shape,
        "order": 1,
        "mode": "nearest",
        "prefilter": False,
    }
    reduced_depth = ndimage.affine_transform(np.where(valid, depth, 0.0).astype(np.float32), **transform)
    reduced_valid = ndimage.affine_transform(valid.astype(np.float32), **transform) >= 1.0 - 1.0e-6
    reduced_box = (
        int(np.floor(x0 * scale)),
        int(np.floor(y0 * scale)),
        int(np.ceil((x1 + 1) * scale)) - 1,
        int(np.ceil((y1 + 1) * scale)) - 1,
    )
    return reduced_depth * scale, reduced_valid, reduced_box, scale


def _screen_candidate(ids, depth, box, allowed_faces):
    valid = (ids >= 0) & np.isfinite(depth)
    if allowed_faces is not None:
        valid[valid] = allowed_faces[ids[valid]]
    fit_depth, fit_valid, fit_box, scale = _detector_raster(depth, valid, box)
    selection, stats = relief_mask(fit_depth, fit_valid, fit_box, method="local")
    fx0, fy0, fx1, fy1 = fit_box
    window = np.s_[fy0 : fy1 + 1, fx0 : fx1 + 1]
    active = selection[window]
    roughness = []
    if active.any():
        allowed = fit_valid[window]
        angle = _roughness(fit_depth[window], allowed)
        labels, count = ndimage.label(active, structure=_NEIGHBORS)
        keep = np.zeros(count + 1, dtype=bool)
        clearance = ~ndimage.binary_dilation(active, structure=_NEIGHBORS, iterations=6)
        for component in range(1, count + 1):
            mask = labels == component
            rim = mask & ~ndimage.binary_erosion(mask, structure=_NEIGHBORS)
            outer = ndimage.binary_dilation(mask, structure=_NEIGHBORS, iterations=16)
            ring = outer & clearance & allowed
            if not ring.any():
                continue
            signal = float(np.quantile(angle[rim], 0.75))
            background = float(np.quantile(angle[ring], 0.75))
            keep[component] = signal >= _MIN_RIM_ANGLE and signal >= _MIN_ROUGHNESS_RATIO * background
            roughness.append(
                {
                    "pixels": int(mask.sum()),
                    "rimAngle": signal,
                    "backgroundAngle": background,
                    "kept": bool(keep[component]),
                }
            )
        active = keep[labels]

    # Query the detector at the original high-resolution sample centers.
    x0, y0, x1, y1 = box
    ratio = RELIEF_SAMPLE_SCALE
    native_x = x0 + (np.arange(ratio * (x1 - x0 + 1)) + 0.5) / ratio
    native_y = y0 + (np.arange(ratio * (y1 - y0 + 1)) + 0.5) / ratio
    sample_x = np.floor(native_x * scale).astype(np.intp) - fx0
    sample_y = np.floor(native_y * scale).astype(np.intp) - fy0
    selected_samples = active[np.ix_(sample_y, sample_x)]
    return selected_samples, dict(
        stats,
        bbox=list(box),
        detectorBox=list(fit_box),
        detectorScale=scale,
        roughness=roughness,
        screenAcceptedPixels=int(active.sum()),
    )


def _indexed_boundary(faces):
    if not len(faces):
        return np.empty((0, 2), dtype=np.uint32), ()
    keys = native_edge_keys(faces, faces[:, [1, 2, 0]])
    unique, counts = np.unique(keys, return_counts=True)
    edges = unique[counts == 1]
    boundary = np.stack((edges >> 32, edges & np.uint64(0xFFFFFFFF)), axis=1).astype(np.uint32)
    first, second = native_manifold_edges(faces)
    graph = coo_matrix(
        (np.ones(len(first), dtype=bool), (first // 3, second // 3)), shape=(len(faces), len(faces))
    ).tocsr()
    _, labels = connected_components(graph, directed=False)
    return boundary, tuple(sorted(np.bincount(labels).tolist(), reverse=True))


def propose_relief_candidate(faces, views, *, allowed_faces=None):
    """Return a preview candidate backed by 2–4 views at least 15° apart.

    Use unfiltered close-ups of the same native mesh with a margin of smooth
    support around each local box. An optional native boolean mask scopes votes
    and fits to an existing region. A geometry candidate can include any
    compact raised feature, so the caller reviews its role before applying it.
    """
    faces = np.asarray(faces)
    if (
        faces.ndim != 2
        or faces.shape[1] != 3
        or not len(faces)
        or faces.dtype.kind not in "iu"
        or faces.min() < 0
        or faces.max() > np.iinfo(np.uint32).max
    ):
        raise ValueError("Expected indexed native triangles")
    views = tuple(views)
    if not 2 <= len(views) <= 4:
        raise ValueError("Provide two to four local relief views")
    if allowed_faces is not None:
        allowed_faces = np.asarray(allowed_faces)
        if allowed_faces.dtype != np.bool_ or allowed_faces.shape != (len(faces),):
            raise ValueError("Expected a boolean mask in native face order")
    directions = [_direction(view.toward_camera) for view in views]
    pairs = []
    minimum_angle = np.cos(np.deg2rad(MIN_RELIEF_VIEW_ANGLE))
    for a, b in combinations(range(len(views)), 2):
        dot = float(np.clip(directions[a] @ directions[b], -1, 1))
        if dot > minimum_angle + 8 * np.finfo(float).eps:
            raise ValueError("Relief directions must be at least 15 degrees apart")
        pairs.append({"views": (a, b), "angleDegrees": float(np.degrees(np.arccos(dot)))})

    observed = np.zeros(len(faces), dtype=np.uint8)
    positive = np.zeros_like(observed)
    reports = []
    for view in views:
        ids, depth, samples, box = _view_arrays(view, len(faces))
        selection, report = _screen_candidate(ids, depth, box, allowed_faces)
        valid = samples >= 0
        if allowed_faces is not None:
            valid[valid] = allowed_faces[samples[valid]]
        seen = np.bincount(samples[valid].astype(np.intp, copy=False), minlength=len(faces))
        hits = np.bincount(samples[valid & selection].astype(np.intp, copy=False), minlength=len(faces))
        enough = seen >= _MIN_FACE_SAMPLES
        vote = enough & (hits >= _MIN_FACE_FRACTION * seen)
        observed += enough
        positive += vote
        reports.append(dict(report, sampledFaces=int(enough.sum()), positiveFaces=int(vote.sum())))

    confirmed = (positive >= 2) & (3 * positive >= 2 * observed)
    selected = np.flatnonzero(confirmed).astype(np.uint32)
    uncertain = np.flatnonzero((positive > 0) & ~confirmed).astype(np.uint32)
    boundary, components = _indexed_boundary(faces[selected])
    return ReliefCandidate(selected, uncertain, boundary, components, tuple(reports), tuple(pairs))
