import unittest

import numpy as np
from cym_floor_geometry import floor_candidates_for_mesh, propose_floor_candidates
from cym_panel_geometry import _mesh, propose_panel_candidates
from scipy.spatial.transform import Rotation


def _vessel(*, solid=False, bevel=False, feet=False, open_bottom=False, height=3.2, recess=False):
    sides = 18
    angles = np.arange(sides) * (2 * np.pi / sides)
    circle = np.column_stack((np.cos(angles), np.sin(angles)))
    vertices, faces, outer_floor, inner_floor, feet_faces = [], [], [], [], []
    radius, wall, thickness = 0.57, 0.067, 0.095

    def ring(size, level):
        indices = np.arange(len(vertices), len(vertices) + sides)
        vertices.extend(np.column_stack((circle * size, np.full(sides, level))))
        return indices

    def bridge(lower, upper, inward=False):
        step = np.arange(sides)
        nxt = (step + 1) % sides
        strip = np.stack(
            (lower[step], lower[nxt], upper[nxt], lower[step], upper[nxt], upper[step]), axis=1
        ).reshape(-1, 3)
        faces.extend(strip[:, [0, 2, 1]] if inward else strip)

    def disk(rim, size, level, outside=False):
        middle = ring(size * 0.56, level)
        center = len(vertices)
        vertices.append([0.0, 0.0, level])
        group = outer_floor if outside else inner_floor
        for i in range(sides):
            j = (i + 1) % sides
            annulus = ((middle[i], rim[i], rim[j]), (middle[i], rim[j], middle[j]))
            for step, triangle in enumerate(annulus):
                if outside and feet and i % 6 == 0 and step == 0:
                    foot = len(vertices)
                    tip = np.asarray(vertices)[list(triangle)].mean(axis=0)
                    tip[2] -= 0.085 * height
                    vertices.append(tip)
                    for a, b in zip(triangle, np.roll(triangle, -1)):
                        feet_faces.append(len(faces))
                        faces.append((b, a, foot))
                else:
                    group.append(len(faces))
                    faces.append(tuple(reversed(triangle)) if outside else triangle)
            group.append(len(faces))
            fan = (center, middle[i], middle[j])
            faces.append(tuple(reversed(fan)) if outside else fan)

    lower = ring(radius * (0.87 if bevel else 1), 0.0)
    upper = ring(radius, height)
    if bevel:
        shoulder = ring(radius, 0.045 * height)
        bridge(lower, shoulder)
        bridge(shoulder, upper)
    else:
        bridge(lower, upper)
    if recess:
        ledge = ring(radius - 0.025, 0.0)
        bridge(ledge, lower)
        lower = ring(radius - 0.025, 0.027)
        bridge(ledge, lower, inward=True)
    if not open_bottom:
        disk(lower, radius * (0.87 if bevel else 1), 0.027 if recess else 0.0, outside=True)
    if solid:
        disk(upper, radius, height)
    else:
        inner_low = ring(radius - wall, 0.0 if open_bottom else thickness)
        inner_high = ring(radius - wall, height)
        bridge(inner_low, inner_high, inward=True)
        bridge(upper, inner_high)
        if not open_bottom:
            disk(inner_low, radius - wall, thickness)
    return (
        np.asarray(vertices),
        np.asarray(faces, dtype=np.uint32),
        np.asarray(outer_floor + inner_floor),
        np.asarray(inner_floor),
        feet_faces,
    )


class FloorGeometryTests(unittest.TestCase):
    def test_floor_role_needs_a_recess_and_separated_external_bands(self):
        for recess, levels, allowed in [
            (True, [0.5, 2.2], True),
            (False, [0.5, 2.2], False),
            (True, [0.5], False),
            (True, [0.5, 0.58], False),
        ]:
            with self.subTest(recess=recess, levels=levels):
                v, f, expected, _, _ = _vessel(recess=recess)
                labels = np.ones(len(f), np.uint32)
                for key, z in enumerate(levels, 2):
                    points = v[:36].copy()
                    points[:, :2] *= 1.04
                    points[:, 2] = z + 0.16 * (points[:, 2] > 0)
                    f = np.vstack((f, f[:36] + len(v)))
                    v = np.vstack((v, points))
                    labels = np.r_[labels, np.full(36, key, np.uint32)]
                v = Rotation.from_rotvec([0.45, 0.7, -0.91]).apply(v) * 3.8 + 30
                for scope in [1, None]:
                    answers, _ = propose_panel_candidates(v, f, labels, parent=scope)
                    matches = [(i, d) for i, d in answers if d["method"] == "matched_floor_pair"]
                    self.assertEqual(len(matches), int(allowed))
                    if allowed:
                        ids, facts = matches[0]
                        self.assertEqual(facts["surroundingBands"], 2)
                        np.testing.assert_array_equal(ids, expected)
                        self.assertTrue(np.all(labels[ids] == 1))

    def test_narrow_cup_and_arbitrary_rotation(self):
        v, f, expected, _, _ = _vessel()
        labels = np.full(len(f), 7, dtype=np.uint32)
        rotations = (Rotation.identity(), Rotation.from_euler("xyz", [47, -61, 32], degrees=True))
        for rotation in rotations:
            with self.subTest(rotation=rotation.as_euler("xyz")):
                transformed = rotation.apply(v) + [0.22, -0.39, 0.52]
                found, stats = propose_floor_candidates(transformed, f, labels, parent=7)
                self.assertEqual(stats["candidates"], 1)
                ids, facts = found[0]
                np.testing.assert_array_equal(ids, expected)
                np.testing.assert_allclose(facts["normalWorld"], rotation.apply([0, 0, -1]), atol=0.035)
                self.assertEqual(facts["method"], "matched_floor_pair")
                self.assertEqual(facts["family"], "floor_pair")
                self.assertEqual(facts["parent"], 7)
                self.assertTrue(0 < facts["areaFraction"] < 1)

    def test_native_welded_feet_stay_outside_the_floor(self):
        v, f, floor, _, feet = _vessel(feet=True)
        v = Rotation.from_euler("xyz", [32, 17, 48], degrees=True).apply(v)
        labels = np.ones(len(f), dtype=np.uint32)
        found, stats = propose_floor_candidates(v, f, labels, parent=1)
        self.assertEqual(stats["candidates"], 1)
        np.testing.assert_array_equal(found[0][0], floor)
        self.assertFalse(np.intersect1d(found[0][0], feet).size)

    def test_solid_beveled_thin_and_open_shapes_have_no_double_floor(self):
        for kwargs in (
            {"solid": True},
            {"solid": True, "bevel": True},
            {"solid": True, "height": 0.14},
            {"open_bottom": True},
        ):
            with self.subTest(kwargs=kwargs):
                v, f, _, _, _ = _vessel(**kwargs)
                labels = np.ones(len(f), dtype=np.uint32)
                self.assertEqual(propose_floor_candidates(v, f, labels, parent=1)[0], [])

    def test_existing_cut_is_respected(self):
        v, f, _, inner_floor, _ = _vessel()
        labels = np.full(len(f), 7, dtype=np.uint32)
        labels[inner_floor] = 9
        self.assertEqual(propose_floor_candidates(v, f, labels, parent=7)[0], [])
        self.assertEqual(propose_floor_candidates(v, f, labels, parent=9)[0], [])

    def test_face_vertex_and_unit_invariance(self):
        v, f, expected, _, _ = _vessel(feet=True)
        rng = np.random.default_rng(3172)
        vertex_order = rng.permutation(len(v))
        face_order = rng.permutation(len(f))
        inverse = np.argsort(vertex_order)
        mapped = inverse[f[face_order]]
        labels = np.ones(len(f), dtype=np.uint32)
        for scale in (0.001, 1.0, 1000.0):
            with self.subTest(scale=scale):
                points = Rotation.from_euler("xyz", [18, -40, 75], degrees=True).apply(v[vertex_order])
                found, stats = propose_floor_candidates(
                    (points * scale).astype(np.float32), mapped, labels, parent=1
                )
                self.assertEqual(stats["candidates"], 1)
                np.testing.assert_array_equal(np.sort(face_order[found[0][0]]), expected)

    def test_panel_local_indices_match_standalone_after_reordering(self):
        v, f, expected, _, _ = _vessel(feet=True)
        v = np.vstack((v, [[2.0, 0.0, 0.0], [3.0, 0.0, 0.0], [3.0, 1.0, 0.0]]))
        f = np.vstack((f, np.arange(len(v) - 3, len(v))))
        labels = np.full(len(f), 7, dtype=np.uint32)
        labels[-1] = 9
        rng = np.random.default_rng(240)
        order = rng.permutation(len(f))
        faces, labels = f[order], labels[order]
        parent_ids = np.flatnonzero(labels == 7)
        panel_mesh = _mesh(v, faces, parent_ids)
        direct, stats = propose_floor_candidates(v, faces, labels, parent=7)
        local = floor_candidates_for_mesh(panel_mesh, parent=7)
        self.assertEqual(stats["candidates"], 1)
        self.assertEqual(len(local), len(direct))
        np.testing.assert_array_equal(parent_ids[local[0][0]], direct[0][0])
        np.testing.assert_array_equal(np.sort(order[direct[0][0]]), expected)
        self.assertEqual(local[0][1], direct[0][1])

    def test_nonmanifold_rim_and_nearly_flat_solid_are_rejected(self):
        v, f, _, _, _ = _vessel()
        f = np.vstack((f, [1, 0, len(v)]))
        v = np.vstack((v, [0.0, 0.0, -0.13]))
        self.assertEqual(propose_floor_candidates(v, f, np.ones(len(f), np.uint32), parent=1)[0], [])

        v, f, _, _, _ = _vessel(solid=True, height=1.0e-8)
        self.assertEqual(propose_floor_candidates(v, f, np.ones(len(f), np.uint32), parent=1)[0], [])

    def test_thin_nested_frusta_do_not_pair_floors_across_components(self):
        v, f, _, _, _ = _vessel(solid=True, height=1.2)
        v[:, :2] *= 0.71 + 0.26 * v[:, 2:3] / 1.2
        inside = v * [0.86, 0.86, 0.90] + [0.0, 0.0, 0.037]
        vertices = np.vstack((v, inside))
        faces = np.vstack((f, f[:, [0, 2, 1]] + len(v)))
        labels = np.ones(len(faces), dtype=np.uint32)
        self.assertEqual(propose_floor_candidates(vertices, faces, labels, parent=1)[0], [])


if __name__ == "__main__":
    unittest.main()
