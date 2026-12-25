import json
import unittest

import numpy as np

from cym_choice import BoundaryCheck, comparison, decide, guard, parse_choices, prepare, resolve
from cym_scene import Scene
from test_cym_boundary_preview import BoundaryFixture
from test_cym_wrap import _plate, _NAMES, _TARGET


class ChoiceTests(BoundaryFixture):
    def setup_pair(self):
        mesh, groups = _plate()
        source = self.mesh_scene(mesh._vertices, mesh._faces, mesh.labels, _NAMES)
        current = self.mesh.with_name('prior')
        peer = self.mesh.with_name('peer')
        labels = source.regions.labels.copy()
        for path in [current, peer]:
            if path == peer:
                labels[groups['upper wall']] = _TARGET
            names = {k:v for k,v in source.names.items() if k in labels}
            path.write_text(json.dumps(dict(labels=labels.tolist(), names=names, meshSha256=source.fingerprint)))
        self.cameras = [dict(azimuth=az, elevation=50) for az in (0, 120)]
        return Scene(self.mesh, prior=current, peer=peer)

    def test_blinded_images_and_hashes(self):
        scene = self.setup_pair()
        folder = self.mesh.with_name('ballot')
        data = prepare(scene, [dict(target=_NAMES[_TARGET], cameras=self.cameras)], folder, 159)
        self.assertTrue(data['items'][0]['supported'])
        responses = [json.dumps(dict(choices=['A' if b['rows'][0]['swapped'] else 'B'])) for b in data['ballots']]
        verdict = decide(folder, responses)['results'][0]
        self.assertEqual(verdict['visual'], 'proposed')
        self.assertEqual(decide(folder, responses[:1]*2)['results'][0]['preference'], 'abstain')
        self.assertEqual(scene.revision, 0)
        with self.assertRaises(FileExistsError):
            prepare(scene, [dict(target=_NAMES[_TARGET], cameras=self.cameras)], folder, 159)
        (folder / '1' / '00.jpg').write_bytes(b'wrong')
        with self.assertRaisesRegex(ValueError, 'image changed'):
            decide(folder, responses)

    def test_single_direction_identical_and_filtered_views(self):
        scene = self.setup_pair()
        mask = scene.regions.labels == _TARGET
        peer = scene.peer.labels == _TARGET
        images, info = comparison(scene, mask, mask, self.cameras)
        self.assertEqual(images[0], images[1])
        self.assertFalse(info['supported'])
        self.assertFalse(comparison(scene, mask, peer, self.cameras[:1]*2)[1]['supported'])
        with self.assertRaisesRegex(ValueError, 'unfiltered'):
            comparison(scene, mask, peer, [dict(only=[_TARGET]), self.cameras[0]])

    def test_guard_requires_both_losses_and_never_overrides_by_name(self):
        scene = self.setup_pair()
        check = BoundaryCheck(scene)
        self.assertEqual(check.measure(np.zeros(len(scene.f), bool)), dict(fold=0., other=0.))
        self.assertGreater(check.measure(scene.regions.labels == _TARGET)['fold'], 0.)
        self.assertTrue(guard(dict(fold=1., other=4.), dict(fold=2., other=2.)))
        self.assertFalse(guard(dict(fold=3., other=4.), dict(fold=2., other=2.)))
        self.assertFalse(guard(dict(fold=1., other=1.), dict(fold=2., other=2.)))

    def test_abstain_on_no_parallax_and_bad_replies(self):
        self.assertEqual(resolve('A', 'B', dict(supported=False)), 'tie')
        self.assertEqual(resolve('A', 'A', dict(supported=True)), 'tie')
        for reply in ['{}', '{"choices":["B","A"]}', '{"choices":["X"]}', '{"choices":["A"],"choices":["A"]}']:
            with self.assertRaises(ValueError):
                parse_choices(reply, 1)

    def test_keep_visual_preference_for_smooth_boundaries_without_endorsing_it(self):
        scene = self.setup_pair()
        folder = self.mesh.with_name('smooth')
        data = prepare(scene, [dict(target=_NAMES[_TARGET], cameras=self.cameras)], folder, 32)
        replies = [json.dumps(dict(choices=['A' if b['rows'][0]['swapped'] else 'B'])) for b in data['ballots']]
        for which in ('current', 'proposed'):
            data['items'][0][which]['fold'] = 0
        (folder / 'review.json').write_text(json.dumps(data))
        row = decide(folder, replies)['results'][0]
        self.assertTrue(row['noFoldEvidence'])
        self.assertEqual((row['visual'], row['preference']), ('proposed', 'abstain'))

    def test_two_clients_receive_only_cards_and_stop_on_error(self):
        from pathlib import Path
        import subprocess
        from unittest.mock import patch
        from cym_choice_run import run_pair
        scene = self.setup_pair()
        folder = self.mesh.with_name('pair')
        prepare(scene, [dict(target=_NAMES[_TARGET], cameras=self.cameras)], folder, 24)

        def client(args, cwd, input, **kwargs):
            self.assertEqual([p.name for p in cwd.glob('*.jpg')], ['card00.jpg'])
            self.assertFalse(any(cwd.glob('*.3mf')))
            response = b'{"choices":["tie"]}'
            if args[0] == 'codex':
                self.assertIn('--ephemeral', args)
                self.assertIn(b'Only teal', input)
                Path(cwd, 'reply.txt').write_bytes(response)
                response = b'{"type":"turn.completed"}'
            else:
                self.assertIn('--no-tools', args)
                self.assertIn('@card00.jpg', args)
            return subprocess.CompletedProcess(args, 0, stdout=response)

        with patch('cym_choice_run.subprocess.run', side_effect=client) as mock:
            for provider in ('deepseek', 'astra'):
                result = run_pair(folder, folder / provider, provider, 'test', 'example')
                self.assertEqual(result['results'][0]['preference'], 'abstain')
            self.assertEqual(mock.call_count, 4)
            with self.assertRaises(ValueError):
                run_pair(folder, folder / 'missing', 'deepseek', 'test', None)
            (folder / '1' / '00.jpg').write_bytes(b'corrupted')
            with self.assertRaisesRegex(ValueError, 'image changed'):
                run_pair(folder, folder / 'corrupt', 'astra', 'test', None)
            self.assertEqual(mock.call_count, 4)
