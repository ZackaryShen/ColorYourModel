"""Bind each successful tool call to its saved replay step, including derived geometry."""
from contextvars import ContextVar
import hashlib
import json


CHANGES = {'set_paint_groups', 'split_silhouettes', 'split_contact', 'split_profile', 'split_terraces', 'split_color_cuts',
           'split_surface_detail', 'split_named_pieces', 'split_piece_row', 'split_panel_cuts', 'extend_tube',
           'assign_gap', 'split_contact_seam',
           'apply_boundary', 'fill_enclosed', 'apply_relief', 'use_intersection', 'absorb_gaps', 'rename_regions', 'partition_surface', 'outline_detail',
           'refine_region', 'claim_regions', 'propose_parts',
           'propose_rim_band', 'propose_motorcycle', 'propose_split',
           'merge_adjacent', 'assign_materials', 'revert_preview', 'reassign_patch'}

VERSION = 1
current_call = ContextVar('cym_current_call', default=None)


def receipt(tool, arguments, revision, step):
    # Round-trip first to normalize integer object keys and tuple-valued MCP arguments.
    value = json.loads(json.dumps([VERSION, tool, arguments, revision, step], allow_nan=False))
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def bind_edit(result, step):
    call = current_call.get()
    if call:
        result['editSha256'] = receipt(*call, result['revision'], step)
    return result


def check_edit(expected, number, tool, arguments, data, *, required):
    if data.get('revision') != number or number > len(expected):
        raise ValueError('MCP edit revision does not match saved steps')
    step = expected[number - 1]
    if required or 'editSha256' in data:
        if data.get('editSha256') != receipt(tool, arguments, number, step):
            raise ValueError('MCP edit receipt does not match saved step')
    elif tool in ('claim_regions', 'propose_parts', 'rename_regions', 'revert_preview'):
        # These legacy operations have a one-to-one mapping to replay arguments.
        expected_op = {
            'claim_regions': 'claim', 'propose_parts': 'shells', 'rename_regions': 'rename',
            'revert_preview': arguments.get('action'),
        }[tool]
        params = {}
        if tool == 'claim_regions':
            params = dict(groups={k: [int(x) for x in v] for k, v in arguments['groups'].items()},
                          planes=arguments.get('planes') or [])
        if tool == 'rename_regions':
            params = dict(names={k: int(v) for k, v in arguments['names'].items()})
        if step != dict(operation=expected_op, parameters=params):
            raise ValueError('Legacy MCP edit does not match the saved operation')
