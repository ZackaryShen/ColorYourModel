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

## Set a precise radius

**Brush radius** appears above the model. Drag the slider or click the number and enter 0.5–200 mm with up to two decimal places. In the field, ↑ and ↓ adjust it by 0.1 mm. Enter confirms and Esc restores the previous value. If the number is invalid, clicking the model asks you to correct it before painting. For a solid brush, use **Parameters** to adjust strength and falloff.

## Paint a region

When the mesh is fully segmented, clicking with Fill paints the region under the pointer. A mesh with incomplete coverage also offers a local fill radius.

- **Fast**: one click colours even a million-face region.
- **Safe with repeated colours**: region identity comes from the region **label**, never the colour — filling region B red while region A is already red does not touch A. This is regression-tested ([why](../technical/fill-routing.md)).

## Undo / redo

Brush, spray, fill, erase and manual region edits share one timeline. Release the pointer before undoing. Use `⌘Z` and `⇧⌘Z` on macOS or `Ctrl+Z` to undo on Windows and Linux. Redo with `Ctrl+Y` on Windows or `Ctrl+Shift+Z` on Linux. If the previous stroke is still processing, undo waits for it. Resetting regions clears both paint and history after confirmation.

## Image projection

Open **Image projection** on the toolbar with a plate selected. Choose a PNG, JPEG, or one of the nine built-in materials.

Use **Inspect source image** to check fine detail before projecting. Double-click to zoom, drag to pan, or use `+`, `−` and `0`. Press `Esc` to return to the same projection settings.

- **Local decal** previews the image on the visible surface near the centre of the view. Click the model to reposition it, or drag a material thumbnail onto the desired spot. Drag directly on the model to move or rotate the decal. In **Scale**, drag a corner of the projection frame. The width slider and millimetre input also resize the pattern. Choose **Orbit** to inspect the sides. Hidden regions and surfaces behind the first visible surface keep their colours.
- **Tile whole model** wraps all surfaces, including hidden regions. Enter the width of one repeat in millimetres. Local images start with mirror repeat. PNG transparency reveals the existing paint.
- Switch between **Original image** and **Baked colors** at the same camera angle. Set the colour limit (1–16) and inspect the palette and covered face count. Dense meshes bake directly on their existing faces. Subdivision and undo-history budgets may limit fine detail. Enlarge the pattern if the preview loses small features.

Choose **Apply to plate** from the baked view. To place another decal from the same view, choose **Apply and continue**. Each application adds one undo step and keeps earlier colours outside its coverage. Continue painting or save a project 3MF to keep the result and its history after moving the source image. For print export, confirm the physical filament for each projected colour. Native mixed-filament recipes require compatible source spools in their original order.

## Gradient painting

Select **Brush** or **Fill**, turn on **Gradient**, and arrange two to eight colours in the settings. Both tools use the same ordered colours.

- With **Brush**, draw across the model. The colours advance from the first to the last stop along the stroke. Release to apply the stroke in one undo step.
- With **Fill**, start inside the region to paint and drag toward the end colour. The same direction is applied across the selected area. Hold Shift for the connected-region fill.

Click the gradient strip in the bottom palette to edit the stops. Choose a solid swatch and click **+** to append it. The left chevron collapses the palette and keeps the active ramp visible.

The ring shows the brush radius on the surface. A translucent trace follows your drag. On wide strokes, a dashed centre line marks an approximate preview while the surface is being prepared or **Eco** is selected. Release to see the final colour. The brush subdivides coarse triangles near the stroke when needed. Fine edges can still differ from the preview around folds and small gaps.

You can start another stroke while the last one finishes. Saving or exporting waits for pending edits. Use **Display settings → Render quality → Eco** to reduce preview work or **Preferences → Interface motion → Off** to remove transitions. Both settings leave the saved colours unchanged.

The **Paint colours** panel groups these strokes by their ordered colour stops. Hover a ramp to locate its painted faces. Select the ramp to reuse its stops. **Save** preserves the ramps even after earlier undo entries expire. Choose **Snapmaker Orca** as the target in **Export** to turn gradient colours into editable native Gradient recipes based on the painted height. Gradient painting is available on mesh plates. Plates converted from GLB textures use the texture painting tools.

## Viewing and navigating

- **Segment view** — toggle region-coloured visualization with yellow boundary outlines.
- **Hover highlight** — hovering with fill/picker/segment tools tints the region under the cursor (GPU shader, instant even on 1.5M-face models). Highlight is display-only; it never changes what a tool targets.
- **View** — use `⌘`-click on macOS or `Ctrl`-click on Windows and Linux to select multiple regions on the model. Press `H` to toggle their visibility or `Esc` to clear the selection.
- **Pan** by holding down the right mouse button and dragging.

## Colours

Pick colours in the bottom palette and verify the filament mapping at export time (see [Exporting](exporting.md)).
