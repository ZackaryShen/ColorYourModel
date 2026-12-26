import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
from cym_partition_metrics import _matching, score_layers, score_partition
from cym_scene import mesh_fingerprint
from scipy.optimize import linear_sum_assignment
from scipy.sparse import csr_matrix
from score_cym_partitions import score_previews


def separate(areas):
    vertices = []
    for i, area in enumerate(areas):
        vertices.extend(((0.,i*3.,0.), (area*2.,i*3.,0.), (0.,i*3.+1.,0.)))
    return np.asarray(vertices), np.arange(len(vertices),dtype=np.uint32).reshape(-1,3)


def score(areas, truth, predicted, named, *, known=None, groups=None):
    v,f = separate(areas)
    mask = [True]*len(f) if known is None else known
    return score_partition(v,f,truth,mask,predicted,named,group_layers=groups)


def square():
    v = np.array([[0.,0.,0.],[1.,0.,0.],[0.,1.,0.],[1.,1.,0.]])
    f = np.array([[0,1,2],[2,1,3]],dtype=np.uint32)
    return v,f


class RegionMetrics(unittest.TestCase):
    def test_merge_and_split_hand_calculation(self):
        merged = score([2.,1.], [31,42], [9,9], {9})['leafOnly']
        click = merged['bestClick']
        self.assertAlmostEqual(click['equalPartMean'],.5)
        self.assertAlmostEqual(click['areaWeightedMean'],5/9)
        self.assertEqual([row['truthId'] for row in click['regions']],[31,42])
        self.assertEqual([row['iou'] for row in click['regions']],[2/3,1/3])
        self.assertAlmostEqual(merged['oneToOne']['meanIoU'],1/3)
        self.assertEqual((merged['overcutArea'],merged['mixedArea']),(0.,1.))
        split = score([2.,1.], [42,42], [9,10], {9,10})['leafOnly']
        self.assertAlmostEqual(split['bestClick']['equalPartMean'],2/3)
        self.assertAlmostEqual(split['oneToOne']['meanIoU'],1/3)
        self.assertEqual((split['overcutArea'],split['mixedArea']),(1.,0.))

    def test_one_to_one_uses_global_optimum_with_loose_click_reuse(self):
        out = score([8.,5.,5.], [2,2,3], [8,9,8], {8,9})['leafOnly']
        self.assertEqual([p['selection']['id'] for p in out['bestClick']['regions']],[8,8])
        self.assertEqual([p['selection']['id'] for p in out['oneToOne']['matched']],[9,8])
        self.assertAlmostEqual(out['oneToOne']['meanIoU'],5/13)

    def test_sparse_optimizer_matches_dense_reference(self):
        rng = np.random.default_rng(440)
        for j in range(120):
            t,p = rng.integers(1,20, size=2)
            matrix = rng.random((t,p))
            matrix[rng.random((t,p)) < .75] = 0.
            matrix *= 10.**(-(j % 100))
            rows, cols = linear_sum_assignment(matrix,maximize=True)
            expected = matrix[rows,cols].sum()
            refs = [{'kind':'leaf','id':i+1} for i in range(p)]
            result = _matching(csr_matrix(matrix), refs, np.arange(t))
            self.assertAlmostEqual(result['summedIoU']/max(expected, 1.e-150),
                                   expected/max(expected, 1.e-150), places=11)

    def test_group_clicks_do_not_allow_overlapping_strict_assignment(self):
        result = score([2.,1.,3.], [1,1,2], [8,9,10], {8,9,10}, groups={'paint':[(9,8)]})
        self.assertAlmostEqual(result['leafOnly']['oneToOne']['meanIoU'],5/9)
        group = result['groupLayers']['paint']
        best = group['bestClickWithGroups']['regions']
        self.assertEqual(best[0]['selection'],{'kind': 'group','members': [8,9]})
        self.assertEqual(best[1]['selection'],{'kind': 'leaf','id': 10})
        self.assertEqual(group['oneToOne']['meanIoU'],1.)
        self.assertEqual(group['oneToOne']['namedCount'],2)
        overmerge = score([2.,1.], [1,2], [8,9], {8,9}, groups={'paint':[(9,8)]})
        self.assertEqual(overmerge['groupLayers']['paint']['bestClickWithGroups']['equalPartMean'],1.)
        self.assertAlmostEqual(overmerge['groupLayers']['paint']['oneToOne']['meanIoU'],1/3)

    def test_sparse_ids_unknown_areas_and_unnamed_are_not_matches(self):
        result = score([2.,1.,100.,500.],[0,1,1,-1],[4,5,4,4294967295],{4,4294967295},
                       known=[True,True,False,False])
        self.assertEqual(result['knownArea'],3.)
        self.assertEqual(result['namedArea'],2.)
        self.assertAlmostEqual(result['namedCoverage'],2/3)
        leaf = result['leafOnly']
        self.assertEqual(leaf['oneToOne']['namedCount'],1)
        self.assertEqual(leaf['absentNamedCount'],1)
        self.assertEqual(leaf['oneToOne']['meanIoU'],.5)
        self.assertEqual(leaf['bestClick']['regions'][1]['selection'],None)
        self.assertEqual(leaf['bestClick']['regions'][0]['truthId'],0)
        self.assertEqual(leaf['overcutArea'],0.)
        self.assertEqual(leaf['mixedArea'],0.)

    def test_independent_part_granularity_and_default_primary(self):
        v,f = separate([1.,1.,1.])
        layers = {'detail': ([1,2,3],[True,True,True]),
                  'assembly': ([9,9,10],[True,True,False])}
        report = score_layers(v,f,layers,[9,9,10],{9,10},primary_layer='assembly')
        self.assertEqual(report['primaryLayer'],'assembly')
        self.assertEqual(list(report['layers']),['assembly','detail'])
        self.assertEqual(report['layers']['assembly']['leafOnly']['oneToOne']['meanIoU'],1.)
        self.assertAlmostEqual(report['layers']['detail']['leafOnly']['oneToOne']['meanIoU'],.5)
        self.assertIsNone(score_layers(v,f,layers,[9,9,10],{9,10})['primaryLayer'])
        json.dumps(report,allow_nan=False)

    def test_zero_area_and_fully_unknown(self):
        for areas,known in [([0.,0.],[True,True]),([3.,4.],[False,False])]:
            row = score(areas,[1,2],[8,9],{8,9},known=known,groups={'paint':[(8,9)]})
            leaf = row['leafOnly']
            self.assertEqual(row['knownArea'],0.)
            self.assertIsNone(row['namedCoverage'])
            self.assertIsNone(leaf['bestClick']['equalPartMean'])
            self.assertIsNone(leaf['oneToOne']['meanIoU'])
            self.assertIsNone(leaf['boundary']['f1'])
            self.assertIsNone(leaf['overcutFraction'])
            json.dumps(row,allow_nan=False)

    def test_named_excess_and_abstention(self):
        none = score([1.,2.],[1,2],[5,6],set())
        self.assertEqual(none['namedCoverage'],0.)
        self.assertEqual(none['leafOnly']['oneToOne']['meanIoU'],0.)
        ex = score([1.,2.,3.],[1,1,1],[5,6,7],{5,6,7})
        self.assertEqual(ex['leafOnly']['oneToOne']['denominator'],3)

    def test_face_permutation_and_input_identifier_order(self):
        areas = [1.,2.,3.,4.]
        v,f = separate(areas)
        gt = np.array([15,3,3,15])
        pr = np.array([9,8,9,10])
        kwargs = {'group_layers':{'group':[(9,8)]}}
        out = score_partition(v,f,gt,[1]*len(f),pr,[10,9,8],**kwargs)
        i = np.array([3,1,0,2])
        permuted = score_partition(v,f[i,::-1],gt[i],[1]*len(f),pr[i],[8,10,9],
                                   group_layers={'group':[(8,9)]})
        self.assertEqual(out,permuted)

    def test_validate_native_shape_group_overlap_and_truth_status(self):
        v,f = square()
        with self.assertRaisesRegex(ValueError,'valid explicit primary'):
            score_layers(v,f,{'a':([1,1],[True,True])},[8,8],[8],primary_layer='missing')
        with self.assertRaisesRegex(ValueError,'named leaves'):
            score_partition(v,f,[1,1],[True,True],[8,9],[8,9],group_layers={'a': [(8,9),(8,9)]})
        with self.assertRaisesRegex(ValueError,'boolean known'):
            score_partition(v,f,[1,1],[0,2],[8,9],[8,9])
        with self.assertRaisesRegex(ValueError,'indexed triangles'):
            score_partition(v,np.array([[0,1,4]]),[1],[True],[8],[8])


class BoundaryMetrics(unittest.TestCase):
    def test_edge_length_drives_strict_precision_and_recall(self):
        v = [[0,0,0],[1,0,0],[0,2,0],[-3,0,0],[0,-4,0]]
        f = [[0,1,2],[0,2,3],[0,3,4],[0,4,1]]
        out = score_partition(v,f,[1,2,2,1],[1]*4,[7,8,7,7],{7,8})
        b = out['leafOnly']['boundary']
        self.assertEqual(b['truthLength'],6.)
        self.assertEqual(b['predictedLength'],5.)
        self.assertEqual(b['matchedLength'],2.)
        self.assertAlmostEqual(b['precision'],2/5)
        self.assertAlmostEqual(b['recall'],1/3)
        self.assertAlmostEqual(b['f1'],4/11)

    def test_unknown_or_unnamed_does_not_earn_boundary(self):
        v,f=square()
        unknown = score_partition(v,f,[1,2],[1,0],[8,9],{8,9})['leafOnly']['boundary']
        self.assertEqual(unknown['eligibleEdges'],0)
        self.assertIsNone(unknown['f1'])
        unnamed = score_partition(v,f,[1,2],[1,1],[8,9],{8})['leafOnly']['boundary']
        self.assertEqual(unnamed['eligibleEdges'],1)
        self.assertIsNone(unnamed['precision'])
        self.assertEqual(unnamed['recall'],0.)
        self.assertEqual(unnamed['f1'],0.)
        self.assertAlmostEqual(unnamed['namedFrontierLength'],2.**.5)
        cut = score_partition(v,f,[1,1],[1,1],[8,9],{8,9})['leafOnly']['boundary']
        self.assertEqual(cut['precision'],0.)
        self.assertIsNone(cut['recall'])
        self.assertEqual(cut['f1'],0.)

    def test_coincident_unwelded_and_nonmanifold_edges_are_excluded(self):
        v,f = square()
        disconnected = np.arange(6).reshape(2,3)
        out=score_partition(v[f.ravel()],disconnected,[1,2],[1,1],[8,9],{8,9})
        self.assertEqual(out['leafOnly']['boundary']['eligibleEdges'],0)
        v=np.vstack([v,[2.,2.,1.]])
        f=np.vstack([f,[1,2,4]])
        out=score_partition(v,f,[1,2,3],[1,1,0],[8,9,0],{8,9})
        self.assertEqual(out['leafOnly']['boundary']['eligibleEdges'],0)

    def test_winding_and_joint_subdivision_preserve_boundary_length(self):
        v,f = square()
        initial = score_partition(v,f,[1,2],[1,1],[8,9],{8,9})
        f[1] = f[1,::-1]
        flipped = score_partition(v,f,[1,2],[1,1],[8,9],{8,9})
        self.assertEqual(initial,flipped)
        v=np.vstack([v,[.5,.5,0.]])
        f=np.array([[0,1,4],[0,4,2],[3,4,1],[3,2,4]])
        split=score_partition(v,f,[1,1,2,2],[1]*4,[8,8,9,9],{8,9})
        b0=initial['leafOnly']['boundary']
        b1=split['leafOnly']['boundary']
        self.assertEqual(b1['f1'],b0['f1'])
        self.assertAlmostEqual(b1['matchedLength'],b0['matchedLength'])


class GenericCli(unittest.TestCase):
    def test_native_geometry_control_rejects_face_or_vote_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / 'vote'
            output.mkdir()
            v, f = square()
            v, f = v.astype('<f4'), f.astype('<u4')
            base = np.ones(2, dtype='<u4')
            for folder in (root, output):
                v.tofile(folder / 'v')
                f.tofile(folder / 'f')
            base.tofile(root / 'labels')
            np.array([1, 2], dtype='<u4').tofile(output / 'labels')
            truth, preview = root / 'parts.npz', root / 'prediction.json'
            np.savez(truth, part_ids=[1, 1])
            preview.write_text(json.dumps({'meshSha256': mesh_fingerprint(v, f, base),
                                           'labels': [1, 1], 'names': {'1': 'Body'}}))
            receipt = {'partitionMode': 'q0', 'regionCount': 2, 'movedFaces': 1, 'inputFaceCount': 2,
                       'inputVertexCount': len(v), 'parameters': {
                           'cutThreshold': 2, 'minRegionFaces': 0, 'dihedralDeg': 5,
                           'eyeSets': 0, 'mergePolicy': 'standard'}}
            (output / 'metrics.json').write_text(json.dumps(receipt))
            report = score_previews(root, truth, preview, geometry_baseline=output)
            layers = report['predictions']['geometry']['layers']['part']
            self.assertEqual(layers['leafOnly']['oneToOne']['meanIoU'], .25)
            f[::-1].tofile(output / 'f')
            with self.assertRaisesRegex(ValueError, 'native face'):
                score_previews(root, truth, preview, geometry_baseline=output)
            f.tofile(output / 'f')
            receipt['parameters']['dihedralDeg'] = 20
            (output / 'metrics.json').write_text(json.dumps(receipt))
            with self.assertRaisesRegex(ValueError, 'settings'):
                score_previews(root, truth, preview, geometry_baseline=output)

    def test_two_previews_are_independent_and_tied_to_native_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            v, f = square()
            v = v.astype('<f4')
            f = f.astype('<u4')
            v.tofile(root/'v')
            f.tofile(root/'f')
            base = np.ones(len(f),dtype='<u4')
            base.tofile(root/'labels')
            checksum = mesh_fingerprint(v, f, base)
            truth = root/'truth.npz'
            np.savez(truth, part_ids=np.array([7,7],dtype='<u4'), meshSha256=checksum)
            primary, second = root/'preview.json', root/'second.json'
            both = {'meshSha256': checksum, 'labels': [1,2], 'names': {'1':'first region','2':'second region'}}
            primary.write_text(json.dumps(dict(both,paintGroups=[{'name': 'paint','members': [1,2]}])))
            second.write_text(json.dumps(dict(both,labels=[1,1],names={'1':'whole region'})))
            report = score_previews(root, truth, primary, second_preview=second)
            self.assertTrue(report['truthFingerprintVerified'])
            self.assertEqual(list(report['predictions']),['primary','second'])
            one = report['predictions']['primary']['layers']['part']
            self.assertEqual(one['leafOnly']['oneToOne']['meanIoU'],.25)
            self.assertEqual(one['groupLayers']['paintGroups']['oneToOne']['meanIoU'],1.)
            two = report['predictions']['second']['layers']['part']
            self.assertEqual(two['leafOnly']['oneToOne']['meanIoU'],1.)
            self.assertFalse(two['groupLayers'])
            json.dumps(report,allow_nan=False)

            second.write_text(json.dumps(dict(both,meshSha256='0'*64)))
            with self.assertRaisesRegex(ValueError,'meshSha256 does not match'):
                score_previews(root, truth, primary, second_preview=second)
            np.savez(truth, part_ids=np.array([7,7],dtype='<u4'), meshSha256='0'*64)
            with self.assertRaisesRegex(ValueError,'Truth meshSha256'):
                score_previews(root, truth, primary)

            # Explicit known flags keep a legitimate zero truth label.
            np.savez(truth, part_ids=np.array([0,1],dtype='<u4'), known_mask=[True,False])
            extra = score_previews(root, truth, primary)
            self.assertFalse(extra['truthFingerprintVerified'])
            self.assertEqual(extra['predictions']['primary']['layers']['part']['knownFaces'],1)


if __name__=='__main__':
    unittest.main()
