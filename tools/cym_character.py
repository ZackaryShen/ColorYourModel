"""Reusable single-pass instructions for independent CYM character reviews."""

_BASE = """Segment the entire character plate. The pose, anatomy and visible print parts
outrank conventional body proportions or height. The subject may be stylized, armored,
seated, leaning on its hands, a bust, or several detached pieces. Inspect opposed solid
and label views with region_atlas. Check proposed labels using only=[...] and pick_surface.
Use claim_regions for unambiguous groups. Where a label mixes parts, restrict a claim to
measured planes or use partition_surface from opposing samples. Use short English names.
Keep brushable groups distinct: hair, face, neck, clothing layers, accessories, skin, armor,
hands, footwear, base, effects and assembly hardware when present. A limb is defined by
its joint connections, not its height. Avoid a single label joining hand and forearm,
both feet or both sleeves. Leave unsupported areas unnamed. Verify named views on two
sides and the final label view. Submit once. Explain uncertainty in Chinese."""

_SURFACE = """Review existing character labels. Read describe_model and inspect_unassigned.
Check major unassigned patches and any visible errors in context and in isolation.
Trace how clothing, limbs, accessories, props and effects actually meet in 3D. For a
winding mixed region, use pick_surface on several isolated angles with samples on BOTH
sides of each transition and on separated lobes. Pass the observed native face IDs to
partition_surface. Use '?' as a competing group for a doubtful area. Do not merge a whole
patch just to raise coverage. Reuse exact names for additions. For a small visible detail,
zoom in and use outline_detail on the visible surface only. Inspect from both sides,
undo spill and check the current labels. Submit once and report uncertainties in Chinese."""

_ANATOMY = """Independently check the anatomy and paired parts of this prior preview. Inspect
describe_model, opposite named views, and inspect_islands(). Focus on real mixed or
missing parts, even when already named. Check all applicable items in order:
1. Isolate hands and their adjacent sleeves or forearms. If a fist or hand is grouped
with a forearm, split at the measured wrist (refine_region). A palm can rest on scenery
or a knee. Verify the fingers, palm and back of the hand; keep cuffs outside. Reuse an
existing hand name only for that same limb.
2. Isolate head, face and hair on front, back and profile. If 'head' includes the rear
hair mass while 'hair' only holds bangs, move that mass to hair while keeping skin, ears
and neck distinct. A bald or detached head needs no invented hair. Preserve good cuts.
3. Inspect isolated sleeves, lower legs, footwear and hands for two disconnected sides.
For a label with distinct limbs, inspect_islands(label), use its cameras and pick_surface
on each side. Use partition_surface with one name for each side; keep the primary original
name for one side to retain small pieces, give the second a distinct functional name.
Separate a long sleeve from a short one. Preserve the distinction between footwear and
bare skin. Do not split uniform effects, matching fasteners or folds solely for being
disconnected. Avoid tiny leftover labels. Recheck joints from other directions.
Prefer measured oblique planes at wrists and ankles; sample opposing groups around curved
contacts before using surface competition. Avoid redoing sound work. Verify named and
label views, undo any spill, submit once even if partial. Explain uncertainties in Chinese."""

_DETAIL = """Inspect fine features in the current preview using sharp, isolated solid
close-ups and two oblique views in context. Check visible clothing details (collar,
tie, buttons, trim), face (eyebrows, eyes, mouth, ears), hair, glove or shoe details.
Confirm each exists on the mesh. Printed texture in a reference alone does not license
inventing geometry. Do not manufacture symmetry. Keep actual holes and sockets distinct.
Prioritize two things. First, check footwear if present. Use gaps mode (pink unassigned
on gray) on unfiltered close-ups. For clearly visible missing edges of straps or soles,
use absorb_gaps with an existing matching label, never capture neighboring skin or a base.
Second, inspect the face. Resolve distinct eyes or brows if visibly sculpted. Keep left
and right features distinct if practical. Choose a few unambiguous features.
Use outline_detail on a fresh close-up and inspect
the new named view. For multiple angles extend the same exact name; do not move an
entire large parent. Preserve existing anatomy. Undo leaks and report any unresolved
details. Submit the inspected preview once, with a short explanation in Chinese."""

_TRIM = """Inspect narrow structural borders on this character and separate the paintable
bands the broad anatomy pass can miss. Use named and solid close-ups from the front and
back. Do not replace sound edits. Follow the physical seam around the part.
For shoes with a solid upper, separate the sole from the upper including the hidden heel
when there is a measured rim. Preserve already separated footwear. Look for bare skin
above sandals and below the ankle joint. Check contrasting shirt cuffs at the wrist.
If there are shorts or trousers with a raised or fluffy hem, examine the lower edges
of BOTH legs. Keep distinct trim out of the leg, smoke and sleeve. For two hems
reuse one short, clear group name where appropriate. Inspect rear joins too.
On a partial body or a kit instead inspect mounting faces, planar cuts, sockets and
pegs. Keep real skin, attachment holes, and any separate hands distinct. Never name
missing parts. If possible distinguish a separate raised plaque from its stand.
Use many pick_surface measurements, then refine_region for a planar division or
partition_surface with smooth=true and opposing samples all around a curved join.
Use outline_detail from different angles when safer. Isolate new groups for a
multi-angle check. Undo spills. Check final labels. Report limitations in Chinese."""

_COMPARE = """Adjudicate existing paint regions against a second independently produced
candidate. Use describe_model and inspect opposed named and solid close-ups.
Treat the peer as another hypothesis. Its label IDs have different meanings. Look
especially for a part that is merged with another in just one preview. Use inspect_peer
on the same views to see its legend and overlap. For a plausible child preview the
cyan intersection via alternatives on two angles 35-65 degrees apart. Only extract it
with use_intersection if the 3D shape agrees. Check that the remainder is coherent.
Verify hidden surfaces from another direction. For partial coverage extend the specific
feature with outline_detail or absorb_gaps if safe. Correct names with rename_regions.
For footwear verify straps, soles and skin individually. Preserve unrelated anatomy.
Check named and label views. Undo spills. Report limitations in Chinese."""

STAGES = {'base': _BASE, 'surface': _SURFACE, 'anatomy': _ANATOMY, 'detail': _DETAIL,
          'trim': _TRIM, 'compare': _COMPARE}


def character_task(stage, prior=None):
    if stage not in STAGES:
        raise ValueError('Unknown character stage')
    if (prior is None) != (stage == 'base'):
        raise ValueError('Use base without --prior; all review stages require --prior')
    target = '32-45' if stage in ('compare', 'trim') else '25-35'
    return STAGES[stage] + f' Aim for {target} calls. Reserve the last three for inspection and submission.'
