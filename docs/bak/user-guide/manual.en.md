# CYM User Manual (v0.1.2)

> **English** | [简体中文](manual.md)
>
> The complete operator's manual: what every button does, every keyboard shortcut, every kind of interaction — plus which capabilities are experimental or have known limitations right now. Written for first-time users; when this page and the code disagree, the source code wins. This page matches **v0.1.2**; the UI language follows the system locale (Chinese on zh systems, English elsewhere) and can be switched any time.
>
> For real-run demos see the [Examples Gallery](../cases/examples.md); for build & development setup see [Getting Started](getting-started.md).

## What is this software for?

The 3D-printing community is full of "white models" — single-colour STL files that are just a pile of unstructured triangles, with no "regions" and no colour. Colouring such a model in a slicer means clicking thousands of tiny triangles one by one — hopeless for anything detailed.

**ColorYourModel (CYM)** divides the mesh into numbered regions based on surface geometry. Pick a colour, click a region and export the coloured 3MF. Check the filament assignments in your slicer.

| Good fit | Poor fit |
|----------|----------|
| Figures / sculptures (characters, creatures, heads with eyes) | Precise CAD part modelling (this is not a CAD tool) |
| Signs / facades / hard-surface architecture | Work that needs UV texture painting (CYM paints flat region colours) |
| AI-generated meshes (Tripo etc.) exported as STL | Heavily holed meshes (picking falls through — see section 6) |
| Dioramas / miniatures | |

```mermaid
flowchart LR
    A["Import STL white model"] --> B["Smart segmentation<br/>(fuse / seed grow)"]
    B --> C["Refine regions<br/>(merge / split / rename)"]
    C --> D["Paint by region<br/>(fill / brush / spray)"]
    D --> E["Export 3MF<br/>(colour + machine presets)"]
    E --> F["Slicer<br/>multi-material print"]
```

> Download: [GitHub Releases](https://github.com/ZackaryShen/ColorYourModel/releases). v0.1.2 ships Windows installers, Linux packages and a macOS universal dmg (unsigned).

## Interface overview

Choose a tool on the **left**, adjust its settings **above the model** and pick colours from the **bottom palette**. The right side shows regions and history. File actions, undo, redo and export are at the top. The status bar shows hints and the face count.

![CYM interface after importing a white model](../../../samples/manual/01-interface.png)

*Import example from an earlier release. Some panels in these screenshots have since moved.*

## 0. Top menu bar (new in v0.1.1)

A classic three-menu bar now sits at the top of the window:

- **File** provides Import Model, Export Model and Quit. CYM asks before quitting with unsaved paint or segmentation changes.
- **View**: Reset view, UI language, light/dark theme, debug-log toggle.
- **Help**: User guide (follows the UI language), Examples gallery, Documentation home, GitHub Discussions, **Check for updates…**, About (version + "check for updates on startup" toggle).

## 1. Importing a model

1. Choose Import model on the welcome screen or in the File menu. Use `⌘O` on Mac or `Ctrl+O` on Windows and Linux to open the picker.
2. After import, check the total face count in the status bar.

You can also drop one file onto the window. Drops use the same import and progress feedback as the file picker. Each mesh opens as a new plate. Opening a 3MF loads its project, with a confirmation when it would replace your current work.

You can inspect and paint a plain model immediately. Some files already contain regions. To divide the model again, follow section 4.

**About formats**:

- Open 3MF projects or import STL, OBJ, PLY, glTF/GLB, FBX and USD meshes. FBX and USD require Blender 4.5 or newer. [Formats, units and colours](exporting.md#exchange-meshes-with-design-tools)
- Sphere-like STLs ("same-latitude rings sharing axis coordinates") used to crash the import; fixed well before v0.1.0.

## 2. Brushes and shortcuts

Only one tool is active at a time. Hover over a button for a hint. Tools with keyboard shortcuts show the key beside their name.

| Icon | Tool | Behaviour | Notes |
|------|------|-----------|-------|
| 🖐️ | View / Navigate | Camera only, never paints | Left rotate, right pan, middle/wheel zoom |
| 🪣 | Fill | Paints from the clicked face; the rule depends on segmentation | **With regions: normal click paints the whole region in one shot**; **without regions: normal click paints a radius-bounded blob**; **Shift+click floods along the surface** (stops at region boundaries when segmented; floods the whole model when not — careful) |
| 🖌️ | Brush | Smooth continuous painting with edge falloff | Best for freehand; one drag = one undo entry |
| 💨 | Spray | Random scattered dots inside the radius | Spray-can texture; scatter density is fixed (no slider yet); shares radius/strength with the brush |
| 🎯 | Smart brush | Brush constrained to one region + normal filtering | Never crosses region boundaries and never bleeds through thin walls; unsegmented, the normal filter still protects back faces |
| 💧 | Eyedropper | Picks the colour under the cursor | Acts only on the initial click — dragging does not re-pick |
| 🧹 | Eraser | Strips colour back to the default base | Affected by radius only — the strength slider does nothing here (erase is a hard reset, no falloff) |
| ✂️ | Segment brush | Drag across faces, release to create a new region | The primary manual segmentation tool; good for patching fuse results |
| 📍 | Lasso | Click vertices to enclose an area, close at the start point (cyan snap hint) | The boundary follows the surface shortest path, hugging the geometry; see section 4 |
| 🌱 | Seed | Use automatic fusion or place seeds for manual growth | See section 4 |

**Brush radius** appears above the model. Drag the slider or click the number and enter 0.5–200 mm with up to two decimal places. In the field, ↑ and ↓ adjust it by 0.1 mm. Enter confirms and Esc restores the previous value. If the number is invalid, clicking the model asks you to correct it before painting. For a solid brush, use **Parameters** to adjust strength and falloff.

The **bottom palette** shows the current colour, its hex value and AMS swatches. Click the arrow to fold or expand it. Verify the filament mapping at export (section 5).

Open **Used colours** in the palette to see the colours, face counts and region counts on the model. Hover to locate a colour or click to use it again.

**Replace colour** (bottom palette → colour management): one click replaces EVERY region that used a colour. Click the **From** swatch to pick a source (from the used-colours list or the current colour), the **To** swatch for a target (used colours + AMS palette + current colour) — the colour is the lookup key, and every region carrying it is swapped in one go, nothing missed. Before applying you get a live dry-run count — "Will change 12,483 faces · 3 region(s) from #8B4513 to #FF0000" — and an explicit **Apply** button; **one Ctrl+Z restores it all**, Ctrl+Y re-applies. Two guard rails: identical source/target disables the button, and the unpainted default grey is refused as a source (it would silently repaint every untouched face). Colours only — regions, names and labels are untouched, and what you see is what exports.

### Gradients and previews

Select Brush or Fill and enable Gradient. Click the gradient strip in the bottom palette to edit two to eight stops. Pick a swatch and click **+** to append it. Use the chevron to collapse the palette.

Drag with Brush to follow a path or with Fill to set a direction. The ring shows the radius at the surface. A dashed line on a wide stroke marks an approximate preview. The result may differ around narrow gaps and folds. Release before undoing. You can paint the next stroke immediately. Save and export wait for pending edits.

Choose **Display settings → Render quality → Eco** to reduce preview work. Choose **Preferences → Interface motion → Off** to skip transitions. Both preserve saved colours.

With View, hold `⌘` on macOS or `Ctrl` on Windows and Linux to select multiple regions on the model. Press `H` to hide or reveal them and `Esc` to clear the selection. In Image projection, use **Inspect source image** to zoom by double-clicking, drag to pan, press `0` to reset and `Esc` to return.

### Undo / redo

Painting, erasing, manual segmentation and lasso share one history. A drag counts as one step. Release before undoing and any pending strokes finish first. **Resetting regions clears paint and history. Save first.**

Open **History** on the right to review the steps. Select an earlier step to go back or a later one to redo it.

### Common shortcuts

| Keys | Context | Action |
|------|---------|--------|
| Hold `⌥` or `Alt` | While using a tool | Orbit temporarily. Release to resume the tool. |
| `⌃` or `Ctrl` + wheel | Over the model | Resize the brush. On Mac use Control. |
| `⌘Z` / `Ctrl+Z` | Outside text fields | Undo. With an open lasso, remove the last point first. |
| `⇧⌘Z` / `Ctrl+Y` / `Ctrl+Shift+Z` | macOS / Windows / Linux | Redo |
| `Backspace` | Lasso tool | Remove the last placed point |
| `Esc` | Lasso tool | Cancel the open loop |
| `Enter` | Lasso tool | Close the region (at least 3 points) |
| `Backspace` | Seed | Clear placed seeds and leave erase mode |
| `Esc` | Seed panel | Keep placed seeds, close the panel and return to View |
| `⇧⌘L` / `Ctrl+Shift+L` | Outside text fields | Toggle the debug log |

> Press `V` for View, `G` for Fill, `B` for Brush, `S` for Smart brush, `I` for Eyedropper, `E` for Eraser or `L` for Lasso.

## 3. Camera and interaction

CYM uses an **orthographic camera**: zooming changes the view scale, not perspective — the model never distorts, which makes checking paint coverage easy.

| Input | Effect |
|-------|--------|
| Scroll wheel | Zoom, range **0.1×–500×** (500× resolves sub-millimetre detail) |
| Middle-drag | Zoom (equivalent to the wheel, continuously smooth) |
| Left-drag | Rotate (View tool; or any tool pressed on **empty space**) |
| Right-drag | Pan |
| `Alt`+Left | Force-rotate under any tool |

Tips:

- **Rotate while painting**: no need to switch back to View — move the mouse off the model and drag, or hold `Alt` and drag. Release and keep painting.
- **Fine detail**: `Ctrl+Wheel` down to a 1–2 mm brush, zoom to 50×–100×, paint dots in Flat shading.
- **No inertia**: drags stop dead on release (damping is intentionally off) — what you drag is what you get.
- With the fill/eyedropper/segment tools, the region under the cursor **highlights** on hover — see what you are about to paint before clicking.
- Brush-class tools show a **3D ring** that follows the mouse with the live radius and colour.
- Once regions exist, a **🎨 Paint view / 🗺️ Segment view** toggle appears in the **top-right** of the viewport: segment view colourises regions by label and outlines boundaries (yellow in the dark theme, amber-brown in light) for quality checks; neighbouring regions are essentially never the same colour (30 palette slots with adjacency-aware allocation).

![Segment view: 13 fused regions, neighbours never sharing a colour](../../../samples/manual/03-segments.png)

*Segment view: the 500K-face cartoon model fused at fold threshold 5° into 13 regions — adjacent regions in different colours, boundaries outlined.*

### Viewport gizmo (new in v0.1.1)

An Orca-style navigation gizmo lives in the **bottom-right** of the viewport:

- **Direction cube**: the six faces carry direction words (Top / Bottom / Front / Back / Left / Right). **Click a face** and the camera animates to that orthographic view; the status bar reports it.
- **Axis triad**: three coloured rods welded to one cube corner map 1:1 to the model X/Y/Z axes.
- **Drag to orbit**: press inside the dial and drag to orbit the camera (same as left-drag rotate).

The gizmo area is isolated from paint / lasso / wheel input — a slip on it never paints the model.

## 4. Smart segmentation

Choose **Seed** under the segmentation tools. The panel docks on the right by default. Drag its title to float it, then double-click the title or click Reset to dock it again. Close it with × or `Esc` to keep the placed seeds. Use `Backspace` in Seed to clear them.

![The Seed panel, Auto (fuse) tab](../../../samples/manual/02-seed-panel.png)

*The Seed panel's Auto (fuse) tab: mode tabs, eye-detection entries, per-layer solo buttons, the fold-threshold slider and "Fuse & generate".*

```mermaid
flowchart TD
    P["🌱 Seed panel"] --> AUTO["🧩 Auto (fuse)"]
    P --> MANU["🌱 Manual (grow)"]
    AUTO --> F["Fold threshold → Fuse & generate<br/>planar + multiview + dihedral edge vote"]
    MANU --> S["Place seeds / suggest / planar·multiview detect"]
    S --> G["Barrier angle → Grow"]
    F --> R["Regions<br/>(then merge/split/lasso to refine)"]
    G --> R
```

### Auto (fuse) — the recommended first stop

One click produces the partition: **Fold threshold** (0–35°, default 5° since v0.1.1) + **🧩 Fuse & generate**. It votes every edge across three channels — planar regions, multi-view evidence, and the dihedral backbone — and only cuts when the cut votes win, which suppresses over-splitting and keeps regions chunky. A staged progress bar runs while it works (detecting planar regions → rendering multi-view evidence → fusing by edge vote).

**Choosing the fold threshold** (the one parameter that matters):

| Model class | Suggested value | Why |
|-------------|-----------------|-----|
| Sculpted figures (characters / creatures) | **0–3°** | Sculpt folds at neck/shoulders/hips spread over many sub-5° edges; only a low threshold separates head / limbs / tail |
| Hard surface (signs / kiosks / architecture) | **5–15°** | Creases are already hard boundaries; a higher threshold keeps flat walls whole |

Lower = finer, higher = coarser. Too fragmented? Raise it and fuse again. Not splitting? Lower it. A 1.5M-face model takes about a minute at 0° — that is normal. Detected **eye regions are protected** and survive the fuse.

> **Changed in v0.1.1**: the fold-threshold default rose from 2° to 5° (sculpted figures still want a manual 2–3°). After a fuse, if you are in paint view a non-blocking card appears at the top of the viewport — **Switch to segment view / Stay in this view** — the choice stays yours.

### Manual (grow) — fine control

1. **Click the model to place seeds.** Each green dot starts one region. In **Erase mode** click a seed to remove it, or press `Backspace` to clear all seeds.
2. Choose **Suggest seeds** and click the suggested positions on the model. Planar, multi-view and cross-section detection and weight controls start hidden. Enable them individually under **Preferences → Experimental features**.
3. Set the **Barrier angle** (10–90°, default 45°: adjacent faces whose normals differ more stop the growth), optionally tick **Optimize (merge tiny regions)**, then **🌱 Grow**.
4. Patches no seed claims fall to the nearest seed.

**Eye detection** starts hidden. Enable it under **Preferences → Experimental features** to show both actions in manual mode.

- **Auto eye detect** searches the whole mesh for symmetrical eye shapes and divides the detected area. You can start without a preselected region.
- **👁 Eye detect**: decomposes the **currently selected region** into globe / sclera / eyelid / socket sub-regions. Requires a selected region first — fuse once, then use **🖱 Pick a partition** to click the eye-area region on the model.

### Regions panel (right) — refining

Fuse/grow results are a starting point; the **Regions** panel cleans up:

- **Select** a row on the right. To pick on the model, switch to View and click a region while holding `⌘` on macOS or `Ctrl` on Windows and Linux. Press `Esc` to clear the selection.
- **Merge** regions by holding the same modifier as you select them. The first region survives. Choose **Preview merge** to check the result before committing.
- **Rename** a region by double-clicking its name.
- **Visibility** can be toggled with the eye icon in each row. In View, press `H` to hide or reveal the selected regions. Hidden regions remain in the export.
- **Split**: re-cut an oversized region along its internal creases (default threshold 30°).
- **Re-cut**: re-run a whole algorithm inside one region (the fix for tubular limbs convex decomposition can't cut); 8 algorithms, see section 6.
- **Reset**: wipe all regions and paint (**not undoable**; an in-app confirmation dialog appears — Cancel or `Esc` touches nothing, only **Confirm reset** runs).

The lasso (📍) is the last mile of refinement — where geometry offers no boundary (a smooth cheek, a flat wall band), draw the region by hand. Click vertices in turn, close at the start point or press `Enter` (≥3 points); closing runs a progress bar (snap → surface boundary completion → enclosure → smoothing → commit) because on million-face meshes every stage is real work.

## 5. Exporting 3MF

Click **💾** in the toolbar (a model must be loaded) to open the export dialog:

1. Choose 3MF (for slicers, default) or a mesh format from **Format**. The following machine and filament settings apply to 3MF.
2. **Vendor / Machine**: currently the embedded **Snapmaker U1** preset (nothing to install).
3. **Nozzle diameter**: 0.2 / 0.4 / 0.6 / 0.8 — the process list filters automatically.
4. **Process**: the print profiles available for that machine + nozzle (0.20 Standard etc.).
5. **Filament (per slot)**: one filament per palette slot; tick several slots and **Apply to selected**, or **Apply to all**. A slot colour preview renders before export.
6. **Target slicer**: Snapmaker Orca (default) or OrcaSlicer (generic) — decides the machine id written into the file.
7. **Choose location & export**. Machine/nozzle/process/filaments/slicer are remembered for next time (the format switch is not — it resets to 3MF).

![Export dialog: machine, nozzle, process and per-slot filaments](../../../samples/manual/04-export-dialog.png)

*The export dialog: 13 regions map to 13 filament slots, each selectable individually or in bulk.*

The exported 3MF is verified end-to-end: imported into Snapmaker Orca (U1), machine, process and multi-filament colours all land correctly (see the [verification case](../cases/01-3mf-end-to-end.md)).

**Mesh exports** write the active plate. OBJ carries up to 256 face colours and opacity levels in a companion MTL. PLY, glTF/GLB, FBX and USD can store painted meshes. STL stores geometry. Save the project to keep all plates and edit history. [Mesh export details](exporting.md#exchange-meshes-with-design-tools)

## Auto-update (new in v0.1.1)

- With startup checks enabled, the app looks for updates in the background. It defers checks while importing or saving. A dot beside Help signals a new version. You can keep working.
- Open **Help** and choose **Check for updates** to check or retry. When a newer release is known, select **Update available** with the version number instead. You can skip the release or turn off startup checks.
- On **Windows** you can cancel the download. If any tab has unsaved changes, return to the editor and save first. Discarding changes to install will lose that work.
- **Toggle**: About → "check for updates on startup" reverses "Never remind" at any time.
- **macOS / Linux**: the dialog links to the GitHub releases page for a manual download.

## 6. Experimental features and current limitations

These work today, but know their edges — not bugs, just the honest water level of v0.1.1.

### Experimental

| Feature | Status | Advice |
|---------|--------|--------|
| The 5 advanced re-cut algorithms: SDF graph-cut / concavity fields / convex decomposition (V-HACD) / curve skeleton / FH graph | The first two are marked experimental in code; all five are recent additions that collapsed hundreds of fragments into 4–7 semantic parts in benchmarks, but are parameter-sensitive | Stick to curvature k-means / dihedral / shape diameter by default; A/B the rest when those fall short |
| ✂️ Cross-section detection (Seed panel) | Purely visual evidence: draws feature cross-sections, **creates no regions and never votes** | Treat it as an analysis overlay, not a segmenter |
| 👁 Eye detection | Sclera is heuristic and low-confidence; globe/eyelid/socket are more reliable | Use as an underlay, refine by hand |
| 👁 MultiView detection | A second-opinion channel (12-view projection consensus) | Pair with planar seeds; weak alone |
| 🐞 Debug log (`Ctrl+Shift+L`) | Diagnostics: shows the frontend log ring | Attach a screenshot when filing bugs |

### Known limitations (v0.1.1)

- **Repeated passes within one stroke darken the colour**: the same face gets mixed multiple times inside a stroke. Slow down, or use fill/smart brush to avoid it.
- **"Step" falloff paints about half the shown radius**, with no separate UI indication.
- **Region boundaries are jagged**: boundary smoothing only mitigates; ruler-straight edges need a different approach.
- **Holes in the mesh** let click-picking fall through (the ray escapes through the hole).
- **Very large models (4M+ faces)**: fusing takes long and can stall the UI — split or decimate first; the first switch to segment view also computes once with a visible hitch.
- **OBJ export quantizes to at most 256 colours**; beyond that, colours merge.
- **The machine preset library currently holds only the Snapmaker U1**: other machines should export with OrcaSlicer (generic) and assign filaments in the slicer.
- **Segment-view colours ≠ your paint**: segment view shows diagnostic colours by region label; the shipped colours are what you painted (labels are the truth, colour is the output).

### Feedback

Crashes, clearly wrong segmentations, unimportable exports: please file at [GitHub Issues](https://github.com/ZackaryShen/ColorYourModel/issues) with the face count (status bar), OS, and a `Ctrl+Shift+L` log screenshot.

## Appendix: status bar, language, theme

- **Status bar**: live hints on the left (lasso and seed tools print full usage on activation; otherwise the last message stays), the active tool and face count in the middle, and on the right the input cheatsheet plus three switches: the **🐞 debug log**, **🌙/☀️ dark/light theme**, and the **中/EN UI language** (theme and language persist across restarts).
- The Regions panel shows "no regions yet" whenever there is nothing to list (before import, or after import before segmenting); the paint/segment view toggle appears only once regions exist.
