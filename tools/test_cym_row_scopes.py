"""Attested native row preferences across undo, later edits and remapped labels."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from cym_paint_groups import preserved_parts
from cym_piece_row_review import accept_piece_row, inspect_piece_rows
from cym_receipts import current_call
from cym_row_scopes import preferred_row_scopes, remember_accepted_row
from cym_scene import Scene, mesh_fingerprint
from test_cym_piece_row_review import piece_row_fixture


def attached_row_fixture(path, *, shared=True):
    vertices, faces, labels = [], [], []
    slots = {}

    def vertex(x, y, z):
        key = (x, y, z)
        if key not in slots:
            slots[key] = len(vertices)
            vertices.append(key)
        return slots[key]

    def quad(corners, label):
        a, b, c, d = (vertex(*p) for p in corners)
        faces.extend(((a, b, c), (a, c, d)))
        labels.extend((label, label))

    def rectangle(x0, x1, y0, y1, z):
        return ((x0, y0, z), (x1, y0, z), (x1, y1, z), (x0, y1, z))

    xs = [-1.0, 0.0, 0.42, 1.0, 1.42, 2.0, 2.42, 3.0, 3.42, 4.0]
    ys = [-1.0, -0.45, 0.45, 1.0]
    for i, (x0, x1) in enumerate(zip(xs[:-1], xs[1:], strict=True)):
        for j, (y0, y1) in enumerate(zip(ys[:-1], ys[1:], strict=True)):
            if j == 1 and i % 2 == 1:
                top, floor = rectangle(x0, x1, y0, y1, 0.42), rectangle(x0, x1, y0, y1, 0)
                quad(top, 7)
                for a in range(4):
                    b = (a + 1) % 4
                    quad((floor[a], floor[b], top[b], top[a]), 7)
            elif shared:
                quad(rectangle(x0, x1, y0, y1, 0), 8)
    if not shared:
        for i in range(1, 8, 2):
            quad(tuple(reversed(rectangle(xs[i], xs[i + 1], -0.45, 0.45, 0))), 8)
    quad(rectangle(0.0, 1.0, 3.0, 4.0, 0), 9)
    vertices, faces = np.asarray(vertices, dtype='<f4'), np.asarray(faces, dtype='<u4')
    base = np.ones(len(faces), dtype='<u4')
    mesh, prior = path / 'mesh.json', path / 'prior.json'
    mesh.write_text(json.dumps(dict(vertices=vertices.tolist(), faces=faces.tolist(), labels=base.tolist())))
    prior.write_text(json.dumps(dict(meshSha256=mesh_fingerprint(vertices, faces, base), labels=labels,
                                     names={'7': 'Row', '8': 'Deck', '9': 'Separate'})))
    return mesh, prior


class RowScopesTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)

    def _accept(self, scene, *, tamper=False):
        menu, _ = inspect_piece_rows(scene, 7)
        self.assertEqual(len(menu['rows']), 1)
        row = menu['rows'][0]
        views = [scene.render(**camera)[1]['view_id'] for camera in row['cameras']]
        review, _ = inspect_piece_rows(scene, 7, row['rowId'], views)
        self.assertTrue(review['ready'])
        args = dict(proposal=review['proposal'], prefix='Detailed')
        counter = current_call.set(('split_piece_row', args))
        try:
            edit = accept_piece_row(scene, **args)
            if tamper:
                edit['editSha256'] = '0' * 64
            remember_accepted_row(scene, edit)
        finally:
            current_call.reset(counter)
        return edit

    def test_attached_row_requires_entire_original_named_group(self):
        mesh, prior = attached_row_fixture(self.path)
        scene = Scene(mesh, prior=prior)
        edit = self._accept(scene)
        groups, _ = preserved_parts(scene, prior)
        self.assertEqual(preferred_row_scopes(scene, prior), [])
        self.assertEqual(preferred_row_scopes(scene, prior, groups=[]), [])
        wrong = [dict(name='Incomplete', members=groups[0]['members'][:-1])]
        self.assertEqual(preferred_row_scopes(scene, prior, groups=wrong), [])
        changed_prior = json.loads(prior.read_text())
        changed_prior['labels'][changed_prior['labels'].index(7)] = 8
        partial_prior = self.path / 'partial-prior.json'
        partial_prior.write_text(json.dumps(changed_prior))
        self.assertEqual(preferred_row_scopes(scene, partial_prior, groups=groups), [])
        before = scene.regions.labels.copy(), scene.names.copy(), scene.steps.copy()
        scopes = preferred_row_scopes(scene, prior, groups=groups)
        self.assertEqual(len(scopes), 1)
        scope = scopes[0]
        self.assertEqual((scope['sourceParent'], scope['originalName'], scope['members']),
                         (7, 'Row', groups[0]['members']))
        self.assertEqual(scope['rowId'], edit['rowId'])
        self.assertEqual(scope['faceCount'], 40)
        self.assertEqual(scope['evidence']['minimumSharedEdges'], 4)
        self.assertEqual(scope['evidence']['supportLabel'], 8)
        np.testing.assert_array_equal(scene.regions.labels, before[0])
        self.assertEqual((scene.names, scene.steps), before[1:])
        scene.modify('paint_groups', groups=groups)
        self.assertEqual(preferred_row_scopes(scene, prior), scopes)

    def test_undo_retires_row_but_restores_previous_geometry_after_later_edits(self):
        mesh, prior = attached_row_fixture(self.path)
        scene = Scene(mesh, prior=prior)
        self._accept(scene)
        groups, _ = preserved_parts(scene, prior)
        members = groups[0]['members']
        collapsed_groups = {name: [key] for key, name in scene.names.items() if key not in members[:2]}
        scene.modify('group', groups={'Collapsed pieces': members[:2], **collapsed_groups})
        collapsed = scene.regions.labels[np.flatnonzero(Scene(mesh, prior=prior).regions.labels == 7)]
        reassembled = [{'name': 'Collapsed group', 'members': np.unique(collapsed).tolist()}]
        self.assertEqual(preferred_row_scopes(scene, prior, groups=reassembled), [])
        scene.modify('undo')
        self.assertTrue(preferred_row_scopes(scene, prior, groups=groups))
        scene.modify('undo')
        self.assertEqual(preferred_row_scopes(scene, prior, groups=groups), [])

    def test_renumbering_keeps_proven_masks_under_new_leaf_ids(self):
        mesh, prior = attached_row_fixture(self.path)
        scene = Scene(mesh, prior=prior)
        self._accept(scene)
        groups, _ = preserved_parts(scene, prior)
        first = preferred_row_scopes(scene, prior, groups=groups)[0]
        ordered = list(reversed(list(scene.names.items())))
        scene.modify('group', groups={f'New {i}': [label] for i, (label, _) in enumerate(ordered)})
        update = {old: i for i, (old, _) in enumerate(ordered, 1)}
        replacement = [{'name': 'New whole row', 'members': sorted(update[key] for key in first['members'])}]
        scope = preferred_row_scopes(scene, prior, groups=replacement)[0]
        self.assertEqual(scope['members'], replacement[0]['members'])
        self.assertEqual(scope['faceIndexSha256'], first['faceIndexSha256'])
        self.assertEqual(scope['evidence']['supportLabel'], update[8])

    def test_renamed_support_keeps_masks_but_edited_support_does_not(self):
        mesh, prior = attached_row_fixture(self.path)
        scene = Scene(mesh, prior=prior)
        self._accept(scene)
        groups, _ = preserved_parts(scene, prior)
        scene.modify('rename', names={'Same faces': 8})
        self.assertTrue(preferred_row_scopes(scene, prior, groups=groups))
        parent = np.flatnonzero(scene.regions.labels == 8)
        scene.modify('outline', parents=[8], name='Changed support', faces=parent[:1].tolist())
        self.assertEqual(preferred_row_scopes(scene, prior, groups=groups), [])

    def test_independent_or_disconnected_support_does_not_prefer_the_group(self):
        for connected in (False, None):
            with self.subTest(connected=connected):
                mesh, prior = (attached_row_fixture(self.path, shared=False) if connected is False
                               else piece_row_fixture(self.path, count=4))
                scene = Scene(mesh, prior=prior)
                self._accept(scene)
                groups, _ = preserved_parts(scene, prior)
                self.assertTrue(groups)
                self.assertEqual(preferred_row_scopes(scene, prior, groups=groups), [])

    def test_forged_callback_receipt_and_preview_only_do_not_create_evidence(self):
        mesh, prior = attached_row_fixture(self.path)
        scene = Scene(mesh, prior=prior)
        edit = self._accept(scene, tamper=True)
        self.assertTrue(edit['splits'])
        groups, _ = preserved_parts(scene, prior)
        self.assertEqual(preferred_row_scopes(scene, prior, groups=groups), [])
        unchecked = self.path / 'unchecked.json'
        unchecked.write_text(json.dumps(dict(meshSha256=scene.fingerprint, names=scene.names,
                                             labels=scene.regions.labels.tolist(), steps=scene.steps)))
        new = Scene(mesh, prior=unchecked)
        with patch('cym_row_scopes._near_edges', side_effect=AssertionError('no verified edit')):
            remember_accepted_row(new, edit)
            self.assertEqual(preferred_row_scopes(new, prior, groups=groups), [])
        replay = Scene(mesh, prior=prior)
        step = scene.steps[0]
        checked = replay.modify(step['operation'], **step['parameters'])
        remember_accepted_row(replay, checked)
        self.assertTrue(preferred_row_scopes(replay, prior, groups=groups))


if __name__ == '__main__':
    unittest.main()
