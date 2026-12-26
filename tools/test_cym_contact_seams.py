"""Check physical seam hypotheses on watertight and interrupted native fixtures."""

import unittest
from types import SimpleNamespace

import numpy as np
from cym_contact_seams import propose_contact_seam
from scipy.spatial.transform import Rotation


def cylinder(grooves=True, interrupted=False):
    levels = np.array([-3, -1.2, -1, -0.8, -0.6, 0.6, 0.8, 1, 1.2, 3])
    z = np.unique(np.round(np.r_[levels, np.linspace(-3, 3, 81)], 9))
    profile = (
        [1.4, 1.4, 1.02, 1.02, 1.25, 1.25, 1.02, 1.02, 1.4, 1.4]
        if grooves
        else np.full(len(levels), 1.4)
    )
    radius = np.interp(z, levels, profile)
    count = 48
    angles = np.arange(count) * (2 * np.pi / count)
    response = (
        np.clip(4 * (np.cos(angles) + 0.2), 0, 1) if interrupted else np.ones(count)
    )
    radius = 1.4 + (radius[:, None] - 1.4) * response[None, :]
    vertices = np.stack(
        (
            radius * np.cos(angles),
            radius * np.sin(angles),
            np.broadcast_to(z[:, None], radius.shape),
        ),
        axis=-1,
    ).reshape(-1, 3)
    a = np.arange(len(vertices) - count)
    b = a // count * count + (a + 1) % count
    sides = np.r_[
        np.stack((a, b, a + count), axis=1), np.stack((b, b + count, a + count), axis=1)
    ]
    lo = np.arange(count)
    hi = (lo + 1) % count
    k = len(vertices) - count
    caps = np.r_[
        np.stack((hi, lo, np.repeat(len(vertices), count)), axis=1),
        np.stack((k + lo, k + hi, np.repeat(len(vertices) + 1, count)), axis=1),
    ]
    return np.r_[vertices, [[0, 0, -3], [0, 0, 3]]], np.r_[sides, caps].astype(
        np.uint32
    )


def scene(vertices, faces):
    return SimpleNamespace(
        v=vertices,
        f=faces,
        revision=0,
        regions=SimpleNamespace(labels=np.ones(len(faces), np.uint32)),
    )


def observations(vertices, faces):
    centers = vertices[faces].mean(axis=1)
    return [
        {
            "positive": [
                int(np.argmin(np.linalg.norm(centers - [1.25 * sign, 0, 0], axis=1)))
            ],
            "negative": [
                int(
                    np.argmin(np.linalg.norm(centers - [1.4 * sign, 0, height], axis=1))
                )
                for height in (-1.9, 1.9)
            ],
        }
        for sign in (-1, 1)
    ]


class ContactSeamTests(unittest.TestCase):
    def setUp(self):
        self.vertices, self.faces = cylinder()
        self.scene = scene(self.vertices, self.faces)
        self.views = observations(self.vertices, self.faces)

    def test_closed_concave_pair_preserves_native_faces_and_scene(self):
        before = self.scene.regions.labels.copy()
        selected, details = propose_contact_seam(self.scene, self.views, parents=[1])
        self.assertEqual(details["status"], "ready")
        self.assertEqual(selected.dtype, np.uint32)
        self.assertTrue(np.all(selected[1:] > selected[:-1]))
        self.assertEqual(len(details["boundaries"]), 2)
        self.assertTrue(
            all(loop["concaveLengthFraction"] > 0.95 for loop in details["boundaries"])
        )
        self.assertEqual(len({loop["edgeSha256"] for loop in details["boundaries"]}), 2)
        self.assertGreater(details["stableAreaIoU"], 0.8)
        self.assertEqual(details["sourceLabels"], {1: len(selected)})
        for item in self.views:
            self.assertIn(item["positive"][0], selected)
            self.assertFalse(np.intersect1d(item["negative"], selected).size)
        np.testing.assert_array_equal(self.scene.regions.labels, before)

    def test_rotation_units_and_permuted_faces_keep_the_same_strip(self):
        original, _ = propose_contact_seam(self.scene, self.views, parents=[1])
        self.assertGreater(len(original), 0)
        rng = np.random.default_rng(7)
        face_order = rng.permutation(len(self.faces))
        vertex_order = rng.permutation(len(self.vertices))
        face_inverse, vertex_inverse = np.argsort(face_order), np.argsort(vertex_order)
        views = [
            {key: face_inverse[ids].tolist() for key, ids in record.items()}
            for record in self.views
        ]
        rotation = Rotation.from_rotvec([0.8, -0.4, 1.0]).as_matrix()
        for scale in (0.001, 1000.0):
            with self.subTest(scale=scale):
                rotated = scene(
                    self.vertices[vertex_order] @ rotation.T * scale,
                    vertex_inverse[self.faces[face_order]].astype(np.uint32),
                )
                picked, details = propose_contact_seam(rotated, views, parents=[1])
                self.assertEqual(details["status"], "ready")
                recovered = face_order[picked]
                iou = len(np.intersect1d(original, recovered)) / len(
                    np.union1d(original, recovered)
                )
                self.assertGreater(iou, 0.995)

    def test_smooth_and_interrupted_grooves_cannot_become_a_closed_seam_by_cutting(
        self,
    ):
        for at, interrupted in ((False, False), (True, True)):
            with self.subTest(grooves=at, interrupted=interrupted):
                vertices, faces = cylinder(grooves=at, interrupted=interrupted)
                result, details = propose_contact_seam(
                    scene(vertices, faces), observations(vertices, faces), parents=[1]
                )
                self.assertEqual(len(result), 0)
                self.assertEqual(details["status"], "rejected")

    def test_unverified_empty_or_overlapping_seed_records_are_refused(self):
        recording = self.views[0]
        malformed = [
            self.views[:1],
            [recording, recording],
            [recording, {"positive": [], "negative": self.views[1]["negative"]}],
            [
                recording,
                {
                    "positive": self.views[1]["positive"],
                    "negative": recording["positive"],
                },
            ],
        ]
        for records in malformed:
            with self.subTest(records=records):
                result, details = propose_contact_seam(self.scene, records, parents=[1])
                self.assertEqual(len(result), 0)
                self.assertEqual(details["status"], "rejected")

    def test_positive_seeds_on_disconnected_shells_are_not_joined(self):
        duplicate = self.vertices + [5, 0, 0]
        faces = np.r_[self.faces, self.faces + len(self.vertices)].astype(np.uint32)
        joined = scene(np.r_[self.vertices, duplicate], faces)
        second = {
            key: (np.array(ids) + len(self.faces)).tolist()
            for key, ids in self.views[1].items()
        }
        result, details = propose_contact_seam(
            joined, [self.views[0], second], parents=[1]
        )
        self.assertEqual(len(result), 0)
        self.assertEqual(details["reason"], "disconnected_positive_seeds")

    def test_open_native_skin_does_not_count_as_a_closed_selection(self):
        x, y, z = self.vertices[self.faces].mean(axis=1).T
        faces = self.faces[~((abs(x) < 0.2) & (y > 1.1) & (abs(z) < 0.4))]
        self.assertLess(len(faces), len(self.faces))
        result, details = propose_contact_seam(
            scene(self.vertices, faces), observations(self.vertices, faces), parents=[1]
        )
        self.assertEqual(len(result), 0)
        self.assertEqual(details["reason"], "open_or_disconnected_selection")

    def test_forbidden_parent_spill_does_not_clip_a_physical_candidate(self):
        original, _ = propose_contact_seam(self.scene, self.views, parents=[1])
        anchors = [index for row in self.views for index in row["positive"]]
        extra = np.setdiff1d(original, anchors)[::19]
        self.assertGreater(len(extra), 0)
        self.scene.regions.labels[extra] = 2
        result, details = propose_contact_seam(self.scene, self.views, parents=[1])
        self.assertEqual(len(result), 0)
        self.assertEqual(details["reason"], "crosses_unapproved_parent")
        self.assertEqual(details["outsideFaces"], len(extra))
        approved, details = propose_contact_seam(self.scene, self.views, parents=[1, 2])
        self.assertEqual(details["status"], "ready")
        np.testing.assert_array_equal(approved, original)


if __name__ == "__main__":
    unittest.main()
