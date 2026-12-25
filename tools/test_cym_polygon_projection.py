"""Offline polygon projection on native face IDs, including depth and provenance."""

from contextlib import contextmanager, nullcontext
import hashlib
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from cym_polygon_projection import _copy_exclusive, _load_document, _mask, _tally, _visibility, _vote, project, render
from cym_preview import read_preview
from cym_scene import Scene
from cym_views import SIZE, Views, _rasterize


def _two_surfaces():
    v = np.array([[-2., 2., -1.], [2., 2., -1.], [0., 2., 2.],
                  [-2., -2., -1.], [2., -2., -1.], [0., -2., 2.]])
    f = np.array([[0, 1, 2], [3, 4, 5]])
    labels = np.array([91, 231], dtype=np.uint32)
    return v, f, labels


class PolygonProjectionTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.mesh = self.root/'mesh.json'
        v, f, labels = _two_surfaces()
        self.mesh.write_text(json.dumps(dict(vertices=v.tolist(), faces=f.tolist(), labels=labels.tolist())))
        self.scene = Scene(self.mesh)

    def _document(self, *regions, azimuth=0, elevation=0, **fields):
        path = self.root/'input.json'
        data = dict(meshSha256=self.scene.fingerprint,
                    views=[dict(azimuth=azimuth, elevation=elevation, regions=list(regions))])
        data.update(fields)
        path.write_text(json.dumps(data), encoding='utf-8')
        return path

    def test_paint_order_and_normalized_names(self):
        path = self._document(dict(name=' Right  Shoe ', xy=[1,1,6,1,6,6,1,6]),
                              dict(name='Sole', xy=[2,2,6,2,6,6,2,6]),
                              dict(name='right shoe', xy=[3,3,5,3,5,5,3,5]))
        names, views = _load_document(path, self.scene.fingerprint, projecting=True)
        raster = _mask(views[0][4], 8)
        self.assertEqual(names, {1: 'right shoe', 2: 'sole'})
        self.assertEqual([raster[0,0], raster[1,1], raster[2,2], raster[4,4]], [0,1,2,1])

    def test_blank_and_ties_survive_split_sparse_vote_ranges(self):
        raster = np.array([[1,1,1,1,1,2,2], [3,3,3,4,4,-1,-1]])
        mask = np.array([[0,1,0,1,0,2,4], [3,0,3,0,0,3,5]])
        ids = np.repeat(np.repeat(raster, 3, axis=0), 3, axis=1)
        tally = _tally(ids, mask, 6)
        with patch('cym_polygon_projection._VOTE_BATCH', 2):
            labels, stats = _vote([tally, tally], 6, 6)
        self.assertEqual(labels.tolist(), [0,0,0,3,0,0])
        self.assertEqual(stats, dict(hiddenFaces=2, tiedFaces=1, blankFaces=2, namedFaces=1))

    def test_vote_matches_independent_counter_with_arbitrary_raster_visibility(self):
        rng = np.random.default_rng(2026)
        for _ in range(15):
            votes = [[] for _ in range(12)]
            tallies = []
            for _ in range(4):
                visible = rng.integers(-1, len(votes), size=(9,9))
                outline = rng.integers(0, 5, size=(3,3))
                tallies.append(_tally(visible, outline, 5))
                for (row, col), face in np.ndenumerate(visible):
                    if face >= 0:
                        votes[face].append(outline[row//3,col//3])
            expected = []
            for ballots in votes:
                counts = np.bincount(ballots, minlength=5)
                leaders = np.flatnonzero(counts == counts.max())
                expected.append(leaders[0] if len(leaders) == 1 else 0)
            with patch('cym_polygon_projection._VOTE_BATCH', 12):
                labels, _ = _vote(tallies, 5, len(votes))
            np.testing.assert_array_equal(labels, expected)

    def test_only_front_triangle_is_sampled_and_rotation_moves_raster(self):
        v, f, labels = _two_surfaces()
        views = Views(v, f, labels)
        front = _visibility(views, 0, 0, False, None)
        self.assertNotIn(0, np.unique(front))
        self.assertIn(1, np.unique(front))
        flipped = _visibility(views, 0, 0, True, None)
        np.testing.assert_array_equal(flipped, front[::-1, ::-1])
        self.assertFalse(np.array_equal(flipped, front))
        screen, *_ = views._project(0, 0, 1, None)
        original, _ = _rasterize(screen, views._f, views._face_ids, None)
        np.testing.assert_array_equal(front[1::3, 1::3], original)
        frame, _ = _rasterize(screen, views._f, views._face_ids, None, viewport=(17, 13))
        self.assertEqual(frame.shape, (13,17))
        self.assertEqual(original.shape, (SIZE,SIZE))

    def test_project_rejects_invalid_manifest_and_changed_fingerprint(self):
        region = dict(name='shoe', xy=[0,0,768,0,1,5])
        with self.assertRaisesRegex(ValueError, 'pixel polygon'):
            project(self.mesh, self._document(region), self.root/'invalid.json')
        with self.assertRaisesRegex(ValueError, 'meshSha256'):
            project(self.mesh, self._document(meshSha256='0'*64), self.root/'bad.json')
        with self.assertRaisesRegex(ValueError, 'existing preview state'):
            project(self.mesh, self._document(labels=[1,2]), self.root/'bad.json')
        with self.assertRaisesRegex(ValueError, 'angles'):
            project(self.mesh, self._document(azimuth=float('inf')), self.root/'bad.json')
        with self.assertRaisesRegex(ValueError, 'pixel polygon'):
            project(self.mesh, self._document(dict(name='shoe', xy=[0,0,True,0,2,4])), self.root/'bad.json')
        self.assertFalse((self.root/'bad.json').exists())

    def test_render_project_round_trip_binds_image_and_never_overwrites(self):
        cameras = self.root/'cameras.json'
        cameras.write_text(json.dumps(dict(views=[dict(azimuth=0, elevation=0, rotate180=True)])))
        images = self.root/'rendered'
        render(self.mesh, cameras, images)
        self.assertTrue((images/'view-01.jpg').is_file())
        with self.assertRaises(FileExistsError):
            render(self.mesh, cameras, images)
        bound = images/'views.json'
        doc = json.loads(bound.read_bytes())
        doc['views'][0]['regions'] = [dict(name='empty background',xy=[0,0,2,0,2,2]),
                                     dict(name=' Front ',xy=[0,0,767,0,767,767,0,767])]
        manifest = self.root/'outline.json'
        manifest.write_text(json.dumps(doc))
        target = self.root/'preview.json'
        stats = project(self.mesh, manifest, target)
        assigned, names, _ = read_preview(target, self.scene)
        self.assertEqual(assigned.tolist(), [0,2])
        self.assertEqual(names[2]['name'], 'front')
        self.assertEqual(stats['emptyRegions'], ['empty background'])
        with self.assertRaises(FileExistsError):
            project(self.mesh, manifest, target)
        doc['views'][0]['rotate180'] = False
        manifest.write_text(json.dumps(doc))
        with self.assertRaisesRegex(ValueError, 'imageSha256'):
            project(self.mesh, manifest, self.root/'drift.json')
        self.assertFalse((self.root/'drift.json').exists())


    def test_multiple_bound_angles_without_hard_links(self):
        schedule = self.root/'camera-schedule.json'
        schedule.write_text(json.dumps({'views': [
            {'azimuth': 0, 'elevation': 0, 'rotate180': True},
            {'azimuth': 180, 'elevation': 0},
            {'azimuth': 20, 'elevation': 10},
        ]}))
        output = self.root/'multi'
        result = self.root/'multi-preview.json'
        with patch('os.link', side_effect=OSError('Hard links unavailable')):
            render(self.mesh, schedule, output)
            manifest = output/'views.json'
            doc = json.loads(manifest.read_bytes())
            for row, name in zip(doc['views'], ('front', 'back', ' FROnt '), strict=True):
                row['regions'] = [dict(name=name, xy=[0,0,767,0,767,767,0,767])]
            painted = self.root/'painted.json'
            painted.write_text(json.dumps(doc))
            project(self.mesh, painted, result)
        loaded = Scene(self.mesh, prior=result)
        np.testing.assert_array_equal(loaded.regions.labels, [2,1])
        self.assertEqual(loaded.names, {1:'front',2:'back'})
        canonical = hashlib.sha256()
        for array in (loaded.v, loaded.f, loaded.base):
            canonical.update(str(array.shape).encode())
            canonical.update(array.tobytes())
        self.assertEqual(doc['meshSha256'], loaded.fingerprint)
        self.assertEqual(loaded.fingerprint, canonical.hexdigest())

    def test_mapped_tallies_close_before_temp_cleanup_on_success_and_failure(self):
        original_load = np.load
        maps = []

        def track_load(*args, **kwargs):
            if stage == 'load' and maps:
                raise ValueError('Load failed')
            result = original_load(*args, **kwargs)
            maps.append(result._mmap)
            return result

        @contextmanager
        def temporary(*args, **kwargs):
            with TemporaryDirectory(*args, **kwargs) as directory:
                try:
                    yield directory
                finally:
                    self.assertTrue(maps)
                    self.assertTrue(all(handle.closed for handle in maps))

        region = dict(name='front', xy=[0,0,767,0,767,767,0,767])
        views = [dict(azimuth=az, elevation=0, regions=[region]) for az in (0,180)]
        path = self._document(views=views)
        for stage in ('success', 'vote', 'load'):
            maps.clear()
            failure = (patch('cym_polygon_projection._vote', side_effect=ValueError('Vote failed'))
                       if stage == 'vote' else nullcontext())
            expected = self.assertRaisesRegex(ValueError, 'failed') if stage != 'success' else nullcontext()
            destination = self.root/f'mapped-{stage}.json'
            with (self.subTest(stage=stage), patch('cym_polygon_projection.np.load', side_effect=track_load),
                  patch('cym_polygon_projection.TemporaryDirectory', temporary), failure, expected):
                project(self.mesh, path, destination)
            self.assertEqual(destination.exists(), stage == 'success')

    def test_render_rolls_back_when_copy_interrupted(self):
        cameras = self.root/'one-camera.json'
        cameras.write_text(json.dumps({'views': [{'azimuth': 0, 'elevation': 0}]}))

        copy = shutil.copyfileobj

        def short_write(source, destination):
            if Path(source.name).suffix == '.jpg':
                return copy(source, destination)
            destination.write(source.read(16))
            raise OSError('Interrupted copy')

        output = self.root/'incomplete'
        with patch('shutil.copyfileobj', side_effect=short_write):
            with self.assertRaisesRegex(OSError, 'Interrupted copy'):
                render(self.mesh, cameras, output)
        self.assertFalse(output.exists())

    def test_exclusive_copy_preserves_a_path_occupied_at_publication(self):
        payload, destination = self.root/'payload', self.root/'destination'
        payload.write_bytes(b'new candidate')
        destination.write_bytes(b'existing candidate')
        with self.assertRaises(FileExistsError):
            _copy_exclusive(payload, destination)
        self.assertEqual(destination.read_bytes(), b'existing candidate')


if __name__ == '__main__':
    unittest.main()
