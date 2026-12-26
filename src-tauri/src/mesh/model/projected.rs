use super::*;
use crate::export::project_state::{
    entry_memory_bytes, entry_wire_len, underpaint_wire_len, GRADIENT_RECORD_BYTES,
    MAX_PERSISTED_HISTORY_BYTES,
};
use crate::mesh::history::RawEntry;
use crate::mesh::index_mask::IndexMask;
use crate::paint::gradient::{hit_point, GradientHit};
use parry3d::{bounding_volume::Aabb, math::Vector, partitioning::Bvh};
use std::sync::{atomic::AtomicBool, OnceLock};

#[derive(Debug)]
pub enum ProjectionApplyError {
    HistoryBudget,
    Invalid(String),
}

impl std::fmt::Display for ProjectionApplyError {
    fn fmt(&self, out: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::HistoryBudget => out.write_str("Projection cannot preserve the existing undo history within its depth, memory or project-file limit"),
            Self::Invalid(message) => out.write_str(message),
        }
    }
}

impl std::error::Error for ProjectionApplyError {}

// Brush splits keep all existing IDs. Store only the parents with
// additional children instead of allocating one vector per original face.
enum Children {
    All(Vec<Vec<u32>>),
    Split {
        items: HashMap<u32, Vec<u32>>,
        mask: IndexMask,
        tree: Box<OnceLock<(Bvh, Vec<u32>)>>,
    },
}

impl Children {
    fn split(count: usize) -> Self {
        Self::Split {
            items: HashMap::new(),
            mask: IndexMask::new(count),
            tree: Box::default(),
        }
    }

    fn add(&mut self, parent: u32, id: u32) {
        match self {
            Self::All(all) => all[parent as usize].push(id),
            Self::Split { items, mask, .. } => {
                mask.insert(parent);
                items.entry(parent).or_insert_with(|| vec![parent]).push(id);
            }
        }
    }

    #[inline]
    fn unchanged(&self, id: u32) -> bool {
        matches!(self, Self::Split {mask, ..} if !mask.contains(id))
    }

    fn ids<'a>(&'a self, parent: &'a u32) -> &'a [u32] {
        match self {
            Self::All(items) => &items[*parent as usize],
            Self::Split { .. } if self.unchanged(*parent) => std::slice::from_ref(parent),
            Self::Split { items, .. } => items
                .get(parent)
                .map(Vec::as_slice)
                .unwrap_or_else(|| std::slice::from_ref(parent)),
        }
    }
}

impl MeshModel {
    fn projection_metadata(&self) -> MeshModel {
        MeshModel {
            unit: self.unit.clone(),
            source_path: self.source_path.clone(),
            source_plate_count: self.source_plate_count,
            source_presets: self.source_presets.clone(),
            source_material_colors: self.source_material_colors.clone(),
            gradient_ramps: self.gradient_ramps.clone(),
            texture_painting: self.texture_painting,
            texture_state_dropped: self.texture_state_dropped,
            texture_slot_mapping: self.texture_slot_mapping.clone(),
            segment_names: self.segment_names.clone(),
            next_manual_label: self.next_manual_label,
            hidden_labels: self.hidden_labels.clone(),
            bbox: self.bbox.clone(),
            ..MeshModel::new()
        }
    }

    /// The worker reads this independent snapshot. Spatial indices are rebuilt on
    /// the accepted topology, so there is no reason to copy them under the lock.
    pub fn projection_snapshot(&self) -> MeshModel {
        MeshModel {
            vertices: self.vertices.clone(),
            faces: self.faces.clone(),
            segment_labels: self.segment_labels.clone(),
            segments: self.segments.clone(),
            face_colors: self.face_colors.clone(),
            paint_sources: self.paint_sources.clone(),
            texture_paint_blends: self.texture_paint_blends.clone(),
            source_material_slots: self.source_material_slots.clone(),
            gradient_faces: self.gradient_faces.clone(),
            projection_faces: self.projection_faces.clone(),
            history: self.history.applied_snapshot(),
            ..self.projection_metadata()
        }
    }

    /// Build a candidate without modifying the plate. History is checked before
    /// committing any edits, allowing the baker to retry a coarser complete level.
    #[cfg(test)]
    pub fn with_projection(
        &self,
        vertices: &[[f32; 3]],
        faces: &[[u32; 3]],
        parents: &[u32],
        face_colors: &[[u8; 4]],
        covered: &[bool],
    ) -> Result<MeshModel, ProjectionApplyError> {
        let (mut mesh, reuse_topology) = self.with_projection_cancellable(
            vertices,
            faces,
            parents,
            face_colors,
            covered,
            &AtomicBool::new(false),
        )?;
        if reuse_topology {
            mesh.build_projection_indices();
        }
        Ok(mesh)
    }

    pub fn with_projection_cancellable(
        &self,
        vertices: &[[f32; 3]],
        faces: &[[u32; 3]],
        parents: &[u32],
        face_colors: &[[u8; 4]],
        covered: &[bool],
        cancelled: &AtomicBool,
    ) -> Result<(MeshModel, bool), ProjectionApplyError> {
        if covered.len() != faces.len()
            || face_colors.len() != faces.len()
            || !covered.iter().any(|&hit| hit)
        {
            return Err(ProjectionApplyError::Invalid(
                "Invalid or empty projection".into(),
            ));
        }
        self.remap_surface(
            vertices,
            faces,
            parents,
            Some((face_colors, covered)),
            &mut [],
            cancelled,
        )
    }

    pub(crate) fn for_brush(
        &self,
        surface: &crate::mesh::subdivision::Refined,
        hits: &mut [GradientHit],
    ) -> Result<MeshModel, String> {
        self.remap_surface(
            &surface.vertices,
            &surface.faces,
            &surface.parents,
            None,
            hits,
            &AtomicBool::new(false),
        )
        .map(|(mesh, _)| mesh)
        .map_err(|err| match err {
            ProjectionApplyError::HistoryBudget => {
                "Brush refinement exceeds the undo history budget".into()
            }
            ProjectionApplyError::Invalid(message) => message,
        })
    }

    // Both tools inherit parent state and saved hits. A brush records its own
    // history entry only after sampling the new surface.
    fn remap_surface(
        &self,
        vertices: &[[f32; 3]],
        faces: &[[u32; 3]],
        parents: &[u32],
        projection: Option<(&[[u8; 4]], &[bool])>,
        hits: &mut [GradientHit],
        cancelled: &AtomicBool,
    ) -> Result<(MeshModel, bool), ProjectionApplyError> {
        use ProjectionApplyError::Invalid;
        let check = || crate::mesh::texture::check_cancelled(cancelled).map_err(Invalid);
        check()?;
        let face_count = faces.len();
        if projection.is_some() && self.history.undo_depth() >= self.history.max_depth() {
            return Err(ProjectionApplyError::HistoryBudget);
        }
        if parents.len() != face_count
            || self.face_colors.len() != self.faces.len()
            || self.segment_labels.len() != self.faces.len()
            || !(self.source_material_slots.is_empty()
                || self.source_material_slots.len() == self.faces.len())
            || faces
                .iter()
                .flatten()
                .any(|&v| v as usize >= vertices.len())
            || parents.iter().any(|&p| p as usize >= self.faces.len())
        {
            return Err(Invalid(
                "Projection topology or per-face state is invalid".into(),
            ));
        }
        let mut mesh = self.projection_metadata();
        mesh.vertices = vertices.to_vec();
        mesh.faces = faces.to_vec();
        let reuse_topology = faces == self.faces
            && vertices == self.vertices
            && parents.iter().enumerate().all(|(i, &p)| i == p as usize);
        let mut children = (!reuse_topology).then(|| {
            if projection.is_some() {
                Children::All(vec![Vec::new(); self.faces.len()])
            } else {
                Children::split(self.faces.len())
            }
        });
        mesh.face_colors.reserve_exact(face_count);
        mesh.segment_labels.reserve_exact(face_count);
        if !self.source_material_slots.is_empty() {
            mesh.source_material_slots.reserve_exact(face_count);
        }
        let mut action = RawEntry {
            kind: OpKind::Projection,
            stroke_id: None,
            colors: Vec::new(),
            labels: Vec::new(),
            gradients: Vec::new(),
            projection_toggles: Vec::new(),
            underpaint: Some(Vec::new()),
            gradient_context: None,
        };
        let start = if projection.is_none() {
            mesh.face_colors.extend_from_slice(&self.face_colors);
            mesh.segment_labels.extend_from_slice(&self.segment_labels);
            mesh.source_material_slots
                .extend_from_slice(&self.source_material_slots);
            mesh.paint_sources.clone_from(&self.paint_sources);
            mesh.texture_paint_blends
                .clone_from(&self.texture_paint_blends);
            mesh.projection_faces.clone_from(&self.projection_faces);
            mesh.gradient_faces.clone_from(&self.gradient_faces);
            self.faces.len()
        } else {
            0
        };
        for (child, &parent) in parents.iter().enumerate().skip(start) {
            if child % 1024 == 0 {
                check()?;
            }
            let id = child as u32;
            let original = self.face_colors[parent as usize];
            let color =
                projection.and_then(|(colors, covered)| covered[child].then(|| colors[child]));
            let hit = color.is_some();
            let was_owned = self.projection_faces.contains(&parent);
            if let Some(children) = &mut children {
                children.add(parent, id);
            }
            mesh.face_colors.push(color.unwrap_or(original));
            mesh.segment_labels
                .push(self.segment_labels[parent as usize]);
            if let Some(&slot) = self.source_material_slots.get(parent as usize) {
                mesh.source_material_slots.push(if hit { 0 } else { slot });
            }
            if hit {
                let previous = self.underpaint(parent, true);
                if previous != FaceUnderpaint::default() {
                    action.underpaint.as_mut().unwrap().push((id, previous));
                }
            } else {
                if let Some(&source) = self.paint_sources.get(&parent) {
                    mesh.paint_sources.insert(id, source);
                }
                if let Some(&blend) = self.texture_paint_blends.get(&parent) {
                    mesh.texture_paint_blends.insert(id, blend);
                }
            }
            if hit || was_owned {
                mesh.projection_faces.insert(id);
            }
            if hit {
                action.colors.push((id, original));
                if !was_owned {
                    action.projection_toggles.push(id);
                }
            }
            if let Some(&sample) = self.gradient_faces.get(&parent) {
                if hit {
                    action.gradients.push((id, sample));
                } else {
                    mesh.gradient_faces.insert(id, sample);
                }
            }
        }
        if matches!(&children, Some(Children::All(all)) if all.iter().any(Vec::is_empty)) {
            return Err(Invalid("Projection dropped a parent face".into()));
        }
        mesh.history = remap_history(
            &self.history,
            &mesh,
            parents,
            children.as_ref(),
            projection.map(|_| action),
            hits,
            cancelled,
        )?;
        if projection.is_none() {
            mesh.segments.clone_from(&self.segments);
            for &parent in &parents[start..] {
                if let Some(segment) = mesh.segments.get_mut(&self.segment_labels[parent as usize])
                {
                    segment.face_count += 1;
                }
            }
        } else if reuse_topology {
            mesh.segments.clone_from(&self.segments);
        } else if !self.segments.is_empty() {
            mesh.rebuild_segments();
        }
        check()?;
        if !reuse_topology && projection.is_some() {
            mesh.compute_normals();
            mesh.compute_bbox();
            mesh.build_projection_indices_cancellable(check)?;
        }
        Ok((mesh, reuse_topology))
    }

    #[cfg(test)]
    fn build_projection_indices(&mut self) {
        self.compute_normals();
        self.compute_bbox();
        self.build_projection_indices_cancellable(|| Ok(()))
            .unwrap();
    }

    fn build_projection_indices_cancellable(
        &mut self,
        check: impl Fn() -> Result<(), ProjectionApplyError>,
    ) -> Result<(), ProjectionApplyError> {
        self.build_kdtree();
        check()?;
        self.build_vertex_kdtree();
        check()?;
        self.build_adjacency();
        check()
    }

    // Apply verifies the exact plate revision before moving its geometry caches.
    pub(crate) fn reuse_projection_topology(&mut self, prior: &mut Self) {
        self.normals = std::mem::take(&mut prior.normals);
        std::mem::swap(&mut self.face_kdtree, &mut prior.face_kdtree);
        std::mem::swap(&mut self.vertex_kdtree, &mut prior.vertex_kdtree);
        self.face_kdtree_degraded = prior.face_kdtree_degraded;
        self.vertex_kdtree_degraded = prior.vertex_kdtree_degraded;
        std::mem::swap(&mut self.face_adjacency, &mut prior.face_adjacency);
        self.vertex_incidence = std::mem::take(&mut prior.vertex_incidence);
    }
}

fn remap_history(
    history: &History,
    mesh: &MeshModel,
    parents: &[u32],
    children: Option<&Children>,
    action: Option<RawEntry>,
    hits: &mut [GradientHit],
    cancelled: &AtomicBool,
) -> Result<History, ProjectionApplyError> {
    let check =
        || crate::mesh::texture::check_cancelled(cancelled).map_err(ProjectionApplyError::Invalid);
    let mut undo = Vec::with_capacity(history.undo_depth() + 1);
    let mut wire_bytes = 8 + action.as_ref().map_or(0, entry_wire_len);
    let tree = OnceLock::new();
    if let Some(children) = children {
        for hit in hits {
            hit.face_id = child_at_hit(*hit, mesh, parents, children, &tree)?;
        }
    }
    for old in history.applied_entries() {
        check()?;
        let Some(children) = children else {
            let entry = old.as_raw();
            wire_bytes += entry_wire_len(&entry);
            if wire_bytes > MAX_PERSISTED_HISTORY_BYTES {
                return Err(ProjectionApplyError::HistoryBudget);
            }
            undo.push(entry);
            continue;
        };
        let count = |face: u32| children.ids(&face).len();
        let expanded_colors: usize = old.colors.iter().map(|&(f, _)| count(f)).sum();
        let expanded_labels: usize = old.labels.iter().map(|&(f, _)| count(f)).sum();
        let expanded_gradients: usize = old.gradients.iter().map(|&(f, _)| count(f)).sum();
        let expanded_toggles: usize = old.projection_toggles.iter().map(|&f| count(f)).sum();
        // Check the payload before allocating. Even a small source entry can
        // expand thousands of times when all its recorded faces are coarse.
        let brush_count = old
            .underpaint
            .iter()
            .flatten()
            .map(|(f, _)| count(*f))
            .sum();
        let brush_bytes: usize = old
            .underpaint
            .iter()
            .flatten()
            .map(|(f, value)| count(*f) * underpaint_wire_len(value))
            .sum();
        let payload = brush_bytes
            + expanded_colors * 8
            + expanded_labels * 8
            + expanded_gradients * GRADIENT_RECORD_BYTES
            + expanded_toggles * 4;
        if wire_bytes + payload > MAX_PERSISTED_HISTORY_BYTES {
            return Err(ProjectionApplyError::HistoryBudget);
        }
        let mut entry = RawEntry {
            underpaint: old
                .underpaint
                .as_ref()
                .map(|v| expand(v, children, brush_count)),
            kind: old.kind,
            stroke_id: old.stroke_id,
            colors: expand(&old.colors, children, expanded_colors),
            labels: expand(&old.labels, children, expanded_labels),
            gradients: expand(&old.gradients, children, expanded_gradients),
            projection_toggles: old
                .projection_toggles
                .iter()
                .flat_map(|f| children.ids(f).iter().copied())
                .collect(),
            gradient_context: old.gradient_context.clone(),
        };
        if let Some(context) = &mut entry.gradient_context {
            for hit in &mut context.points {
                check()?;
                hit.face_id = child_at_hit(*hit, mesh, parents, children, &tree)?;
            }
        }
        wire_bytes += entry_wire_len(&entry);
        if wire_bytes > MAX_PERSISTED_HISTORY_BYTES {
            return Err(ProjectionApplyError::HistoryBudget);
        }
        undo.push(entry);
    }
    if let Some(action) = action {
        undo.push(action);
    }
    if !can_persist_undo_states(
        &undo,
        mesh,
        history.byte_budget(),
        wire_bytes,
        MAX_PERSISTED_HISTORY_BYTES,
        cancelled,
    )? {
        return Err(ProjectionApplyError::HistoryBudget);
    }
    history
        .projection_history(undo)
        .ok_or(ProjectionApplyError::HistoryBudget)
}

pub(super) struct BrushChildren(Children);

/// Remap the current stroke first. A no-op never expands the undo stack.
pub(super) fn map_brush_hits(
    mesh: &MeshModel,
    parents: &[u32],
    hits: &mut [GradientHit],
) -> Result<BrushChildren, String> {
    let start = mesh.faces.len() - parents.len();
    let mut children = Children::split(start);
    for (index, &id) in parents.iter().enumerate() {
        children.add(id, (start + index) as u32);
    }
    let tree = OnceLock::new();
    for hit in hits {
        hit.face_id = child_at_hit(*hit, mesh, parents, &children, &tree)
            .map_err(|error| error.to_string())?;
    }
    Ok(BrushChildren(children))
}

pub(super) fn split_history(
    mesh: &MeshModel,
    parents: &[u32],
    children: &BrushChildren,
) -> Result<History, String> {
    remap_history(
        &mesh.history,
        mesh,
        parents,
        Some(&children.0),
        None,
        &mut [],
        &AtomicBool::new(false),
    )
    .map_err(|err| match err {
        ProjectionApplyError::HistoryBudget => {
            "Brush refinement exceeds the undo history budget".into()
        }
        ProjectionApplyError::Invalid(message) => message,
    })
}

// Undo moves live gradient and brush records into redo. Check every reachable
// save point when the worst case would exceed the wire or memory ceiling.
fn can_persist_undo_states(
    entries: &[RawEntry],
    mesh: &MeshModel,
    memory_limit: usize,
    mut bytes: usize,
    budget: usize,
    cancelled: &AtomicBool,
) -> Result<bool, ProjectionApplyError> {
    use std::mem::size_of;
    let brush_size = size_of::<(u32, FaceUnderpaint)>();
    let gradient_size = size_of::<(u32, GradientSample)>();
    let mut memory: usize = entries.iter().map(entry_memory_bytes).sum();
    if bytes > budget || memory > memory_limit {
        return Ok(false);
    }
    let tracked_faces: usize = entries
        .iter()
        .filter(|entry| entry.underpaint.is_some())
        .map(|entry| entry.colors.len())
        .sum();
    let max_gradient = mesh.gradient_faces.len();
    if bytes + max_gradient * GRADIENT_RECORD_BYTES + 4 * entries.len() + tracked_faces * 22
        <= budget
        && memory + max_gradient * gradient_size + tracked_faces * brush_size <= memory_limit
    {
        return Ok(true);
    }
    let gradient_bytes = |len| {
        if len == 0 {
            0
        } else {
            4 + len * GRADIENT_RECORD_BYTES
        }
    };
    let mut active_gradients: HashSet<_> = mesh.gradient_faces.keys().copied().collect();
    let mut brushes = HashMap::new();
    for face in 0..mesh.faces.len() as u32 {
        let value = mesh.underpaint(face, true);
        if value != FaceUnderpaint::default() {
            brushes.insert(face, value);
        }
    }
    for entry in entries.iter().rev() {
        crate::mesh::texture::check_cancelled(cancelled).map_err(ProjectionApplyError::Invalid)?;
        let restored = entry
            .colors
            .iter()
            .filter(|(face, _)| active_gradients.remove(face))
            .count();
        bytes = bytes - gradient_bytes(entry.gradients.len()) + gradient_bytes(restored);
        memory = memory - entry.gradients.len() * gradient_size + restored * gradient_size;
        active_gradients.extend(entry.gradients.iter().map(|&(face, _)| face));
        if let Some(stored) = &entry.underpaint {
            let native = entry.kind == OpKind::Projection;
            bytes -= stored
                .iter()
                .map(|(_, v)| underpaint_wire_len(v))
                .sum::<usize>();
            memory -= stored.len() * brush_size;
            for &(face, _) in &entry.colors {
                if let Some(mut value) = brushes.remove(&face) {
                    if !native && value.slot != 0 {
                        brushes.insert(
                            face,
                            FaceUnderpaint {
                                slot: value.slot,
                                ..Default::default()
                            },
                        );
                        value.slot = 0;
                    }
                    if value != FaceUnderpaint::default() {
                        bytes += underpaint_wire_len(&value);
                        memory += brush_size;
                    }
                }
            }
            for &(face, mut value) in stored {
                if !native {
                    value.slot = brushes.get(&face).map_or(0, |prior| prior.slot);
                }
                brushes.insert(face, value);
            }
        }
        if bytes > budget || memory > memory_limit {
            return Ok(false);
        }
    }
    Ok(true)
}

fn expand<T: Copy>(records: &[(u32, T)], children: &Children, count: usize) -> Vec<(u32, T)> {
    if count == records.len() && matches!(children, Children::Split { .. }) {
        return records.to_vec();
    }
    let mut result = Vec::with_capacity(count);
    let mut start = 0;
    for (i, &(parent, value)) in records.iter().enumerate() {
        if children.unchanged(parent) {
            continue;
        }
        result.extend_from_slice(&records[start..i]);
        start = i + 1;
        result.extend(children.ids(&parent).iter().map(|&child| (child, value)));
    }
    result.extend_from_slice(&records[start..]);
    result
}

fn child_at_hit(
    hit: GradientHit,
    mesh: &MeshModel,
    parents: &[u32],
    children: &Children,
    tree: &OnceLock<(Bvh, Vec<u32>)>,
) -> Result<u32, ProjectionApplyError> {
    let tree = match children {
        Children::All(_) => tree,
        Children::Split { tree, .. } => tree.as_ref(),
    };
    let parent = hit.face_id;
    let own = children.ids(&parent);
    if own.len() == 1 {
        return Ok(own[0]);
    }
    let contains = |id: u32| hit_point(mesh, GradientHit { face_id: id, ..hit }).is_ok();
    let found =
        if own.len() <= 32 || (matches!(children, Children::Split { .. }) && own.len() < 1024) {
            own.iter().copied().find(|&id| contains(id))
        } else {
            let (bvh, ids) = tree.get_or_init(|| {
                // For a fine stroke only index the children of replaced triangles.
                let ids: Vec<u32> = match children {
                    Children::Split { items, .. } => items.values().flatten().copied().collect(),
                    Children::All(_) => Vec::new(),
                };
                let len = if ids.is_empty() {
                    mesh.faces.len()
                } else {
                    ids.len()
                };
                let bvh = Bvh::from_iter(
                    Default::default(),
                    (0..len).map(|i| {
                        let id = ids.get(i).copied().unwrap_or(i as u32);
                        (
                            i,
                            Aabb::from_points(
                                mesh.faces[id as usize]
                                    .map(|v| Vector::from_array(mesh.vertices[v as usize])),
                            ),
                        )
                    }),
                );
                (bvh, ids)
            });
            let pt = Vector::from_array(hit.point);
            let margin = 1.0e-5 + pt.abs().max_element() * f32::EPSILON * 4.;
            let query = Aabb::new(pt - Vector::splat(margin), pt + Vector::splat(margin));
            bvh.intersect_aabb(&query)
                .map(|i| ids.get(i as usize).copied().unwrap_or(i))
                .filter(|&id| {
                    let same = if ids.is_empty() {
                        parents[id as usize] == parent
                    } else {
                        own.binary_search(&id).is_ok()
                    };
                    same && contains(id)
                })
                .min()
        };
    found.ok_or_else(|| {
        ProjectionApplyError::Invalid(
            "Cannot locate saved gradient hit on subdivided surface".into(),
        )
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::mesh::history::GradientTool;
    use crate::paint::gradient::GradientHit;
    const RED: [u8; 4] = [200, 0, 0, 255];
    const BLUE: [u8; 4] = [0, 0, 200, 255];
    const GREEN: [u8; 4] = [0, 200, 0, 255];

    fn base() -> MeshModel {
        let mut mesh = MeshModel::new();
        mesh.vertices = vec![[0., 0., 0.], [4., 0., 0.], [0., 4., 0.]];
        mesh.faces = vec![[0, 1, 2]];
        mesh.face_colors = vec![BLUE];
        mesh.segment_labels = vec![27];
        mesh.source_material_slots = vec![5];
        mesh.source_material_colors = vec![Some(BLUE); 5];
        mesh.rebuild_segments();
        mesh
    }

    #[test]
    fn projection_transfers_hits_slots_history_and_overrides_only_covered_children() {
        let mut old = base();
        let sample = GradientSample {
            from: RED,
            to: BLUE,
            mix: 10,
            ramp_id: 0,
        };
        let hit = GradientHit {
            face_id: 0,
            point: [0.3, 3.0, 0.],
        };
        old.apply_gradient(
            &[(0, sample)],
            GradientContext {
                tool: GradientTool::Brush,
                stops: [RED, BLUE].into(),
                points: [hit].into(),
                radius: 4.,
                whole_region: false,
            },
        );
        let mut vertices = old.vertices.clone();
        vertices.push([2., 2., 0.]);
        let mut new = old
            .with_projection(
                &vertices,
                &[[0, 1, 3], [0, 3, 2]],
                &[0, 0],
                &[GREEN, sample.rgba()],
                &[true, false],
            )
            .unwrap();
        // Persist while RGB assignments are still unconfirmed. The reopened plate
        // must own its baked colours and complete history without an image file.
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("projected.3mf");
        let report = crate::export::threemf::write_project_3mf(
            &[crate::export::threemf::ProjectPlate {
                name: "Projected".into(),
                mesh: &new,
            }],
            0,
            &path,
            None,
            None,
            crate::export::threemf::ProjectWritePurpose::EngineeringSave,
            &|_, _| {},
        )
        .unwrap();
        assert_eq!(report.history_truncated, [false]);
        let restored = crate::threemf::load_plate(&path, 0, &|_, _| {}).unwrap();
        assert_eq!(
            restored.engineering_state,
            crate::threemf::EngineeringState::Restored
        );
        assert!(!restored.history_dropped);
        assert!(!restored.mesh.texture_painting);
        assert_eq!(restored.mesh.history.to_raw(), new.history.to_raw());
        assert_eq!(
            restored.mesh.source_material_colors,
            new.source_material_colors
        );
        new = restored.mesh;
        assert_eq!(new.segment_labels, [27, 27]);
        assert_eq!(new.source_material_slots, [0, 5]);
        assert_eq!(new.history.gradient_context().unwrap().points[0].face_id, 1);
        assert_eq!(new.projection_faces, HashSet::from([0]));
        assert_eq!(new.gradient_faces.len(), 1);
        assert_eq!(new.history.undo_depth(), 2);
        new.apply_eraser(Some(2), &[0]);
        assert!(new.projection_faces.is_empty());
        new.seek_edit(2).unwrap();
        assert_eq!(new.face_colors, [GREEN, sample.rgba()]);
        assert_eq!(new.projection_faces, HashSet::from([0]));
        new.seek_edit(0).unwrap();
        assert!(new.projection_faces.is_empty());
        assert_eq!(new.face_colors, [BLUE, BLUE]);
        assert_eq!(new.source_material_slots, [5, 5]);
        new.seek_edit(2).unwrap();
        assert_eq!(new.projection_faces, HashSet::from([0]));
        assert_eq!(new.gradient_faces.len(), 1);
        new.apply_paint(None, &[(0, RED)]);
        assert!(new.projection_faces.contains(&0));
        assert!(!new.history.can_redo());
        new.apply_gradient(
            &[(0, sample)],
            GradientContext {
                tool: GradientTool::Brush,
                stops: [RED, BLUE].into(),
                points: [GradientHit {
                    face_id: 0,
                    point: [1., 0., 0.],
                }]
                .into(),
                radius: 4.,
                whole_region: false,
            },
        );
        assert!(new.projection_faces.is_empty());
        let bytes = crate::export::project_state::encode_history(&new.history);
        new.history =
            crate::export::project_state::decode_history_with_ramps(&bytes, 2, &new.gradient_ramps)
                .unwrap()
                .unwrap();
        new.seek_edit(new.history.undo_depth() - 1).unwrap();
        assert_eq!(new.projection_faces, HashSet::from([0]));
    }

    #[test]
    fn projection_ownership_survives_a_late_eraser_in_a_coalesced_stroke() {
        let mesh = base();
        let mut candidate = mesh
            .with_projection(&mesh.vertices, &mesh.faces, &[0], &[GREEN], &[true])
            .unwrap();
        candidate.apply_paint(Some(141), &[(0, BLUE)]);
        candidate.apply_eraser(Some(141), &[0]);
        assert_eq!(candidate.history.undo_depth(), 2);
        assert!(candidate.projection_faces.is_empty());
        let bytes = crate::export::project_state::encode_history(&candidate.history);
        let mut history = crate::export::project_state::decode_history(&bytes, 1)
            .unwrap()
            .unwrap();
        history
            .undo_with_owners(
                &mut candidate.face_colors,
                &mut candidate.segment_labels,
                &mut candidate.gradient_faces,
                &mut candidate.projection_faces,
            )
            .unwrap();
        assert_eq!(candidate.face_colors, [GREEN]);
        assert_eq!(candidate.projection_faces, HashSet::from([0]));
    }

    #[test]
    fn projection_budget_includes_gradient_samples_that_move_to_redo_after_undo() {
        let sample = GradientSample {
            from: BLUE,
            to: GREEN,
            mix: 12,
            ramp_id: 0,
        };
        let entry = RawEntry {
            kind: OpKind::Paint,
            stroke_id: None,
            colors: vec![(0, BLUE)],
            labels: vec![],
            gradients: vec![],
            underpaint: None,
            projection_toggles: vec![],
            gradient_context: None,
        };
        let initial = 8 + entry_wire_len(&entry);
        let entries = [entry];
        let mut live = base();
        live.gradient_faces.insert(0, sample);
        let stop = AtomicBool::new(false);
        assert!(!can_persist_undo_states(
            &entries,
            &live,
            usize::MAX,
            initial,
            initial + GRADIENT_RECORD_BYTES,
            &stop
        )
        .unwrap());
        assert!(can_persist_undo_states(
            &entries,
            &live,
            usize::MAX,
            initial,
            initial + GRADIENT_RECORD_BYTES + 4,
            &stop
        )
        .unwrap());
    }

    #[test]
    fn projection_budget_counts_brush_provenance_moving_into_redo() {
        let mut live = base();
        let source = (BLUE, BLUE);
        let blend = TexturePaintBlend {
            base: BLUE,
            coverage: 0.5,
        };
        live.paint_sources.insert(0, source);
        live.texture_paint_blends.insert(0, blend);
        let entries = [RawEntry {
            kind: OpKind::Paint,
            stroke_id: None,
            colors: vec![(0, BLUE)],
            labels: vec![],
            gradients: vec![],
            underpaint: Some(vec![]),
            projection_toggles: vec![],
            gradient_context: None,
        }];
        let wire = 8 + entry_wire_len(&entries[0]);
        let memory = entry_memory_bytes(&entries[0]);
        let wire_limit = wire + underpaint_wire_len(&live.underpaint(0, false));
        let memory_limit = memory + std::mem::size_of::<(u32, FaceUnderpaint)>();
        let stop = AtomicBool::new(false);
        assert!(!can_persist_undo_states(
            &entries,
            &live,
            memory_limit,
            wire,
            wire_limit - 1,
            &stop
        )
        .unwrap());
        assert!(!can_persist_undo_states(
            &entries,
            &live,
            memory_limit - 1,
            wire,
            wire_limit,
            &stop
        )
        .unwrap());
        assert!(
            can_persist_undo_states(&entries, &live, memory_limit, wire, wire_limit, &stop)
                .unwrap()
        );
    }

    #[test]
    fn projection_retries_a_coarser_history_level_without_losing_a_prior_color_edit() {
        let mut mesh = base();
        mesh.history = History::with_limits(50, 640);
        mesh.apply_paint(None, &[(0, GREEN)]);
        mesh.apply_paint(None, &[(0, RED)]);
        mesh.history
            .undo_with_owners(
                &mut mesh.face_colors,
                &mut mesh.segment_labels,
                &mut mesh.gradient_faces,
                &mut mesh.projection_faces,
            )
            .unwrap();
        assert!(mesh.history.can_redo());
        // Many children would force the old paint delta plus this projection
        // beyond the tiny test budget. Reject that candidate without eviction.
        let faces = vec![mesh.faces[0]; 64];
        assert!(matches!(
            mesh.with_projection(&mesh.vertices, &faces, &[0; 64], &[BLUE; 64], &[true; 64]),
            Err(ProjectionApplyError::HistoryBudget)
        ));
        assert_eq!(mesh.face_colors, [GREEN]);
        assert!(mesh.history.can_redo());

        let mut result = mesh
            .with_projection(&mesh.vertices, &mesh.faces, &[0], &[BLUE], &[true])
            .unwrap();
        assert_eq!(result.history.undo_depth(), 2);
        assert!(!result.history.can_redo());
        for expected in [GREEN, BLUE] {
            result
                .history
                .undo_with_owners(
                    &mut result.face_colors,
                    &mut result.segment_labels,
                    &mut result.gradient_faces,
                    &mut result.projection_faces,
                )
                .unwrap();
            assert_eq!(result.face_colors, [expected]);
            assert!(result.projection_faces.is_empty());
        }
    }

    #[test]
    fn projection_budget_failure_preserves_previous_undo_and_redo() {
        let mut mesh = base();
        mesh.history = History::with_limits(1, 4096);
        mesh.apply_paint(None, &[(0, RED)]);
        assert!(matches!(
            mesh.with_projection(&mesh.vertices, &mesh.faces, &[0], &[BLUE], &[true]),
            Err(ProjectionApplyError::HistoryBudget)
        ));
        assert_eq!(mesh.history.undo_depth(), 1);
        assert_eq!(mesh.face_colors, [RED]);
    }
}
