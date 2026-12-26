//! Stage only the children of touched faces. No other command can see the
//! temporary topology while the paint command holds the plate lock.
use super::*;
use crate::paint::gradient::{self, BrushPatch, GradientHit};

type Samples = Vec<(u32, GradientSample)>;

fn reserve<T>(items: &mut Vec<T>, count: usize) -> Result<(), String> {
    if items.capacity() - items.len() < count {
        items
            .try_reserve_exact(brush_indices::growth(items.len(), count))
            .map_err(|_| "Insufficient memory for brush refinement".to_owned())?;
    }
    Ok(())
}

impl MeshModel {
    pub(crate) fn sample_brush_patch(
        &mut self,
        mut patch: BrushPatch,
        hits: &mut [GradientHit],
        stops: &[[u8; 4]],
        radius: f32,
    ) -> Result<(Samples, Vec<u32>), String> {
        let base = self.faces.len();
        let vertices = self.vertices.len();
        let slots = self.source_material_slots.len();
        if self.face_colors.len() != base
            || self.segment_labels.len() != base
            || !(slots == 0 || slots == base)
        {
            return Err("Invalid per-face state for brush refinement".into());
        }

        let count = patch.faces.len();
        reserve(&mut self.vertices, patch.vertices.len())?;
        reserve(&mut self.faces, count)?;
        reserve(&mut self.face_colors, count)?;
        reserve(&mut self.segment_labels, count)?;
        if slots > 0 {
            reserve(&mut self.source_material_slots, count)?;
        }

        let mut centers = HashMap::with_capacity(patch.replaced.len());
        for (id, face) in &mut patch.replaced {
            centers.insert(*id, self.face_center(*id));
            std::mem::swap(&mut self.faces[*id as usize], face);
        }
        self.vertices.extend_from_slice(&patch.vertices);
        self.faces.extend_from_slice(&patch.faces);
        for (i, &parent) in patch.parents.iter().enumerate() {
            let id = (base + i) as u32;
            self.face_colors.push(self.face_colors[parent as usize]);
            self.segment_labels
                .push(self.segment_labels[parent as usize]);
            if slots > 0 {
                self.source_material_slots
                    .push(self.source_material_slots[parent as usize]);
            }
            if let Some(&source) = self.paint_sources.get(&parent) {
                self.paint_sources.insert(id, source);
            }
            if let Some(&blend) = self.texture_paint_blends.get(&parent) {
                self.texture_paint_blends.insert(id, blend);
            }
            if self.projection_faces.contains(&parent) {
                self.projection_faces.insert(id);
            }
            if let Some(&sample) = self.gradient_faces.get(&parent) {
                self.gradient_faces.insert(id, sample);
            }
        }

        let edit = self.stage_brush_adjacency(&patch.parents, &centers);
        let candidate =
            projected::map_brush_hits(self, &patch.parents, hits).and_then(|children| {
                let samples =
                    gradient::sample_staged_brush(self, hits, stops, radius, edit.excluded())?;
                if !samples
                    .iter()
                    .any(|&(face, sample)| gradient::changes(self, face, sample, stops))
                {
                    return Ok(None);
                }
                let history = projected::split_history(self, &patch.parents, &children)?;
                Ok(Some((history, samples)))
            });
        let error = match candidate {
            Ok(Some((history, samples))) => {
                self.commit_brush_adjacency(edit);
                self.update_brush_indices(vertices, &patch.parents, &centers);
                self.history = history;
                for &parent in &patch.parents {
                    if let Some(segment) =
                        self.segments.get_mut(&self.segment_labels[parent as usize])
                    {
                        segment.face_count += 1;
                    }
                }
                return Ok((samples, patch.parents));
            }
            Ok(_) => None,
            Err(error) => Some(error),
        };

        // History budget, invalid hit, empty coverage or the work cap can
        // reject the gesture. Keep original face IDs, undo AND redo intact.
        for (id, original) in patch.replaced {
            self.faces[id as usize] = original;
        }
        for id in base as u32..self.faces.len() as u32 {
            self.paint_sources.remove(&id);
            self.texture_paint_blends.remove(&id);
            self.projection_faces.remove(&id);
            self.gradient_faces.remove(&id);
        }
        self.vertices.truncate(vertices);
        self.faces.truncate(base);
        self.face_colors.truncate(base);
        self.segment_labels.truncate(base);
        self.source_material_slots.truncate(slots);
        self.discard_brush_adjacency(edit);
        match error {
            Some(message) => Err(message),
            None => Ok((Vec::new(), Vec::new())),
        }
    }
}
