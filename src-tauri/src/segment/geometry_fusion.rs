use super::{
    dihedral::segment_by_dihedral_angle,
    fuse::{fuse_with_policy, FuseResult, MergePolicy},
    multiview::{detect_multiview_regions_with_progress, MultiViewParams},
    planar::{detect_planar_regions, PlanarParams},
};
use crate::mesh::{loader::ProgressFn, model::MeshModel};

// Shared by the product command and headless A/B runs. Only the command emits
// Tauri events, so the baseline does not need a separate algorithm.
pub(crate) fn run_geometry_fusion(
    mesh: &mut MeshModel,
    cut_threshold: i32,
    min_region_faces: u32,
    dihedral_deg: f32,
    eye_sets: &[Vec<u32>],
    emit_progress: impl Fn(f32, &str) + Clone + Send + Sync + 'static,
) -> Result<(FuseResult, [usize; 3], [u64; 5]), String> {
    run_with_policy(
        mesh,
        cut_threshold,
        MergePolicy::Standard(min_region_faces as usize),
        dihedral_deg,
        eye_sets,
        emit_progress,
    )
}

pub(crate) fn reference_partition(mesh: &mut MeshModel) -> Result<Vec<u32>, String> {
    let (result, _, _) = run_with_policy(mesh, 2, MergePolicy::Reference, 5., &[], |_, _| {})?;
    Ok(result.segment_labels)
}

fn run_with_policy(
    mesh: &mut MeshModel,
    cut_threshold: i32,
    policy: MergePolicy,
    dihedral_deg: f32,
    eye_sets: &[Vec<u32>],
    emit_progress: impl Fn(f32, &str) + Clone + Send + Sync + 'static,
) -> Result<(FuseResult, [usize; 3], [u64; 5]), String> {
    // Per-stage wall-time instrumentation (0.2.0-P0): the Known Issues list
    // documents multi-million-face models stalling >30min in the edge vote;
    // these timings make that measurable per run via `fuse-debug` + the log
    // instead of a stopwatch next to the screen. Purely observational — no
    // control flow reads them.
    let t_start = std::time::Instant::now();
    let mut t_stage = std::time::Instant::now();

    let n = mesh.faces.len();
    let detect_min = (n / 500).max(2);

    // Layer 1: geometric backbone (裁决源).
    emit_progress(0.02, "fuse:planar");
    let planar_regions = detect_planar_regions(
        mesh,
        &PlanarParams {
            angle_thr_deg: 15.0,
            dist_thr_factor: 1.0 / 30.0,
            min_region_faces: detect_min,
        },
    );
    let planar_ms = t_stage.elapsed().as_millis() as u64;
    t_stage = std::time::Instant::now();
    // Layer 3: machine-vision evidence channel — the long pole. Each rendered
    // view reports 0.08 → 0.50. The callback must be 'static (ProgressFn), so
    // it owns an AppHandle clone like every other command's progress wiring.
    emit_progress(0.08, "fuse:multiview");
    let mv_progress = emit_progress.clone();
    let multiview_regions = detect_multiview_regions_with_progress(
        mesh,
        &MultiViewParams {
            view_count: 12,
            angle_thr_deg: 20.0,
            min_region_faces: detect_min,
            match_threshold: 1,
        },
        &move |f, _| mv_progress(0.08 + 0.42 * f, "fuse:multiview"),
    );
    let multiview_ms = t_stage.elapsed().as_millis() as u64;
    t_stage = std::time::Instant::now();

    // Layer 0: geometry backbone — dihedral crease vote. On smooth / single-
    // colour / organic meshes planar+multiview return little or nothing, so
    // without this the fused partition collapses to one region (cat-model
    // diagnosis: planar=0, multiview=125 disconnected islands → 1 fused
    // region). Dihedral creases (leg–body, ear–head, tail–base) cut regardless
    // of colour/flatness, giving the edge vote real signal. Computed
    // transiently: we read the per-face labels into region sets, then reset the
    // mesh's labels so `fuse_region_sets` re-labels everything itself.
    // The dihedral pipeline's own progress (0.05→0.95 over its four stages) is
    // remapped into the fuse's global 0.50→0.90 window under `fuse:fold_*`
    // keys, so the bar keeps moving through the heaviest single stage.
    let dihedral_sets: Vec<Vec<u32>> = {
        let fold_emit = emit_progress.clone();
        let fold_progress: Box<ProgressFn> = Box::new(move |f, stage| {
            let key = match stage {
                "dihedral:edges" => "fuse:fold_edges",
                "dihedral:regions" => "fuse:fold_regions",
                "dihedral:merge" => "fuse:fold_merge",
                _ => "fuse:fold_finalize",
            };
            fold_emit(0.50 + 0.40 * f, key);
        });
        let _segs = segment_by_dihedral_angle(mesh, dihedral_deg, &*fold_progress);
        let mut map: std::collections::HashMap<u32, Vec<u32>> = std::collections::HashMap::new();
        for (i, &l) in mesh.segment_labels.iter().enumerate() {
            map.entry(l).or_default().push(i as u32);
        }
        let sets: Vec<Vec<u32>> = map.into_values().collect();
        let nfaces = mesh.segment_labels.len();
        mesh.segment_labels = vec![0u32; nfaces];
        mesh.segments.clear();
        mesh.segment_names.clear();
        sets
    };
    let dihedral_ms = t_stage.elapsed().as_millis() as u64;
    t_stage = std::time::Instant::now();

    let planar_sets: Vec<Vec<u32>> = planar_regions
        .iter()
        .map(|r| r.face_indices.clone())
        .collect();
    let multiview_sets: Vec<Vec<u32>> = multiview_regions
        .iter()
        .map(|r| r.face_indices.clone())
        .collect();
    // Layer 4.5: user-confirmed semantic eye regions (`detect_eye_regions`).
    // The frontend passes the regions it has on screen; each is a per-semantic
    // list of face indices (globe / sclera / eyelid / socket). Empty / missing
    // means "no eye regions in scope" — the fuse stays a 3-channel vote.

    // Edge vote + tiny-region merge — indeterminate (fuse_region_sets has no
    // internal progress), but the key flips the ProgressBar to its animated
    // stripe instead of a frozen percentage.
    emit_progress(0.92, "fuse:vote");
    let result = fuse_with_policy(
        mesh,
        &planar_sets,
        &multiview_sets,
        &dihedral_sets,
        eye_sets,
        cut_threshold,
        policy,
    )
    .map_err(|e| e.to_string())?;
    let vote_ms = t_stage.elapsed().as_millis() as u64;
    let total_ms = t_start.elapsed().as_millis() as u64;

    Ok((
        result,
        [planar_sets.len(), multiview_sets.len(), dihedral_sets.len()],
        [planar_ms, multiview_ms, dihedral_ms, vote_ms, total_ms],
    ))
}

#[cfg(test)]
#[path = "geometry_audit.rs"]
mod audit;
