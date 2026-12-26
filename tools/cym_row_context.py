"""Read-only painting hints for raw native rows, based on neighboring geometry."""

from collections import Counter
from dataclasses import dataclass

import numpy as np
from cym_patch import native_manifold_edges
from cym_structure import _triangle_distance2
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree
from scipy.stats import rankdata

_MAX_FACES = 200_000
_MAX_VERTICES = 400_000
_MAX_ROWS = 24
_MAX_MEMBERS = 512
_MAX_ROW_FACE_VISITS = 600_000
_MAX_NEIGHBOR_VISITS = 600_000
_MAX_DISTANCE_PAIRS = 8_000_000
_MAX_LOCAL_TRIANGLES = 5_000
_AREA_SAMPLES = 224
_END_VERTICES = 96
_NEAR_FRACTION = 0.35


@dataclass
class _Work:
    members: int = 0
    row_faces: int = 0
    neighbors: int = 0
    pairs: int = 0

    def take(self, field, count, limit):
        used = getattr(self, field)
        if used + count > limit:
            setattr(self, field, limit)
            return False
        setattr(self, field, used + count)
        return True


class _Context:
    def __init__(self, vertices, faces):
        self.vertices = vertices
        self.faces = faces
        self.edges = None
        self.shells = None
        self.spatial = None
        self.valence = None

    def whole_islands(self, parts):
        """Count connected candidates sharing no vertex index with other faces."""
        if self.valence is None:
            self.valence = np.bincount(self.faces.ravel().astype(np.intp, copy=False))
        count = 0
        for ids, *_ in parts:
            keys, local = np.unique(self.faces[ids], return_counts=True)
            count += int(np.array_equal(self.valence[keys], local))
        return count

    def _topology(self):
        if self.edges is None:
            a, b = native_manifold_edges(self.faces)
            slots = np.full(self.faces.size, -1, dtype=np.int32)
            slots[a], slots[b] = b // 3, a // 3
            self.edges = (slots.reshape(-1, 3), a // 3, b // 3)
        return self.edges

    def neighbors(self):
        return self._topology()[0]

    def support_shells(self):
        if self.shells is None:
            _, a, b = self._topology()
            graph = coo_matrix(
                (np.ones(len(a), dtype=bool), (a, b)), shape=(len(self.faces), len(self.faces))
            ).tocsr()
            self.shells = connected_components(graph, directed=False, return_labels=True)[1]
        return self.shells

    def _spatial_index(self):
        if self.spatial is None:
            triangles = self.vertices[self.faces]
            low, high = triangles.min(axis=1), triangles.max(axis=1)
            centers = (low + high) * 0.5
            radius = (high - low).max(axis=1) * 0.5
            # Bucket by triangle size. A single large support face must not
            # enlarge every query against densely tessellated parts.
            exponents = np.frexp(np.maximum(radius, 1.0e-12))[1]
            buckets = []
            for exponent in np.unique(exponents):
                ids = np.flatnonzero(exponents == exponent)
                buckets.append((float(radius[ids].max()), ids, cKDTree(centers[ids])))
            self.spatial = (triangles, low, high, buckets)
        return self.spatial

    def nearby_faces(self, low, high, row_mask, work):
        if work.neighbors >= _MAX_NEIGHBOR_VISITS or work.pairs >= _MAX_DISTANCE_PAIRS:
            return None
        _, lower, upper, buckets = self._spatial_index()
        center = (low + high) * 0.5
        half_span = float((high - low).max() * 0.5)
        parts = []
        for radius, ids, tree in buckets:
            reach = radius + half_span + 1.0e-12
            count = int(tree.query_ball_point(center, reach, p=np.inf, return_length=True))
            if not work.take("neighbors", count, _MAX_NEIGHBOR_VISITS):
                return None
            indices = ids[tree.query_ball_point(center, reach, p=np.inf)]
            overlap = np.all((lower[indices] <= high) & (upper[indices] >= low), axis=1)
            parts.append(indices[overlap & ~row_mask[indices]])
        found = np.sort(np.concatenate(parts))
        return found if len(found) <= _MAX_LOCAL_TRIANGLES else None


def _row_shape(context, labels, row, world_scale):
    members = row["members"]
    gaps = np.asarray(row["spacingWorld"], dtype=float)
    axis = np.asarray(row["axisWorld"], dtype=float)
    if (
        not 3 <= len(members) <= 64
        or gaps.shape != (len(members) - 1,)
        or not np.isfinite(gaps).all()
        or np.any(gaps <= 0)
        or axis.shape != (3,)
        or not np.isfinite(axis).all()
        or not np.isclose(np.linalg.norm(axis), 1.0)
    ):
        return None
    pitch = float(np.median(gaps))
    parts, widths, areas = [], [], []
    for ids, facts in members:
        ids = np.asarray(ids)
        extent = np.asarray(facts["extent"], dtype=float)
        major = np.asarray(facts["localAxesWorld"], dtype=float)[-1]
        area = float(facts["area"])
        if (
            ids.ndim != 1
            or ids.dtype.kind not in "iu"
            or not len(ids)
            or ids.min() < 0
            or ids.max() >= len(labels)
            or np.any(labels[ids] != row["parent"])
            or extent.shape != (3,)
            or np.any(extent <= 0.0)
            or not np.isfinite(extent).all()
            or major.shape != (3,)
            or not np.isfinite(major).all()
            or not np.isclose(np.linalg.norm(major), 1.0)
            or not np.isfinite(area)
            or area <= 0.0
        ):
            return None
        points = context.vertices[np.unique(context.faces[ids])]
        parts.append((ids, points, extent, major))
        widths.append(float(np.ptp(points @ axis) * world_scale))
        areas.append(area)
    row_ids = np.concatenate([part[0] for part in parts])
    if len(np.unique(row_ids)) != len(row_ids):
        return None
    extent = np.array([part[2] for part in parts])
    majors = np.array([part[-1] for part in parts])
    ranks = rankdata(np.round(gaps / pitch, 2))
    trend = 0.0 if np.ptp(ranks) == 0 else float(abs(np.corrcoef(np.arange(len(ranks)), ranks)[0, 1]))
    q10, q90 = np.quantile(gaps, [0.10, 0.90])
    evidence = {
        "memberCount": len(parts),
        "medianAspect": float(np.median(extent[:, 2] / extent[:, 1])),
        "medianWidthThickness": float(np.median(extent[:, 1] / extent[:, 0])),
        "medianAxialAlignment": float(np.median(abs(majors @ axis))),
        "medianRowOccupancy": float(np.median(widths) / pitch),
        "medianLengthPitch": float(np.median(extent[:, 2]) / pitch),
        "pitchQuantileRatio": float(q90 / q10),
        "pitchRankTrend": trend,
        "areaVariation": float(np.std(areas) / np.mean(areas)),
    }
    return parts, row_ids, pitch, evidence


def _native_end_joins(context, parts, row_mask):
    neighbors = context.neighbors()
    ends = []
    for ids, points, _, major in parts:
        other = neighbors[ids]
        outside = (other >= 0) & ~row_mask[other]
        where, edge = np.nonzero(outside)
        f = context.faces[ids[where]]
        a = context.vertices[f[np.arange(len(f)), edge]]
        b = context.vertices[f[np.arange(len(f)), (edge + 1) % 3]]
        along = points @ major
        length = np.linalg.norm(b - a, axis=1)
        end = ((a + b) @ major / 2.0 - along.min()) / np.ptp(along)
        at_end = (end <= 0.12) | (end >= 0.88)
        total = length.sum()
        ends.append(
            total > 0 and np.any(end <= 0.12) and np.any(end >= 0.88) and length[at_end].sum() / total >= 0.80
        )
    return float(np.mean(ends))


def _point_samples(triangles, points, major):
    a, b, c = triangles.transpose(1, 0, 2)
    weights = np.linalg.norm(np.cross(b - a, c - a), axis=1)
    cumulative = np.cumsum(weights)
    if cumulative[-1] <= 0.0:
        return None
    which = np.searchsorted(cumulative, (np.arange(_AREA_SAMPLES) + 0.5) * cumulative[-1] / _AREA_SAMPLES)
    uv = np.random.default_rng(1808).random((_AREA_SAMPLES, 2))
    uv = np.where(uv.sum(axis=1, keepdims=True) > 1.0, 1.0 - uv, uv)
    cloud = a[which] + uv[:, :1] * (b - a)[which] + uv[:, 1:] * (c - a)[which]
    axial = points @ major
    lo, hi = axial.min(), axial.max()
    if not hi > lo:
        return None
    axial = (axial - lo) / (hi - lo)
    poles = []
    for at_end in (axial <= 0.08, axial >= 0.92):
        end = points[at_end]
        if len(end) > _END_VERTICES:
            # Keep all tied end vertices on coarse models, and evenly sample
            # denser caps instead of only inspecting an arbitrary near vertex.
            order = np.argsort(end @ major, kind="stable")
            end = end[order[np.linspace(0, len(order) - 1, _END_VERTICES, dtype=int)]]
        poles.append(end)
    samples = np.vstack((cloud, *poles))
    return samples, len(poles[0]), (samples[:_AREA_SAMPLES] @ major - lo) / (hi - lo)


def _near_support(context, part, row_mask, world_scale, pitch, work):
    ids, points, extent, major = part
    limit = _NEAR_FRACTION * min(extent[0], pitch) / world_scale
    candidates = context.nearby_faces(points.min(axis=0) - limit, points.max(axis=0) + limit, row_mask, work)
    if candidates is None:
        return None
    if not len(candidates):
        return 0.0, 0, False, None
    sampled = _point_samples(context.vertices[context.faces[ids]], points, major)
    if sampled is None:
        return None
    samples, lower_pole_count, axial = sampled
    if not work.take("pairs", len(samples) * len(candidates), _MAX_DISTANCE_PAIRS):
        return None
    triangles = context.vertices[context.faces[candidates]]
    minimum = np.full(len(samples), np.inf)
    closest = np.zeros(len(samples), dtype=np.int32)
    for start in range(0, len(samples), 32):
        block = slice(start, start + 32)
        distance = _triangle_distance2(samples[block], triangles[None])
        nearest = distance.argmin(axis=1)
        minimum[block] = distance[np.arange(len(nearest)), nearest]
        closest[block] = candidates[nearest]
    near = minimum <= limit * limit
    area_hits = near[:_AREA_SAMPLES]
    contact_bins = np.count_nonzero(np.histogram(axial[area_hits], bins=np.linspace(0.0, 1.0, 9))[0])
    split = _AREA_SAMPLES + lower_pole_count
    both = bool(near[_AREA_SAMPLES:split].any() and near[split:].any())
    support = None
    if near.any():
        shell = context.support_shells()[closest[near]]
        values, count = np.unique(shell, return_counts=True)
        support = int(values[np.argmax(count)])
    return float(area_hits.mean()), int(contact_bins), both, support


def _assessment(name, reason, evidence):
    compact = {key: round(value, 4) if isinstance(value, float) else value for key, value in evidence.items()}
    return {"assessment": name, "reason": reason, "evidence": compact}


def _evaluate(context, labels, row, world_scale, work):
    evidence = {}
    members = row["members"]
    face_visits = sum(len(ids) for ids, _ in members)
    if not work.take("members", len(members), _MAX_MEMBERS) or not work.take(
        "row_faces", face_visits, _MAX_ROW_FACE_VISITS
    ):
        return _assessment("undetermined", "row_geometry_budget", evidence)
    shape = _row_shape(context, labels, row, world_scale)
    if shape is None:
        return _assessment("undetermined", "invalid_or_stale_row", evidence)
    parts, row_ids, pitch, evidence = shape
    evidence["wholeIndexedIslands"] = context.whole_islands(parts)
    row_mask = np.zeros(len(labels), dtype=bool)
    row_mask[row_ids] = True
    aspect = evidence["medianAspect"]
    alignment = evidence["medianAxialAlignment"]
    fill = evidence["medianRowOccupancy"]
    if alignment >= 0.90 and fill >= 0.84 and evidence["medianWidthThickness"] >= 4.0:
        end_joins = _native_end_joins(context, parts, row_mask)
        evidence["exactTwoEndJoinFraction"] = end_joins
        if end_joins >= 0.80:
            return _assessment("structural_continuation", "indexed_end_joints_in_an_axial_run", evidence)

    progressive = evidence["pitchQuantileRatio"] >= 1.25 and evidence["pitchRankTrend"] >= 0.80
    if alignment <= 0.25 and aspect >= 5.0 and progressive:
        return _assessment("independent_candidates", "progressively_spaced_transverse_members", evidence)
    parallel = alignment <= 0.25 and aspect >= 5.0 and 0.25 <= fill <= 0.75 and not progressive
    slender = alignment <= 0.25 and aspect >= 10.0 and evidence["medianLengthPitch"] >= 20.0 and fill >= 0.85
    compact = aspect <= 2.5 and 0.25 <= fill <= 0.84
    if not (parallel or slender or compact):
        return _assessment("undetermined", "overlapping_geometry", evidence)

    contacts = [_near_support(context, part, row_mask, world_scale, pitch, work) for part in parts]
    known = [report for report in contacts if report is not None]
    evidence["sampledMemberCount"] = len(known)
    if len(known) < 0.80 * len(parts):
        return _assessment("undetermined", "contact_budget_or_incomplete_support", evidence)
    area, bins, both, shells = zip(*known, strict=True)
    shell_votes = Counter(s for s in shells if s is not None)
    common = max(shell_votes.values(), default=0) / len(parts)
    two_ends = sum(both) / len(parts)
    near_area = float(np.median(area))
    coverage = float(np.median(bins)) / 8.0
    evidence.update(
        nearSupportArea=near_area,
        supportedLength=coverage,
        twoEndSupportFraction=two_ends,
        commonSupportFraction=common,
    )
    if parallel and common >= 0.80 and two_ends >= 0.80 and coverage >= 0.875 and near_area >= 0.23:
        return _assessment("common_support", "parallel_members_along_one_nearby_shell", evidence)
    missing_fraction = 1.0 - len(known) / len(parts)
    if slender and common + missing_fraction <= 0.65:
        return _assessment(
            "independent_candidates", "slender_overlapping_spans_with_distinct_support", evidence
        )
    if compact and two_ends + missing_fraction <= 0.25:
        return _assessment(
            "independent_candidates", "compact_spaced_members_without_end_attachment", evidence
        )
    return _assessment("undetermined", "overlapping_geometry", evidence)


def row_context(vertices, faces, labels, rows):
    """Evaluate raw propose_piece_rows rows as optional painting context.

    Keys are the existing row IDs. Assessments do not establish physical
    function, material, or permission to edit. Keep normal review available
    for every assessment, including abstentions and scenes over the budget.
    """
    rows = list(rows)
    if not rows:
        return {}
    vertices, faces, labels = np.asarray(vertices), np.asarray(faces), np.asarray(labels)
    if len(faces) > _MAX_FACES or len(vertices) > _MAX_VERTICES:
        return {row["rowId"]: _assessment("undetermined", "scene_budget", {}) for row in rows}
    if (
        vertices.ndim != 2
        or vertices.shape[1] != 3
        or not len(vertices)
        or vertices.dtype.kind not in "fiu"
        or not np.isfinite(vertices).all()
        or faces.ndim != 2
        or faces.shape[1] != 3
        or not len(faces)
        or faces.dtype.kind not in "iu"
        or faces.min() < 0
        or faces.max() >= len(vertices)
        or labels.shape != (len(faces),)
        or labels.dtype.kind not in "iu"
    ):
        raise ValueError("Expected finite native row geometry and one integer label per face")
    vertices = vertices.astype(float, copy=False)
    low, high = vertices.min(axis=0), vertices.max(axis=0)
    scale = float(np.max(high - low))
    if not scale > 0 or not np.isfinite(scale):
        return {row["rowId"]: _assessment("undetermined", "no_geometry_extent", {}) for row in rows}
    context = _Context((vertices - (low + (high - low) / 2.0)) / scale, faces)
    work = _Work()
    return {
        row["rowId"]: (
            _evaluate(context, labels, row, scale, work)
            if i < _MAX_ROWS
            else _assessment("undetermined", "row_budget", {})
        )
        for i, row in enumerate(rows)
    }
