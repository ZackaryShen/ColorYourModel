# Appendix · Per-object scores for 26 untextured meshes

[中文](Vision-Per-Object.md) · [English](Vision-Per-Object-EN.md)

[Summary](Vision-Segmentation-EN.md) · [Getting started](Vision-Setup-EN.md) · [Everyday objects](Vision-Mesh-Benchmark-EN.md) · [Characters](Vision-Characters-EN.md) · [Previous experiments](Vision-History-EN.md) · [Release checks](Vision-Release-EN.md) · **All 26 scores**

Sorted by four-view vision-only strict IoU. Reference and predicted counts are numbers of regions, with predictions from vision-only projection. Edge F1 refers to the exact native edges for this projection. All other percentages are strict IoU. Both desktop columns count selected regions including unnamed IDs. The initial proposal and both reviews are historical results.

| ID | Reference | Predicted | Vision | Edge F1 | Default | Added | First pass | Astra review | DeepSeek review |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| S03 | 3 | 3 | 94.80% | 17.47% | 2.92% | 2.92% | 94.92% | 94.92% | 94.92% |
| N27 | 2 | 2 | 89.56% | 29.17% | 1.24% | 1.24% | 100.00% | 100.00% | 100.00% |
| S06 | 2 | 2 | 85.53% | 82.64% | 0.41% | 0.41% | 100.00% | 100.00% | 100.00% |
| N19 | 13 | 14 | 83.84% | 62.19% | 10.25% | 10.25% | 77.26% | 77.26% | 20.26% |
| N10 | 5 | 6 | 72.69% | 37.96% | 16.66% | 16.66% | 75.37% | 75.37% | 75.37% |
| N15 | 6 | 6 | 67.38% | 58.30% | 11.72% | 11.72% | 57.41% | 57.41% | 57.41% |
| S13 | 12 | 12 | 64.54% | 63.35% | 13.02% | 13.02% | 98.23% | 98.23% | 25.50% |
| N33 | 4 | 4 | 63.08% | 15.77% | 21.26% | 21.26% | 67.66% | 67.66% | 67.66% |
| N16 | 8 | 7 | 62.59% | 35.97% | 23.08% | 23.08% | 63.78% | 63.78% | 63.78% |
| S10 | 9 | 11 | 61.77% | 1.36% | 1.93% | 1.93% | 28.60% | 84.08% | 40.08% |
| N34 | 21 | 13 | 55.82% | 77.83% | 83.13% | 83.13% | 65.18% | 100.00% | 100.00% |
| N30 | 12 | 11 | 53.08% | 30.36% | 2.74% | 2.74% | 58.86% | 58.86% | 58.86% |
| N13 | 19 | 17 | 48.02% | 1.34% | 7.22% | 7.22% | 71.95% | 71.95% | 71.95% |
| N25 | 24 | 17 | 44.44% | 11.58% | 23.91% | 23.91% | 61.54% | 63.89% | 61.54% |
| N04 | 4 | 6 | 44.14% | 8.88% | 5.50% | 5.50% | 50.78% | 50.78% | 50.78% |
| S11 | 17 | 22 | 40.75% | 41.13% | 6.40% | 9.13% | 79.25% | 79.25% | 79.25% † |
| N21 | 5 | 6 | 37.06% | 9.08% | 10.95% | 10.95% | 35.30% | 35.30% | 35.30% |
| N20 | 173 | 87 | 35.10% | 5.63% | 50.70% | 51.28% | 8.02% | 94.31% | 27.60% |
| N05 | 7 | 3 | 30.92% | 0.55% | 13.37% | 13.37% | 27.51% | 27.51% | 27.51% |
| N01 | 7 | 19 | 30.53% | 27.14% | 10.80% | 10.80% | 67.43% | 67.43% | 67.43% |
| N32 | 4 | 10 | 29.00% | 12.21% | 0.71% | 0.71% | 42.00% | 42.00% | 42.00% |
| N35 | 13 | 15 | 28.24% | 6.13% | 8.33% | 8.33% | 35.77% | 35.77% | 35.77% |
| N22 | 33 | 38 | 25.10% | 23.95% | 14.43% | 14.43% | 8.53% | 62.36% | 8.53% † |
| S18 | 13 | 4 | 20.14% | 37.77% | 25.09% | 25.09% | 23.37% | 23.37% | 23.37% |
| N14 | 14 | 24 | 14.75% | 8.90% | 21.10% | 21.10% | 23.22% | 23.22% | 23.22% |
| S02 | 4 | 19 | 13.20% | 33.51% | 2.29% | 2.29% | 99.67% | 99.67% | 99.67% |
| Mean | — | — | 49.85% | 28.47% | 14.97% | 15.09% | 58.52% | 67.48% | 56.07% |

† DeepSeek review failed. The historical protocol retained the first pass. Vision only used a single attempt with no retries. Means use the unrounded per-object scores.

Verification used native face order and annotated faces with nonzero area. Two implementations independently checked grouping and edges against all 338 records. See the object study for workflows, inputs and budgets. IDs locate the original records and were withheld from the vision model.

The annotations come from [PartNeXt](https://authoritywang.github.io/partnext/) by Penghao Wang and colleagues. See the [annotations](https://huggingface.co/datasets/AuWang/PartNeXt_raw) and [meshes](https://huggingface.co/datasets/AuWang/PartNeXt_mesh). This page gives aggregate and per-object results without distributing models, annotation files or user photos.

---

← [Release checks](Vision-Release-EN.md)
