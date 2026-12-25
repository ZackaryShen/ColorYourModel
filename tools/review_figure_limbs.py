"""Joint pass over one character's voted wrist/ankle splits from repartition_figure.py.

Use --previous-graph in successive local runs, then pass the final graph.json and
the matching --pose-replay directory here. Use --coverage-views to select
angles by measured visibility. One anonymous whole-body check, plus
one optional diagnostic trace per disputed limb with --reobserve. With
--compare-terminals, disputed tips with traced attachments can trigger one
extra shape request, including when whole views only see the extremity.
With --coverage-views and --compare-terminals, unrecognized contacts may trigger one
additional full-model batch focused on those contacts.
With --trace-attachments, unresolved conflicts may trigger a three-view path
check and one isolated shape check per eligible cut.
With --review-knees, one additional blind request per eligible measured leg
checks the two surface cores after whole-body approval. When the reconstructed
chain and pelvis route agree, the visual request checks for contradictions
instead of naming the cores. With --reobserve one misplaced grid cell alongside
two located views, or a panel-qualified clear reply, can trigger one
color-swapped check from new angles. A lone four-view leg without held-out support can request one
extra pose sweep per model with --reobserve. An unresolved ankle can still have a separate chain preview without
changing the ankle decision. With no previous
cut for an attempted parent, paired thigh and shin sections can also
trigger one blind request if the shin routes toward the pelvis. A retained
leg without an ankle frame is also checked if its entire measured shin was
assigned to the foot. A confirmed conflict withholds the cut. These appear
separately under bendReviews and cannot authorize an ankle, a foot, a material
or a paint mask. Both paths require status 'preview' for kneeSide and shin. additionalKnee and additionalShin
are cross-label suggestions for inspection only. The leg remains intact.
Use paintable.faces for the surface preview. selectedNode identifies the
underlying anatomical region. The original local node stays in node.
The wrist or ankle boundary still requires review. The result references
the original graph nodes. Pass reviewed-graph.json to the next --previous-graph
to exclude vetoed local decisions. The original graph is left untouched.
"""
import argparse
from copy import copy
from itertools import combinations
import json
import subprocess
from pathlib import Path

import numpy as np

from figure_constellation import VIEWS, review
from figure_graph import FigureGraph
from figure_vote import VOTERS
from figure_routes import root_paths, same_branch, separate
from figure_pose import origin_support, pose_views, reconstruct, review_origin
from repartition_figure import add_grid, infer


def repeated_cut(current, history):
    """Require the exact same faces from two distinct, non-inherited localizations."""
    body = current['proposal']['body']
    link = current['expected']

    def supported(row):
        decision = row.get('decision') or {}
        review = row.get('review') or {}
        return (row.get('geometry') and not row.get('historyChoice') and not row.get('terminalConflict')
                and set(row.get('voters') or ()) == set(VOTERS) and row.get('expected') == link
                and decision.get('status') in ('preview', 'anatomy') and decision.get('body') == body
                and decision.get('joint') == link['joint'] and review.get('body') == body
                and review.get('shapeDecision') == 'keep' and all(review.get(k) == v for k, v in link.items()))

    locate = current.get('inputs', {}).get('locate')
    return bool(locate and supported(current) and any(
        row.get('inputs', {}).get('locate') not in (None, '', locate) and supported(row)
        for row in history))


def collect(scene, labels, controls):
    tips, upstream, records = {}, {}, {}
    for label, node, distal, ids, observation in scene.terminal_splits():
        key = str(label)
        if key in tips:
            raise ValueError('Resolve competing cuts of the same parent before joint review')
        tips[key] = np.zeros(len(labels), bool)
        tips[key][ids] = True
        upstream[key] = (labels == label) & ~tips[key]
        history = next(rows for candidate, rows in scene.split_history(label) if candidate == node)
        records[key] = dict(node=node, distal=distal, observation=observation,
                            repeated=repeated_cut(observation['evidence'], history))
    for label in controls:
        if str(label) in tips or not (labels == label).any():
            raise ValueError('Expected a distinct existing control region')
        tips[str(label)] = labels == label
    return tips, upstream, records


def choose(records, reports, routes, origins):
    """Allocate a terminal at most once. Missing slots are never positive evidence."""
    decisions = {}
    for key, record in records.items():
        ev = record['observation']['evidence']
        verdict, local = ev['review'], ev['decision']
        report = reports[key]
        kind = 'arm' if ev['expected']['joint'] == 'wrist' else 'leg'
        signed = local['status'] in ('preview', 'anatomy')
        route = routes.get(key, {}).get('kind')
        trace = origins.get(key) or {}
        root = {'shoulder': 'arm', 'hip': 'leg'}.get(trace.get('root')) if trace.get('roots') == 3 else None
        entry = decisions[key] = dict(status='review', kind=None, distal=record['distal'],
                                      node=record['node'], local=local, reason='insufficient evidence')
        terminal = 'hand' if kind == 'arm' else 'foot'
        confirmed = (report['kind'] == kind and report['terminal'] == terminal
                     and report['segments'] == ['terminal'] and report['status'] != 'conflict')
        entry['terminalCorroborated'] = confirmed
        if ev.get('terminalConflict'):
            entry['reason'] = local['reason']
        elif not report['observations']:
            entry['reason'] = 'missing or invalid joint review'
        elif verdict.get('shapeDecision') != 'keep':
            entry['reason'] = 'shape objection'
        elif (route and route != kind) or (root and root != kind):
            entry['reason'] = 'opposite torso attachment'
        elif (signed and record.get('repeated') and route == kind and report['status'] == 'supported'
              and report['kind'] == kind and report['terminal'] == terminal
              and report['segments'] == ['middle', 'terminal']):
            # The limb is consistent but the reviewer disputes how far the
            # highlight extends. Do not endorse the seam or use it as an anchor.
            entry.update(kind=kind, status='anatomy', boundaryReview=True,
                         reason='repeated cut with disputed terminal extent')
        elif (report['status'] == 'conflict' or report['kind'] not in ('unknown', kind)
              or (report['segments'] and report['segments'] != ['terminal'])):
            entry['reason'] = 'contradictory whole-body observations'
        elif signed and ev.get('contact'):
            if confirmed:
                entry.update(kind=kind, status='anatomy', boundaryReview=True, surface=None,
                             body=terminal, reason='open contact corroborated by whole-body views')
            else:
                entry['reason'] = 'unconfirmed open contact'
        elif signed:
            entry.update(kind=kind, status='retained', reason='consistent existing split')
        elif (confirmed and local.get('suggestion') == terminal
              and local.get('jointCandidate') == ev['expected']['joint']
              and ev['geometry'] and root == kind and (ev.get('branch') or {}).get('kind') == kind):
            entry.update(kind=kind, status='pending', reason='origin requires independent corroboration')

    blocked = set()
    for a, b in combinations(decisions, 2):
        left, right = decisions[a], decisions[b]
        if not left['kind'] or not right['kind']:
            continue
        ea, eb = [records[k]['observation']['evidence'] for k in (a, b)]
        if same_branch(ea, eb) or reports[a]['relations'][b]['status'] == 'same':
            blocked.update((a, b))
    for kind in ('arm', 'leg'):
        slots = [k for k, d in decisions.items() if d['kind'] == kind and k not in blocked]
        if len(slots) > 2:
            # Do not arbitrarily break ties or infer a missing hand from two feet.
            anchored = [k for k in slots if routes.get(k, {}).get('kind') == kind
                        and decisions[k]['status'] == 'retained']
            blocked.update(k for k in slots if len(anchored) != 2 or k not in anchored)
    for k in blocked:
        decisions[k].update(status='review', kind=None, reason='nonexclusive terminal assignment')

    for k, entry in decisions.items():
        if entry['status'] != 'pending':
            continue
        kind = entry['kind']
        rivals = [t for t, d in decisions.items() if d['status'] == 'retained' and d['kind'] != kind
                  and d['terminalCorroborated'] and d['local'].get('joint')
                  and routes.get(t, {}).get('kind') == d['kind']]
        # Occlusion can hide an entire foot. Test distinctness on the actual
        # mesh rather than extrapolating across a missing camera observation.
        if (len(rivals) == 2 and k in routes
                and all(separate(routes[a], routes[b]) for a, b in combinations([k, *rivals], 2))
                and all(reports[a]['relations'][b]['observations']
                        and reports[a]['relations'][b]['status'] not in ('same', 'conflict')
                        for a, b in combinations([k, *rivals], 2))):
            entry.update(status='anatomy', reason='independent origin and two distinct opposite limbs',
                         body='hand' if kind == 'arm' else 'foot', selectedNode=entry['distal'],
                         surface=None, anchors=rivals)
        else:
            entry.update(status='review', kind=None)
    return decisions


def visual_context(v, f, labels, tips, upstream):
    """Complete truncated close-ups with a dominant edge-connected neighbor in gray."""
    from figure_joints import _boundary_pairs

    context = dict(upstream)
    for key, mask in upstream.items():
        edges, pairs = _boundary_pairs(f, tips[key], len(v))
        if not len(edges):
            continue
        # Compare physical lengths, not triangle counts. A minority contact
        # (base, adjacent knee or prop) cannot supply the missing outline.
        lengths = np.linalg.norm(v[edges[:, 0]]-v[edges[:, 1]], axis=1)
        ids, inverse = np.unique(labels[pairs[:, 1]], return_inverse=True)
        shared = np.bincount(inverse, weights=lengths)
        dominant = shared.argmax()
        if ids[dominant] != int(key) and shared[dominant] > lengths.sum()/2:
            context[key] = mask | (labels == ids[dominant])
    return context


def unseen_contacts(decisions, reports):
    """Allow a second look only for valid abstentions, never against a visible objection."""
    for key, entry in decisions.items():
        report = reports[key]
        if entry['reason'] != 'unconfirmed open contact' or report['status'] != 'uncertain':
            continue
        views = report['observations']
        if len(views) != len(VIEWS) or any(row['kind'] != 'unknown' for row in views):
            continue
        if all(rel['status'] in ('different', 'unknown') and len(rel['observations']) == len(VIEWS)
               for rel in report['relations'].values()):
            yield key


def focus_contacts(args, v, f, az, el, tips, context, keys, reports):
    """Reframe the whole model. Preserve the original inter-limb relationships."""
    probe = copy(args)
    probe.output = args.output / 'focus'
    probe.output.mkdir()
    if args.replay:
        probe.replay = args.replay / 'focus'
    # Offset by half a yaw step to avoid repeating any camera in the first sweep.
    extra = review(probe, v, f, az+15, el, {k: tips[k] for k in keys}, infer,
                   upstream={k: context[k] for k in keys})
    from figure_terminals import _distinct
    merged = dict(reports)
    for key, report in extra.items():
        if (report['status'] == 'conflict' or report['kind'] != 'arm' or report['terminal'] != 'hand'
                or report['segments'] != ['terminal']
                or any(rel['status'] in ('same', 'conflict') for rel in report['relations'].values())):
            continue
        # The new framing omits other highlights. An unknown pair must be
        # separable in 3D before we accept a second tip without pair votes.
        if any(rel['status'] == 'unknown' and not _distinct(v, f, tips[key], tips[other])
               for other, rel in reports[key]['relations'].items()):
            continue
        merged[key] = dict(report, relations=reports[key]['relations'])
    return extra, merged


def bend_review_ankles(decisions, records, routes, origins, tips):
    """Collect unresolved ankle parents and any corroborated foot masks to exclude."""
    unresolved = {}
    for key, decision in decisions.items():
        if decision['status'] != 'review' or not decision.get('terminalCorroborated'):
            continue
        evidence = records[key]['observation']['evidence']
        if evidence['expected']['joint'] != 'ankle' or evidence.get('terminalConflict'):
            continue
        if decision['reason'] == 'insufficient evidence':
            unresolved[int(key)] = None
            continue
        # A local abstention about shape leaves room for an independent
        # review of the leg, provided the confirmed foot stays out of it.
        local = evidence['review']
        origin = origins.get(key) or {}
        if (decision['reason'] == 'shape objection' and local.get('shapeDecision') == 'review'
                and local.get('body') == 'leg' and evidence.get('geometry')
                and routes.get(key, {}).get('kind') == 'leg'
                and not (origin.get('roots') == 3 and origin.get('root') == 'shoulder')):
            unresolved[int(key)] = tips[key]
    return unresolved


def withhold_ankles(scene, decisions, bends):
    """Withhold a contradicted boundary, never promote a disputed knee."""
    blocked = {key for key, review in bends.items()
               if review.get('ankleConflict') or review.get('boundaryUnresolved')}
    for key in blocked:
        status = 'anatomy' if bends[key].get('ankleConflict') else 'review'
        decisions[key].update(status=status, selectedNode=None, boundaryReview=True,
                              terminalCorroborated=False, reason='measured shin inside proposed foot')
        scene.set_active_split(int(key))
    for entry in decisions.values():
        if not blocked.isdisjoint(entry.get('anchors', [])):
            entry.update(status='review', selectedNode=None, reason='terminal anchor withheld')


def _second_pose(args, v, f, az, el, skeleton):
    from figure_chain_views import match_second_pose, needs_second_pose
    if not needs_second_pose(skeleton):
        return {}
    probe = copy(args)
    probe.output = args.output / 'chain-check'
    if args.replay:
        probe.replay = args.replay / 'chain-check'
    try:
        probe.output.mkdir()
        # Half the separation between the front and nearest side camera.
        angles, reply = pose_views(probe, v, f, az+30, el, infer, add_grid)
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}
    return match_second_pose(skeleton, reconstruct(v, angles, reply))


def run(args):
    mesh = args.mesh
    v = np.fromfile(mesh/'v', '<f4').reshape(-1, 3)
    f = np.fromfile(mesh/'f', '<u4').reshape(-1, 3)
    labels = np.fromfile(mesh/'labels', '<u4')
    az, el = json.loads((mesh/'camera.json').read_text())
    scene = FigureGraph.open(v, f, labels, args.graph)
    tips, upstream, records = collect(scene, labels, args.control)
    review_knees = getattr(args, 'review_knees', False)
    unsplit = [k for k in scene.unsplit_parents() if str(k) not in tips] if review_knees else []
    if not tips and not unsplit:
        raise ValueError('No wrist/ankle splits or controls to review')
    args.output.mkdir(parents=True, exist_ok=False)
    pose = copy(args)
    pose.replay = args.pose_replay
    angles, reply = pose_views(pose, v, f, az, el, infer, add_grid)
    skeleton = reconstruct(v, angles, reply)
    if review_knees:
        from figure_chain_views import chain_views
        skeleton['validationFits'] = chain_views(v, angles, reply, skeleton)
        if args.reobserve:
            skeleton['validationFits'].update(_second_pose(args, v, f, az, el, skeleton))

    def check_bends(cuts, unresolved=None):
        from figure_knee_review import review_unsplit
        parents = unsplit + list(cuts) + list(unresolved or {})
        if not parents:
            return {}
        protected = scene.reserved_parents() | {int(k) for k in tips}
        return review_unsplit(args, v, f, labels, az, parents, skeleton, infer,
                              reserved=np.isin(labels, list(protected)), cuts=cuts, unresolved=unresolved)

    if not tips:
        bends = check_bends({})
        scene.save(args.output/'reviewed-graph.json')
        return dict(decisions={}, bendReviews=bends, trunk=skeleton['trunk'],
                    poseInput=(args.pose_replay/'pose.sha256').read_text())
    routes = root_paths(v, f, skeleton['trunk'], tips, upstream)
    context = visual_context(v, f, labels, tips, upstream) if getattr(args, 'coverage_views', False) else upstream
    reports = review(args, v, f, az, el, tips, infer, upstream=context)
    origins = {}
    for key, record in records.items():
        ev = record['observation']['evidence']
        route = routes.get(key)
        if ev.get('origin'):
            origins[key] = ev['origin']
        elif (args.reobserve and route and route['kind'] and
              route['kind'] != ('arm' if ev['expected']['joint'] == 'wrist' else 'leg')):
            probe = copy(args)
            probe.output = args.output / key
            probe.output.mkdir()
            if args.replay:
                probe.replay = args.replay / key
            probe.branch = route
            answer = review_origin(probe, v, f, az, el, infer)
            origins[key] = origin_support(answer, 'arm') or origin_support(answer, 'leg')
    decisions = choose(records, reports, routes, origins)
    focused = {}
    original = reports
    compare = getattr(args, 'compare_terminals', False) or getattr(args, 'trace_attachments', False)
    if getattr(args, 'coverage_views', False) and compare:
        keys = list(unseen_contacts(decisions, reports))
        if keys:
            focused, reports = focus_contacts(args, v, f, az, el, tips, context, keys, reports)
            decisions = choose(records, reports, routes, origins)
    comparisons = {}
    if compare:
        from figure_terminals import adjudicate
        comparisons = adjudicate(args, scene, v, f, tips, upstream, records, decisions,
                                 reports, routes, origins, infer)
        if getattr(args, 'trace_attachments', False):
            from figure_attachment import review_attachments
            review_attachments(args, v, f, tips, records, decisions, reports, routes,
                               origins, comparisons, infer)
    bends = {}
    if review_knees:
        cuts = {int(k): tips[k] for k, d in decisions.items()
                if d['kind'] == 'leg' and d['status'] == 'retained'
                and not d.get('boundaryReview') and d.get('selectedNode', d['node']) != d['distal']
                and not records[k]['observation']['evidence'].get('ankleFrame')}
        unresolved = bend_review_ankles(decisions, records, routes, origins, tips)
        bends = check_bends(cuts, unresolved)
        withhold_ankles(scene, decisions, bends)
    for key, entry in decisions.items():
        entry.setdefault('selectedNode', None if entry['status'] == 'review' else entry['node'])
        evidence = records[key]['observation']['evidence']
        # Preserve independently traced objections, even if their identity is
        # unresolved. Only revoke support from a rejected local positive.
        if ((entry['status'] == 'review' or entry.get('boundaryReview'))
                and entry['local']['status'] in ('preview', 'anatomy')):
            scene.withhold_support(int(key), entry['node'], evidence['id'], entry['reason'])
    from figure_exposure import paintable_sets
    selections = {k: scene.face_indices(d['selectedNode']) for k, d in decisions.items()
                  if d['selectedNode'] and d['status'] != 'review'}
    for key, surface in paintable_sets(args.output, v, f, selections).items():
        decisions[key]['paintable'] = surface
    if review_knees:
        from figure_knee_review import review_leg
        reserved = np.isin(labels, list(scene.reserved_parents() | {int(k) for k in tips}))
        for key in selections:
            if key in bends:
                continue
            review_leg(args, v, f, az, key, decisions[key], records[key]['observation']['evidence'],
                       infer, reserved, skeleton,
                       foot=tips[key] if decisions[key].get('terminalCorroborated') else None)
    scene.save(args.output/'reviewed-graph.json')
    return dict(decisions=decisions, origins=origins, terminalChecks=comparisons,
                **(dict(bendReviews=bends) if unsplit or bends else {}),
                routes=routes, reports=original, focused=focused, trunk=skeleton['trunk'],
                anatomicalTrunk=skeleton.get('anatomicalTrunk'),
                poseInput=(args.pose_replay/'pose.sha256').read_text(),
                reviewInput=((args.replay or args.output)/'constellation.sha256').read_text())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('mesh', 'graph', 'output'):
        parser.add_argument(name, type=Path)
    parser.add_argument('--pose-replay', required=True, type=Path)
    parser.add_argument('--control', type=int, action='append', default=[],
                        help='Also review an unsplit region without assigning it a joint.')
    parser.add_argument('--coverage-views', action='store_true',
                        help='Choose four separated cameras by visibility of the least exposed regions.')
    parser.add_argument('--compare-terminals', action='store_true',
                        help='Check traced hand/foot reversals with paired isolated and in-place views.')
    parser.add_argument('--trace-attachments', action='store_true',
                        help='Include terminal comparison and verify disputed cuts along visible surface paths.')
    parser.add_argument('--review-knees', action='store_true',
                        help='Check knee and shin cores on accepted legs or unsplit bent parents.')
    parser.add_argument('--reobserve', action='store_true')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--relay', type=Path)
    mode.add_argument('--replay', type=Path)
    options = parser.parse_args()
    result = run(options)
    (options.output/'result.json').write_text(json.dumps(result, indent=2, ensure_ascii=False))
    summary = result['decisions']
    if result.get('bendReviews'):
        summary = dict(decisions=summary, bendReviews=result['bendReviews'])
    print(json.dumps(summary, indent=2))
