"""Native white fusion must remain auditable when a named preview is present."""

import json
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from cym_fusion_peer import prepare_vote
from cym_scene import Scene


class FusionPeerTests(unittest.TestCase):
    def test_row_votes_exclude_spills_background_and_partial_matches(self):
        from cym_piece_row_review import _vote_agreement

        labels = np.array([9, 9, 2100000100, 17, 19, 19, 0, 19], dtype=np.uint32)
        sizes = dict(zip(*np.unique(labels, return_counts=True), strict=True))
        members = [(np.array(ids), {}) for ids in ([0, 1], [2, 3], [4, 5], [6])]
        evidence = _vote_agreement(members, labels, sizes)
        self.assertEqual(evidence, {"exactPieces": 1, "containedPieces": 2, "totalPieces": 4})

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "原生 vote"
        self.root.mkdir()
        self.mesh = self.root / "source.json"
        self.source = {
            "vertices": [[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0]],
            "faces": [[0, 1, 2], [2, 1, 3]],
            "labels": [51, 51],
        }
        self.mesh.write_text(json.dumps(self.source))
        self.native = self.root / "cym-native"
        self.native.touch()
        self.target = self.root / "output"
        self.issue = None
        self.invocations = []
        runner = patch("cym_native.subprocess.run", self.invoke)
        runner.start()
        self.addCleanup(runner.stop)

    def invoke(self, args, *, cwd, **options):
        _, operation, *flags = args
        self.invocations.append(operation)
        receipt = {"protocolVersion": 1}
        if operation == "--protocol":
            receipt["operations"] = ["fuse-white"] if self.issue != "old" else ["prepare-white"]
            receipt["capabilities"] = {"fuseWhite": self.issue != "old"}
        else:
            self.assertEqual(operation, "fuse-white")
            paths = dict(zip(flags[::2], flags[1::2], strict=True))
            src, out = Path(paths["--input"]), Path(paths["--out"])
            self.assertEqual(out.parent, Path(cwd))
            self.assertEqual({p.name for p in src.iterdir()}, {"v", "f", "labels"})
            self.assertEqual(np.fromfile(src / "labels", "<u4").tolist(), [1, 1])
            out.mkdir()
            for name in ("v", "f"):
                (out / name).write_bytes((src / name).read_bytes())
            if self.issue == "vertex":
                v = np.fromfile(src / "v", "<f4")
                v[0] += 0.00001
                v.tofile(out / "v")
            if self.issue == "order":
                f = np.fromfile(src / "f", "<u4")
                f.reshape(-1, 3)[::-1].tofile(out / "f")
            np.asarray([17, 61], dtype="<u4").tofile(out / "labels")
            if self.issue == "trailing":
                with (out / "labels").open("ab") as stream:
                    stream.write(b"x")
            counters = {
                "formatVersion": 1,
                "partitionMode": "q0",
                "inputLabel": 1,
                "inputVertexCount": 4,
                "inputFaceCount": 2,
                "regionCount": 2,
                "movedFaces": 2,
                "faceBytesPreserved": True,
                "vertexBytesPreserved": True,
                "parameters": {
                    "cutThreshold": 2,
                    "minRegionFaces": 0,
                    "dihedralDeg": 5,
                    "eyeSets": 0,
                    "mergePolicy": "standard",
                },
            }
            if self.issue == "changed":
                counters["parameters"]["eyeSets"] = 1
            if self.issue == "counts":
                counters["regionCount"] = 3
            if self.issue == "empty":
                counters["movedFaces"] = 0
            (out / "metrics.json").write_text(json.dumps(counters))
            receipt.update(
                operation=operation,
                formatVersion=1,
                partitionMode="q0",
                vertexCount=4,
                faceCount=2,
                regionCount=2,
            )
        return CompletedProcess(args, 0, json.dumps(receipt))

    def test_randomized_labels_are_replaced_only_in_private_input(self):
        peer = prepare_vote(self.native, self.mesh, self.target)
        self.assertEqual(self.invocations, ["--protocol", "fuse-white"])
        self.assertEqual(json.loads(self.mesh.read_bytes()), self.source)
        self.assertEqual([p.name for p in self.target.iterdir() if p.is_dir()], [])
        self.assertTrue((self.target / "metrics.json").is_file())
        prior = self.root / "named.json"
        prior.write_text(
            json.dumps(
                {"meshSha256": Scene(self.mesh).fingerprint, "names": {"1": "Shell"}, "labels": [1, 1]}
            )
        )
        scene = Scene(self.mesh, prior=prior, peer=peer)
        self.assertEqual(scene.peer.labels.tolist(), [17, 61])
        self.assertEqual(scene.regions.labels.tolist(), [1, 1])
        self.assertEqual(scene.base.tolist(), [51, 51])

    def test_untrusted_output_or_legacy_binary_never_yields_a_peer(self):
        for issue in ("old", "order", "vertex", "trailing", "changed", "counts", "empty"):
            with self.subTest(issue=issue):
                self.issue = issue
                dest = self.root / issue
                with self.assertRaises(RuntimeError):
                    prepare_vote(self.native, self.mesh, dest)
                self.assertFalse((dest / "preview.json").exists())

    def test_destination_is_fresh_and_existing_data_stays_untouched(self):
        self.target.mkdir()
        asset = self.target / "preview.json"
        asset.write_text("keep")
        with self.assertRaises(FileExistsError):
            prepare_vote(self.native, self.mesh, self.target)
        self.assertEqual(asset.read_text(), "keep")
        self.assertFalse(self.invocations)
