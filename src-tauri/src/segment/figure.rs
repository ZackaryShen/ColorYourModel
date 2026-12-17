//! Bounded, read-only variant of CYM's multi-source seed growth.
//! Input IDs refer to rendered faces. No vertex snapping, fill of unseen shells or undo entries.
use super::seeded::{dist3, face_centroid, Key};
use crate::mesh::model::MeshModel;
use petgraph::graph::NodeIndex;
use serde::{Deserialize, Serialize};
use std::{
    cmp::Reverse,
    collections::{BTreeMap, BinaryHeap},
    sync::OnceLock,
};

#[derive(Deserialize)]
pub(crate) struct Part {
    pub layer: String,
    pub zones: Vec<String>,
    pub name: [String; 2],
    #[serde(default)]
    pub sealed: bool,
    size: String,
}

// The prompt, correction menu and growth limits use the same local vocabulary.
pub(crate) fn catalog() -> &'static BTreeMap<String, Part> {
    static PARTS: OnceLock<BTreeMap<String, Part>> = OnceLock::new();
    PARTS.get_or_init(|| {
        serde_json::from_str(include_str!(
            "../../../src/components/Reference/figureCatalog.json"
        ))
        .expect("invalid built-in figure catalog")
    })
}

#[derive(Deserialize)]
pub(crate) struct FigureInput {
    pub faces: Vec<u32>,
    pub labels: Vec<Option<String>>,
    pub direction: [f32; 3],
    pub spacing: f32,
    #[serde(rename = "sectionUp")]
    pub section_up: Option<[f32; 3]>,
    // One quadrant of the OpenSCAD solid of revolution, (depth, radius).
    pub profile: Vec<[f32; 2]>,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct FigurePatch {
    pub part: String,
    pub seeds: Vec<usize>,
    pub face_indices: Vec<u32>,
}

impl FigureInput {
    fn validate(&self, n: usize) -> Result<(), String> {
        let norm = self.direction.iter().map(|v| v * v).sum::<f32>();
        if !(0.999..=1.001).contains(&norm)
            || self
                .section_up
                .is_some_and(|up| !(0.999..=1.001).contains(&up.iter().map(|v| v * v).sum::<f32>()))
            || !self.spacing.is_finite()
            || self.spacing <= 0.0
            || !(1..=80).contains(&self.faces.len())
            || self.faces.len() != self.labels.len()
            || self.faces.iter().any(|&f| f as usize >= n)
            || self
                .labels
                .iter()
                .flatten()
                .any(|s| !catalog().contains_key(s))
            || !(2..=32).contains(&self.profile.len())
            || self.profile[0][0] != 0.0
            || self
                .profile
                .iter()
                .flatten()
                .any(|v| !(0.0..=1.01).contains(v))
            || self
                .profile
                .windows(2)
                .any(|p| p[0][0] >= p[1][0] || p[0][1] < p[1][1])
        {
            return Err("Invalid figure seed or envelope".into());
        }
        Ok(())
    }

    fn contains(&self, origin: [f32; 3], p: [f32; 3], radius: f32) -> bool {
        let d = [p[0] - origin[0], p[1] - origin[1], p[2] - origin[2]];
        let z = (d[0] * self.direction[0] + d[1] * self.direction[1] + d[2] * self.direction[2])
            .abs()
            / radius;
        let Some(ring) = self.profile.windows(2).find(|pair| pair[1][0] >= z) else {
            return false;
        };
        let [[a, lo], [b, hi]] = [ring[0], ring[1]];
        let width = lo + (hi - lo) * (z - a) / (b - a);
        d[0] * d[0] + d[1] * d[1] + d[2] * d[2] <= (width * width + z * z) * radius * radius
    }
}

pub(crate) fn grow(mesh: &MeshModel, input: FigureInput) -> Result<Vec<FigurePatch>, String> {
    let n = mesh.faces.len();
    input.validate(n)?;
    if mesh.face_adjacency.node_count() != n || mesh.normals.len() != n {
        return Err("Figure topology is unavailable".into());
    }
    // A cut can be invisible from the front. Block the actual end faces before
    // growth, including unsampled triangles. Leave the sculpted rim editable.
    let mut section = vec![false; n];
    if let Some(up) = input.section_up {
        let height = |p: &[f32; 3]| p[0] * up[0] + p[1] * up[1] + p[2] * up[2];
        let (low, high) = mesh
            .vertices
            .iter()
            .map(height)
            .fold((f32::INFINITY, f32::NEG_INFINITY), |(lo, hi), h| {
                (lo.min(h), hi.max(h))
            });
        // Match bottomMarkers: one thousandth of a sampling pitch.
        let limit = low + input.spacing * 0.001;
        if high > limit {
            for (i, face) in mesh.faces.iter().enumerate() {
                section[i] = face
                    .iter()
                    .all(|&v| height(&mesh.vertices[v as usize]) <= limit);
            }
        }
    }
    let mut labels = input.labels.clone();
    let mut owner = vec![usize::MAX; n];
    let mut cost = vec![f32::INFINITY; n];
    let mut queue = BinaryHeap::new();
    for (id, &face) in input.faces.iter().enumerate() {
        if section[face as usize] {
            continue;
        }
        let slot = &mut owner[face as usize];
        if *slot != usize::MAX {
            if labels[*slot] != labels[id] {
                labels[*slot] = None;
            }
            continue;
        }
        *slot = id;
        cost[face as usize] = 0.0;
        queue.push((Reverse(Key(0.0)), face));
    }
    let centers = (0..n as u32)
        .map(|f| face_centroid(mesh, f))
        .collect::<Vec<_>>();
    // Small anatomical landmarks get a single sample pitch. Larger surfaces
    // may span two pitches across a fold. Unknown dots still compete.
    let radii = labels
        .iter()
        .map(|part| {
            input.spacing
                * match part.as_ref().map(|key| catalog()[key].size.as_str()) {
                    // At most half the minimum marker separation for a facial detail.
                    Some("fine") => 0.5,
                    Some("small") | None => 1.0,
                    Some("broad") => 2.0,
                    _ => 1.5,
                }
        })
        .collect::<Vec<_>>();
    while let Some((Reverse(d), face)) = queue.pop() {
        let i = face as usize;
        if d.0 > cost[i] {
            continue;
        }
        let seed = owner[i];
        let origin = centers[input.faces[seed] as usize];
        for nb in mesh.face_adjacency.neighbors(NodeIndex::new(i)) {
            let j = nb.index();
            if section[j] || cost[j] <= d.0 {
                continue;
            }
            let a = mesh.normals[i];
            let b = mesh.normals[j];
            let dot = (a[0] * b[0] + a[1] * b[1] + a[2] * b[2]).clamp(-1.0, 1.0);
            // A sharp return cannot transfer a seed to the reverse side of a thin sheet.
            if dot <= 0.0 {
                continue;
            }
            let next = d.0 + dist3(&centers[i], &centers[j]) * (1.0 + 4.0 * (1.0 - dot));
            if next < cost[j]
                && next <= radii[seed] * 2.0
                && input.contains(origin, centers[j], radii[seed])
            {
                owner[j] = seed;
                cost[j] = next;
                queue.push((Reverse(Key(next)), j as u32));
            }
        }
    }
    // Merge only adjoining patches with the same label. Two hands, for example,
    // remain independently selectable even when the model called both "hand".
    let mut patches = Vec::new();
    for (id, &start) in input.faces.iter().enumerate() {
        if owner[start as usize] != id {
            continue;
        }
        let Some(part) = &labels[id] else {
            continue;
        };
        let mut faces = vec![start];
        let mut seeds = vec![id + 1];
        owner[start as usize] = usize::MAX;
        let mut head = 0;
        while head < faces.len() {
            let i = faces[head] as usize;
            head += 1;
            for nb in mesh.face_adjacency.neighbors(NodeIndex::new(i)) {
                let j = nb.index();
                let k = owner[j];
                if k != usize::MAX && labels[k].as_ref() == Some(part) {
                    if input.faces[k] as usize == j {
                        seeds.push(k + 1);
                    }
                    faces.push(j as u32);
                    owner[j] = usize::MAX;
                }
            }
        }
        patches.push(FigurePatch {
            part: part.clone(),
            seeds,
            face_indices: faces,
        });
    }
    Ok(patches)
}

#[cfg(test)]
mod tests {
    use super::*;
    fn strip() -> MeshModel {
        let mut m = MeshModel::new();
        m.vertices = vec![
            [0., 0., 0.],
            [1., 0., 0.],
            [0., 1., 0.],
            [1., 1., 0.],
            [2., 0., 0.],
            [2., 1., 0.],
            [0., 0., -0.01],
            [1., 0., -0.01],
            [0., 1., -0.01],
        ];
        m.faces = vec![[0, 1, 2], [1, 3, 2], [1, 4, 3], [4, 5, 3], [6, 7, 8]];
        m.compute_normals();
        m.build_adjacency();
        m
    }
    fn job() -> FigureInput {
        FigureInput {
            faces: vec![0, 3],
            labels: vec![Some("hand".into()), Some("hand".into())],
            direction: [0., 0., 1.],
            spacing: 2.,
            section_up: None,
            profile: vec![[0., 1.], [0.7, 0.]],
        }
    }
    #[test]
    fn combines_only_connected_matching_patches() {
        let m = strip();
        let r = grow(&m, job()).unwrap();
        assert_eq!(r.len(), 1);
        assert_eq!(r[0].face_indices.len(), 4);
        let mut input = job();
        input.faces.push(1);
        input.labels.push(None);
        let r = grow(&m, input).unwrap();
        assert_eq!(r.len(), 2);
        assert!(r
            .iter()
            .flat_map(|r| r.face_indices.iter())
            .all(|&f| f != 1 && f != 4));
    }
    #[test]
    fn a_partial_figure_blocks_bottom_seeds_and_growth_across_the_rim() {
        let mut m = strip();
        m.vertices[0][2] = 0.25;
        m.compute_normals();
        let mut input = job();
        input.section_up = Some([0., 0., 1.]);
        // Put the disconnected back sheet above the cut plane as well.
        for vertex in &mut m.vertices[6..] {
            vertex[2] = 1.;
        }
        let patches = grow(&m, input).unwrap();
        assert_eq!(patches.len(), 1);
        assert_eq!(patches[0].face_indices, vec![0]);
        let mut invalid = job();
        invalid.section_up = Some([0.; 3]);
        assert!(grow(&m, invalid).is_err());
    }

    #[test]
    fn facial_details_cannot_expand_like_large_surfaces() {
        let m = strip();
        let mut input = job();
        input.faces = vec![0];
        input.labels = vec![Some("eyebrow".into())];
        input.spacing = 0.8;
        assert_eq!(grow(&m, input).unwrap()[0].face_indices, vec![0]);
        for (key, part) in catalog() {
            assert!(key.bytes().all(|c| c.is_ascii_lowercase()));
            assert!(matches!(
                part.size.as_str(),
                "fine" | "small" | "regular" | "broad"
            ));
        }
    }

    #[test]
    fn bounds_growth_and_abstains_on_ambiguous_faces() {
        let m = strip();
        let mut input = job();
        input.spacing = 0.1;
        assert_eq!(
            grow(&m, input)
                .unwrap()
                .iter()
                .map(|p| p.face_indices.len())
                .sum::<usize>(),
            2
        );
        let mut input = job();
        input.faces[1] = 0;
        input.labels[1] = Some("face".into());
        assert!(grow(&m, input).unwrap().is_empty());
        let mut invalid = job();
        invalid.faces[0] = 99;
        assert!(grow(&m, invalid).is_err());
    }
    #[test]
    #[ignore = "local figure benchmark with frozen view seeds"]
    fn replay_figure() {
        let root = std::path::PathBuf::from(std::env::var_os("CYM_FIGURE_CASES").unwrap());
        #[derive(Deserialize)]
        struct Case {
            input: std::path::PathBuf,
            plate: usize,
            jobs: Vec<std::path::PathBuf>,
        }
        let cases: Vec<Case> = serde_json::from_slice(&std::fs::read(root).unwrap()).unwrap();
        for case in cases {
            let mut m = crate::threemf::load_plate(&case.input, case.plate, &|_, _| {})
                .unwrap()
                .mesh;
            if m.face_adjacency.node_count() != m.faces.len() {
                m.build_adjacency();
            }
            if m.normals.len() != m.faces.len() {
                m.compute_normals();
            }
            for path in case.jobs {
                let input = serde_json::from_slice(&std::fs::read(&path).unwrap()).unwrap();
                let patches = grow(&m, input).unwrap();
                serde_json::to_writer(
                    std::io::BufWriter::new(
                        std::fs::File::create(path.with_extension("patches")).unwrap(),
                    ),
                    &patches,
                )
                .unwrap();
            }
        }
    }
}
