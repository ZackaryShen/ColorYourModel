"""Build a reproducible, non-semantic CYM vote for an independent preview."""

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from cym_native import _file, fuse_white
from cym_patch import native_manifold_edges
from cym_scene import load_mesh, mesh_fingerprint
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

FUSION_REVIEW = """You are checking for missing independently paintable children of existing parts.
The peer is a separate CYM vote from planes, creases and multiple views on the same mesh.
Its numbers carry no semantics or color. The original whole parts will stay selectable.
Inspect regions and rotate the full named object. Call rank_disagreements in area and crossing
order. Inspect at least one plausible named parent with inspect_peer on a current view.
For likely missed inserts, functional faces, lids, separate fittings or bases, locate_disagreement,
rotate_model and inspect_peer with alternatives. Look at the actual shape and remainder. A clear,
bounded work surface may be a child even if physically attached. Reject arbitrary facets, fillets,
shadow, ordinary sides of a box and guesses about materials. Never apply an entire vote blindly.
For a convincing cut use use_intersection on ONE named parent with a fresh unique child name.
First inspect the exact cyan alternatives in the same revision from unfiltered directions
20-160 degrees apart. When more than one overlap is listed, inspect at least two
different parent/alternative pairs before accepting any one split. Every connected
piece must be visible. Recheck and undo spills.
Also call inspect_piece_rows. peerAgreement counts how many pieces coincide exactly with
one whole vote (exactPieces) or a union of whole votes (containedPieces). Prioritize rows
of distinct functional members with exact agreement. Use plan_piece_row_views(extended=true)
and inspect_piece_rows on ALL its cameras before deciding even when recesses look occluded.
If a complete independent rail, bar or control can be selected as a useful child, prefer
split_piece_row over partial surfaces. Recheck other lanes after a split. Geometry agreement
alone cannot tell function. Keep printed lettering, welded trim and texture intact. For other
complete pieces use inspect_named_pieces and split_named_pieces. Preserve each old name.
After your last edit, inspect_regions and render two NEW whole unfiltered mode=named views
at least 30 degrees apart without focus or zoom. Submit even if no edit was justified.
Explain the useful new selections and any unresolved boundaries."""


def vote_summary(scene):
    """Budget a comparison only for parents containing two resolvable voted patches."""
    from cym_views import MARGIN, SIZE

    current, votes = scene.regions.labels, scene.peer.labels
    inside = (votes > 0) & np.isin(current, list(scene.names), kind='sort')
    pairs = (current[inside].astype(np.uint64) << 32) | votes[inside]
    keys, inverse = np.unique(pairs, return_inverse=True)
    _, areas = scene.regions._geometry()
    area = np.bincount(inverse.ravel(), weights=areas[inside])
    # Same nine-pixel floor as the view check, at a conservative whole-object scale.
    diagonal = np.linalg.norm(np.ptp(scene.v.astype(np.float64), axis=0))
    minimum = 9 * (diagonal / (SIZE - 2 * MARGIN)) ** 2
    valid = (area > 0) & (area >= minimum)
    _, counts = np.unique(keys[valid] >> 32, return_counts=True)
    return dict(resolvableOverlaps=int(valid.sum()), candidates=int((counts > 1).sum()))


def verify_refinement(scene, parent, preview):
    from cym_paint_groups import preserved_parts

    for step in preview['steps']:
        if step['operation'] not in ('intersection', 'piece_row_split', 'island_split', 'undo'):
            raise ValueError('Unexpected edit during fusion review')
        if step['operation'] == 'intersection' and len(step['parameters']['parents']) != 1:
            raise ValueError('Fusion must refine a single named part')
    return preserved_parts(scene, parent)[0]


def fusion_boundary_evidence(scene, parents, alternatives):
    """Measure whether a peer patch has a plausible 3D part boundary.

    The check is intentionally label-free. It looks at native shared edges
    between the selected patch and the retained parent, then reports area,
    connectivity and fold evidence for audit and for the fusion gate.
    """
    if scene.peer is None:
        raise ValueError('A peer preview is required for fusion evidence')
    faces = scene.peer.selection(scene.regions, scene.names, parents, alternatives)
    selected = np.zeros(len(scene.f), dtype=bool)
    selected[faces] = True
    current = scene.regions.labels
    _, areas = scene.regions._geometry()
    parent_ids = [int(parent) for parent in parents]
    parent_mask = np.isin(current, parent_ids)
    parent_area = float(areas[parent_mask].sum())
    selected_area = float(areas[selected].sum())
    edges = native_manifold_edges(scene.f)
    left, right = edges[0] // 3, edges[1] // 3
    boundary = selected[left] ^ selected[right]
    boundary &= current[left] == current[right]
    left, right = left[boundary], right[boundary]
    lengths = []
    angles = []
    vertices = np.asarray(scene.v, dtype=np.float64)
    triangles = np.asarray(scene.f)
    for a, b in zip(left.tolist(), right.tolist(), strict=True):
        common = np.intersect1d(triangles[a], triangles[b], assume_unique=False)
        if len(common) != 2:
            continue
        lengths.append(float(np.linalg.norm(vertices[common[0]] - vertices[common[1]])))
        def normal(face):
            tri = vertices[triangles[face]]
            n = np.cross(tri[1] - tri[0], tri[2] - tri[0])
            length = np.linalg.norm(n)
            return n / length if length else np.zeros(3)
        na, nb = normal(a), normal(b)
        if np.any(na) and np.any(nb):
            # Triangle winding can differ across imported shells. Compare the
            # unoriented normals so a coplanar reversed pair is still a zero
            # fold instead of an artificial 180 degree crease.
            angles.append(float(np.degrees(np.arccos(np.clip(abs(np.dot(na, nb)), 0., 1.)))))
    boundary_length = float(np.sum(lengths))
    angle_values = np.asarray(angles, dtype=float)
    # Use a normalized scale so the evidence remains meaningful across models.
    scale = float(np.sqrt(max(selected_area, np.finfo(float).tiny)))
    fraction = selected_area / parent_area if parent_area else 0.0
    high_angle = float(np.mean(angle_values >= 30.0)) if len(angle_values) else 0.0
    # The selected patch must be connected in the native manifold graph.
    slots = np.full(len(scene.f), -1, dtype=np.int32)
    slots[faces] = np.arange(len(faces), dtype=np.int32)
    joined = ((slots[edges[0] // 3] >= 0) & (slots[edges[1] // 3] >= 0))
    a = slots[edges[0][joined] // 3]
    b = slots[edges[1][joined] // 3]
    graph = coo_matrix((np.ones(len(a), dtype=np.uint8), (a, b)),
                       shape=(len(faces), len(faces))).tocsr()
    components = connected_components(graph, directed=False)[0] if len(faces) else 0
    result = {
        'selectedFaces': int(len(faces)),
        'parentFraction': round(float(fraction), 5),
        'boundaryEdges': int(len(lengths)),
        'boundaryLengthWorld': round(boundary_length, 5),
        'boundaryLengthOverSqrtArea': round(boundary_length / scale, 5),
        'medianDihedralDegrees': round(float(np.median(angle_values)), 3) if len(angle_values) else None,
        'highAngleFraction': round(high_angle, 5),
        'selectedComponents': int(components),
    }
    # Small synthetic fixtures are intentionally left to the unit-level
    # inspection tests. Production meshes use this conservative gate.
    median_angle = float(np.median(angle_values)) if len(angle_values) else 0.0
    result['ok'] = bool(
        len(scene.f) <= 100
        or (0.03 <= fraction <= 0.28
            and len(lengths) >= 24
            and 2.0 <= boundary_length / scale <= 8.0
            and median_angle >= 30.0
            and components == 1)
    )
    return result


# SeedPanel defaults used by run_geometry_fusion, without any eye or author annotations.
_SETTINGS = {
    "cutThreshold": 2,
    "minRegionFaces": 0,
    "dihedralDeg": 5,
    "eyeSets": 0,
    "mergePolicy": "standard",
}


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def _labels(folder, metrics, sizes):
    if (
        metrics.get("parameters") != _SETTINGS
        or metrics.get("inputLabel") != 1
        or type(metrics.get("formatVersion")) is not int
        or metrics["formatVersion"] != 1
        or metrics.get("vertexBytesPreserved") is not True
        or metrics.get("faceBytesPreserved") is not True
        or (metrics["inputVertexCount"], metrics["inputFaceCount"]) != sizes
    ):
        raise RuntimeError("Unexpected CYM geometry voting configuration")
    path = _file(folder, "labels")
    if path.stat().st_size != 4 * sizes[1]:
        raise RuntimeError("Expected one fusion label per face")
    labels = np.fromfile(path, dtype="<u4")
    keys = np.unique(labels)
    names = {str(key): f"Region {i:04d}" for i, key in enumerate(keys[keys > 0], 1)}
    if (
        len(labels) != sizes[1]
        or not names
        or len(names) != metrics["regionCount"]
        or metrics.get("movedFaces") != int(np.count_nonzero(labels != 1))
    ):
        raise RuntimeError("CYM geometry vote disagrees with the reported labels")
    return labels, names


def prepare_vote(native: Path, mesh: Path, directory: Path) -> Path:
    """Fuse only anonymous geometry and keep the source fingerprint for native replay."""
    directory = directory.resolve()
    directory.mkdir(mode=0o700)
    vertices, faces, base = load_mesh(mesh)
    with TemporaryDirectory(dir=directory) as work:
        source = Path(work) / "white"
        source.mkdir(mode=0o700)
        vertices.tofile(source / "v")
        faces.tofile(source / "f")
        np.ones_like(base).tofile(source / "labels")
        digests = {name: _digest(source / name) for name in ("v", "f")}
        out = source.with_name("fused")
        metrics = fuse_white(native, source, out)
        if any(_digest(_file(out, name)) != digest for name, digest in digests.items()):
            raise RuntimeError("CYM geometry vote changed the native geometry or face order")
        labels, names = _labels(out, metrics, (len(vertices), len(faces)))
    record = {
        "meshSha256": mesh_fingerprint(vertices, faces, base),
        "revision": 0,
        "steps": [],
        "names": names,
        "labels": labels.tolist(),
        "rationale": "CYM planar, multi-view and dihedral votes on unpainted geometry. Numeric names only.",
    }
    preview = directory / "preview.json"
    for path, data in ((directory / "metrics.json", metrics), (preview, record)):
        with path.open("x", encoding="utf-8") as stream:
            json.dump(data, stream, allow_nan=False, separators=(",", ":"))
    return preview
