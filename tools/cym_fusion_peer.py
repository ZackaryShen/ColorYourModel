"""Build a reproducible, non-semantic CYM vote for an independent preview."""

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from cym_native import _file, fuse_white
from cym_scene import load_mesh, mesh_fingerprint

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
20-160 degrees apart. Every connected piece must be visible. Recheck and undo spills.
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
