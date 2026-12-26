# Getting Started

> Part of the CYM wiki. Start here if you want to build and run ColorYourModel.

## What you need

- [Node.js](https://nodejs.org/) ≥ 18 (frontend toolchain)
- [Rust](https://www.rust-lang.org/tools/install) stable + Cargo (backend)
- [Tauri 2 system prerequisites](https://v2.tauri.app/start/prerequisites/) — on Windows this is mainly WebView2

## Build & run

```bash
git clone https://github.com/ZackaryShen/ColorYourModel.git
cd ColorYourModel

npm install
npm run tauri dev      # first run compiles the Rust backend (~2-3 min)
```

The dev build gives you hot reload for the frontend; incremental Rust builds are fast after the first compile.

For a packaged release build, use `npm run tauri build` (produces the installer for your platform).

## Your first colour job

1. **Import** a model via the 📂 button or drag the file onto the window. See [mesh formats](exporting.md#exchange-meshes-with-design-tools) for available formats, units and colours.
2. **Segment** — nothing runs automatically; open the **Seed panel** and click fuse (or place seeds and grow) — see [Seed Tools](seed-tools.md). The model stays fully usable unsegmented: normal Fill clicks are radius-bounded.
3. **Refine regions** — merge, split or rename regions in the right panel, or resegment a single one. In View, hold `⌘` on macOS or `Ctrl` on Windows and Linux while clicking regions, then press `H` to hide or reveal them.
4. **Paint** — choose a swatch and click a region with Fill. For a gradient, choose Brush, turn on Gradient and drag across the surface. Release to apply one stroke. See [Painting Tools](painting-tools.md#gradient-painting) for preview quality and shortcuts. Resetting all regions also clears colour and undo history.
5. **Export** a 3MF with machine presets for Snapmaker Orca or OrcaSlicer, or [export the active mesh](exporting.md#exchange-meshes-with-design-tools) to continue in a design tool.

```mermaid
flowchart LR
    A["Import model"] --> B["Segment<br/>(Seed panel: fuse / grow)"]
    B --> C["Refine regions"]
    C --> D["Paint"]
    D --> E["Export 3MF"]
    D --> G["Export coloured mesh"]
    E --> F["Slice & print"]
```

## Convert an embedded GLB texture

Open one static GLB from the file menu or drag it onto CYM. It needs UVs and one embedded opaque PNG or JPEG base-color texture. Inspect the original texture and converted faces side by side, in a single view, or using the comparison slider. The 1–16 color limit controls the editable model palette. Confirm to add the converted model as a new plate, then use the existing painting tools.

The preview follows the application theme. Existing plates and the workspace save destination are preserved while previewing and importing the GLB.

## Verification & tests

```bash
npx tsc --noEmit               # TypeScript
npx vitest run                 # frontend unit tests
cd src-tauri && cargo test --lib   # backend unit + regression tests
```

## Debug logging

```bash
# Windows PowerShell
$env:RUST_LOG="debug"; npm run tauri dev

# Linux / macOS
RUST_LOG=debug npm run tauri dev
```

Frontend exceptions are captured by the JS bridge and viewable in the in-app **DebugLogViewer** (see [Crash Diagnostics](../technical/crash-diagnostics.md)).

## Troubleshooting

| Symptom | What to check |
|---------|---------------|
| First run takes minutes | Normal — Rust compiles from scratch; later runs are incremental |
| Model fails to load | Check the log; UV-sphere-style meshes with many coincident-axis vertices are supported since the kdtree fix (`69a17ea`) |
| Which language opens first? | On first use, Chinese system locales start in Chinese and other locales start in English. Switching languages saves your choice. |
