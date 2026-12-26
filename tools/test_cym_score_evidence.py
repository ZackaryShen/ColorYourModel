"""Regression checks for the offline first-preview scorer."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cym_astra import digest
from cym_scene import Scene
from score_cym_astra import audit_case
from test_cym_regions import cube


class FirstPreviewEvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.job = self.root / 'demo'
        self.job.mkdir()
        mesh = self.root / 'mesh.json'
        v, f = cube()
        mesh.write_text(json.dumps(dict(vertices=v.tolist(), faces=f.tolist(), labels=[1] * len(f))))
        self.case = dict(name='demo', geometry=str(mesh), references=[])
        self.save('request', dict(model='gpt-6.3-astra', inputs=[dict(file=str(mesh), sha256=digest(mesh))]))
        scene = Scene(mesh, output=self.job / 'preview.json')
        self.calls, self.events = [], []
        for az in (0, 90):
            _, meta = scene.render(az, 0, mode='labels')
            self.record('rotate_model', meta, azimuth=az, elevation=0, mode='labels')
        scene.submit(0, 'One solid')
        self.record('submit_preview', dict(submitted=True, faceCount=len(f), revision=0),
                    revision=0, rationale='One solid')

    def save(self, name, data):
        (self.job / (name + '.json')).write_text(json.dumps(data))

    def record(self, tool, data, **args):
        call = dict(server='cym', tool=tool, arguments=args, status='completed')
        self.calls.append(call)
        content = [dict(type='text', text=json.dumps(data)), dict(type='image', data='image')]
        self.events.append(dict(type='item.completed', item=dict(
            type='mcp_tool_call', **call, result=dict(content=content))))

    def check(self, tool, data, *, image=True):
        self.record(tool, data)
        if not image:
            self.events[-1]['item']['result']['content'].pop()
        for records in (self.calls, self.events):
            records.insert(1, records.pop())
        self.save('trace', dict(calls=self.calls, elapsed=2, returncode=0))
        (self.job / 'events.jsonl').write_text(''.join(json.dumps(e) + '\n' for e in self.events))
        audit_case(self.case, self.root, self.root)

    def test_numbered_assembly_with_geometry_counts(self):
        self.check('inspect_assembly', dict(parts=[dict(number=1, firstFace=0, endFace=12)]))

    def test_empty_assembly_cannot_certify_exploration(self):
        with self.assertRaisesRegex(ValueError, 'Missing CYM result evidence'):
            self.check('inspect_assembly', dict(parts=[dict(number=1, firstFace=0, endFace=0)]))
        self.assertFalse((self.job / 'labels.json').exists())

    def test_patch_with_measurements_counts(self):
        self.check('preview_patch', dict(patch='token', faces=4, area=2.5))

    def test_patch_without_render_cannot_certify_exploration(self):
        with self.assertRaisesRegex(ValueError, 'Missing CYM result evidence'):
            self.check('preview_patch', dict(patch='token', faces=4, area=2.5), image=False)

    def test_call_summary_alone_is_insufficient(self):
        self.events[0]['item']['arguments'] = dict(azimuth=15, elevation=0, mode='labels')
        with self.assertRaisesRegex(ValueError, 'differ from raw'):
            self.check('pick_surface', dict(hits=[dict(face=2)]))
