"""Verify exploration from MCP results without copying its images into the batch manifest."""

import json
from itertools import zip_longest

import numpy as np
from cym_astra import required_backend_failure


def _event_calls(path):
    with path.open(encoding='utf-8') as stream:
        for line in stream:
            event = json.loads(line)
            if event.get('type') == 'item.completed' and event['item']['type'] == 'mcp_tool_call':
                item = event['item']
                yield {key: item.get(key) for key in ('server', 'tool', 'arguments', 'status')}, item.get('result')


def backend_failure_in_events(path):
    """Read the backend reason when trace counters cannot certify the stage."""
    try:
        for call, result in _event_calls(path):
            if reason := required_backend_failure(call, result):
                return reason
    except (OSError, ValueError, KeyError, TypeError):
        # Preserve the original audit error if the raw artifact cannot be read.
        pass
    return None


def _result(result):
    result = result or {}
    content = result.get('content') or []
    if result.get('isError') or result.get('is_error'):
        return {}, False
    data = result.get('structured_content')
    if data is None and content and content[0]['type'] == 'text':
        try:
            data = json.loads(content[0]['text'])
        except ValueError:
            pass
    if not isinstance(data, dict):
        data = {}
    # Standalone MCP Image results can arrive wrapped as a JSON tool result.
    if data.get('isError') or data.get('is_error'):
        return {}, False
    blocks = content + (data.get('content') or [])
    image = any(block['type'] == 'image' and block.get('data') for block in blocks)
    return data, image


def _positive(data, key):
    value = data.get(key)
    return type(value) in (int, float) and value > 0


def _peer_evidence(data, image):
    return image and (
        any(_positive(parent, 'faceCount') for parent in data.get('parents', []))
        or _positive(data, 'visibleFaces')
    )


def _multiview_evidence(data, image, view_ids, *, seam):
    # A preview token requires sufficiently separated views of the proposed change.
    if not (image and data.get('preview') and _positive(data, 'visibleFaces')):
        return False
    observed = {row['viewId'] for row in data.get('cameras', [])
                if row.get('viewId') in view_ids and _positive(row, 'visibleFaces')
                and (not seam or _positive(row, 'visibleSeamEdges'))}
    return len(observed) >= 2


def _measured(tool, data):
    if tool == 'pick_surface':
        return any(isinstance(hit, dict) and type(hit.get('face')) is int for hit in data.get('hits', []))
    if tool == 'inspect_regions':
        return any(_positive(row, 'face_count') for row in data.get('regions', []))
    if tool == 'inspect_islands':
        return _positive(data, 'face_count') or _positive(data, 'inspected_label_count')
    if tool == 'inspect_unassigned':
        return _positive(data, 'total_area')
    if tool == 'query_adjacency':
        return type(data.get('label')) is int and isinstance(data.get('neighbors'), list)
    if tool == 'inspect_cross_section':
        return bool(data.get('components'))
    if tool == 'fit_limb':
        return any(point is not None for point in data.get('points', []))
    if tool == 'preview_relief':
        return _positive(data, 'selectedFaces')
    if tool in ('preview_enclosed', 'preview_retrace', 'preview_seam', 'preview_subdivision', 'preview_groove', 'preview_wrap'):
        return _positive(data, 'visibleFaces')
    return False


def _direction(data):
    if not data.get('content_bounds'):
        return None
    vector = np.asarray(data['camera']['toward_camera'], dtype=float)
    if vector.shape != (3,) or not np.isclose(np.linalg.norm(vector), 1):
        raise ValueError('Invalid camera direction in CYM result')
    return vector


def audit_events(path, trace, preview, reference_count, *, compare=False, organize_only=False,
                 receipts=None, preview_digest=None, required_color_review=None):
    from cym_receipts import VERSION, CHANGES, check_edit
    if receipts is not None and (type(receipts) is not int or receipts != VERSION):
        raise ValueError('Unknown edit receipt protocol')
    revision = 0
    if not path.is_file():
        raise ValueError('Missing CYM MCP event evidence')
    directions, seen = [], set()
    group_views, edits = [], []
    current_views, terrace_receipt, terrace_edits = {}, None, []
    color_receipt, color_edits = None, []
    piece_receipt, piece_edits = None, []
    row_receipt, row_edits, row_camera_args = None, [], {}
    gap_receipt, gap_edits, gap_checks = None, [], []
    panel_receipt, panel_edits = None, []
    tube_receipt, tube_edits = None, []
    detail_receipt, detail_edits, detail_cameras = None, [], {}
    seam_receipt, seam_edits = None, []
    reviewed_color = required_color_review is None
    measured = inspected = compared = submitted = False
    for expected, event in zip_longest(trace['calls'], _event_calls(path)):
        if event is None or event[0] != expected:
            raise ValueError('Saved trace calls differ from raw CYM MCP events')
        call, result = event
        if reason := required_backend_failure(call, result):
            raise ValueError(reason)
        if call['tool'] == 'inspect_contact_seam':
            seam_receipt = None
        if call['status'] != 'completed':
            continue
        tool, args = call['tool'], call['arguments']
        data, image = _result(result)
        if tool in CHANGES:
            revision += 1
            check_edit(preview['steps'], revision, tool, args, data, required=receipts is not None)
            if tool != 'assign_gap':
                gap_receipt = None
        if tool == 'inspect_terraces':
            terrace_receipt = None
            if data.get('proposal') and image:
                from cym_relief_review import verify_review
                terrace_receipt = verify_review(current_views, args, data, result)
        elif tool == 'split_terraces':
            from cym_relief_review import verify_edit
            terrace_edits.append(verify_edit(terrace_receipt, args, data))
            terrace_receipt = None
        elif tool == 'inspect_contact_seam' and data.get('ready') is True:
            from cym_contact_review import verify_review
            seam_receipt = verify_review(args, data, result, current_views, row_camera_args)
            measured = True
        elif tool == 'split_contact_seam':
            from cym_contact_review import verify_edit
            seam_edits.append(verify_edit(seam_receipt, args, data))
            seam_receipt = None
        elif tool == 'inspect_surface_detail':
            detail_receipt = None
            if data.get('ready') is True:
                from cym_detail_review import verify_review
                detail_receipt = verify_review(args, data, result, current_views,
                                               detail_cameras.get(args.get('view_id')))
                measured = True
        elif tool == 'split_surface_detail':
            from cym_detail_review import verify_edit
            detail_edits.append(verify_edit(detail_receipt, args, data))
            detail_receipt = None
        elif tool == 'inspect_panel_cuts':
            panel_receipt = None
            if data.get('proposal') and image:
                from cym_panel_review import verify_review
                panel_receipt = verify_review(current_views, args, data, result,
                                              camera_arguments=row_camera_args)
                measured = True
        elif tool == 'split_panel_cuts':
            from cym_panel_review import verify_edit
            panel_edits.append(verify_edit(panel_receipt, args, data))
            panel_receipt = None
        elif tool == 'inspect_tube_extensions':
            tube_receipt = None
            if data.get('proposal') and image:
                from cym_tube_review import verify_review
                tube_receipt = verify_review(current_views, args, data, result)
                measured = True
        elif tool == 'extend_tube':
            from cym_tube_review import verify_edit
            tube_edits.append(verify_edit(tube_receipt, args, data))
            tube_receipt = None
        elif tool == 'inspect_named_pieces':
            piece_receipt = None
            if data.get('proposal') and image:
                from cym_island_review import verify_review
                piece_receipt = verify_review(current_views, args, data, result)
        elif tool == 'split_named_pieces':
            from cym_island_review import verify_edit
            piece_edits.append(verify_edit(piece_receipt, args, data))
            piece_receipt = None
        elif tool == 'inspect_gaps':
            gap_receipt = None
            if data.get('proposal') and image:
                from cym_gap_review import verify_review
                gap_receipt = verify_review(current_views, args, data, result,
                                            camera_arguments=row_camera_args)
                measured = True
        elif tool == 'assign_gap':
            from cym_gap_review import verify_edit
            gap_edits.append(verify_edit(gap_receipt, args, data))
            gap_receipt = None
        elif tool == 'inspect_piece_rows':
            row_receipt = None
            if data.get('proposal') and image:
                from cym_piece_row_review import verify_review
                row_receipt = verify_review(current_views, args, data, result,
                                            camera_arguments=row_camera_args)
                measured = True
        elif tool == 'split_piece_row':
            from cym_piece_row_review import verify_edit
            row_edits.append(verify_edit(row_receipt, args, data))
            row_receipt = None
        elif tool == 'inspect_color_cuts':
            color_receipt = None
            if data.get('proposal') and image:
                from cym_color_review import verify_review
                color_receipt = verify_review(current_views, args, data, result)
                if required_color_review is not None:
                    reviewed_color |= (color_receipt[0] == required_color_review['proposal']
                                       and color_receipt[2] == required_color_review['index'])
        elif tool == 'split_color_cuts':
            from cym_color_review import verify_edit
            color_edits.append(verify_edit(color_receipt, args, data))
            color_receipt = None
        if organize_only and tool in ('set_paint_groups', 'revert_preview'):
            from cym_paint_groups import verify_group_edit
            edits.append(verify_group_edit(tool, args, data, len(edits) + 1))
        if tool == 'rotate_model' and image:
            direction = _direction(data)
            if direction is not None:
                if data.get('view_id') and data.get('filtered') is False:
                    if (gap_edits and data.get('revision') == preview['revision']
                            and data.get('mode') == 'named' and args.get('mode') == 'named'):
                        gap_checks.append(direction)
                    current_views[data['view_id']] = (data.get('revision'), direction)
                    detail_cameras[data['view_id']] = data['camera']
                    row_camera_args[data['view_id']] = args
                if all(direction @ prev < .99999 for prev in directions):
                    directions.append(direction)
                measured |= data.get('filtered') is True and any(args.get(key) for key in ('only', 'hide', 'clip'))
                if data.get('revision') == preview['revision']:
                    if data.get('mode') == 'grouped' and args.get('mode') == 'grouped':
                        from cym_paint_groups import full_frame
                        # Pre-autoFit logs still carry the original camera arguments.
                        if full_frame(args) and data.get('autoFit', True) is True:
                            group_views.append({**data, 'autoFit': True})
                    inspected |= data.get('mode') in ('labels', 'named')
        elif tool == 'inspect_assembly' and image:
            measured |= any(_positive(part, 'number') and type(part.get('firstFace')) is int
                            and type(part.get('endFace')) is int
                            and 0 <= part['firstFace'] < part['endFace'] <= len(preview['labels'])
                            for part in data.get('parts', []))
        elif tool == 'preview_patch' and image:
            measured |= bool(data.get('patch')) and _positive(data, 'faces') and _positive(data, 'area')
        elif tool == 'inspect_folds' and image:
            measured |= _positive(data, 'convexEdges') or _positive(data, 'concaveEdges')
        elif tool == 'inspect_peer' and _peer_evidence(data, image):
            compared = measured = True
        elif tool == 'preview_detail_scan':
            views = [row['viewId'] for row in data.get('observations', [])
                     if row.get('viewId') and not row.get('skip')
                     and (_positive(row, 'areaFraction') or _positive(row, 'missingComponentFaces'))]
            measured |= _multiview_evidence(data, image, views, seam=False)
        elif tool in ('preview_footwear_rim', 'preview_relief_refit'):
            measured |= _multiview_evidence(data, image, args.get('view_ids', []),
                                            seam=tool == 'preview_footwear_rim')
        elif tool == 'reference_image' and image:
            seen.add(args['index'])
        elif tool == 'submit_preview':
            if receipts is not None and (not preview_digest or data.get('previewSha256') != preview_digest):
                raise ValueError('Submitted preview does not match the native output digest')
            submitted = (data.get('submitted') is True and data.get('revision') == preview['revision']
                         and data.get('faceCount') == len(preview['labels']))
        else:
            measured |= _measured(tool, data)
    if terrace_edits != [step for step in preview.get('steps', []) if step['operation'] == 'terraces']:
        raise ValueError('Replayed relief steps differ from the reviewed plate edits')
    if not reviewed_color:
        raise ValueError('Inspect the preflight reference cuts before submitting this review')
    if color_edits != [step for step in preview.get('steps', []) if step['operation'] == 'color_cuts']:
        raise ValueError('Replayed reference cuts differ from the visible proposals')
    if piece_edits != [step for step in preview.get('steps', []) if step['operation'] == 'island_split']:
        raise ValueError('Replayed pieces differ from the inspected native components')
    if row_edits != [step for step in preview.get('steps', []) if step['operation'] == 'piece_row_split']:
        raise ValueError('Replayed piece rows differ from the inspected spatial order')
    if gap_edits != [step for step in preview.get('steps', []) if step['operation'] == 'gap_assign']:
        raise ValueError('Replayed gaps differ from the reviewed islands or destinations')
    if gap_edits and not any(a @ b <= np.cos(np.pi / 6) + 1e-7 for a in gap_checks for b in gap_checks):
        raise ValueError('Check the final gap assignment in two unfiltered named views 30 degrees apart')
    if panel_edits != [step for step in preview.get('steps', []) if step['operation'] == 'panel_cuts']:
        raise ValueError('Replayed panel cuts differ from the inspected surfaces')
    if tube_edits != [step for step in preview.get('steps', []) if step['operation'] == 'tube_extension']:
        raise ValueError('Replayed tube extensions differ from the inspected regions')
    if detail_edits != [step for step in preview.get('steps', []) if step['operation'] == 'surface_detail']:
        raise ValueError('Replayed detail steps differ from the inspected surface')
    if seam_edits != [step for step in preview.get('steps', []) if step['operation'] == 'contact_seam']:
        raise ValueError('Replayed contact seams differ from the inspected selections')
    if organize_only and edits != preview['steps']:
        raise ValueError('Recorded paint group commands differ from replay steps')
    if organize_only or preview.get('paintGroups'):
        from cym_paint_groups import verify_group_views
        verify_group_views(group_views, preview.get('paintGroups', []), organize_only)
        inspected = True
    if compare and not compared:
        raise ValueError('Compare stage has no successful peer inspection evidence')
    if len(directions) < 2 or not inspected or not measured or not submitted or seen != set(range(reference_count)):
        raise ValueError('Missing CYM result evidence for exploration or submission')
