# How well can CYM segment an untextured model without reference photos?

[中文](Vision-Segmentation.md) · [English](Vision-Segmentation-EN.md)

**Summary** · [Getting started](Vision-Setup-EN.md) · [Everyday objects](Vision-Mesh-Benchmark-EN.md) · [Characters](Vision-Characters-EN.md) · [Previous experiments](Vision-History-EN.md) · [Release checks](Vision-Release-EN.md) · [All 26 scores](Vision-Per-Object-EN.md)

**Keep visual segmentation off by default and offer it to a small group of testers.** A mesh alone is enough to obtain suggestions worth inspecting. The evidence supports preview, editing and explicit confirmation. It does not establish complete automatic segmentation, consistently correct character details or a measured reduction in manual effort.

## For a first attempt

For confidential projects, start with **Segment mesh locally**. This produces selectable regions on the device. If you are comfortable sending model views, configure a provider when prompted, return to regions and choose **Identify mesh parts with AI**. No set of photographs is required. A bare mesh cannot tell you its original paint colours. Start with one clear reference if you want to reproduce a specific finish.

## What we measured

- **Can a model find parts from renders alone?** Astra traced four untextured renders for each of 26 everyday objects. A fixed program projected the outlines back onto the mesh. Strict intersection over union (IoU) averaged **49.85%** for the complete grouping. Native edge F1 averaged **28.47%**. Only one object reached 90% strict IoU.
- **What does the current desktop selection provide?** The default selection on the same objects included many unnamed geometric regions. Strict IoU was **14.97%** and edge F1 **16.41%**. Selected regions with AI names covered **38.37%** of annotated surface area. Accepting every eligible merge in replay raised strict IoU to just 15.59%. Users still need to select and adjust regions.
- **What could active exploration and 3D constraints add?** In the archived workflow on the same meshes, active Astra review achieved **67.48%** strict IoU and DeepSeek Flash review **56.07%**. Both reviewed an Astra first pass. Tools, budgets and grouping differed. These historical scores do not describe the current desktop button.
- **How well does it handle characters?** We compared 384 visible points on three characters with prior blind AI reviews of mesh views. These points lack independent human labels. Given-location classification reached 89.3% and 88.8% in two rounds. Free tracing with projection matched at 43.2% of points in both rounds. Providing categories and explanations raised this to 82.0%, yet 23 points received a consistent category that conflicted with the review. Point hits tell us little about full-surface precision or exact boundaries.

## Why the AI needs to question geometric regions

Initial geometry mixed parts on 25 of 26 objects. **Even with the answers, assigning each geometric region to one part would misplace an average of 17.36% of annotated area.** Snapping by majority vote reduced strict IoU from 49.85% to 45.31%.

First revisit disputed regions from new angles. Use mesh edges and local shape to propose split locations, then test constrained OpenSCAD shapes. Preserve the original and compare alternatives for multi-view agreement, seam quality and loss of correct regions. Handle naming, splitting and merging as separate decisions. Compare on new objects with equal budgets before measuring manual correction time.

## Scope

Compiled on 2026-12-29. Review baseline `7e3b408` and feature snapshot `0c51819`. The visual runs preceded the saved-response replay of the selection fix and final setup-panel safeguards. New inferences used `gpt-6.3-astra`. DeepSeek results came from archived outputs. Previously seen objects and characters are reused cases here. Whole-object segmentation, selectable subregions, sampled labels and user time have different denominators and remain separate.

---

[Getting started](Vision-Setup-EN.md) →
