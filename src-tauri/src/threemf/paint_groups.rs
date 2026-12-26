//! Optional named parent regions over the plate's existing leaf labels.
use std::collections::{HashMap, HashSet};

use serde::{Deserialize, Serialize};

use crate::export::project_state::Fingerprint;
use crate::mesh::model::MeshModel;

const MAX_GROUPS: usize = 256;
const MAX_MEMBERS: usize = 8192;
const MAX_NAME_CHARS: usize = 96;
pub(super) const MAX_SIDECAR_BYTES: u64 = 256 * 1024;

#[derive(Clone, Debug, Deserialize, PartialEq, Eq, Serialize)]
pub(crate) struct PaintGroup {
    pub name: String,
    pub members: Vec<u32>,
}

#[derive(Clone)]
pub(crate) struct PaintGroups {
    groups: Vec<PaintGroup>,
    by_label: HashMap<u32, usize>,
    label_stamp: u64,
}

impl PaintGroups {
    pub(crate) fn seal(mesh: &MeshModel, mut groups: Vec<PaintGroup>) -> Result<Self, String> {
        if !(1..=MAX_GROUPS).contains(&groups.len()) {
            return Err("Expected 1 to 256 paint groups".into());
        }
        if mesh.segment_labels.len() != mesh.faces.len() {
            return Err("Paint groups require one leaf label per face".into());
        }

        let mut names: Vec<String> = Vec::with_capacity(groups.len());
        let mut by_label = HashMap::new();
        for (index, group) in groups.iter_mut().enumerate() {
            let name = group.name.trim();
            if name.is_empty()
                || name.chars().count() > MAX_NAME_CHARS
                || group.name.chars().any(char::is_control)
            {
                return Err("Expected a nonempty paint group name of at most 96 characters without control characters".into());
            }
            let key = name.split_whitespace().collect::<Vec<_>>().join(" ");
            if names
                .iter()
                .any(|other| focaccia::unicode_full_case_eq(other, &key))
            {
                return Err("Paint group names must be distinct".into());
            }
            names.push(key);
            group.name = name.to_owned();

            if group.members.len() < 2 || group.members.len() > MAX_MEMBERS - by_label.len() {
                return Err(
                    "Expected at least two members per paint group and at most 8192 overall".into(),
                );
            }
            for &label in &group.members {
                if label == 0 || by_label.insert(label, index).is_some() {
                    return Err("Paint group members must be distinct positive leaf labels".into());
                }
            }
        }

        let live: HashSet<u32> = mesh
            .segment_labels
            .iter()
            .copied()
            .filter(|label| by_label.contains_key(label))
            .collect();
        if live.len() != by_label.len() {
            return Err("Paint group member has no faces".into());
        }

        Ok(Self {
            groups,
            by_label,
            label_stamp: label_stamp(&mesh.segment_labels),
        })
    }

    pub(crate) fn for_labels(&self, labels: &[u32]) -> Option<&Self> {
        (label_stamp(labels) == self.label_stamp).then_some(self)
    }

    pub(crate) fn name_for_label(&self, label: u32) -> Option<&str> {
        self.by_label
            .get(&label)
            .map(|&index| self.groups[index].name.as_str())
    }

    pub(crate) fn groups(&self) -> &[PaintGroup] {
        &self.groups
    }
}

// FNV-1a over the complete ordered label buffer. An ID match alone is ambiguous
// after a resegmentation, even if the new regions have the same face counts.
fn label_stamp(labels: &[u32]) -> u64 {
    let mut stamp = 0xcbf2_9ce4_8422_2325_u64;
    for byte in labels.iter().flat_map(|label| label.to_le_bytes()) {
        stamp = (stamp ^ u64::from(byte)).wrapping_mul(0x0000_0100_0000_01b3);
    }
    stamp
}

pub(super) fn part_name(ordinal: usize) -> String {
    format!("Metadata/cym/segment_groups_{}.json", ordinal + 1)
}

#[derive(Serialize)]
struct SidecarWrite<'a> {
    version: u32,
    fingerprint: Fingerprint,
    label_stamp: String,
    groups: &'a [PaintGroup],
}

#[derive(Deserialize)]
struct SidecarRead {
    version: u32,
    fingerprint: Fingerprint,
    label_stamp: String,
    groups: Vec<PaintGroup>,
}

pub(crate) fn engineering_entry(
    ordinal: usize,
    mesh: &MeshModel,
    fingerprint: Fingerprint,
) -> Result<Option<(String, Vec<u8>)>, String> {
    let Some(groups) = mesh.active_paint_groups() else {
        return Ok(None);
    };
    let bytes = serde_json::to_vec(&SidecarWrite {
        version: 1,
        fingerprint,
        label_stamp: format!("{:016x}", groups.label_stamp),
        groups: &groups.groups,
    })
    .map_err(|error| error.to_string())?;
    if bytes.len() as u64 > MAX_SIDECAR_BYTES {
        return Err("Paint group metadata exceeds its maximum size".into());
    }
    Ok(Some((part_name(ordinal), bytes)))
}

pub(super) fn read_engineering(
    mesh: &MeshModel,
    bytes: &[u8],
    fingerprint: Fingerprint,
) -> Result<PaintGroups, String> {
    let saved: SidecarRead = serde_json::from_slice(bytes).map_err(|error| error.to_string())?;
    if saved.version != 1 || saved.fingerprint != fingerprint {
        return Err("Paint groups belong to a different version or plate geometry".into());
    }
    let groups = PaintGroups::seal(mesh, saved.groups)?;
    if u64::from_str_radix(&saved.label_stamp, 16) != Ok(groups.label_stamp) {
        return Err("Paint groups belong to a different set of face labels".into());
    }
    Ok(groups)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::export::project_state::encode_plate_state;
    use crate::export::threemf::{write_project_3mf, ProjectPlate, ProjectWritePurpose};
    use crate::threemf::{load_plate, opc::Package, test_support::Fixture, EngineeringState};

    fn mesh() -> MeshModel {
        let mut mesh = MeshModel::new();
        mesh.vertices = vec![[0., 0., 0.], [1., 0., 0.], [0., 1., 0.], [0., 0., 1.]];
        mesh.faces = vec![[0, 1, 2], [0, 1, 3], [0, 2, 3], [1, 2, 3]];
        mesh.segment_labels = vec![0, 4, 9, 12];
        mesh.segment_names.insert(4, "Blade".into());
        mesh.init_default_colors();
        mesh.compute_bbox();
        mesh.rebuild_segments();
        mesh
    }

    fn group(name: &str, members: &[u32]) -> PaintGroup {
        PaintGroup {
            name: name.into(),
            members: members.to_vec(),
        }
    }

    #[test]
    fn validation_rejects_ambiguous_names_and_invalid_members() {
        let mesh = mesh();
        for groups in [
            vec![group(" ", &[4, 9])],
            vec![group("Rotor\u{7f}", &[4, 9])],
            vec![group(&"转".repeat(97), &[4, 9])],
            vec![group("Rotor", &[4])],
            vec![group("Rotor", &[4, 4])],
            vec![group("Rotor", &[0, 4])],
            vec![group("Rotor", &[4, 100])],
            vec![group("Rotor", &[4, 9]), group("Wing", &[9, 12])],
            vec![
                group(" Straẞe   A ", &[4, 9]),
                group("STRASSE A", &[12, 14]),
            ],
        ] {
            assert!(PaintGroups::seal(&mesh, groups).is_err());
        }
        let grouped = PaintGroups::seal(&mesh, vec![group(" 转子 ", &[4, 9])]).unwrap();
        assert_eq!(grouped.groups(), &[group("转子", &[4, 9])]);
    }

    #[test]
    fn multi_plate_save_restores_exact_leaves_and_optional_dto_metadata() {
        let first = mesh();
        let mut second = mesh();
        second.paint_groups =
            Some(PaintGroups::seal(&second, vec![group("转子", &[4, 9])]).unwrap());
        second.rebuild_segments();
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("two-plates.3mf");
        let progress = |_, _: &str| {};
        write_project_3mf(
            &[
                ProjectPlate {
                    name: "First".into(),
                    mesh: &first,
                },
                ProjectPlate {
                    name: "Second".into(),
                    mesh: &second,
                },
            ],
            0,
            &path,
            None,
            None,
            ProjectWritePurpose::EngineeringSave,
            &progress,
        )
        .unwrap();

        let package = Package::open(&path).unwrap();
        assert!(!package.part_names().contains(&part_name(0)));
        assert!(package.part_names().contains(&part_name(1)));
        let plain = load_plate(&path, 0, &progress).unwrap();
        assert_eq!(plain.engineering_state, EngineeringState::Restored);
        assert!(plain.mesh.active_paint_groups().is_none());
        let saved = load_plate(&path, 1, &progress).unwrap();
        assert_eq!(saved.engineering_state, EngineeringState::Restored);
        assert_eq!(saved.mesh.faces, second.faces);
        assert_eq!(saved.mesh.segment_labels, second.segment_labels);
        assert_eq!(saved.mesh.segment_names, second.segment_names);
        assert_eq!(saved.mesh.face_colors, second.face_colors);
        assert_eq!(
            saved.mesh.active_paint_groups().unwrap().groups(),
            &[group("转子", &[4, 9])]
        );
        let dto = serde_json::to_value(saved.mesh.to_dto().segments).unwrap();
        assert_eq!(dto[1]["paintGroup"], "转子");
        assert_eq!(dto[2]["paintGroup"], "转子");
        assert!(dto[0].get("paintGroup").is_none());
        assert!(dto[3].get("paintGroup").is_none());
    }

    #[test]
    fn old_corrupt_and_mismatched_parts_keep_the_base_engineering_state() {
        let mut mesh = mesh();
        mesh.paint_groups = Some(PaintGroups::seal(&mesh, vec![group("Rotor", &[4, 9])]).unwrap());
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("source.3mf");
        let plate = ProjectPlate {
            name: "Original".into(),
            mesh: &mesh,
        };
        let progress = |_, _: &str| {};
        write_project_3mf(
            &[plate],
            0,
            &path,
            None,
            None,
            ProjectWritePurpose::EngineeringSave,
            &progress,
        )
        .unwrap();
        let mut package = Package::open(&path).unwrap();
        let group_part = part_name(0);
        let parts: Vec<_> = package
            .part_names()
            .into_iter()
            .map(|name| {
                let bytes = package.read(&name).unwrap();
                (name, bytes)
            })
            .collect();
        let mut entries: Vec<_> = parts
            .iter()
            .filter(|(name, _)| *name != group_part)
            .map(|(name, bytes)| (name.as_str(), bytes.clone()))
            .collect();
        let old = Fixture::new(&entries);
        entries.push((&group_part, b"{bad json".to_vec()));
        let corrupt = Fixture::new(&entries);

        for fixture in [&old, &corrupt] {
            let plate = load_plate(fixture.path(), 0, &progress).unwrap();
            assert_eq!(plate.engineering_state, EngineeringState::Restored);
            assert_eq!(plate.mesh.faces, mesh.faces);
            assert_eq!(plate.mesh.segment_labels, mesh.segment_labels);
            assert_eq!(plate.mesh.segment_names, mesh.segment_names);
            assert!(plate.mesh.active_paint_groups().is_none());
        }

        let mut entries: Vec<_> = parts
            .iter()
            .map(|(name, bytes)| (name.as_str(), bytes.clone()))
            .collect();
        mesh.segment_labels.swap(1, 3);
        mesh.rebuild_segments();
        assert!(mesh.active_paint_groups().is_none());
        let saved_plate = entries
            .iter_mut()
            .find(|(name, _)| *name == "Metadata/cym/plate_1.bin")
            .unwrap();
        saved_plate.1 = encode_plate_state(&mesh);
        let mismatched = Fixture::new(&entries);
        let plate = load_plate(mismatched.path(), 0, &progress).unwrap();
        assert_eq!(plate.engineering_state, EngineeringState::Restored);
        assert_eq!(plate.mesh.segment_labels, mesh.segment_labels);
        assert!(plate.mesh.active_paint_groups().is_none());

        entries.retain(|(name, _)| !name.starts_with("Metadata/cym/") || *name == group_part);
        let plain = Fixture::new(&entries);
        let plate = load_plate(plain.path(), 0, &progress).unwrap();
        assert_eq!(plate.engineering_state, EngineeringState::Absent);
        assert!(plate.mesh.segment_names.is_empty());
        assert!(plate.mesh.active_paint_groups().is_none());
    }

    #[test]
    fn undo_restores_groups_when_it_restores_the_exact_partition() {
        let mut mesh = mesh();
        mesh.paint_groups = Some(PaintGroups::seal(&mesh, vec![group("Rotor", &[4, 9])]).unwrap());
        mesh.rebuild_segments();
        assert_eq!(mesh.segments[&4].paint_group.as_deref(), Some("Rotor"));
        mesh.merge_segments(4, &[9]).unwrap();
        assert!(mesh.segments[&4].paint_group.is_none());
        assert!(mesh.active_paint_groups().is_none());
        assert!(mesh.seek_edit(0).unwrap().labels_changed);
        mesh.rebuild_segments();
        assert_eq!(mesh.segments[&4].paint_group.as_deref(), Some("Rotor"));
        assert_eq!(mesh.segments[&9].paint_group.as_deref(), Some("Rotor"));
        assert!(mesh.seek_edit(1).unwrap().labels_changed);
        mesh.rebuild_segments();
        assert!(mesh.segments[&4].paint_group.is_none());
    }
}
