# Characters without reference photos

[中文](Vision-Characters.md) · [English](Vision-Characters-EN.md)

[Summary](Vision-Segmentation-EN.md) · [Getting started](Vision-Setup-EN.md) · [Everyday objects](Vision-Mesh-Benchmark-EN.md) · **Characters** · [Previous experiments](Vision-History-EN.md) · [Release checks](Vision-Release-EN.md) · [All 26 scores](Vision-Per-Object-EN.md)

## Can the model find and trace a part on its own?

**Astra often recognized a part when given a location. Results varied more when it had to find, name and trace the part.** The test used Sanji, Luffy and a Yingzhao bust, 3,306,391 triangles in total. The model saw shaded renders without external photos, mesh files, face IDs or CYM proposals.

Each mesh had eight fixed 768 × 768 views. We used `gpt-6.3-astra` at medium effort. Each of the 128 visible sample points per mesh corresponds to a different native face. Hits measure agreement with earlier blind AI reviews of unpainted renders. No independent human labels were available. Models may recognize familiar characters from prior knowledge. The denominator includes nine uncertain points as misses. Four additional angles supplied 192 points. Two AI reviewers agreed on 175 with a definite label. These are new angles of the same three meshes. The scorer strips side prefixes, so it cannot evaluate left–right confusion.

| Task | First run | Second run | Matches in both runs | Additional 175 points |
|---|---:|---:|---:|---:|
| Given a location, pick one of 48 labels | 343/384 · 89.3% | 341/384 · 88.8% | 333/384 · 86.7% | Not run |
| Free names and outlines, image lookup | 217/384 · 56.5% | 187/384 · 48.7% | 163/384 · 42.4% | Not run |
| Free names and outlines, fixed projection | 213/384 · 55.5% | 186/384 · 48.4% | 166/384 · 43.2% | 98 and 88, both 75 |
| Category rules and outlines, image lookup | 321/384 · 83.6% | 320/384 · 83.3% | 306/384 | Not run |
| Category rules and outlines, fixed projection | 326/384 · 84.9% | 330/384 · 85.9% | 315/384 · 82.0% | 158 and 155, both 149 |

The location task used marked images in independent sessions. None of those responses went into tracing. Both tracing tasks used unmarked renders in two independent sessions per object and round, with four odd and four even views. The model returned 2D polygons. A fixed routine projected visible pixels onto native faces with a 3 × 3 depth sample grid. Later polygons overwrite earlier polygons within a view. The leading vote wins per face. Ties and hidden faces stay empty. There was no geometric snapping, skeleton or manual refinement. Direct image lookup is the closest readout of pure vision. Projection additionally uses the native depth correspondence.

## Which objects varied most?

| 128 points per object | Given point A / B | Free projection A / B | Constrained C / D | Area of entire mesh assigned the same known category both times, free → constrained |
|---|---:|---:|---:|---:|
| Sanji | 109 / 110 | 60 / 62 | 104 / 100 | 37.2% → 80.9% |
| Luffy | 116 / 112 | 53 / 32 | 107 / 113 | 20.8% → 77.9% |
| Yingzhao | 118 / 119 | 100 / 92 | 115 / 117 | 67.9% → 93.5% |

Free names covered 90.6% and 90.5% of Luffy’s surface, yet only 20.8% of the total surface mapped to the same known category both times. **A colourful preview can still label the wrong parts.** Expanding from the odd four views to eight increased hits from 195 to 213 in A and reduced them from 192 to 186 in B. Additional views can reveal more geometry and introduce conflicting evidence.

## Separate vocabulary from geometry

1. **Change only the scoring dictionary.** In A and B, 119 and 141 points had nonempty names outside the original dictionary. Recognizing category keys and 34 previously recorded aliases raised the number matching the review both times from 166 to 218 without moving any polygon.
2. **Run again with constrained output.** C and D were exploratory runs added after A and B. All subjects shared 48 categories, definitions and an output schema including priors such as dragon and fire. Of 160 newly consistent hits, 143 had previously had an unmapped label at least once. Among the 193 clear points that already mapped in both baseline runs, joint hits changed from 166 to 164. This subgroup was selected by baseline outcome.
3. **Consistent errors matter.** Excluding uncertain targets, the count of points given a consistent known label that conflicted with the review rose from 8 to 23. The constraints improved comparability. This experiment cannot attribute the gain to more accurate boundaries. The constrained vocabulary is an experimental comparison outside the default desktop workflow.

A separate check ignores the scoring vocabulary. For points on the same figure, we tested whether two points annotated with the same class also received the same nonempty name. We normalized case and whitespace and removed left and right prefixes. Excluding nine uncertain targets left 375 points. We calculated each metric by object, then averaged over the three objects and two runs with equal weights.

| Condition | Pair precision | Pair recall | Pair F1 | Pair F1 on the 175 new-angle points |
|---|---:|---:|---:|---:|
| Free naming A/B | 86.21% | 48.33% | 59.38% | 59.80% |
| Constrained C/D | 87.49% | 85.52% | 86.41% | 87.55% |

**Most of the gain came from giving points in the same category a common name.** A consistent wrong label can also score well. Individual points occur in multiple pairs, so pairs cannot be counted as independent samples.

## What the desktop core actually suggested

We separately ran local segmentation, multi-view AI review and optional cuts on the same meshes. Each case used three formal Astra requests through production frontend logic, WebGL, workers and Rust computation. A test bridge stood in for desktop IPC. We applied no merges and saved no decisions. Timings reflect one machine and service session. **Coverage** counts surface area with suggested names, including wrong names.

| Model | Faces | Initial groups / selected | Named groups, default → all cuts | Named area, default → all cuts | Elapsed |
|---|---:|---:|---:|---:|---:|
| Sanji | 1,879,325 | 72 / 72 | 32 → 32 | 65.56% → 65.56% | 76 s |
| Luffy | 974,438 | 18,249 / 100 | 17 → 17 | 56.75% → 55.13% | 74 s |
| Yingzhao | 452,628 | 75 / 75 | 11 → 13 | 29.10% → 86.65% | 55 s |

- Sanji received suggestions for sleeves, coat and trousers. Hair, face and shoes retained gaps. A dragon-shaped effect was called fire.
- Luffy had 1,382 single-triangle regions. Enabling every cut added 8,989 head faces and withdrew the shin suggestion on 20,254 faces for review. The original shin included part of a shoe.
- Splitting separated large areas of the head and torso on Yingzhao. Ear and brow details need inspection. More named area alone cannot demonstrate accurate edges.

A separately frozen Chinese name mapping found suggestions at 191 of 384 points by default and 267 with all cuts. Strict hits were 78 and 146. Of 18 and 26 mapped misses, two and four had uncertain annotations. **16 and 22 were definite mismatches**. Each state had 95 unmapped names. Unnamed counts were 193 and 117. The desktop workflow permits finer Chinese labels and items pending review, making a direct ranking against forced English labels misleading.

The formal desktop comparison used nine requests. Six earlier calls before an ordering correction were excluded. The vision-only character test used 30 sessions, with six marked-point calls and twelve calls for each outline condition. Repeated calls count as observations on the same objects.

---

← [Everyday objects](Vision-Mesh-Benchmark-EN.md)　·　[Previous experiments](Vision-History-EN.md) →
