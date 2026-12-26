"""Explore one uncolored plate, review independent selections, optionally publish one new 3MF."""
import argparse
import json
import shutil
from pathlib import Path
from time import monotonic
from tempfile import TemporaryDirectory

import numpy as np

from cym_astra import ADAPTIVE, prompt_for, run
from cym_receipts import VERSION
from cym_character_run import (_audit_stage, _check_files, _file, _read,
                               _snapshot_references, _write_manifest)
from cym_export import check_editor_budget, export_preview
from cym_export_constraints import scad
from cym_fusion_peer import FUSION_REVIEW, prepare_vote, verify_refinement, vote_summary
from cym_prepare import prepare
from cym_scene import Scene, load_mesh
from cym_relief_review import relief_candidates
from cym_topology import read_topology


GAP_REVIEW = """Review missing surfaces in the existing named preview. Call inspect_gaps()
and inspect_unassigned. Rotate the whole object in named and gaps mode to understand
the pose and physical boundaries. Focus on the largest islands with named neighbors.
For each plausible island compare all named neighbors, including very short contacts.
Use plan_gap_views(candidate, target) for the seam that best fits the surface,
especially if hidden in the overview. Render the suggestedViews via rotate_model
(unfiltered) and use inspect_gaps(candidate, view_ids) with 2–4 current views.
Include an overview from the opposite side to check the full extent of the island.
The color overlay shows contact, not part identity. Check the whole island. A long seam
can be a cuff, collar, joint or neighboring part. Do not assign by majority contact or
nearest name. Compare the shape on both sides of each seam in multiple views.
Read competition.continuousNeighbors as possible continuations, never automatic labels.
If multiple neighbors continue smoothly, inspect the competing contacts from both sides.
When nativeFold cannot separate them, treat the whole island as ambiguous unless
the full views clearly show one part. A fold cannot authorize a partial assignment.
Only use assign_gap(proposal, target) if one of readyTargets clearly continues the same part
throughout. Leave ambiguous, occluded or mixed islands unclaimed. No other changes except
undo. Refresh the menu and cameras after every edit. Check for spills in two final
unfiltered named views at least 30 degrees apart. Explain any remaining ambiguity."""

RELIEF = """The named starting point is a coarse first pass. Inspect closed thin objects for true
raised decoration. Use inspect_regions for scale and location, then use inspect_terraces
with two to four actual unfiltered views, 30+ degrees apart, showing the raised face.
Look from the other side if plates are inverted. Backing and uncertain walls must stay
with each existing base. Use split_terraces only for ready candidates that give useful
selections. Select all good ones at once. Separate native leaves per object are valuable.
Inspect the named result and the underside. If useful, rename new regions to succinct
visual roles, keeping distinct, consistent part identities. Do not invent the maker's
materials or colors. Only use split_terraces, rename_regions and undo for edits.
Abstain if no supported raised pattern. Review and submit the actual current revision."""


CONNECTION_REVIEW = """Check the listed receiver labels on this white model for a support cut short.
Use describe_model, inspect_regions and opposed whole named views to understand the
object and its orientation. Inspect the indicated tube ends using inspect_tube_extensions
with the label alone, then use the candidate string and 2–4 new views of the junction.
Focus on centerWorld. Look across the tube, first from one side and then 40–60 degrees
around it. Keep the donor, extension and receiver visible together. Never clip or hide.
The orange proposal belongs on the blue support only if its cross-section continues
through a smooth seam to the first actual junction. A sleeve, intentional band, collar,
decorative seam or separate insert must stay distinct. Check reference images for conflicts.
Only extend_tube and undo are allowed edits. Check each listed receiver even if you
decline to edit. After an edit inspect fresh opposite named views. Undo spills. Preserve
every original name. Submit the current revision once and describe ambiguous boundaries.
Candidate receiver labels: """


SURFACE_GUIDANCE = """Use surfaceContext with the white views. On a plausible control, display or instrument,
check whether the candidate occupies most of the parent's visible front
(candidateOwnedFrontFraction) with a narrow peripheral remainder. Compare its widthToLength,
nearby similarPlanarPeers and reverse view. Keep hairline trim with its parent. A face on
an already isolated key, button or thin cover usually just removes its own sidewalls.
High oppositeFacingRemainderCoverageOfCandidate alone can also describe an intact slab.
Split a broad operating zone only if the surrounding assembly supports a separate finish."""

CONTROL_GUIDANCE = """Review control_bank groups BEFORE their supporting array. They use nearby short
rows and the spacing of a larger bank to verify complete, separately operable controls.
This evidence may disappear when a supporting row is edited. Re-read the current menu after
each edit. Check that every member is a complete independent control. Retain separate
selections for genuine edge keys even if they differ in size. Skip frames and spacers."""

STRUCTURE_REVIEW = """Review an independent first pass for useful selections within named parts.
Start with describe_model, inspect_regions and two different whole views. Check physical
orientation and attachment points. The print may be inverted or exploded. Use
inspect_panel_cuts and inspect_islands with no arguments to locate candidates.

Look first for distinct working faces and load-bearing sections. Compare the two sides
of a plate. Require evidence for a SECOND function. An ordinary top and underside of
one intact solid do not qualify. A high squareRimFraction means a rectangular edge
where the surface simply turns into sidewalls. Keep these together unless independent
evidence shows a separate insert. When a working face has a distinct rim and a
different role from the backing, separate that surface alone. For a contact skin
require workingFace. It measures an unobstructed thin face with separated raised
mounts on the other side. Verify their role visually before accepting. A plain
contact surface, even if curved, is not an independent part. Prefer a continuous
crease_island over a curved skin that wraps over the rim. Check the surrounding
attachments. For a bent support spanning different roles, consider both bend_end
pieces together and keep the middle in place. If reviewSeparately is true, there
is no valid joint cut. Do not split a support just because it bends.
Reject simple undersides, inner walls,
fillets, smooth decoration guesses and inner/outer skins of a single structural role.
Use bendReference when present. It measures which end aligns with a named landmark
in 3D. Check the landmark's identity, and name the pair relative to it. When an axis
is unclear use numbered roles. Never derive handedness from screen position.
Check the surrounding object. A loop or a thin wall alone does not imply a useful part.
Also check fasciaMethod. For recessed_fascia look for a bounded display, working or
trim front below an overhang or set back in a housing. For paired_rim_skin inspect
both sides of a rimmed display or ornament separately. Review each using exactly
its suggestedViews and a single candidate ID. Keep at most one side separately
paintable, leaving the other with the rim. A shared edge cannot prove a joint.
Skip obscured proposals, ordinary walls, and skins lacking an independent use.
A matched_floor_pair is a recessed bottom with two coaxial rims and external bands.
Inspect it from outside the base, straight through the opening on the opposite
side and from an oblique view. Review the entire paired selection together.
Select the paired insert as one part if the assembled container supports that role.
Keep ordinary vessels intact. Do not invent details hidden inside.
Use inspect_panel_cuts(label, view_ids, candidates) and split_panel_cuts with short role
names. Compare overlapping alternatives separately. Slate is the part left behind.
""" + SURFACE_GUIDANCE + """

Next look for repeated independent instances. An ordered row of user-operated surfaces,
moving parts, controls, strings, keys or prominent trim can deserve individual selection.
Run inspect_piece_rows without arguments for repeated pieces, and also for radiating
supports or fins even when inspect_islands is empty. For radial_arms look at both views
from the root folds to the free tips. Give each complete spoke, blade or strut its own
selection when they are individually paintable despite sharing a hub. Keep flat stars
and patterns on a solid disc intact. The menu includes straight rows, parallel arrays, periodic spacing
and circles of separate pieces. Check every lane of a control bank. In a periodic row
the larger gaps can separate repeating groups within one ordered series of controls.
""" + CONTROL_GUIDANCE + """
Interlock reports indicate pieces threaded through each other in two verified views.
If outsideRowPairIds are present, look for a chain alternating between rows. Preserve
the chain as one leaf unless individual links serve distinct roles.
Read context when available. wholeIndexedIslands counts members sharing no vertex
indices with other faces. This does not prove a physical joint or clearance.
Separate complete, individually paintable inserts, trim, slats and brackets on a
support. Preserve spans of one panel cut at intersections, fused grids, lettering,
and continuous relief. For structural_continuation or common_support, keep them as
a unit unless you can see evidence of independent function or ornament.
Inspect useful rows first. For each
row render its suggested cameras using rotate_model with the exact azimuth, elevation,
focus and zoom. Call inspect_piece_rows(label, row, view_ids) with its parent, rowId and
fresh views. If a line or parallel_array is occluded, use plan_piece_row_views(label, row, extended=true).
Render every verified camera and inspect the row again. Only if the plan returns extended=true,
pass extended=true with all five or six view IDs. Each member and the remainder can rely on
different pairs within the set. Check each whole instance. When ready, use
split_piece_row(proposal, prefix) to number the whole row in one action. Give different
rows distinct prefixes. Keep the original ID and name for the residual piece. Refresh
the list after a split before using another row ID. Prefer this over manual batches.
Keep incidental hardware, small attachments, shaft segments, mating ends and bearing
layers together. Avoid disassembling every subpart of a unit. Check up to five candidate
sets with inspect_named_pieces and use split_named_pieces for whole supported instances.
Leave one in the original leaf. Number new names consistently. For a long series, split
up to eight at a time and re-inspect the remainder on the new revision.

All splits require a fresh preview from two to four unfiltered views (up to six on an extended row).
Check each part and remainder from at least two directions at least 30 degrees
apart with both cut and remainder visible. Use the camera hints, close views and opposite
obliques. Keep each original ID and name. Match its language. Use only split_panel_cuts,
split_named_pieces, split_piece_row and undo for edits. Check the result in fresh named views from both
sides. Undo mistakes. Submit the current revision once even when abstaining. Mention
ambiguous or missing details. Avoid guessing materials or colors."""


LOCAL_REVIEW = """Inspect the existing named white model for local paint details and assembly interfaces.
Work independently from the visible geometry. Find the pose of each object with several
complementary views, including the undersides. A missing side, detached pieces, support
base or print orientation may be deliberate. Do not assume the object is whole.
Use inspect_panel_cuts with feature="fittings", "domes", "plaque" or "relief", split_panel_cuts
and undo for local refinements. Never change existing names or merge base parts.

First identify substantial bodies by region_atlas, pick_surface and inspect_regions.
For each likely cut end or joint on a substantial body call inspect_panel_cuts(label,
feature="fittings"). Check at least one even if uncertain. A fitting can be a flat
attachment face separate from a curved skin, a protruding joint including sidewalls,
or a blind socket including walls and floor. They are useful separate selections when
masking paint during assembly. Check every candidate against the actual white view.
A flat cut with a continuous closed rim on a curved body is useful even when its
mating part is missing. Name the actual surface. Do not assert an unseen connection.
Small edge triangles alone need not disqualify a coherent selection. Decline ordinary
facets, ambiguous ridges, or visible spill beyond the interface.
For each, use its suggestedViews first with rotate_model, no filters. Add an
oblique if needed. Call inspect_panel_cuts with feature="fittings", same label, one
candidate ID and 2–4 fresh view_ids. Inspect BOTH the colored patch and the dark
remainder. Split only a coherent ready surface. Re-query the parent on the new revision
before considering another, never subdivide a fitting or reuse an old view.

For small buttons, rivets or studs, call inspect_panel_cuts(feature="domes") once.
Check matching series across adjoining panels, including residual labels. The
slate backingLabel on a residual is the visible support and remains unchanged.
Compare nearby details together. When one is hidden, check that candidate
alone from its own suggestedViews. Use two current unfiltered views each time.
Confirm each separate ready detail with its own concise role and stable position.
Reject natural bumps, fabric folds and anatomy. A circular rim alone proves no role.

Then look for raised ornaments on unfiltered white close-ups. Use pick_surface to
find the named parent and XYZ. Center the full motif and leave smooth backing around it.
Use inspect_detail_sites(view_id) for optional camera targets in that view, or draw an
inclusive [left,top,right,bottom] search box in its 768x768 image. Do not trace the outline.
For a broad flat pad with a continuous step use plan_detail_views(label, view_id, box)
and feature="plaque". For branched or curved motifs use plan_relief_views(label, view_id, box)
and feature="relief". If the plaque route cannot support a clearly curved motif, try
plan_relief_views from the original white close-up. If that plan is undetermined, use
a less oblique seed with more visible backing, or leave the motif unchanged.
For a successful plan render all three cameras exactly with rotate_model, without filters.
Verify the entire motif and smooth backing fit in the boxes. Call inspect_panel_cuts with
the feature, label and all three fresh view_ids and boxes in corresponding order.
Inspect the actual highlighted selection before splitting. Leave ordinary anatomy,
facets, skin folds, unsupported branches, and ambiguous natural bumps intact.

For accepted proposals call split_panel_cuts with distinct, concise functional names
in the prior language. Check the updated view from other directions. Undo any spill.
Conserve whole-part structure. Check the final unfiltered named and labels views and
submit exactly once, even when abstaining. Note missed areas without guessing a score."""


COLOR_REVIEW = """Check one or more photo-supported cuts inside the existing named parts.
Start with describe_model, examine every reference_image and inspect_regions for scale and roles.
Use inspect_color_cuts on the suggested reference with 2 to 4 current unfiltered views.
Look from the fitted direction AND another side. Judge the photo / aligned white / supported
pixels card before the overlays. Each visiblePixels pair counts detail and remainder.
The vivid preview is the proposed selection, slate is the rest of its parent. Check for
accidental fragments, stripe interruptions, shadow lines and unsupported backside spill.
Check other references for contradictions. Decline ambiguous cuts even if ready. You can
retry from different directions. Apply useful ready IDs in ONE split_color_cuts call,
then examine the actual result in named views including the opposite side. Undo a bad
split. For each NEW selection that spans different features, inspect_named_pieces on
the new label in 2–4 fresh unfiltered views. Use split_named_pieces to separate distinct
parts with strong visible support. Keep repeats of the same motif together. Leave
scraps with the remainder. Reinspect after editing. Give the NEW leaves including
the remainder short, concrete, unique surface names with rename_regions.
Keep all original names unchanged so the original parts remain selectable. Allowed edits
are split_color_cuts, split_named_pieces or rename_regions for new labels, and undo. Submit once, even when
abstaining. State what remains uncertain."""


def _color_check(mesh, prior, images):
    from cym_color_review import _proposal
    scene = Scene(mesh, images, prior=prior)
    attempts = []
    for index in range(len(images)):
        result = _proposal(scene, index)
        attempts.append(dict(index=index, reason=result['reason'], candidates=len(result['candidates']),
                             skippedBudget=result.get('skippedBudget', [])))
        if result['candidates']:
            return dict(index=index, attempts=attempts, proposal=result['proposal'])
    return dict(index=None, attempts=attempts)


def _verify_colors(initial_names, final_names, preview, check):
    for step in preview['steps']:
        if step['operation'] not in ('color_cuts', 'island_split', 'rename', 'undo'):
            raise ValueError('Unexpected geometry edit during color review')
        if step['operation'] == 'island_split' and step['parameters']['parent'] in initial_names:
            raise ValueError('Only separate disconnected pieces of newly extracted accents')
        if step['operation'] == 'color_cuts':
            params = step['parameters']
            if params['index'] != check['index'] or params['proposal'] != check['proposal']:
                raise ValueError('Changed color proposal after preflight')
    if any(final_names.get(k) != v for k, v in initial_names.items()):
        raise ValueError('Color review must preserve existing leaf names')


def _probe_writer(native, directory):
    """Check an actual two-layer round trip before any paid request."""
    with TemporaryDirectory(dir=directory) as scratch:
        root = Path(scratch)
        mesh = root / 'check.json'
        mesh.write_text(json.dumps(dict(
            vertices=[[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]],
            faces=[[0, 2, 1], [0, 1, 3], [1, 2, 3], [2, 0, 3]], labels=[1] * 4)))
        common = dict(meshSha256=Scene(mesh).fingerprint,
                      labels=[1, 2, 3, 3], names={'1': 'A', '2': 'B', '3': 'C'})
        first, second = root / 'first.json', root / 'second.json'
        for path, ids in ((first, [1, 2]), (second, [1, 3])):
            path.write_text(json.dumps(dict(common, paintGroups=[dict(name='Test', members=ids)])))
        export_preview(native, mesh, first, root / 'probe.3mf', family_preview=second)


def _white_input(source, native, directory, plate):
    """Keep original face order but withhold all painting, names and source metadata."""
    if source.is_file() and source.suffix.lower() in ('.stl', '.3mf'):
        prepare(native, source, directory / 'import', plate=plate, white_only=True, binary_white=True,
                white_topology=source.suffix.lower() == '.3mf')
        return directory / 'import' / 'white'
    v, f, labels = load_mesh(source)
    mesh = directory / 'white'
    mesh.mkdir(mode=0o700)
    v.tofile(mesh / 'v')
    f.tofile(mesh / 'f')
    np.ones_like(labels).tofile(mesh / 'labels')
    return mesh


def _inputs(path):
    return [_file(path / name) for name in ('v', 'f', 'labels')] if path.is_dir() else [_file(path)]


def _relief_candidates(mesh, prior):
    scene = Scene(mesh, prior=prior)
    report = relief_candidates(scene)
    # Never expose guessed physical part counts or original slots to the agent.
    return dict(status=report['status'], candidates=len(report['candidates']),
                seamCheck=report.get('seamCheck', False), unnamedParents=report.get('unnamedParents', 0))


def _verify_relief(scene, preview):
    starting = scene.names.copy()
    for step in preview['steps']:
        if step['operation'] not in ('terraces', 'rename', 'undo'):
            raise ValueError('Unexpected geometry edit during relief review')
        scene.modify(step['operation'], **step['parameters'])
        if any(scene.names.get(k) != v for k, v in starting.items()):
            raise ValueError('Relief review must preserve existing leaf names')


def _connection_check(mesh, prior):
    from cym_patch import native_manifold_edges
    from cym_tube_geometry import _MAX_SCENE_FACES, _MAX_SCENE_VERTICES
    from cym_tube_review import inspect_tube_extensions

    scene = Scene(mesh, prior=prior)
    if len(scene.f) > _MAX_SCENE_FACES or len(scene.v) > _MAX_SCENE_VERTICES:
        return dict(status='native_face_budget', receivers=[], inspected=0)
    a, b = native_manifold_edges(scene.f)
    labels = scene.regions.labels
    x, y = labels[a // 3], labels[b // 3]
    split = x != y
    # No tube can end at a named neighbour without a closed loop of shared edges.
    keys, counts = np.unique(np.concatenate((x[split], y[split])), return_counts=True)
    eligible = [int(k) for k, n in zip(keys, counts, strict=True) if k in scene.names and n >= 3]
    # The scoped solver rechecks the whole mesh for nonmanifold edges on each call.
    budget = min(32, 1_500_000 // max(len(scene.f), 1))
    receivers = []
    for k in eligible[:budget]:
        menu, _ = inspect_tube_extensions(scene, k)
        if menu['candidates']:
            receivers.append(k)
    return dict(status='partial' if len(eligible) > budget else 'ok',
                inspected=min(len(eligible), budget), receivers=receivers)


def _verify_connections(original_names, scene, preview, trace, check):
    from cym_mcp import parse_index
    if original_names != scene.names or any(step['operation'] not in ('tube_extension', 'undo')
                                            for step in preview['steps']):
        raise ValueError('Only unchanged named parts and reviewed support extensions are allowed')
    inspected = {parse_index(call['arguments'].get('label')) for call in trace['calls']
                 if call['tool'] == 'inspect_tube_extensions' and call['status'] == 'completed'}
    if not inspected.issuperset(check['receivers']):
        raise ValueError('Inspect every proposed support junction before submitting')


def _gap_check(mesh, prior):
    from cym_gap_review import inspect_gaps
    menu, _ = inspect_gaps(Scene(mesh, prior=prior))
    return dict(menu['diagnostics'], adjacent=sum(bool(row['neighbors']) for row in menu['candidates']))


def _verify_gaps(initial_names, scene, preview, trace):
    if (scene.names != initial_names
            or any(step['operation'] not in ('gap_assign', 'undo') for step in preview['steps'])):
        raise ValueError('Only reviewed islands may move to existing named neighbors')
    if not any(call['tool'] == 'inspect_gaps' and call['status'] == 'completed'
               and call['arguments'].get('candidate') is None for call in trace['calls']):
        raise ValueError('Inspect the residual island menu before submitting')


def _structure_check(mesh, prior):
    from cym_island_review import piece_summary
    from cym_panel_review import panel_summary
    scene = Scene(mesh, prior=prior)
    menu = panel_summary(scene)
    panels = menu['diagnostics'].copy()
    panels['candidates'] = sum(len(row['candidates']) for row in menu['parents'])
    return dict(panels=panels, pieces=piece_summary(scene))


def _verify_structure(scene, prior, preview, trace, check):
    from cym_paint_groups import preserved_parts
    if any(step['operation'] not in ('panel_cuts', 'island_split', 'piece_row_split', 'undo')
           for step in preview['steps']):
        raise ValueError('Unexpected edit during structure review')
    for kind, tool in [('panels', 'inspect_panel_cuts'), ('pieces', 'inspect_islands')]:
        if check[kind]['candidates'] and not any(
            call['tool'] == tool and call['status'] == 'completed' and call['arguments'].get('label') is None
            for call in trace['calls']
        ):
            raise ValueError(f'Inspect the preflight {kind} before submitting')
    preserved_parts(scene, prior)


def _verify_local(scene, prior, preview, trace):
    from cym_paint_groups import preserved_parts
    if not any(call['tool'] == 'inspect_panel_cuts' and call['status'] == 'completed'
               and call['arguments'].get('feature') == 'fittings' for call in trace['calls']):
        raise ValueError('Inspect fittings before submitting the local review')
    for step in preview['steps']:
        if step['operation'] == 'undo':
            continue
        if (step['operation'] != 'panel_cuts'
                or step['parameters'].get('feature') not in ('fittings', 'relief', 'domes', 'plaque')):
            raise ValueError('Unexpected edit during local review')
    return preserved_parts(scene, prior)[0]


def _resume_stages(folder, manifest):
    if folder is None:
        return {}
    record = _read(folder / 'batch.json')
    if (record['source'] != manifest['source'] or record['plate'] != manifest['plate']
            or [i['sha256'] for i in record['modelInputs']] != [i['sha256'] for i in manifest['modelInputs']]):
        raise ValueError('Cannot resume a different source, plate, white mesh or reference set')
    rows = {}
    for item in record['stages']:
        if item['status'] != 'verified':
            break
        name = item['stage']
        if name in rows or name not in ('base', 'connections', 'gaps', 'fusion', 'relief', 'details', 'structure',
                                        'local', 'assembly', 'family'):
            raise ValueError('Invalid stage history')
        rows[name] = item
    return rows


def _resume_stage(folder, path, row, expected):
    """Copy immutable evidence into a new run. Verify every edit as for a live stage."""
    stage = folder / path.name
    if stage.is_symlink() or row['output'] != _file(stage / 'preview.json'):
        raise ValueError('Changed source preview in the earlier run')
    actual = row['inputs']
    for key in ('model', 'editReceipts', 'prompt', 'organizeOnly', 'groupLayer', 'fusionReview'):
        if expected.get(key) != actual.get(key):
            raise ValueError(f'Cannot resume with changed {key}')
    for key in ('prior', 'keepParts', 'peer'):
        if expected.get(key, {}).get('sha256') != actual.get(key, {}).get('sha256'):
            raise ValueError(f'Cannot resume with changed {key} preview')
    if [i['sha256'] for i in expected['inputs']] != [i['sha256'] for i in actual['inputs']]:
        raise ValueError('Cannot resume with changed stage inputs')
    path.mkdir(mode=0o700)
    for name in ('request.json', 'trace.json', 'events.jsonl', 'preview.json'):
        source = stage / name
        if source.is_symlink() or not source.is_file():
            raise ValueError(f'Missing replay evidence: {name}')
        shutil.copyfile(source, path / name)
    if _file(path / 'preview.json')['sha256'] != row['output']['sha256']:
        raise ValueError('Preview changed while copying evidence')
    return _read(path / 'trace.json'), actual


def paint_plan(source, directory, *, native=None, plate=0, references=(), prior=None,
               timeout=1200, relief=True, review_colors=False, review_structure=False,
               review_connections=False, review_gaps=False, review_fusion=False,
               review_local=False, resume_from=None, runner=run):
    """Run the fixed stages once each. Never publish an unverified or one-sided result."""
    source = Path(source).resolve(strict=True)
    directory = Path(directory).resolve()
    native = Path(native).resolve(strict=True) if native is not None else None
    prior = Path(prior).resolve(strict=True) if prior is not None else None
    previous = Path(resume_from).resolve(strict=True) if resume_from is not None else None
    references = [Path(p).resolve(strict=True) for p in references]
    original = source.is_file() and source.suffix.lower() in ('.3mf', '.stl')
    if original and (not native or prior):
        raise ValueError('Use --native for 3MF/STL. An existing --prior requires its original mesh.')
    if plate < 0 or (plate and (not original or source.suffix.lower() != '.3mf')):
        raise ValueError('Only a 3MF accepts a nonzero plate number')
    if not 1 <= timeout <= 86400:
        raise ValueError('Provide a stage timeout from 1 to 86400 seconds')
    if len(references) > 5:
        raise ValueError('Choose up to five references')
    if review_colors and not references:
        raise ValueError('Supply at least one --reference for --review-colors')
    if review_fusion and not native:
        raise ValueError('Supply --native for --review-fusion')
    inputs = _inputs(source)
    if prior:
        initial = Scene(source, prior=prior)
        if initial.paint_groups:
            raise ValueError('Use the named leaves before grouping as --prior')
        inputs.append(_file(prior))
        del initial
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    manifest = dict(status='preparing', source=inputs, plate=plate, stages=[])
    _write_manifest(directory, manifest)
    watched = list(inputs)
    if native:
        manifest['native'] = _file(native)
        watched.append(manifest['native'])
    try:
        if native:
            _probe_writer(native, directory)
        images, manifest['references'] = _snapshot_references(references, directory)
        mesh = source if prior else _white_input(source, native, directory, plate)
        topology = None
        if original and source.suffix.lower() == '.3mf':
            location = directory / 'import' / 'native'
            watched.extend(_file(p) for p in sorted(location.iterdir()))
            topology = read_topology(mesh, location)
            manifest['nativeMapping'] = topology.metrics
        if native:
            if topology is not None:
                check_editor_budget(len(topology.vertices), len(topology.faces))
            else:
                v, f, _ = load_mesh(mesh)
                check_editor_budget(len(v), len(f))
                del v, f, _
        submitted = _inputs(mesh) + [_file(p) for p in images]
        watched.extend(submitted)
        manifest['modelInputs'] = submitted
        if review_fusion:
            peer = prepare_vote(native, mesh, directory / 'geometry')
            manifest['geometry'] = dict(peer=_file(peer), metrics=_file(peer.with_name('metrics.json')))
            watched.extend(manifest['geometry'].values())
        manifest['status'] = 'exploring'
        if previous:
            manifest['resumeFrom'] = _file(previous / 'batch.json')
        cached = _resume_stages(previous, manifest)

        def stage(name, base=None, *, keep_parts=None, peer=None):
            _check_files(watched)
            path = directory / name
            grouping = name in ('assembly', 'family')
            task = {'base': ADAPTIVE, 'relief': RELIEF, 'structure': STRUCTURE_REVIEW,
                    'local': LOCAL_REVIEW, 'gaps': GAP_REVIEW, 'fusion': FUSION_REVIEW}.get(name, '')
            if name == 'connections':
                task = CONNECTION_REVIEW + json.dumps(manifest['connectionCheck']['receivers'])
            if name == 'details':
                task = COLOR_REVIEW + f" Suggested zero-based reference index {manifest['colorCheck']['index']}."
            expected = dict(inputs=submitted, model='gpt-6.3-astra', editReceipts=VERSION,
                            prompt=prompt_for(task, organize_only=grouping, families=name == 'family',
                                              keep_parts=keep_parts, with_references=bool(images)))
            if base:
                expected['prior'] = _file(base)
            options = {}
            if peer:
                expected.update(peer=_file(peer), fusionReview=True)
                options.update(peer=peer, defer_renames=True, fusion_review=True)
            if keep_parts:
                expected['keepParts'] = _file(keep_parts)
            if grouping:
                expected.update(organizeOnly=True, groupLayer=name)
            row = dict(stage=name, status='running', timeout=timeout, inputs=expected)
            manifest['stages'].append(row)
            _write_manifest(directory, manifest)
            started = monotonic()
            try:
                if name in cached:
                    trace, expected = _resume_stage(previous, path, cached[name], expected)
                    row.update(inputs=expected, replayedFrom=cached[name]['output'])
                else:
                    trace = runner(mesh, images, path, task, prior=base, timeout=timeout,
                                   organize_only=grouping, families=name == 'family', keep_parts=keep_parts, **options)
                _check_files(watched)
                scene = Scene(mesh, images, prior=base, peer=peer, keep_parts=keep_parts)
                initial_names = scene.names.copy()
                color_check = manifest.get('colorCheck') if name == 'details' else None
                output = _audit_stage(path, scene, trace, len(images), expected, compare=peer is not None,
                                      required_color_review=color_check)
                doc = _read(path / 'preview.json')
                if grouping and any(step['operation'] not in ('undo', 'paint_groups') for step in doc['steps']):
                    raise ValueError('Grouping changed the immutable leaves')
                if name == 'connections':
                    _verify_connections(initial_names, scene, doc, trace, manifest['connectionCheck'])
                if name == 'gaps':
                    _verify_gaps(initial_names, scene, doc, trace)
                if name == 'fusion':
                    row['refinedParents'] = len(verify_refinement(scene, base, doc))
                if name == 'relief':
                    _verify_relief(Scene(mesh, prior=base), doc)
                if name == 'details':
                    _verify_colors(initial_names, scene.names, doc, color_check)
                if name == 'structure':
                    _verify_structure(scene, base, doc, trace, manifest['structureCheck'])
                if name == 'local':
                    row['refinedParents'] = len(_verify_local(scene, base, doc, trace))
                if name == 'base':
                    source_code = scad(doc['steps'], allow_empty=True)
                    if source_code:
                        (path / 'constraints.scad').write_text(source_code, encoding='utf-8')
                        row['constraints'] = _file(path / 'constraints.scad')
                row.update(output=output, status='verified', calls=len(trace['calls']), replayed=name in cached,
                           leaves=len(scene.names), groups=len(scene.paint_groups))
                watched.append(output)
                return path / 'preview.json'
            except Exception as error:
                row.update(status='failed', error=type(error).__name__)
                raise
            finally:
                row['seconds'] = round(monotonic() - started, 3)
                _write_manifest(directory, manifest)

        if prior is None:
            from cym_solid import solid_profile
            solid_profile([[0, 0], [1, 0], [0, 1]], 0, 1)
            prior = stage('base')
        # Correct shared seams before locking the whole-part ancestry of any later splits.
        if review_connections:
            check = manifest['connectionCheck'] = _connection_check(mesh, prior)
            if check['receivers']:
                prior = stage('connections', prior)
        if review_gaps:
            check = manifest['gapCheck'] = _gap_check(mesh, prior)
            if check['adjacent']:
                prior = stage('gaps', prior)
        keep_parts = None
        if review_fusion:
            check = manifest['fusionCheck'] = vote_summary(Scene(mesh, prior=prior, peer=peer))
            if check['candidates']:
                refined = stage('fusion', prior, peer=peer)
                if manifest['stages'][-1]['refinedParents']:
                    keep_parts = prior
                prior = refined
        if relief:
            manifest['relief'] = _relief_candidates(mesh, prior)
            if manifest['relief']['candidates']:
                keep_parts, prior = keep_parts or prior, stage('relief', prior)
        if review_colors:
            manifest['colorCheck'] = _color_check(mesh, prior, images)
            if manifest['colorCheck']['index'] is not None:
                keep_parts, prior = keep_parts or prior, stage('details', prior)
        if review_structure:
            check = manifest['structureCheck'] = _structure_check(mesh, prior)
            if any(item['candidates'] for item in check.values()):
                keep_parts, prior = keep_parts or prior, stage('structure', prior)
        if review_local:
            local = stage('local', prior)
            if manifest['stages'][-1]['refinedParents']:
                keep_parts = keep_parts or prior
            prior = local
        # Both reviews start at exactly the same leaves. Neither gets to see its peer.
        assembly = stage('assembly', prior, keep_parts=keep_parts)
        family = stage('family', prior)
        _check_files(watched)
        if native:
            manifest['status'] = 'exporting'
            _write_manifest(directory, manifest)
            target = directory / 'preview.3mf'
            export_preview(native, mesh, assembly, target, group_unassigned=True,
                           family_preview=family, native_topology=topology)
            manifest['project'] = _file(target)
        manifest['status'] = 'verified'
        _write_manifest(directory, manifest)
        return manifest
    except Exception as error:
        manifest.update(status='failed', error=type(error).__name__)
        _write_manifest(directory, manifest)
        raise


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('source', type=Path, help='One 3MF, STL, mesh JSON, or binary mesh directory')
    cli.add_argument('directory', type=Path, help='New local directory for proofs and result')
    cli.add_argument('--native', type=Path, help='Path to cym-native, required for 3MF/STL')
    cli.add_argument('--prior', type=Path, help='Start from a verified ungrouped preview of the supplied mesh')
    cli.add_argument('--resume-from', type=Path, help='Recheck verified stages of an earlier run in the new directory')
    cli.add_argument('--plate', type=int, default=0, help='Zero-based 3MF plate index')
    cli.add_argument('--reference', dest='references', action='append', type=Path, default=[])
    cli.add_argument('--timeout', type=int, default=1200, help='Wall-clock seconds per stage')
    cli.add_argument('--no-relief', dest='relief', action='store_false', help='Keep existing detail boundaries')
    cli.add_argument('--review-colors', action='store_true',
                     help='Review stable color and fold splits on the first supported reference')
    cli.add_argument('--review-connections', action='store_true',
                     help='Check continuous tube ends before grouping or splitting the original parts')
    cli.add_argument('--review-gaps', action='store_true',
                     help='Check contiguous unclaimed surfaces against neighboring parts before splitting')
    cli.add_argument('--review-fusion', action='store_true',
                     help='Review native geometry votes as optional child selections. Requires --native.')
    cli.add_argument('--review-structure', action='store_true',
                     help='Review folded supports, working faces and individual repeated parts')
    cli.add_argument('--review-local', action='store_true',
                     help='Inspect blind sockets, fitted ends and raised detail before forming groups')
    print(json.dumps(paint_plan(**vars(cli.parse_args())), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
