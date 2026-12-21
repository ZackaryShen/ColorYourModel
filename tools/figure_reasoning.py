"""Reconcile independent observations only after the geometry vote has passed."""
import hashlib
import json

from figure_layers import BODY


JOINTS = {
    ('hand', 'arm'): 'wrist', ('arm', 'torso'): 'shoulder',
    ('leg', 'foot'): 'ankle', ('leg', 'torso'): 'hip',
    ('head', 'neck'): 'neck', ('head', 'torso'): 'neck', ('neck', 'torso'): 'neck',
}


def attachment(body, role_check):
    """Require a unique anatomical counterpart on the other side of the cut."""
    other = {role.split('/')[0] for role, detail in role_check.items()
             if not detail['target'] and '/' in role}
    if len(other) != 1:
        return None
    neighbor = other.pop()
    joint = JOINTS.get((body, neighbor)) or JOINTS.get((neighbor, body))
    if joint:
        return dict(joint=joint, neighbor=neighbor)


def resolve(layers, expected, geometry, verdict, history):
    """A shape objection, a different body, or conflicting history blocks promotion."""
    body, surface = layers['body'], layers['surface']
    seen = verdict.get('body'), verdict.get('surface')
    observed = verdict.get('joint'), verdict.get('neighbor')
    agrees = expected and observed == (expected['joint'], expected['neighbor'])

    def decision(status, reason):
        return dict(status=status, reason=reason,
                    body=body if status != 'review' else None,
                    surface=surface if status == 'preview' else None,
                    joint=expected['joint'] if agrees and geometry and status != 'review' else None)

    if verdict.get('shapeDecision') != 'keep':
        return decision('review', 'unverified shape or coverage')
    if seen[0] != body:
        return decision('review', 'body identity conflict')
    if expected and not agrees:
        return decision('review', 'unconfirmed anatomical neighbor')
    previous = [row['decision'] for row in history
                if isinstance(row.get('decision'), dict) and row['decision'].get('body')]
    if any(row['body'] != body for row in previous):
        return decision('review', 'prior body conflict')
    if expected and any(row.get('joint') not in (None, expected['joint']) for row in previous):
        return decision('review', 'prior joint conflict')
    conflict = any(row.get('surface') not in (None, surface) for row in previous)
    if surface == 'unknown':
        if (body == 'leg' and agrees and geometry and expected['joint'] == 'ankle'
                and seen[1] in ('skin', 'clothing', 'armor', 'unknown')):
            return decision('anatomy', 'surface undecided')
        return decision('review', 'unresolved surface')
    if verdict['decision'] == 'keep' and not conflict:
        return decision('preview', 'independent agreement')
    # Only a joint separating two distinct anatomical segments can survive
    # a material disagreement. Never reinterpret a hair/face or costume split.
    if (agrees and geometry and body in BODY and surface in ('skin', 'clothing', 'armor')
            and seen[1] in ('skin', 'clothing', 'armor', 'unknown')):
        return decision('anatomy', 'surface undecided')
    return decision('review', 'unresolved surface')


def opposed_terminal(scene, label, parent, selected, areas, body, expected):
    """Compare distal surfaces even if the selected side changed between rounds."""
    import numpy as np
    from figure_vote import MIN_IOU

    joint = expected['joint']
    if joint not in ('wrist', 'ankle'):
        return None
    current = selected[parent] if body in ('hand', 'foot') else ~selected[parent]
    other, tip, root = (('ankle', 'foot', 'hip') if joint == 'wrist' else
                        ('wrist', 'hand', 'shoulder'))
    weights = areas[parent]

    def overlap(a, b):
        union = weights[a | b].sum()
        return float(weights[a & b].sum() / union) if union else 0.

    for node, entries in scene.split_history(label):
        for row in entries:
            if (row.get('historyChoice') or (row.get('expected') or {}).get('joint') != other
                    or not row.get('geometry')):
                continue
            prior = row.get('decision', {})
            origin = row.get('origin') or {}
            # A disputed identity with three traced roots can block a reversal,
            # but it can never turn into a positive hand/foot vote.
            signed = prior.get('status') in ('anatomy', 'preview') and prior.get('joint') == other
            traced = (prior.get('suggestion') == tip and origin.get('root') == root
                      and origin.get('roots') == 3 and prior.get('jointCandidate') == other)
            if not signed and not traced:
                continue
            mask = np.zeros_like(parent)
            mask[scene.face_indices(node)] = True
            old = mask[parent] if row['proposal']['body'] == tip else ~mask[parent]
            distal, proximal = overlap(old, current), overlap(~old, ~current)
            if min(distal, proximal) >= MIN_IOU:
                return dict(node=node, source=row['id'], joint=other,
                            distalIoU=distal, proximalIoU=proximal)


def reconcile(args, proposal, selected, record, joints, result, areas):
    meta = record['cuts'][record['winner']]
    seam = joints['seam']
    expected = attachment(proposal.layers['body'], meta['roleCheck'])
    geometry = seam['supported']
    if expected and meta.get(expected['joint'], {}).get('terminals'):
        geometry = True
    verdict = result['verdict']
    if not expected:
        verdict['shapeDecision'] = verdict['decision']
    history = args.scene.history(args.label, selected)
    contact = meta.get('contact', {}).get('contact')
    continuation = bool(contact and seam.get('bestContinuation'))
    decision = resolve(proposal.layers, expected, geometry or continuation, verdict, history)
    disputed = record['vote'].get('surfaceDispute')
    if disputed and decision.get('body'):
        decision.update(status='anatomy', surface=None, reason='surface differs across views')
    if contact and not continuation:
        decision = dict(status='review', body=None, surface=None, joint=None,
                        reason='missing open contact continuation')
    elif contact and decision['body']:
        # Open sections establish direction but cannot certify the exact seam.
        decision.update(status='anatomy', surface=None, joint=None, jointCandidate='wrist',
                        reason='open contact requires boundary review')
    archive = args.replay or args.output
    inputs = {stage: (archive/(stage+'.sha256')).read_text() for stage in ('locate', 'verify')}
    for stage in ('locate', 'verify'):
        reply = json.loads((archive/(stage+'.json')).read_text())
        inputs[stage+'Reply'] = hashlib.sha256(json.dumps(reply, sort_keys=True).encode()).hexdigest()
    fields = ('body', 'surface', 'joint', 'neighbor', 'shapeDecision', 'decision')
    if contact or record['vote'].get('crossCheck'):
        inputs['firstLocate'] = (archive.parent/'locate.sha256').read_text()
    if contact:
        reply = json.loads((archive.parent/'locate.json').read_text())
        inputs['firstReply'] = hashlib.sha256(json.dumps(reply, sort_keys=True).encode()).hexdigest()
    evidence = dict(inputs=inputs, proposal=proposal.layers, roles=meta['roleCheck'],
                    expected=expected, geometry=geometry, voters=record['vote']['voters'],
                    cameraGroups=record['vote']['cameraGroups'],
                    review={key: verdict.get(key) for key in fields})
    ankle = meta.get('ankle')
    if ankle and ankle.get('terminals') and proposal.layers['body'] == 'leg':
        evidence['ankleFrame'] = {key: ankle[key] for key in ('center', 'axis', 'radius', 'terminals')}
    if record['vote'].get('shaftGuide'):
        evidence['shaftGuide'] = record['vote']['shaftGuide']
    if disputed:
        evidence['surfaceDispute'] = disputed
    if contact:
        evidence['contact'] = dict(meta['contact'], atlasCheck=record['vote']['atlasCheck'])
    if record['vote'].get('historyChoice'):
        evidence['historyChoice'] = record['vote']['historyChoice']
    if getattr(args, 'skeleton', False):
        evidence.update(branch=args.branch, alternate=proposal.alternate)
        inputs['pose'] = args.pose_key
        if getattr(args, 'pose_fit_key', None):
            inputs['poseFit'] = args.pose_fit_key
        # Without a fitted limb, two local views can agree on the wrong
        # anatomy. A clear opposite attachment vetoes even a plausible seam.
        if (not args.branch and getattr(args, 'trunk', None) is not None and expected
                and expected['joint'] in ('wrist', 'ankle') and decision['body']):
            from figure_routes import root_paths
            parent = args.mesh_labels == args.label
            distal = selected if decision['body'] in ('hand', 'foot') else parent & ~selected
            path = root_paths(args.vertices, args.faces, args.trunk,
                              {args.label: distal}, {args.label: parent & ~distal}).get(args.label)
            if path:
                result['route'] = evidence['route'] = path
                expected_kind = 'arm' if expected['joint'] == 'wrist' else 'leg'
                if path['kind'] and path['kind'] != expected_kind:
                    decision = dict(status='review', reason='opposite torso attachment',
                                    body=None, surface=None, joint=None)
                    result['reviewCandidate'] = meta['directory']
        if 'origin' in result:
            inputs['origin'] = (archive/'origin.sha256').read_text()
            support = evidence['origin'] = result['origin']
            # A proximal trace can explain a disagreement, never override
            # blind identity rejection or create a confirmed surface.
            if (expected and support and support['roots'] == 3 and decision['reason'] == 'body identity conflict'
                    and not any(row.get('decision', {}).get('body') not in (None, proposal.layers['body'])
                                for row in history)):
                decision['suggestion'] = proposal.layers['body']
                decision['jointCandidate'] = expected['joint']
                result['reviewCandidate'] = meta['directory']
    if decision['body'] and expected and expected['joint'] in ('wrist', 'ankle') and args.previous_graph:
        parent = args.mesh_labels == args.label
        conflict = opposed_terminal(args.scene, args.label, parent, selected, areas,
                                    decision['body'], expected)
        if conflict:
            evidence['terminalConflict'] = result['terminalConflict'] = conflict
            decision = dict(status='review', reason='conflicting historical attachment',
                            body=None, surface=None, joint=None)
            result['reviewCandidate'] = meta['directory']
    if decision['body'] and expected and not geometry and seam.get('bestContinuation'):
        decision['jointCandidate'] = expected['joint']
    evidence['decision'] = decision
    evidence['id'] = hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()
    node = args.scene.observe(args.label, selected, joints, evidence)
    if expected and expected['joint'] in ('ankle', 'wrist'):
        result['requiresJointReview'] = True
    result.update(resolution=decision, node=node, evidenceId=evidence['id'], status=decision['status'],
                  preview=meta['directory'] if decision['status'] == 'preview' else None)
    if decision['status'] == 'anatomy':
        result['anatomyPreview'] = meta['directory']


def pair_witness(proposal, record, eligible, angles):
    """Only insufficient camera coverage can be repaired by reobservation."""
    vote, cuts = record['vote'], record['cuts']
    if (vote['reason'] != 'insufficient_votes' or 'ABC' not in eligible or not proposal.layers
            or any(not score['agrees'] for score in vote['pair_scores'])):
        return None
    for cut in cuts.values():
        # No unseen markers means no vote. A single actual held-out
        # objection must still veto the batch.
        if cut.get('excluded') == 'omitted view unconfirmed' and cut.get('heldOut') == {}:
            if any(not role['agrees'] for role in cut.get('roleCheck', {}).values()):
                return None
            continue
        if cut.get('excluded') not in (None, 'insufficient anchors'):
            return None
    if len(vote['voters']) == 1:
        key = vote['voters'][0]
    elif not vote['voters'] and cuts['ABC'].get('ankle', {}).get('terminals'):
        # An ankle may be visible on only one side in each camera pair.
        # Its full atlas must face a separate measured atlas, never itself.
        key = 'ABC'
    else:
        return None
    link = attachment(proposal.layers['body'], cuts[key]['roleCheck'])
    if not link:
        return None
    withdrawn = cuts[key].get(link['joint'], {}).get('withdrawn', {})
    rows = [{**row, **{side: [i for i in row[side] if i not in withdrawn.get(row['view'], {}).get(side, [])]
                        for side in ('positive', 'negative')}} for row in proposal.rows]
    cameras = {(az % 360, el) for row, (az, el) in zip(rows, angles)
               if row['view'] in key and (row['positive'] or row['negative'])}
    return dict(key=key, cameras=cameras, mask=eligible[key], layers=proposal.layers,
                measuredAnkle=bool(cuts[key].get('ankle', {}).get('terminals')), link=link, rows=rows)


def same_joint_different_finish(first, second):
    """Permit disagreement about a covering only on one whole segment of a limb."""
    if not first or not second or first.alternate or second.alternate:
        return False
    def endpoints(proposal):
        if not proposal.layers or proposal.target != {proposal.name}:
            return None
        body = proposal.layers['body']
        neighbor = {'hand': 'arm', 'leg': 'foot'}.get(body)
        roles = set(proposal.roles.values())
        if (neighbor and proposal.layers['surface'] in ('skin', 'clothing', 'armor')
                and len(roles) == 2 and proposal.name in roles):
            other = (roles - proposal.target).pop()
            if other.startswith(neighbor + '/'):
                return body, other
    ends = endpoints(first)
    return bool(ends and ends == endpoints(second) and first.name != second.name)


def cross_check(first, second, areas, baseline, *, full_atlas=False):
    """Require disjoint camera sets, reciprocal anchors and agreement on both sides."""
    import numpy as np
    from figure_vote import MIN_IOU

    counts = (2, 3) if full_atlas else (2,)
    if (not first or not second or first['link'] != second['link'] or
            first['layers'] != second['layers'] or not first['cameras'].isdisjoint(second['cameras'])
            or any(len(row['cameras']) not in counts for row in (first, second))):
        return None
    if (first['link']['joint'] == 'ankle' and 'ABC' in (first['key'], second['key'])
            and not all(row.get('measuredAnkle') for row in (first, second))):
        return None
    a, b = first['mask'], second['mask']
    for source, other in ((first, second), (second, first)):
        for side, expected in [('positive', True), ('negative', False)]:
            seen = {i for row in other['rows'] for i in row[side]}
            ids = {i for row in source['rows'] if row['view'] in source['key'] for i in row[side]}
            if not ids - seen or any(other['mask'][i] != expected or baseline[i] != expected for i in ids):
                return None

    def overlap(x, y):
        union = areas[x | y].sum()
        return float(areas[x & y].sum() / union) if union else 0.

    # Areas outside the mixed region must be zero. The baseline is never an extra voter.
    target = min(overlap(a, b), overlap(a, baseline), overlap(b, baseline))
    remainder = min(overlap(~a, ~b), overlap(~a, ~baseline), overlap(~b, ~baseline))
    if not np.isfinite([target, remainder]).all() or min(target, remainder) < MIN_IOU:
        return None
    return dict(disputed_area=float(areas[a ^ b].sum()), voters=['first/' + first['key'], 'second/' + second['key']],
                cameras=[sorted(row['cameras']) for row in (first, second)],
                target_iou=target, complement_iou=remainder)


def needs_joint_view(result, layers):
    """When every cut fails patch coverage, try new cameras, never relax coverage."""
    if not layers or result['status'] != 'no geometry consensus':
        return False
    record = result['competition']
    cuts = record['cuts']
    return (record['vote']['reason'] == 'insufficient_votes' and 'ABC' in cuts and
            all(cut.get('excluded') == 'region evidence' for cut in cuts.values()) and
            attachment(layers['body'], cuts['ABC']['roleCheck']) is not None)
