"""Joint pass over one character's voted wrist/ankle splits from repartition_figure.py.

Use --previous-graph in successive local runs, then pass the final graph.json and
the matching --pose-replay directory here. One anonymous whole-body check, plus
one optional diagnostic trace per disputed limb with --reobserve. The result references
the original graph nodes. No mesh, material, or prior observations are overwritten.
"""
import argparse
from copy import copy
from itertools import combinations
import json
from pathlib import Path

import numpy as np

from figure_constellation import review
from figure_graph import FigureGraph
from figure_routes import root_paths, separate
from figure_pose import origin_support, pose_views, reconstruct, review_origin
from repartition_figure import add_grid, infer


def collect(scene, labels, controls):
    tips, upstream, records = {}, {}, {}
    for label, node, distal, ids, observation in scene.terminal_splits():
        key = str(label)
        if key in tips:
            raise ValueError('Resolve competing cuts of the same parent before joint review')
        tips[key] = np.zeros(len(labels), bool)
        tips[key][ids] = True
        upstream[key] = (labels == label) & ~tips[key]
        records[key] = dict(node=node, distal=distal, observation=observation)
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
        if not report['observations']:
            entry['reason'] = 'missing or invalid joint review'
        elif verdict.get('shapeDecision') != 'keep':
            entry['reason'] = 'shape objection'
        elif (route and route != kind) or (root and root != kind):
            entry['reason'] = 'opposite torso attachment'
        elif (report['status'] == 'conflict' or report['kind'] not in ('unknown', kind)
              or (report['segments'] and report['segments'] != ['terminal'])):
            entry['reason'] = 'contradictory whole-body observations'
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
        branches = [e.get('branch') for e in (ea, eb)]
        # Indices identify slots only within one reconstructed skeleton.
        fit = ea['inputs'].get('poseFit')
        same_branch = (all(branches) and fit and fit == eb['inputs'].get('poseFit')
                       and (branches[0]['index'] == branches[1]['index']
                            or not set(branches[0]['sources'].items()).isdisjoint(branches[1]['sources'].items())))
        if same_branch or reports[a]['relations'][b]['status'] == 'same':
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
                         anchors=rivals)
        else:
            entry.update(status='review', kind=None)
    return decisions


def run(args):
    mesh = args.mesh
    v = np.fromfile(mesh/'v', '<f4').reshape(-1, 3)
    f = np.fromfile(mesh/'f', '<u4').reshape(-1, 3)
    labels = np.fromfile(mesh/'labels', '<u4')
    az, el = json.loads((mesh/'camera.json').read_text())
    scene = FigureGraph.open(v, f, labels, args.graph)
    tips, upstream, records = collect(scene, labels, args.control)
    if not tips:
        raise ValueError('No wrist/ankle splits or controls to review')
    args.output.mkdir(parents=True, exist_ok=False)
    pose = copy(args)
    pose.replay = args.pose_replay
    angles, reply = pose_views(pose, v, f, az, el, infer, add_grid)
    skeleton = reconstruct(v, angles, reply)
    routes = root_paths(v, f, skeleton['trunk'], tips, upstream)
    reports = review(args, v, f, az, el, tips, infer, upstream=upstream)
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
    return dict(decisions=choose(records, reports, routes, origins), origins=origins,
                routes=routes, reports=reports, trunk=skeleton['trunk'],
                poseInput=(args.pose_replay/'pose.sha256').read_text(),
                reviewInput=((args.replay or args.output)/'constellation.sha256').read_text())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('mesh', 'graph', 'output'):
        parser.add_argument(name, type=Path)
    parser.add_argument('--pose-replay', required=True, type=Path)
    parser.add_argument('--control', type=int, action='append', default=[],
                        help='Also review an unsplit region without assigning it a joint.')
    parser.add_argument('--reobserve', action='store_true')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--relay', type=Path)
    mode.add_argument('--replay', type=Path)
    options = parser.parse_args()
    result = run(options)
    (options.output/'result.json').write_text(json.dumps(result, indent=2, ensure_ascii=False))
    print(json.dumps(result['decisions'], indent=2))
