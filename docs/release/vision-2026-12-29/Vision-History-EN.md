# What the earlier experiments established

[中文](Vision-History.md) · [English](Vision-History-EN.md)

[Summary](Vision-Segmentation-EN.md) · [Getting started](Vision-Setup-EN.md) · [Everyday objects](Vision-Mesh-Benchmark-EN.md) · [Characters](Vision-Characters-EN.md) · **Previous experiments** · [Release checks](Vision-Release-EN.md) · [All 26 scores](Vision-Per-Object-EN.md)

The observations below come from archived previews, controlled comparisons and review logs. Each test asks a different question. Retries, photographs and camera angles do not add independent objects. Intersection over union (IoU) is overlap divided by union, with 1 indicating a perfect match. Pixels, face counts and physical surface area have different denominators.

## From panda markings to general parts

| Case and conditions | Observation | Failure modes |
|---|---|---|
| Panda patches, baseline `6169b31`, results for the tuned DeepSeek Flash and geometry workflow | Left and right IoU on visible annotated faces. Wide face 0.72 / 0.72, retry 0.43 / 0.42. Asymmetric design 0.87 / 0.76, retry 0.68 / 0.77 | One seated example needed two clicks and reached 0.83 / 0.88. A separate automatic run gave 0.73 / 0.78. When both panda eyes were obscured, three early runs selected the rider’s eyes |
| Exaid lid, specific complete part | 14/18 strict passes when visible. Correctly empty in 9/9 absent cases. Front view alone and front-led three-view sets both passed 3/3 | Three rear misses and one cross-view boundary error. Passing required ID, name, colour estimate and an independent evidence point |
| Exaid black mask | 13/14 visible successes. All six returned negatives were correctly empty | Three other requests failed, leaving only 6/9 completed correct negatives. The original eye-patch logic confused orange decoration with eye patches |
| Panda G3 vehicle, four shuffled photos | DeepSeek, SAM and geometry matched 2,512,934 of 2,726,746 faces after the frozen reorder, about 92.16% | Same object, triangle counts including 6,086 mixed-colour parent faces. This does not measure transfer to new instances |
| SB-555V motorcycle, 14 objects, four materials | Original material-slot matches including hidden, small and unassigned faces were 199,643/287,620, or 69.41% | Sharp edges helped create candidates. Touching parts, continuous panels and hidden inward surfaces needed stronger evidence |

**Lesson.** Check the identity of the object and its correspondence to the target before deciding whether a component is present. Treat shared names, shared colours and permission to merge geometry separately. Unsupported rear surfaces can remain pending without requiring a full photo set upfront.

## The 80-point target for the motorcycle

On Dec 12–17, `096a3b7` through `8d9e415`, the target combined first-pass selection, parameter edits and timed manual corrections by the same operator. Replaying archived DeepSeek responses and matching four material regions by area IoU yielded 86.42% for one photo, 86.72% for two oblique/rear views and 86.74% for three, with a mean of 86.63%. The weakest single-photo region scored 81.79%. The initial geometry had 68 groups. Strict matching against four annotated groups heavily penalized fragmentation.

Parameter edits passed 4/4. The measured components totaled 71.66 points. Paired manual timing covered 0/6 paths, leaving the 80-point target unresolved. The parameter test evaluates constrained local previews. It does not reconstruct a full CAD history.

A separate Dec 26 frozen evaluation, `5d9de38`, replayed 12 scenarios across three categories with identical face labels. The rule required every paired region to reach at least 90% IoU. Geometry passed 0/12 and the Astra pipeline passed 9/12. The six Exaid and three rendered-cup scenarios passed. The three Exaid plates had just 1, 1 and 2 annotated regions. All motorcycle scenarios fell short at 0.864330, 0.867477 and 0.867477. The equal-category average of 0.955476 obscures these misses. Automated checks earned 73.887/75. Manual correction remains pending at 0/24 paths.

## Characters, poses and 3D structure

| Stage | Scope and result | Implication |
|---|---|---|
| Dec 17 · `c8ee1c4` | Eleven predefined targets on seven meshes in five groups. Pixel IoU of the mapped DeepSeek selection projected onto the visible view against a hand-traced mask, misses scored as zero. Standard prompt with one / three photos 22.59% / 22.71%, coordinate grid plus disambiguation 49.51% / 37.94% | Luffy's fist touching the ground failed all four conditions. Height alone cannot distinguish a hand from a foot |
| Dec 18 · `f4fb63f` | Without photos, two three-view sets and local review per object. Definite name suggestions for Sanji, Luffy, Yingzhao and the motorcycle were 4/48, 1/27, 2/16 and 6/43 | 13/134 counts suggestions across parent and child rows. High outline overlap can still carry a wrong name |
| Dec 19 · `3029e94` | A 3D semantic graph recorded adjacency and seams. Six of nine character details produced full previews. One had an anatomical label only. Two lacked geometric agreement | The hand on a knee included 2,393/2,393 labelled positives and 0/972 negatives. Sparse annotations covered only 36.26% of the parent area. The wrist seam remained provisional |
| Dec 20 · `da2264b` | In one case all four views abstained on the hand on a knee. Two follow-up reviews using reframed whole-body views identified the hand | A new angle recovered a missed part. The supporting fist still included 3/2,661 labelled negatives. Follow-ups reused local decisions |
| Dec 21 · `1584ecd` | Four synthetic poses and six legs with three runs each produced 11/18 previews. Raised leg 3/3, kneeling 6/6, airborne sides 2/3 and 0/3, short leg in tall boot 0/3 | Bilateral sections and joint axes helped with some fused parts. A preview alone does not establish accuracy. Tall boots and unsupported poses remain counterexamples |

Later experiments separated inspection, geometric constraints, preview, reinspection from new angles and accepting or reverting a proposal. CYM provides native faces and candidates. Vision interprets parts. Constrained OpenSCAD volumes support trial cuts. Research tools can explicitly request close-ups. The desktop white-mesh workflow caps requests and includes only part of this research workflow.

## Three characters with reference photographs

The older “pure GPT” comparison beginning at `5c6e5c6` used **two photographs per model**. The table uses the fixed vocabulary on 384 native visible-face points. Hits measure agreement with blind AI reviews of mesh renders. No independent human labels were available. Keep this separate from the new no-photo experiments.

| Method | Sanji /128 | Luffy /128 | Yingzhao /128 | Hits /384 | New angles /175 |
|---|---:|---:|---:|---:|---:|
| Direct outline lookup | 58 | 95 | 100 | 253 | Unmeasured |
| Fixed projection to triangles | 62 | 101 | 102 | 265 | 118 |
| Astra with active CYM 3D tools | 87 | 88 | 115 | 290 | 148 |
| Joint workflow with automatic close-ups | 88 | 90 | 115 | 293 | 148 |
| Name a given point | 111 | 114 | 120 | 345 | Unmeasured |

Active methods have additional tools and camera budgets. Close-ups did not improve the new-angle total, and Luffy scored lower than fixed projection in this evaluation. In a targeted historical repair, additional views raised Yingzhao ornament area IoU from 69.92% to 86.90% on a selected detail. Cross-version results cannot isolate the effect of adding photographs.

## Is a single photo enough?

Twelve paired objects held the underlying fine regions fixed and varied parent selection. The best one-click area-weighted IoU against author material slots or parts, averaged equally across models, was 61.38% without a photo and 62.30% with one, a 0.92 percentage-point difference. Changing the strategy to force colour evidence first yielded 57.01%.

A separate logged experiment allowed new splits. Twelve objects scored 37.51% / 44.26% with zero / one photo. The seven objects offering three photos scored 42.46% / 52.27% / 44.56% with zero / one / three photos. These figures were checked against logs only. **Start with one usable view and add a view when it supplies specific missing evidence.**

## Earlier mesh reviews and the 36-object development set

On an earlier paired set of 21 objects, geometric strict IoU was 15.74% and the Astra first pass reached 55.59%. Two revisions of Astra review achieved 59.32% and 62.33%, while DeepSeek achieved 58.93% and 57.74%. U40 had two quota interruptions and received zero in the first Astra revision. The remaining 20 objects showed no net gain after excluding it. Service availability can move the average.

Revision numbers below identify experiments, independent of app versions. The separate R36 development set contained 36 PartNeXt everyday objects from 36 creators, reused during tuning. It did not supply independently annotated characters or motorcycles. Each object had at most two attempts. The first validated output counted and two failures scored zero. Strict IoU penalizes extra and missing regions. The best-click scores allow each true part to choose its closest region and permit reuse.

| R36 stage | Strict IoU | Best click · part | Best click · area | Objects at 90% strict IoU |
|---|---:|---:|---:|---:|
| Geometry | 19.32% | 56.43% | 43.89% | 0/36 |
| Shared Astra first pass `94185b1` | 59.40% | 69.75% | 81.72% | 5/36 |
| Revision 62 · Astra review | 55.91% | 68.62% | 76.15% | 2/36 |
| Revision 62 · DeepSeek review | 56.39% | 68.02% | 77.43% | 5/36 |
| Revision 65 · Astra fusion | 59.85% | 70.53% | 81.72% | 5/36 |
| Revision 67 · Astra local completion | 58.37% | 71.05% | 82.61% | 6/36 |
| Revision 72 · Astra fusion | 60.02% | 70.47% | 81.53% | 5/36 |
| Revision 72 · structure review and local completion | 59.73% | 70.49% | 81.18% | 5/36 |

Revision 72 at `15fe068d` finished 34 objects on the first attempt and two on retry. **36/36 is the workflow completion count.** Six improved over the first pass, five regressed and 25 were essentially unchanged. Strict IoU rose by 0.33 percentage points and area-weighted best click fell by 0.54 points. Within this revision, strict IoU fell from 60.02% after fusion to 59.73% after structure review. Revision numbers do not count objects.

DeepSeek scored zero after both R05 attempts failed in revision 62. The later 26-object Z39 protocol retained the first pass on failure. The results require separate reporting. R36 and Z39 contain 62 distinct pairs of vertex and face array hashes. This cannot rule out similar shapes with different topology.

---

← [Characters](Vision-Characters-EN.md)　·　[Release checks](Vision-Release-EN.md) →
