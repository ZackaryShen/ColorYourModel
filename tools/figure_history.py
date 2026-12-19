"""Propose a previously reviewed split for a fresh geometry and blind review."""

from collections import Counter
from itertools import combinations

import numpy as np

from figure_reasoning import attachment
from figure_vote import BASELINE, MIN_IOU, VOTERS


def _direction(roles):
    """Compare body assignments independently of surface material."""
    if not roles or not all(role.get('agrees') is True for role in roles.values()):
        return None
    sides = ({name.split('/')[0] for name, role in roles.items() if role['target']},
             {name.split('/')[0] for name, role in roles.items() if not role['target']})
    return sides if all(sides) and not sides[0] & sides[1] else None


def _overlap(weights, left, right):
    ratios = []
    for a, b in ((left, right), (~left, ~right)):
        union = weights[a | b].sum()
        ratios.append(float(weights[a & b].sum() / union) if union else 0.)
    return dict(zip(('target_iou', 'complement_iou'), ratios))


def _locate_keys(values):
    if isinstance(values, str):
        values = (values,)
    return {value.strip() for value in values if isinstance(value, str) and value.strip()}


def _camera_sets(groups):
    return [frozenset((az % 360, el) for az, el in group) for group in groups or ()]


def _history_source(evidence, body, link, direction, current_inputs, mode, current_cameras, current_pair):
    if evidence.get('historyChoice'):
        return None, 'history-derived observation'
    decision, review = (evidence.get(key) or {} for key in ('decision', 'review'))
    assessed = (evidence.get('geometry') is True and decision.get('joint') == link['joint'])
    candidate = (mode == 'recover' and evidence.get('geometry') is False and
                 decision.get('status') == 'preview' and decision.get('joint') is None and
                 decision.get('jointCandidate') == link['joint'])
    if (decision.get('status') not in ('preview', 'anatomy') or
            not (assessed or candidate) or decision.get('body') != body or
            review.get('shapeDecision') != 'keep' or
            review.get('body') != body or any(review.get(k) != v for k, v in link.items()) or
            evidence.get('expected') != link or (evidence.get('proposal') or {}).get('body') != body or
            _direction(evidence.get('roles')) != direction):
        return None, 'unconfirmed or incompatible observation'

    inputs = evidence.get('inputs') or {}
    voters = set(evidence.get('voters') or ())
    locate = _locate_keys((inputs.get('locate'),))
    cross_view = False
    if assessed and len(voters) >= 2 and voters <= set(VOTERS):
        source_inputs = locate
    elif (len(voters) == 2 and len({v.split('/')[0] for v in voters}) == 2 and
          voters <= {f'{round_}/{pair}' for round_ in ('first', 'second') for pair in VOTERS}):
        # Legacy cross-view sources already passed disjoint cameras and reciprocal anchors.
        cross_view = True
        source_inputs = locate | _locate_keys((inputs.get('firstLocate'),))
        if len(source_inputs) != 2:
            return None, 'unconfirmed independent geometry'
    else:
        return None, 'unconfirmed independent geometry'

    if not source_inputs:
        return None, 'missing historical locate input'
    if mode == 'recover':
        if not source_inputs - current_inputs:
            return None, 'repeated locate input'
        previous_cameras = _camera_sets(evidence.get('cameraGroups'))
        if previous_cameras:
            current_views = frozenset().union(*current_cameras)
            if not current_views or not any(
                    len(group) == 2 and group.isdisjoint(current_views)
                    for group in previous_cameras):
                return None, 'no independent historical camera pair'
        else:
            # An identical atlas and pair identify the prior cameras. The
            # opposite pair was validated as disjoint when originally elected.
            matching_pair = any(f'{round_}/{current_pair}' in voters and
                                _locate_keys((inputs.get(key),)) & current_inputs
                                for round_, key in (('first', 'firstLocate'), ('second', 'locate')))
            if not cross_view or not matching_pair:
                return None, 'unknown historical camera pair'
    return sorted(source_inputs - current_inputs), None


def _anchors(proposal, cuts, keys, joint, parent):
    ids = {side: set() for side in ('positive', 'negative')}
    for key in keys:
        withdrawn = cuts[key].get(joint, {}).get('withdrawn', {})
        for row in proposal.rows:
            view = row['view']
            if view not in key:
                continue
            for side in ids:
                ids[side].update(set(row[side]) - set(withdrawn.get(view, {}).get(side, ())))
    if not all(len(side) >= 2 for side in ids.values()) or ids['positive'] & ids['negative']:
        return None
    arrays = tuple(np.array(sorted(side), dtype=np.intp) for side in ids.values())
    if any(idx[0] < 0 or idx[-1] >= len(parent) or not parent[idx].all() for idx in arrays):
        return None
    return arrays


def choose_history(scene, parent_label, proposal, zones, areas, parent, eligible, record,
                   locate_inputs, *, camera_groups=None):
    """Return (geometry proposal or None, JSON-ready audit).

    The result needs fresh blind review and global geometry reconciliation.
    A history-selected observation must carry historyChoice when persisted.
    """
    vote, cuts = record['vote'], record['cuts']
    winner = record['winner']
    current_inputs = _locate_keys(locate_inputs)
    audit = dict(reason=None, mode=None, checked=[], rejected={})
    if not proposal.layers or not current_inputs:
        return None, dict(audit, reason='missing current evidence')
    if (winner is None and vote['reason'] == 'insufficient_votes' and
            len(vote['voters']) == 1 and vote['voters'][0] in VOTERS and BASELINE in eligible and
            all(cut.get('excluded') in (None, 'insufficient anchors') for cut in cuts.values())):
        mode, keys = 'recover', [*vote['voters'], BASELINE]
    elif winner and vote['reason'] == 'consensus' and len(vote['consensus']) >= 2:
        mode, keys = 'stabilize', list(dict.fromkeys([winner, *vote['consensus']]))
    else:
        return None, dict(audit, reason='ineligible current vote')
    audit['mode'] = mode

    body = proposal.layers['body']
    current = cuts[keys[0]]['roleCheck']
    direction = _direction(current)
    link = attachment(body, current)
    if (not link or not direction or direction[0] != {body} or any(
            _direction(cuts[key]['roleCheck']) != direction or
            attachment(body, cuts[key]['roleCheck']) != link for key in keys)):
        return None, dict(audit, reason='incompatible current joint or direction')
    anchors = _anchors(proposal, cuts, keys, link['joint'], parent)
    if not anchors:
        return None, dict(audit, reason='missing or inconsistent current anchors')
    positive, negative = anchors

    weights = areas[parent]
    masks = {key: eligible[key][parent] for key in keys}
    if any(min(_overlap(weights, masks[a], masks[b]).values()) < MIN_IOU
           for a, b in combinations(keys, 2)):
        return None, dict(audit, reason='current target or complement disagreement')

    if mode == 'recover' and (not eligible[BASELINE][positive].all() or
                              eligible[BASELINE][negative].any()):
        return None, dict(audit, reason='current ABC violates anchors')

    current_cameras = _camera_sets(camera_groups)
    compatible, rejected = [], Counter()
    for node, observations in scene.split_history(parent_label):
        sources = []
        for evidence in observations:
            independent, failure = _history_source(evidence, body, link, direction,
                                                   current_inputs, mode, current_cameras,
                                                   vote['voters'][0])
            if failure:
                rejected[failure] += 1
            else:
                sources.append(dict(id=evidence['id'], independent_inputs=independent,
                                    joint_geometry=evidence['geometry']))
        if not sources:
            continue

        mask = np.zeros(len(parent), dtype=bool)
        mask[scene.face_indices(node)] = True
        row = dict(node=node, sources=sorted(sources, key=lambda source: source['id']),
                   overlap={key: _overlap(weights, mask[parent], current_mask)
                            for key, current_mask in masks.items()})
        audit['checked'].append(row)
        if (mode == 'recover' and not any(source['joint_geometry'] for source in sources) and
                not np.array_equal(mask, eligible[BASELINE])):
            row['reason'] = 'unverified joint requires exact current ABC'
            continue
        if any(min(pair.values()) < MIN_IOU for pair in row['overlap'].values()):
            row['reason'] = 'historical target or complement disagreement'
            continue
        if not mask[positive].all() or mask[negative].any():
            row['reason'] = 'historical cut violates current anchors'
            continue
        roles = proposal.check_areas(zones, areas, mask)
        if _direction(roles) != direction or attachment(body, roles) != link:
            row['reason'] = 'historical cut violates current role evidence'
            continue
        source = max(row['sources'], key=lambda entry: entry['joint_geometry'])
        compatible.append(dict(mask=mask, roleCheck=roles, node=node, mode=mode, source=source['id']))
    audit['checked'].sort(key=lambda row: row['node'])
    audit['rejected'] = dict(sorted(rejected.items()))
    if len(compatible) != 1:
        reason = 'ambiguous historical cuts' if compatible else 'no compatible historical cut'
        return None, dict(audit, reason=reason)
    choice = compatible[0]
    if mode == 'recover':
        choice.update(mask=eligible[BASELINE], roleCheck=cuts[BASELINE]['roleCheck'])
    else:
        proposed, current_scores = [], []
        for key in vote['consensus']:
            proposed.extend(_overlap(weights, choice['mask'][parent], masks[key]).values())
            current_scores.extend(_overlap(weights, masks[winner], masks[key]).values())
        if min(proposed) <= min(current_scores):
            return None, dict(audit, reason='current cut at least as stable')
    return choice, dict(audit, reason='history supports geometry', selected=choice['node'])
