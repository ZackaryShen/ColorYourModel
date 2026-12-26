"""Advisory visible-face and native parent context on synthetic surfaces."""

import unittest

import numpy as np
from cym_surface_context import describe_surface_context
from scipy.spatial.transform import Rotation
from test_cym_fascia_geometry import _fascia, _subdivide
from test_cym_staggered_pieces import _controls


def _box_front(extents):
    v, f, labels = _controls([[0, 0, 0]], extents)
    return v, f, labels, np.array([0, 1], dtype=np.uint32)


def _bezeled_skin():
    corners = np.array([[-1, -1], [1, -1], [1, 1], [-1, 1]], dtype=float)
    vertices = np.vstack(
        (
            np.c_[corners * [2.0, 0.30], np.full(4, 0.07)],
            np.c_[corners * [2.055, 0.34], np.zeros(4)],
        )
    )
    faces = [[0, 1, 2], [0, 2, 3]]
    for i in range(len(corners)):
        j = (i + 1) % len(corners)
        faces.extend(([j, i, i + 4], [j, i + 4, j + 4]))
    triangles = np.asarray(faces, dtype=np.uint32)
    return vertices, triangles, np.full(len(faces), 7, dtype=np.uint32), np.array([0, 1])


class SurfaceContextTests(unittest.TestCase):
    def _context(self, mesh, view=(0, 0, 1)):
        v, f, labels, selected = mesh
        return describe_surface_context(v, f, labels, parent=7, native=selected, normal=view)

    def test_peripheral_remainder_differs_from_an_equally_broad_reverse_face(self):
        edged = self._context(_bezeled_skin())
        case = self._context(_box_front([4.0, 0.60, 0.08]))
        front, paired = edged["projection"], case["projection"]
        self.assertGreater(front["candidateOwnedFrontFraction"], 0.8)
        self.assertEqual(front["peripheralShareOfFrontRemainder"], 1.0)
        self.assertEqual(front["oppositeFacingRemainderCoverageOfCandidate"], 0.0)
        self.assertGreater(paired["candidateOwnedFrontFraction"], 0.98)
        self.assertGreater(paired["oppositeFacingRemainderCoverageOfCandidate"], 0.98)
        self.assertIsNone(paired["peripheralShareOfFrontRemainder"])

    def test_thin_visible_surfaces_can_have_repeated_planes_and_undersampled_projection(self):
        context = self._context(_box_front([8.0, 0.16, 0.9]))
        self.assertAlmostEqual(context["footprint"]["widthToLength"], 0.02)
        self.assertEqual(context["projection"]["status"], "undersampled")
        self.assertGreater(context["projection"]["candidateOwnedFrontFraction"], 0.98)
        (peer,) = context["similarPlanarPeers"]
        self.assertEqual(peer["faceCount"], 2)
        self.assertAlmostEqual(peer["normalAgreement"], -1.0)

    def test_optional_discovery_prefilter_skips_ordinary_strips_and_bent_faces(self):
        v, f, labels, strip = _box_front([8.0, 0.16, 0.90])
        edged = np.r_[strip, [4, 5]]
        for native in (strip, edged):
            evidence = describe_surface_context(
                v, f, labels, parent=7, native=native, normal=[0, 0, 1], require_compact_planar=True
            )
            self.assertEqual(evidence, {"status": "not_compact_planar"})
        self.assertEqual(self._context((v, f, labels, strip))["status"], "ok")

    def test_hidden_patch_can_cover_the_footprint_without_owning_the_front(self):
        data = self._context(_box_front([4.0, 0.6, 0.5]), view=(0, 0, -1))
        self.assertGreater(data["projection"]["candidateFootprintFraction"], 0.98)
        self.assertEqual(data["projection"]["candidateOwnedFrontFraction"], 0.0)
        self.assertEqual(data["projection"]["candidateUnoccludedInParentFraction"], 0.0)

    def test_rotation_rescaling_and_shared_edge_subdivision_preserve_context(self):
        v, f, fascia = _fascia()
        chosen = np.flatnonzero(fascia == 2)
        normal = np.cross(v[f[chosen[0], 1]] - v[f[chosen[0], 0]], v[f[chosen[0], 2]] - v[f[chosen[0], 0]])
        n = normal / np.linalg.norm(normal)
        original = n.copy()
        labels = np.full(len(f), 7, dtype=np.uint32)
        base = self._context((v, f, labels, chosen), view=n)
        rotation = Rotation.from_rotvec([0.63, -0.9, 0.33])
        dense_v, dense_f, dense_l = _subdivide(rotation.apply(v) * 2.4 + [2, -3.5, 7], f, labels)
        dense_selected = (4 * chosen[:, None] + np.arange(4)).ravel()
        dense = self._context((dense_v, dense_f, dense_l, dense_selected), view=rotation.apply(n))
        for key in (
            "widthToLength",
            "majorSpanRelativeToParent",
            "minorSpanRelativeToParent",
            "areaRelativeToParent",
        ):
            self.assertAlmostEqual(base["footprint"][key], dense["footprint"][key])
        for key in ("candidateOwnedFrontFraction", "oppositeFacingRemainderCoverageOfCandidate"):
            self.assertAlmostEqual(base["projection"][key], dense["projection"][key], delta=0.025)
        np.testing.assert_array_equal(n, original)

    def test_context_stays_within_selected_parent_and_respects_native_budget(self):
        v, f, labels, native = _box_front((2, 1, 0.3))
        extra = np.broadcast_to(f[:1], (36_001, 3))
        f = np.vstack([f, extra])
        labels = np.r_[labels, np.full(len(extra), 8, dtype=np.uint32)]
        self.assertEqual(self._context((v, f, labels, native))["status"], "ok")
        self.assertEqual(
            describe_surface_context(v, f, labels, parent=8, native=[30], normal=[0, 0, 1]),
            {"status": "parent_face_budget"},
        )
        with self.assertRaisesRegex(ValueError, "inside one positive parent"):
            self._context((v, f, labels, np.array([0, 30])))
