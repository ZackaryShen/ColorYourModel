# Painting Tools

> Part of the CYM wiki — the colouring toolbox and everything around it.

The tools in action:

<video controls width="640" src="https://github.com/ZackaryShen/ColorYourModel/releases/download/media/painting-tools-demo.mp4"></video>

## The tools

| Tool | What it does |
|------|--------------|
| **View** | orbit / inspect (painting disabled) |
| **Brush** | paint faces under the cursor with radius + strength |
| **Spray** | scattered dots inside the radius (density setting) — organic texture |
| **Smart brush** | like the brush, but respects region boundaries |
| **Fill** | paints the **whole region you click** (see below) |
| **Eyedropper** | pick the colour under the cursor into the palette |
| **Eraser** | strip colour back to the default |
| **Segment brush** | drag across faces, release to create a new region |
| **Lasso** | draw a closed loop of points; the enclosed area becomes a region |
| **Seed** | place seeds for the Seed panel (see [Seed Tools](seed-tools.md)) |

Tools are mutually exclusive — selecting one deactivates the others.

## Fill is region-authoritative

Clicking with Fill paints exactly the region the clicked face belongs to. Two consequences worth knowing:

- **Fast**: one click colours even a million-face region.
- **Safe with repeated colours**: region identity comes from the region **label**, never the colour — filling region B red while region A is already red does not touch A. This is regression-tested ([why](../technical/fill-routing.md)).

## Undo / redo

One unified timeline covers brush, spray, fill, erase and manual region edits — `Ctrl+Z` / `Ctrl+Y` (or the toolbar buttons) walk it back and forth. Backend-enforced, so it stays consistent across tools.

## Image projection

Open **Image projection** on the toolbar with a plate selected. Choose a PNG, JPEG, or one of the nine built-in materials.

- **Local decal** previews the image on the visible surface near the centre of the view. Click the model to reposition it, or drag a material thumbnail onto the desired spot. Drag directly on the model to move or rotate the decal. In **Scale**, drag a corner of the projection frame. The width slider and millimetre input also resize the pattern. Choose **Orbit** to inspect the sides. Hidden regions and surfaces behind the first visible surface keep their colours.
- **Tile whole model** wraps all surfaces, including hidden regions. Enter the width of one repeat in millimetres. Local images start with mirror repeat. PNG transparency reveals the existing paint.
- Switch between **Original image** and **Baked colors** at the same camera angle. Set the colour limit (1–16) and inspect the palette and covered face count. Dense meshes bake directly on their existing faces. Subdivision and undo-history budgets may limit fine detail. Enlarge the pattern if the preview loses small features.

Choose **Apply to plate** from the baked view. To place another decal from the same view, choose **Apply and continue**. Each application adds one undo step and keeps earlier colours outside its coverage. Continue painting or save a project 3MF to keep the result and its history after moving the source image. For print export, confirm the physical filament for each projected colour. Native mixed-filament recipes require compatible source spools in their original order.

## Gradient painting

Select **Brush** or **Fill**, turn on **Gradient**, and arrange two to eight colours in the settings. Both tools use the same ordered colours.

- With **Brush**, draw across the model. The colours advance from the first to the last stop along the stroke. Release to apply the stroke in one undo step.
- With **Fill**, start inside the region to paint and drag toward the end colour. The same direction is applied across the selected area. Hold Shift for the connected-region fill.

Painting follows the mesh triangles. Large triangles can produce stepped edges or make a thin stroke appear wider.

The **Paint colours** panel groups these strokes by their ordered colour stops. Hover a ramp to locate its painted faces. Select the ramp to reuse its stops. **Save** preserves the ramps even after earlier undo entries expire. Choose **Snapmaker Orca** as the target in **Export** to turn gradient colours into editable native Gradient recipes based on the painted height. Gradient painting is available on mesh plates. Plates converted from GLB textures use the texture painting tools.

## Viewing and navigating

- **Segment view** — toggle region-coloured visualization with yellow boundary outlines.
- **Hover highlight** — hovering with fill/picker/segment tools tints the region under the cursor (GPU shader, instant even on 1.5M-face models). Highlight is display-only; it never changes what a tool targets.
- **Brush cursor** — a 3D ring follows the mouse showing brush radius and colour.
- **Space to pan** — hold `Space` to pan the camera, release to go back to orbit.

## Colours

Pick palette colours from the colour panel; the palette slots map to filament slots at export time (see [Exporting](exporting.md)).
