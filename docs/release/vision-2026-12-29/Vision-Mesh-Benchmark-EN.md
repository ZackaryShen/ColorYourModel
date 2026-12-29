# A no-photo test on 26 everyday objects

[中文](Vision-Mesh-Benchmark.md) · [English](Vision-Mesh-Benchmark-EN.md)

[Summary](Vision-Segmentation-EN.md) · [Getting started](Vision-Setup-EN.md) · **Everyday objects** · [Characters](Vision-Characters-EN.md) · [Previous experiments](Vision-History-EN.md) · [Release checks](Vision-Release-EN.md) · [All 26 scores](Vision-Per-Object-EN.md)

## The same meshes, three workflows

**Vision-only tracing produced useful rough regions but remained unreliable for complete objects.** Strict IoU averaged **49.85%** with a median of 46.23%. Only 1 of 26 reached 90%. The current desktop default selection scored **14.97%**. An earlier active 3D research workflow reached **67.48%**. Only part of that workflow is integrated into the desktop dialog.

The Z39 set contained 7 + 19 PartNeXt objects. Native face order and annotation hashes were verified. Model inputs excluded category names, original filenames, authors, photos, texture maps and ground truth. This is a repeat evaluation of a previously sealed cohort. See the [PartNeXt project](https://authoritywang.github.io/partnext/) and [original annotations](https://huggingface.co/datasets/AuWang/PartNeXt_raw).

- **Vision only.** One independent Astra session per object saw four 768 × 768 renders from different directions. No vocabulary or tools were provided. All 1,317 output polygons passed coordinate checks. Fixed depth maps projected them onto visible faces and identical names were grouped together. There were no initial parts, snapping, hole filling or manual corrections.
- **Desktop core.** A local test bridge connected production frontend logic, WebGL, workers and the Rust core. CYM defined regions from geometry. Astra inspected numbered views and local structure, then proposed names, splits and merges. All 26 cases completed in three calls each, for 78 requests and 218 views in total. Median elapsed time was 44.6 seconds. We left 22 optional merges off. There were no optional splits on this set. We recorded selections just before confirmation.
- **Archived active 3D research.** On `017c6eb`, the Astra first pass and two review paths could request new angles, split and reorganize candidates. We rescored the original outputs without making new DeepSeek requests. Both reviewers used the same initial proposal. Their tools, prompts and budgets differed.

## Reading the scores

Strict IoU uses a one-to-one assignment that maximizes total area-based intersection over union between proposed and annotated regions. Divide that sum by the larger region count. Missing and fragmented parts both lower the score. This measures geometry and grouping without requiring an exact textual match to the annotator’s name.

**Best one-click IoU** allows each annotated part to pick the closest proposed region, including reuse. We report equal weighting by part and weighting by true surface area. This estimates an ideal selection. **Boundary F1** is the harmonic mean of precision and recall by exact native edge length between two annotated faces. Both predicted faces must be included and have different IDs to form a boundary. Even a shift by one mesh edge can count as a miss. Every object has annotated boundaries, so F1 is zero for an empty prediction of cut edges. Uncovered true regions still count against the score. Metrics are calculated per object, then averaged equally over 26 objects.

| Workflow | Strict IoU | Best click · part | Best click · area | Boundary F1 | Proposal coverage |
|---|---:|---:|---:|---:|---:|
| New · only first view projected | 27.12% | 31.61% | 34.03% | 14.00% | 44.11% |
| New · pure vision, four views | **49.85%** | 61.00% | 64.40% | **28.47%** | 90.24% |
| New · all CYM geometric regions | 16.41% | 45.23% | 40.61% | 16.09% | 100% |
| New · desktop default, including numbered groups | **14.97%** | 42.30% | 39.24% | 16.41% | 98.07% |
| New · after adding named regions, including numbered groups | 15.09% | 43.01% | 40.10% | 16.41% | 98.92% |
| New · only AI-named suggestions | 16.89% | 20.63% | 24.54% | 6.53% | 39.23% |
| Archived · Astra and CYM first pass | 58.52% | 67.97% | 75.52% | 43.88% | 100% |
| Archived · active Astra review | **67.48%** | 76.41% | 76.90% | **44.46%** | 100% |
| Archived · DeepSeek Flash review | 56.07% | 68.73% | 73.38% | 43.88% | 100% |

Row one projects only the first output of a four-view request. It cannot measure what a model would do if sent just one render. Against the desktop default, four-view vision improved strict IoU on 22 objects and lost on four. Boundary F1 rose on 17 and fell on nine. Pure vision groups identical names across faces. Desktop defaults preserve boundaries. Tasks, budgets and grouping policies all affect the comparison.

Each pure-vision call ran once without retries in a separate experimental script. Median duration was 60.6 seconds. Three exceeded the desktop Astra adapter's 120-second per-request limit, the slowest taking about 292 seconds. The current desktop timeout would affect a direct port.

We treated absolute changes below 0.001 percentage points as ties. Relative to their shared first pass, archived Astra review improved five objects with 21 ties. DeepSeek improved three, lost two and tied on 21. Its 24/26 replayable reviews were supplemented with original first-pass results on failures S11 and N22, per the original protocol. Seven and five objects respectively achieved at least 90% strict IoU. Both workflows used tools.

## Named proposals and selected regions

The desktop default included 1,110 selected regions retaining geometric IDs. The selected subset with AI names covered 38.37% of the surface. Adding every active suggested name added four groups and 86 triangles, bringing that coverage to 39.23%. Neither state enabled automatic merging. Offline replay reused 78 responses across 26 objects. Two cases exercised the button directly. The rest invoked the same selection logic.

| Case | Total selected | Selected with names | Named faces | Change |
|---|---:|---:|---:|---|
| S11 · 133 initial groups | 100 → 103 | 5 → 8 | 401 → 485 | Retained 95 unnamed groups |
| N20 · 184 initial groups | 100 → 101 | 0 → 1 | 0 → 2 | Retained 100 unnamed groups, manual review still needed |

When scoring only the named subset, 15 objects improved in strict score over all geometric regions, yet the total matched IoU fell on every object. A smaller denominator can raise the mean. The new action recovers missed selections without improving recognition itself.

## What happens if every eligible merge is accepted?

We replayed the same 78 responses offline using the UI components at `fbe297b`. An isolated browser repeated the test at `0c51819`. All 78 reconstructed request hashes matched the frozen inputs, as did the names and per-face groups after merging under all three strategies. We kept the actual eligibility rules and unnamed groups, checked every available merge and made no manual naming changes or splits. Each strategy offered 22 merges across ten objects and removed 45 regions while retaining exactly the same selected faces. Scores give all 26 objects equal weight.

| Starting selection | Total regions before → after | Strict IoU | Best click · area | Edge F1 |
|---|---:|---:|---:|---:|
| Default | 1,279 → 1,234 | 14.97% → **15.59%** | 39.24% → 41.09% | 16.41% → 16.35% |
| Add named regions | 1,283 → 1,238 | 15.09% → 15.71% | 40.10% → 41.94% | 16.41% → 16.35% |
| Select all geometric regions | 1,490 → 1,445 | 16.41% → 17.03% | 40.61% → 42.46% | 16.09% → 16.02% |

All three strategies improved strict IoU on nine objects and reduced it on one, leaving sixteen unchanged. From the default selection, the N21 flashlight went from 17 to nine groups. Strict IoU rose from 10.95% to 23.21% while edge F1 remained zero. The S18 bucket went from 16 to 12 groups, closer to the annotated count of 13, yet strict IoU fell from 25.09% to 21.16%. **Merging helped some groupings. Inspect exactly which parts a merge combines.**

## Counterexamples

| How the case was chosen | Four-view strict IoU | Four-view boundary F1 | Interpretation |
|---|---:|---:|---|
| S03 · highest strict IoU | 94.80% | 17.47% | Good grouping of the guitar body, with substantial disagreement at exact mesh edges |
| N25 · rank 13, lower median | 44.44% | 11.58% | 17 proposed regions for 24 annotated regions, covering 69.15% |
| S02 · lowest strict IoU | 13.20% | 33.51% | 19 proposals for 4 annotations. Individual barrel staves were treated as distinct parts |
| N14 · lowest score among objects with at least 95% coverage | 14.75% | 8.90% | Coverage reached 97.88% despite clear errors |

During archived active review, N20 went from 25 to 168 regions against 173 annotated parts. Strict IoU rose from 8.02% to 94.31%. The set of native edges separating regions stayed identical and boundary F1 remained at 30.24%. Separating disconnected shells can improve grouping without moving a single seam.

## Why naming the existing cells cannot solve everything

**Geometry capacity check with ground truth.** Freeze the CYM partition and give each cell the true label occupying the largest area within it. This idealized diagnostic uses the answers after inference. On 25 of 26 objects at least one initial region crossed true part boundaries. Even with the answers, a single assignment per cell would leave an average of **17.36%** of labelled area incorrect. Existing geometric boundaries contain just **43.06%** of the true shared-edge length. Renaming and merging alone cannot introduce the missing seams.

**Offline countertest.** Use the same visual output and assign a name to an entire geometric cell only when it covers more than half the cell's area. Otherwise leave it blank or preserve that cell under a unique ID. Ground truth was consulted only after generating the predictions.

| Method | Strict IoU | Boundary F1 | Strict gains / losses vs projection |
|---|---:|---:|---:|
| Fixed projection | 49.85% | 28.47% | Baseline |
| Majority label, leave others blank | 45.31% | 19.37% | 16 / 10 |
| Majority label, retain other IDs | 32.64% | 16.92% | 3 / 23 |

The first alternative won more often but lost heavily on a few objects. Hard snapping to existing boundaries is a poor default. A more promising direction is to preserve competing outlines, revisit disputed cells, try reversible constrained cuts and evaluate the new boundary separately from the part label.

---

← [Getting started](Vision-Setup-EN.md)　·　[Characters](Vision-Characters-EN.md) →
