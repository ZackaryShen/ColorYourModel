//! Offline comparison on identical mesh snapshots, without appearance, assembly or region hints.
use super::*;
use std::{env, fs, path::PathBuf};

#[derive(serde::Deserialize)]
struct Geometry {
    vertices: Vec<[f32; 3]>,
    faces: Vec<[u32; 3]>,
}

#[test]
#[ignore = "use CYM_FUSION_RESULTS snapshots and a separate CYM_AUDIT_OUTPUT directory"]
fn compare_geometry_partitions() {
    let src = PathBuf::from(env::var_os("CYM_FUSION_RESULTS").unwrap());
    let dst = PathBuf::from(env::var_os("CYM_AUDIT_OUTPUT").unwrap());
    fs::create_dir_all(&dst).unwrap();
    assert_ne!(src.canonicalize().unwrap(), dst.canonicalize().unwrap());
    for key in env::var("CYM_AUDIT_IDS").unwrap().split(',') {
        let id: usize = key.parse().unwrap();
        let geo: Geometry =
            serde_json::from_slice(&fs::read(src.join(format!("{id}.json"))).unwrap()).unwrap();
        let mut mesh = MeshModel::new();
        mesh.vertices = geo.vertices;
        mesh.faces = geo.faces;
        mesh.compute_normals();
        mesh.compute_bbox();
        mesh.build_adjacency();
        let n = mesh.faces.len();
        let save = |method: &str, labels: &[u32]| {
            assert_eq!(n, labels.len());
            let bytes: Vec<u8> = labels.iter().flat_map(|v| v.to_le_bytes()).collect();
            fs::write(dst.join(format!("{id}-{method}.u32")), bytes).unwrap();
            println!("{id} {method}: {n} faces");
        };
        let reset = |m: &mut MeshModel| {
            m.init_default_colors();
            m.segment_labels = vec![0; n];
            m.segments.clear();
            m.segment_names.clear();
            m.history = Default::default();
        };
        reset(&mut mesh);
        let reference = reference_partition(&mut mesh).unwrap();
        save("reference", &reference);
        refine(&mesh, &reference, save);
        reset(&mut mesh);
        // A minimum of one keeps all nonempty patches from the same vote.
        let (raw, _, _) = run_geometry_fusion(&mut mesh, 2, 1, 5., &[], |_, _| {}).unwrap();
        save("raw", &raw.segment_labels);
    }
}

// Within each CYM region, contract long, smooth contacts before short bridges.
// Keep the intermediate partitions to measure how much precision costs in picks.
fn refine(mesh: &MeshModel, reference: &[u32], save: impl Fn(&str, &[u32])) {
    use crate::segment::manual::shared_edge;
    use petgraph::visit::EdgeRef;
    let diff = |a: u32, b: u32| {
        let p = mesh.vertices[a as usize];
        let q = mesh.vertices[b as usize];
        [p[0] - q[0], p[1] - q[1], p[2] - q[2]]
    };
    let length = |v: [f32; 3]| (v[0] * v[0] + v[1] * v[1] + v[2] * v[2]).sqrt();
    let mut area: Vec<f32> = mesh
        .faces
        .iter()
        .map(|&[a, b, c]| {
            let [x, y, z] = diff(b, a);
            let [u, v, w] = diff(c, a);
            length([y * w - z * v, z * u - x * w, x * v - y * u]) * 0.5
        })
        .collect();
    let total = area.iter().map(|&a| a as f64).sum::<f64>() as f32;
    let mut parent: Vec<_> = (0..area.len() as u32).collect();
    let mut contacts = Vec::new();
    // Half weight at the same five-degree fold used by the baseline.
    let fold = 1.0 - 5f32.to_radians().cos();
    for e in mesh.face_adjacency.edge_references() {
        let (i, j) = (e.source().index(), e.target().index());
        if reference[i] != reference[j] || i == j {
            continue;
        }
        let Some((a, b)) = shared_edge(mesh, i as u32, j as u32) else {
            continue;
        };
        let [x, y, z] = mesh.normals[i];
        let [u, v, w] = mesh.normals[j];
        let bend = (1.0 - (x * u + y * v + z * w).clamp(-1., 1.)) / fold;
        let weight = length(diff(a, b)) / (1. + bend * bend);
        if weight > 0. {
            contacts.push((i.min(j), i.max(j), weight));
        }
    }
    // Powers of four halve the characteristic width at each finer scale.
    for (name, divisor) in [("fine", 1024.), ("mid", 256.), ("coarse", 64.)] {
        let cap = total / divisor;
        loop {
            // Greedy matching, with deterministic tie-breaking by face index.
            contacts.sort_unstable_by(|a, b| {
                b.2.total_cmp(&a.2)
                    .then_with(|| (a.0, a.1).cmp(&(b.0, b.1)))
            });
            if contacts.is_empty() {
                break;
            }
            let mut used = vec![false; area.len()];
            for &(i, j, _) in &contacts {
                if !used[i] && !used[j] && area[i] + area[j] <= cap {
                    parent[j] = i as u32;
                    area[i] += area[j];
                    used[i] = true;
                    used[j] = true;
                }
            }
            if !used.contains(&true) {
                break;
            }
            contacts.retain_mut(|(i, j, _)| {
                let a = parent[*i] as usize;
                let b = parent[*j] as usize;
                *i = a.min(b);
                *j = a.max(b);
                a != b
            });
            contacts.sort_unstable_by_key(|&(i, j, _)| (i, j));
            contacts.dedup_by(|a, b| {
                if a.0 == b.0 && a.1 == b.1 {
                    b.2 += a.2;
                    true
                } else {
                    false
                }
            });
        }
        for i in 0..parent.len() {
            parent[i] = parent[parent[i] as usize];
        }
        save(name, &parent);
    }
}
