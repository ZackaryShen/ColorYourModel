"""Reusable single-pass instructions for independent CYM character reviews."""

_NAME_STYLE = """Use readable English part names with words separated by spaces.
Use full anatomical sides first when established (left forearm, right sleeve).
Avoid codes, joined words and L/R suffixes. Verify the side on the subject."""
_NAME_HINTS = "Review nameFormatHints from describe_model before renaming, they do not prove identity."
_KEEP_NAMES = "Keep existing spelling when adding faces to an existing group."

_BASE = """Segment the entire character plate. The pose, anatomy and visible print parts
outrank conventional body proportions or height. The subject may be stylized, armored,
seated, leaning on its hands, a bust, or several detached pieces. Inspect opposed solid
and label views with region_atlas. Check proposed labels using only=[...] and pick_surface.
Use claim_regions for unambiguous groups. Where a label mixes parts, restrict a claim to
measured planes or use partition_surface from opposing samples. Use short English names.
At a fused contact, rotate to see behind it and pick both sides. Prefer
split_silhouettes: trace the entire part in two near-perpendicular views,
allow for hidden portions, and pick visible interior seeds in each. Verify
the contact from a new oblique view and undo any spill. On paired parts,
use the near side for each seed and keep opposite limbs separate. Combine
contiguous pieces of one paint material (e.g. locks of hair) by reusing
the exact name, while protecting separate trim. For a measured
plate, shaft or base use split_contact with a snug OpenSCAD box or cylinder. Pick
the intended surface from different directions. Use split_profile to follow an
uneven joint with a measured extrusion. Isolate the result and check the
neighbor and underside before continuing. Leave uncertain residuals unassigned.
Keep brushable groups distinct: hair, face, neck, clothing layers, accessories, skin, armor,
hands, footwear, base, effects and assembly hardware when present. A limb is defined by
its joint connections, not its height. Avoid a single label joining hand and forearm,
both feet or both sleeves. Trace each limb through its joints to the extremity.
Check close-ups on the actual face normal (including raised brows, lashes and ears)
and any layered cloth or footwear. Use inspect_folds for uncertain relief. Name the
visible garment instead of the hidden limb it covers. If a small relief has a clear
boundary, outline_detail or preview_relief can separate it. Leave unsupported areas
unnamed. Verify named views on two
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
Prioritize two things. First, check footwear if present. Use preview_footwear_rim on
a physical shoe edge from two unfiltered oblique close-ups that show both sides of
the proposed seam. A whole closed shoe can yield a new sole. For a sandal or existing
sole, identify the same-side foot and protect the strap. Check the proposed rim
and hidden faces, then apply_boundary only if supported. Report possible name-only
corrections separately. For unnamed gaps,
use gaps mode and absorb_gaps with the matching label, protecting skin and the base.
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
candidate. Start with describe_model and rank_disagreements. Large disagreements
include legitimate subdivisions and are priorities for inspection, not corrections.
For uncertain pairs call locate_disagreement(parent, peer), pass the suggested
rotate objects to rotate_model and compare named and solid close-ups. A missing
view means you must explore another angle. When hasRemainder is false inspect the
peer legend without alternatives; never extract a whole existing parent.
Recheck IDs after edits. Also check small meaningful details and opposite sides.
Treat the peer as another hypothesis. Its label IDs have different meanings. Look
especially for a part that is merged with another in just one preview. Use inspect_peer
on the same views to see its legend and overlap. For a plausible child preview the
cyan intersection via alternatives on two angles 35-65 degrees apart. Only extract it
with use_intersection if the 3D shape agrees. Check that the remainder is coherent.
Verify hidden surfaces from another direction. For partial coverage extend the specific
feature with outline_detail or absorb_gaps if safe. Preserve names on unchanged regions.
Choose descriptive names when geometry supports a split, a new group or a merge.
For footwear verify straps, soles and skin individually. Preserve unrelated anatomy.
Check named and label views. Undo spills. Report limitations in Chinese. In the final
report, list name-only suggestions separately with the current name, proposed name and evidence."""

_ACCENTS = """Look for missing painted accents on a character, using the white model
and references. Start from describe_model, then inspect two whole named views and
the actual close-up surface. Do not assume all paint marks have geometry. Identify
the most important details not independently paintable yet.
For sculpted faces, inspect an unobstructed frontal close-up even if the orientation is
upside down. For a fine branching motif on skin use preview_relief with method=local
and enough room all around the ornament, then check the cyan result. A sparse result
or a missing lobe calls for a better angle. For an already named partial motif,
try preview_detail_scan(method="refit") to orbit its surface. Compare all three
columns: solid, current, proposed. Preserve gaps. If cameras miss the detail, use
preview_relief_refit with 2-4 fresh close-ups showing the surrounding surface.
Inspect all proposed extensions before applying. Check sidewalls with preview_wrap.
Separate real forehead or ear ornaments, eyelash ridges,
and lips from skin. Keep the negative space between strands. Preserve existing eyes.
For layered clothing, check the shirt visible inside the jacket, lapels, buttons,
fasteners and shoe laces. Inspect from a view normal to the feature. Use preview_relief
for buttons or small relief on a smooth background, multiple boxes for repeated
features. Leave a margin of smooth background. Apply only what looks correct in cyan.
When relief misses a feature, try a different angle or use outline_detail on the actual
boundary. Check the backs of ornaments. For plainly sculpted skin don't invent facial
details. Focus then on actual clothing seams and correct mixed labels or ambiguous names.
Use rename_regions to specify which garment a trim belongs to, and distinguish
anatomical sides when proved. Prefer familiar, short English names identifying the
physical part. Check named and label images after editing, undo leaks, submit the best
defensible result once and report limitations in Chinese."""

_SCENERY = """Audit the boundary between a character, their gear, and large effects.
Look at references and the entire plate from several angles. Isolate each large
effect with only. Confirm what it represents in the geometry. A broad effect can
contain a distinct creature or sculpture (face, mane, horns, wings), or it can be
one continuous swirl. Do not invent anatomy. Where modeled, separate the recognizable
form as one brushable group from surrounding free strands, preserving real gaps.
Trace the join on the front, rear and side before deciding. Use several pick_surface
samples on each side of curved seams, protecting distant lobes of the original group.
Use partition_surface with smooth=true for this shape, then check the whole new group
in isolation and against the original skin and clothing. Do not force symmetry.
Also inspect any uncertain intersections with arms, legs, shoulder accessories, coat
tails and the stand. If two parts share a color they may still be distinct. Preserve
verified anatomy. Correct names only when the evidence supports it. Use familiar
short English part names, undo spill, check final labels, submit the best defensible
preview once and explain uncertain transitions in Chinese."""

_CLEANUP = """Audit fine paint boundaries on this character plate. Review the named
groups against solid views. Find the face even when it is tilted, inverted or separate
from the hands. Inspect fine raised features up close from their actual normal.
Look for small skin-colored holes inside sculpted brows, eyelashes, eyes, lips or
ornaments. Use inspect_islands and preview_enclosed on the skin donor and the relevant
named details together. Use unfiltered close-ups from at least two directions.
Check byTarget and hiddenFaces. The repair follows the native mesh, not a bounding box.
If yellow marks internal sampling holes and not intentional inlays, use fill_enclosed
once for those groups. Recheck from other angles. Preserve space between real strands,
the mouth opening, tear ducts, incisions and jewelry. Never repeat to bypass the area cap.
Then inspect the profile of each ear. If there is a distinct modeled ridge around
the ear and a clear attachment, separate it as an independently paintable ear, keeping
adjacent hair, cheeks and neck intact. Do not invent absent jewelry or printed marks.
Inspect any change in context and in isolation. Undo poor edits and preserve the
others. Submit the best supported result once, reporting limitations in Chinese."""

_RETRACE = """Review small existing facial features at high magnification. Find their
centers with pick_surface. Choose only regions with unmistakable speckled holes or
broken inner coverage. For each, render two unfiltered named close-ups 25-40 degrees
apart with zoom up to 12, keeping the entire feature in both images. Compare solid.
Use preview_retrace with the named skin donor and existing feature ID as target.
Draw the same precise external boundary on both views in their own pixel coordinates.
Preserve the mouth opening and objects in front, and negative space around strands.
Inspect both proposed images and use apply_boundary only if the detail is cleaner.
Verify visually in another view. For an ambiguous outline skip the edit. Do not
add geometry or guess texture from a photo. Inspect final labels, submit once
and mention remaining limitations in Chinese."""

_BOUNDARIES = """Check thin gaps and misplaced transitions in a posed character.
Inspect named views and gaps from several directions. If there are many tiny
unnamed fragments on a subdivided plate, compare preview_subdivision from 2-4
unfiltered angles about 50-110 degrees apart. Check the proposed native labels,
including hidden counts. If appropriate use apply_boundary once for the whole plate.
Then compare named and solid from the exact same CLOSE camera. Check the hairline,
temples and any garment-to-skin transitions for jagged overreach and opposite-color
islands. Use actual 3D surface normals, including tilted heads. If an existing name
crosses the true silhouette, use outline_detail from a clear close-up with only the
wrong donor in parents and the EXACT existing destination name. Trace the misplaced
strip at the sculpted edge on each side. Never include brows, accessories or important
hair curls. A real hard fold may also support preview_seam and apply_boundary.
Keep continuous skin intact and retain uncertain joins. Inspect the changed boundaries
from new directions, undo poor edits, verify final labels, submit once and report in Chinese."""

_WRAP = """Audit raised details including their 3D sidewalls. Inspect named vs
solid views, use pick_surface for physical centers. Find the face, which may be
tilted or upside down. Render 2-4 unfiltered named close-ups 30-50 degrees apart
near its actual normal, showing the whole face. Use preview_wrap on the head or
skin donor and its existing eyebrows, upper and lower lashes, eye shapes, forehead
decorations and lips together (up to 12). It follows sidewalls to a concave root.
Check byTarget, hidden counts and all proposed images. For unseenTargets add a
camera or retry with a smaller set. Only apply_boundary for improved boundaries.
Inspect isolated results and other angles, undo spill. Check small sculpted garment
fasteners against their own vest or coat donor separately. Keep unrelated labels
intact, skip uncertain areas and flat printed marks. Review final named views,
submit once and explain any limits in Chinese."""

_GROOVES = """Check fine sculpted lines that are missing between existing painted details.
Orient to the head using pick_surface and close-ups. Compare solid, named, and
inspect_folds at the SAME camera. Look above each upper lash row toward the brow
for a second distinct sculpted eyelid crease. This is a narrow arc, separate from
the hair texture and the eyelash itself. Skip smooth surfaces. If a continuous
groove is visible, inspect each side independently at zoom where the line spans
roughly half the image. Compare it from a second angle about 30 degrees away.
Use preview_groove with two unfiltered views, the skin parent, a path along the
blue valley on the first view, and a pixel toward its steep bank (usually brow
side for an eyelid crease). Trace only the arc, stopping before it joins other
creases. Name the feature, e.g. left eyelid crease. Check both cyan views for
spill. Use apply_boundary only if supported. For a failed fit adjust the view
or shorten the path, then skip if still uncertain. Recheck in profile. Do not
invent eyes or mark every wrinkle. Preserve existing names, lips and lashes.
Check final named and label views. Submit once and report in Chinese."""

_TAILORING = """Review outerwear as separate layers. Compare solid and named close-ups of
the chest from front, profile and above. Inspect folds to identify a real folded
lapel between a neckline and an outer coat. Check the tip and the return to the
collar. Some smooth coats have no sculpted lapels. Do not mark an imaginary seam.
If a physical lapel exists, outline its visible extent from the clearest angle
inside the coat only. Use the same name around the edge, protecting buttons,
neckwear and the shirt. Inspect the back and side of the garment for missed
matching fasteners. On clear raised fasteners use preview_relief on the garment
and extend the exact existing label with apply_relief. Check for spill with a
side and isolated view. Keep unresolved folds and accessories as they were.
Finish with named and labels views and report limitations in Chinese."""

_JOINTS = """Check ankle-to-heel boundaries from both sides, especially where the foot
bends relative to the shin. Do not infer upright posture or assign by height.
Isolate each foot and its own lower leg with the shoe separately visible. Turn
to the rear, both profiles and the underside. Find the rear edge of the heel,
arch, toes and ankle connection by picking native faces. Check folds for real
sole or strap edges. Only edit if a foot includes an obvious leg fragment or
the shin includes the heel. Give the rounded heel to the foot, respecting
ankle motion. Preserve existing straps, soles and other labels. For a small
visible error use outline_detail on a close-up with the sole wrong parent and
the exact existing target name. Inspect the change from another direction.
For a large curved error use partition_surface only if the two adjacent regions
have clear boundaries and several anchors each. Avoid changes to other feet.
Undo spill, inspect final labels, submit once and report uncertainty in Chinese."""

_CONTACTS = """Review merged parts in this existing character or bust, using actual 3D contacts.
Look at named and solid views from opposite directions. Find leaves that span distinct
paintable surfaces. Prioritize real cuffs, footwear soles and straps, hands gripping or
touching a prop, holes, armor inserts, hair and clothing trim. Only use features present.
Trace continuity around each contact before choosing the physical boundary. A hand can
be lower than a knee. Do not transfer labels from a nearby limb or another subject.
Before decorative details trace BOTH arms from shoulder through elbow and sleeve end
to the fingers. At every hand-object contact check if the hand has been absorbed
by the object. Follow both legs through ankle, exposed skin and shoe in the same way.
For fused contacts with a crease use inspect_contact_seam first. Rotate two unfiltered
solid close-ups 40-120 degrees apart around the joint. Keep both sides of the seam in
view. Use pick_surface on both images. Spread positive picks through the target, e.g.
back of hand, thumb and fingers. Put negatives just outside each junction, e.g. sleeve
lining AND touching object. Include any labels the target crosses in parents. If a pick
misses, change angle and check the seam, not just the label. Verify orange coverage.
Accept with split_contact_seam only when no neighboring surface or cuff is absorbed.
For a second ring repeat from fresh views with both ends excluded. If no closed seam,
use silhouettes for useful bounded shapes. Zoom in on the COMPLETE target. Call
inspect_silhouette_samples before split_silhouettes. Check parent IDs and projected
triangle bounds from BOTH views. Enclose each verified triangle completely even where
another piece occludes it. If a projection is implausible, check the original pick or
replace the view. Never pad the whole outline to force a split. Check the new leaf and
residual in unfiltered named and solid views, including a new direction. Undo spills,
missing bands or holes. Keep physical names on the residual. Never turn a visible
fragment into a claim about an entire hidden part. Use only split_contact_seam,
split_silhouettes, rename_regions and undo for edits. Preserve all sound selections. Inspect final labels,
submit even when no split is justified, and state remaining uncertainty in Chinese."""


_STRUCTURE = """Look for THROUGH-HOLES and exposed stepped bases inside existing named
leaves, without inventing either. Inspect the entire plate, then isolate plausible
parents to find the feature, including turned, tipped and detached pieces.
For a straight tunnel, e.g. through a grip or for mounting, try inspect_surface_detail
with kind bore on the housing leaf, no pixel first. A blind socket is not a tunnel.
For a stepped elongated exterior such as a boot sole, determine the OUTWARD direction
from actual solid geometry. It can point up, forward or sideways. Render an unfiltered
view nearly normal to this plane, zoom, pick its broad flat center, check the parent ID,
then inspect_surface_detail with kind outer_band. Try a better angle if justified.
If the orange footprint stops abruptly inside an unbroken smooth cap, inspect actual
neighboring labels on this SAME body. Repeat the inspection with the adjacent named
leaf ID as neighbor BEFORE splitting. Check the magenta addition in all three views.
Prefer the complete band only when it follows the same physical feature.
Don't use a supporting floor or transfer evidence between bodies. Check orange masks
in all three insets against blue parent and surrounding grey geometry. Split stable,
useful details only. Use a new name that describes the actual surface. Inspect the
result and its remaining parent from a fresh unfiltered angle. Undo any spill.
Only use split_surface_detail and revert_preview for edits. Preserve all prior names.
Submit the final labels even if no cut was justified. State limitations in Chinese."""


STAGES = {'base': _BASE, 'surface': _SURFACE, 'anatomy': _ANATOMY, 'detail': _DETAIL,
          'contacts': _CONTACTS, 'structure': _STRUCTURE,
          'trim': _TRIM, 'compare': _COMPARE, 'accents': _ACCENTS, 'scenery': _SCENERY,
          'cleanup': _CLEANUP, 'retrace': _RETRACE, 'boundaries': _BOUNDARIES, 'wrap': _WRAP,
          'grooves': _GROOVES, 'tailoring': _TAILORING, 'joints': _JOINTS}


def character_task(stage, prior=None):
    if stage not in STAGES:
        raise ValueError('Unknown character stage')
    if (prior is None) != (stage == 'base'):
        raise ValueError('Use base without --prior; all review stages require --prior')
    target = '32-45' if stage in ('base', 'compare', 'trim', 'accents', 'scenery', 'cleanup',
                                  'retrace', 'boundaries', 'contacts') else '25-35'
    naming = [_NAME_STYLE]
    if stage != 'compare':
        naming.append(_NAME_HINTS)
    naming.append(_KEEP_NAMES)
    return ('\n'.join([*naming, STAGES[stage]])
            + f' Aim for {target} calls. Reserve the last three for inspection and submission.')
