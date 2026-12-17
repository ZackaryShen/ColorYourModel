//! Bounded, read-only variant of CYM's multi-source seed growth.
//! Input IDs refer to rendered faces. No vertex snapping, fill of unseen shells or undo entries.
use super::seeded::{dist3, face_centroid, Key};
use crate::mesh::model::MeshModel;
use petgraph::graph::NodeIndex;
use serde::{Deserialize, Serialize};
use std::{cmp::Reverse, collections::BinaryHeap};

#[derive(Deserialize)]
pub(crate) struct FigureInput {
    pub faces: Vec<u32>,
    pub labels: Vec<Option<String>>,
    pub direction: [f32; 3],
    pub spacing: f32,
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
            || !self.spacing.is_finite()
            || self.spacing <= 0.0
            || !(1..=80).contains(&self.faces.len())
            || self.faces.len() != self.labels.len()
            || self.faces.iter().any(|&f| f as usize >= n)
            || self
                .labels
                .iter()
                .flatten()
                .any(|s| s.is_empty() || s.len() > 20 || !s.bytes().all(|b| b.is_ascii_lowercase()))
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
    let mut labels = input.labels.clone();
    let mut owner = vec![usize::MAX; n];
    let mut cost = vec![f32::INFINITY; n];
    let mut queue = BinaryHeap::new();
    for (id, &face) in input.faces.iter().enumerate() {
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
                * match part.as_deref() {
                    Some("face" | "neck" | "hand" | "foot" | "accessory") | None => 1.0,
                    Some("base" | "effect" | "wing" | "mount") => 2.0,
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
            if cost[j] <= d.0 {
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
