"""Build a reproducible, non-semantic CYM vote for an independent preview."""

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from cym_native import _file, fuse_white
from cym_scene import load_mesh, mesh_fingerprint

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
