//! Recover boundaries lost when many small patches attach to the same backing surface.
//! Work only inside one stock CYM label at a time, before numbering the AI atlas.
use crate::mesh::model::MeshModel;
use nalgebra::Vector3;
use petgraph::{unionfind::UnionFind, visit::EdgeRef};
use std::collections::BTreeMap;

// One patch budget is CYM's default 0.2% crumb threshold expressed in surface
// area. On the split motorcycle, 8 budgets fragmented the tail and 16 linked
// the drive to the engine. Use 10 for the first pass, then absorb only crumbs.
const GROUP_BUDGET: f64 = 10.0;

pub(super) fn refine(
    mesh: &MeshModel,
    raw: &[u32],
    labels: &mut [u32],
    count: usize,
    min_faces: usize,
) {
    let mut area = vec![0.; count];
    let mut faces = vec![0usize; count];
    let mut owners = vec![0usize; count];
    for ((face, &patch), &parent) in mesh.faces.iter().zip(raw).zip(labels.iter()) {
        let [a, b, c] = face.map(|v| Vector3::from(mesh.vertices[v as usize]).cast::<f64>());
        let id = patch as usize;
        area[id] += (b - a).cross(&(c - a)).norm() * 0.5;
        faces[id] += 1;
        owners[id] = parent as usize;
    }
    let crumb = area.iter().sum::<f64>() * (min_faces as f64 / raw.len() as f64);
    if !crumb.is_finite() || crumb <= 0. {
        return;
    }
    let budget = GROUP_BUDGET * crumb;

    // A big intact wall or a densely tessellated tread is not evidence of a
    // bad merge. Require substantial *absorbed* surface and face count.
    let mut absorbed = vec![(0., 0usize); count];
    for (id, &owner) in owners.iter().enumerate() {
        if id != owner {
            absorbed[owner].0 += area[id];
            absorbed[owner].1 += faces[id];
        }
    }
    let suspect = |owner: u32| {
        let (surface, n) = absorbed[owner as usize];
        surface >= budget && n >= min_faces
    };
    if !owners.iter().any(|&owner| suspect(owner as u32)) {
        return;
    }

    let normals = super::sdf::oriented_normals(mesh);
    let mut contacts = BTreeMap::new();
    for edge in mesh.face_adjacency.edge_references() {
        let (f, g) = (edge.source().index(), edge.target().index());
        if labels[f] != labels[g] || raw[f] == raw[g] || !suspect(labels[f]) {
            continue;
        }
        let Some((u, v)) = super::manual::shared_edge(mesh, f as u32, g as u32) else {
            continue;
        };
        let [p, q] = [u, v].map(|i| Vector3::from(mesh.vertices[i as usize]).cast::<f64>());
        let [a, b] = [f, g].map(|i| Vector3::from(normals[i]).cast::<f64>());
        let key = (raw[f].min(raw[g]), raw[f].max(raw[g]));
        // cos²(half the fold angle) gives long smooth seams priority.
        *contacts.entry(key).or_insert(0.) +=
            (p - q).norm() * (1. + a.dot(&b).clamp(-1., 1.)) * 0.5;
    }
    let mut ranked: Vec<_> = contacts
        .into_iter()
        .map(|((i, j), contact)| {
            let size = (area[i as usize] + area[j as usize]).sqrt();
            let score = if size > 0. { contact / size } else { 0. };
            (score, i, j)
        })
        .collect();
    ranked.sort_by(|a, b| b.0.total_cmp(&a.0));
    let mut groups = UnionFind::<u32>::new(count);
    // Delay attaching leftovers to a large backing plate until its smaller
    // neighbours have had a chance to form their own coherent panels.
    for cleanup in [false, true] {
        for &(_, i, j) in &ranked {
            let (x, y) = (groups.find_mut(i), groups.find_mut(j));
            if x == y {
                continue;
            }
            let (a, b) = (area[x as usize], area[y as usize]);
            let allow_merge = if cleanup {
                a.min(b) < crumb
            } else {
                a + b <= budget
            };
            if !allow_merge {
                continue;
            }
            groups.union(x, y);
            area[groups.find(x) as usize] = a + b;
        }
    }
    // The surviving stock id belongs to its own raw set, so ids from
    // different parents cannot collide even after this replacement.
    for (parent, &patch) in labels.iter_mut().zip(raw) {
        if suspect(*parent) {
            *parent = groups.find(patch);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::segment::fuse::{fuse_with_policy, MergePolicy};
    use std::collections::HashSet;

    // Each rectangular patch touches its neighbours along one fold.
    fn strip(n: u32, scale: f32) -> MeshModel {
        let mut mesh = MeshModel::new();
        for i in 0..=n {
            for y in [0., scale] {
                mesh.vertices
                    .push([scale * i as f32, y, scale * (i % 2) as f32]);
            }
        }
        for i in 0..n {
            let a = 2 * i;
            mesh.faces
                .extend([[a, a + 2, a + 1], [a + 1, a + 2, a + 3]]);
        }
        mesh.compute_normals();
        mesh.build_adjacency();
        mesh.segment_labels.resize(mesh.faces.len(), 0);
        mesh
    }

    #[test]
    fn small_folds_do_not_chain_through_the_whole_model() {
        let patches: Vec<_> = (0..120).map(|i| vec![i * 2, i * 2 + 1]).collect();
        let run = |policy, scale| {
            let mut mesh = strip(120, scale);
            fuse_with_policy(&mut mesh, &[], &[], &patches, &[], 2, policy)
                .unwrap()
                .segment_labels
        };
        let stock = run(MergePolicy::Standard(0), 1.);
        assert!(stock.iter().all(|&id| id == stock[0]));
        let labels = run(MergePolicy::Reference, 1.);
        assert_ne!(labels[0], labels[239]);
        assert!(labels.chunks_exact(2).all(|pair| pair[0] == pair[1]));
        assert!(labels.iter().copied().collect::<HashSet<_>>().len() < patches.len() / 2);
        assert_eq!(labels, run(MergePolicy::Reference, 8.));
    }

    #[test]
    fn split_preserves_existing_seams_and_does_not_revive_dust() {
        let mesh = strip(120, 1.);
        let mut raw: Vec<u32> = (0..240).map(|id| id / 2).collect();
        // A second parent is one intact panel with a single absorbed crumb.
        raw[162..].fill(81);
        let mut labels = vec![0; 240];
        labels[160..].fill(81);
        refine(&mesh, &raw, &mut labels, 82, 8);
        assert_ne!(labels[0], labels[159]);
        assert!(!labels[..160].contains(&81));
        assert!(labels[160..].iter().all(|&id| id == 81));
    }

    #[test]
    fn zero_area_does_not_invent_new_seams() {
        let mesh = strip(120, 0.);
        let mut labels = vec![0; 240];
        let raw: Vec<u32> = (0..240).map(|id| id / 2).collect();
        refine(&mesh, &raw, &mut labels, 120, 8);
        assert_eq!(labels, vec![0; 240]);
    }

    #[test]
    #[ignore = "replay the output directory of record_geometry_fusion_baseline"]
    fn check_reference_parts_against_stock() {
        use std::{env, fs, path::PathBuf};
        #[derive(serde::Deserialize)]
        struct Case {
            vertices: Vec<[f32; 3]>,
            faces: Vec<[u32; 3]>,
            labels: Vec<u32>,
        }
        let directory = PathBuf::from(env::var_os("CYM_FUSION_RESULTS").unwrap());
        assert!(directory.join("0.json").is_file());
        for index in 0.. {
            let path = directory.join(format!("{index}.json"));
            if !path.exists() {
                break;
            }
            let case: Case =
                serde_json::from_reader(std::io::BufReader::new(fs::File::open(path).unwrap()))
                    .unwrap();
            let mut mesh = MeshModel::new();
            mesh.vertices = case.vertices;
            mesh.faces = case.faces;
            mesh.compute_normals();
            mesh.compute_bbox();
            mesh.build_adjacency();
            mesh.segment_labels.resize(mesh.faces.len(), 0);
            let labels = crate::segment::geometry_fusion::reference_partition(&mut mesh).unwrap();
            assert_eq!(labels.len(), case.labels.len());
            let before = case.labels.iter().collect::<HashSet<_>>().len();
            let after = labels.iter().collect::<HashSet<_>>().len();
            let pairs = labels.iter().zip(&case.labels).collect::<HashSet<_>>();
            assert_eq!(
                pairs.len(),
                after,
                "case {index} crossed an original CYM boundary"
            );
            println!(
                "case {index}, {} faces, {before} -> {after} regions",
                labels.len()
            );
        }
    }
}
