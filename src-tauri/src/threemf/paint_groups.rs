//! Optional named parent regions over the plate's existing leaf labels.
use std::collections::{HashMap, HashSet};

use serde::{Deserialize, Serialize};

use crate::export::project_state::Fingerprint;
use crate::mesh::history::HistoryEntry;
use crate::mesh::model::MeshModel;

const MAX_GROUPS: usize = 256;
const MAX_MEMBERS: usize = 8192;
const MAX_NAME_CHARS: usize = 96;
pub(super) const MAX_SIDECAR_BYTES: u64 = 256 * 1024;

#[derive(Clone, Copy, Default, Deserialize)]
#[serde(rename_all = "lowercase")]
pub(crate) enum GroupLayer {
    #[default]
    Assembly,
    Family,
}

impl GroupLayer {
    pub(crate) const ALL: [Self; 2] = [Self::Assembly, Self::Family];

    pub(crate) fn stored(self, mesh: &MeshModel) -> &Option<PaintGroups> {
        match self {
            Self::Assembly => &mesh.paint_groups,
            Self::Family => &mesh.paint_families,
        }
    }

    pub(super) fn part_name(self, ordinal: usize) -> String {
        let stem = match self {
            Self::Assembly => "segment_groups",
            Self::Family => "segment_families",
        };
        format!("Metadata/cym/{stem}_{}.json", ordinal + 1)
    }
}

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
    rolling_stamp: u64,
}

impl PaintGroups {
    pub(crate) fn seal(mesh: &MeshModel, groups: Vec<PaintGroup>) -> Result<Self, String> {
        if mesh.segment_labels.len() != mesh.faces.len() {
            return Err("Paint groups require one leaf label per face".into());
        }
        Self::seal_labels(&mesh.segment_labels, groups)
    }

    fn seal_labels(labels: &[u32], mut groups: Vec<PaintGroup>) -> Result<Self, String> {
        if !(1..=MAX_GROUPS).contains(&groups.len()) {
            return Err("Expected 1 to 256 paint groups".into());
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

        let live: HashSet<u32> = labels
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
            label_stamp: label_stamp(labels),
            rolling_stamp: rolling_stamp(labels),
        })
    }

    pub(crate) fn matches_stamp(&self, stamp: u64) -> bool {
        self.label_stamp == stamp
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
pub(crate) fn label_stamp(labels: &[u32]) -> u64 {
    let mut stamp = 0xcbf2_9ce4_8422_2325_u64;
    for byte in labels.iter().flat_map(|label| label.to_le_bytes()) {
        stamp = (stamp ^ u64::from(byte)).wrapping_mul(0x0000_0100_0000_01b3);
    }
    stamp
}

// A position-dependent checksum can follow sparse history entries cheaply.
// The ordered FNV stamp still verifies each candidate before it is trusted.
fn face_stamp(face: usize, label: u32) -> u64 {
    let mut word = (face as u64) << 32 | u64::from(label);
    word ^= word >> 30;
    word = word.wrapping_mul(0xbf58_476d_1ce4_e5b9);
    word ^= word >> 27;
    word = word.wrapping_mul(0x94d0_49bb_1331_11eb);
    word ^ (word >> 31)
}

fn rolling_stamp(labels: &[u32]) -> u64 {
    labels
        .iter()
        .enumerate()
        .fold(0, |stamp, (face, &label)| stamp ^ face_stamp(face, label))
}

fn replay_labels(
    labels: &mut [u32],
    entry: &HistoryEntry,
    mut stamp: Option<&mut u64>,
) -> Option<()> {
    for &(face, next) in &entry.labels {
        let face = face as usize;
        let label = labels.get_mut(face)?;
        if let Some(stamp) = stamp.as_deref_mut() {
            *stamp ^= face_stamp(face, *label) ^ face_stamp(face, next);
        }
        *label = next;
    }
    Some(())
}

fn find_anchor<'a>(
    labels: &[u32],
    entries: impl Iterator<Item = &'a HistoryEntry>,
    groups: &PaintGroups,
) -> Option<usize> {
    let mut entries = entries.peekable();
    entries.peek()?;
    let mut labels = labels.to_vec();
    let mut stamp = rolling_stamp(&labels);
    for (i, entry) in entries.enumerate() {
        if entry.labels.is_empty() {
            continue;
        }
        replay_labels(&mut labels, entry, Some(&mut stamp))?;
        if stamp == groups.rolling_stamp && groups.matches_stamp(label_stamp(&labels)) {
            return Some(i + 1);
        }
    }
    None
}

#[derive(Serialize)]
struct SidecarWrite<'a> {
    version: u32,
    fingerprint: Fingerprint,
    label_stamp: String,
    groups: &'a [PaintGroup],
    #[serde(skip_serializing_if = "Option::is_none")]
    dormant: Option<DormantBinding>,
}

#[derive(Deserialize)]
struct SidecarRead {
    version: u32,
    fingerprint: Fingerprint,
    label_stamp: String,
    groups: Vec<PaintGroup>,
    dormant: Option<DormantBinding>,
}

#[derive(Deserialize, Serialize)]
struct DormantBinding {
    current_label_stamp: String,
    history_offset: i32,
}

pub(crate) fn engineering_entry(
    ordinal: usize,
    mesh: &MeshModel,
    fingerprint: Fingerprint,
    layer: GroupLayer,
    current_stamp: u64,
    history_kept: [usize; 2],
) -> Result<Option<(String, Vec<u8>)>, String> {
    let Some(groups) = layer.stored(mesh) else {
        return Ok(None);
    };
    let dormant = if groups.matches_stamp(current_stamp) {
        None
    } else {
        let undo = mesh.history.applied_entries().rev().take(history_kept[0]);
        let redo = mesh.history.redo_entries().rev().take(history_kept[1]);
        let offset = find_anchor(&mesh.segment_labels, undo, groups)
            .map(|n| -(n as i32))
            .or_else(|| find_anchor(&mesh.segment_labels, redo, groups).map(|n| n as i32));
        let Some(history_offset) = offset else {
            return Ok(None);
        };
        Some(DormantBinding {
            current_label_stamp: format!("{current_stamp:016x}"),
            history_offset,
        })
    };
    let bytes = serde_json::to_vec(&SidecarWrite {
        version: if dormant.is_some() { 2 } else { 1 },
        fingerprint,
        label_stamp: format!("{:016x}", groups.label_stamp),
        groups: &groups.groups,
        dormant,
    })
    .map_err(|error| error.to_string())?;
    if bytes.len() as u64 > MAX_SIDECAR_BYTES {
        return Err("Paint group metadata exceeds its maximum size".into());
    }
    Ok(Some((layer.part_name(ordinal), bytes)))
}

pub(super) fn read_engineering(
    mesh: &MeshModel,
    bytes: &[u8],
    fingerprint: Fingerprint,
    current_stamp: u64,
) -> Result<PaintGroups, String> {
    let saved: SidecarRead = serde_json::from_slice(bytes).map_err(|error| error.to_string())?;
    if saved.fingerprint != fingerprint || mesh.segment_labels.len() != mesh.faces.len() {
        return Err("Paint groups belong to a different version or plate geometry".into());
    }
    let valid_stamp = |stamp| u64::from_str_radix(&saved.label_stamp, 16) == Ok(stamp);
    let replayed;
    let labels = match (saved.version, saved.dormant) {
        (1, None) if valid_stamp(current_stamp) => &mesh.segment_labels,
        (2, Some(binding))
            if u64::from_str_radix(&binding.current_label_stamp, 16) == Ok(current_stamp) =>
        {
            replayed = restore_anchor(mesh, binding.history_offset)
                .ok_or("Paint group history is not available")?;
            &replayed
        }
        _ => return Err("Paint groups belong to a different version or set of face labels".into()),
    };
    let groups = PaintGroups::seal_labels(labels, saved.groups)?;
    if !valid_stamp(groups.label_stamp) {
        return Err("Paint group history no longer reaches its leaf labels".into());
    }
    Ok(groups)
}

fn restore_anchor(mesh: &MeshModel, offset: i32) -> Option<Vec<u32>> {
    let count = offset.unsigned_abs() as usize;
    if offset == 0
        || count
            > if offset < 0 {
                mesh.history.undo_depth()
            } else {
                mesh.history.redo_depth()
            }
    {
        return None;
    }
    let mut labels = mesh.segment_labels.clone();
    if offset < 0 {
        for entry in mesh.history.applied_entries().rev().take(count) {
            replay_labels(&mut labels, entry, None)?;
        }
    } else {
        for entry in mesh.history.redo_entries().rev().take(count) {
            replay_labels(&mut labels, entry, None)?;
        }
    }
    Some(labels)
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
        second.paint_families =
            Some(PaintGroups::seal(&second, vec![group("使用蓝色", &[4, 12])]).unwrap());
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
        assert!(!package
            .part_names()
            .contains(&GroupLayer::Assembly.part_name(0)));
        assert!(package
            .part_names()
            .contains(&GroupLayer::Assembly.part_name(1)));
        let plain = load_plate(&path, 0, &progress).unwrap();
        assert_eq!(plain.engineering_state, EngineeringState::Restored);
        assert!(plain
            .mesh
            .active_group_layer(GroupLayer::Assembly)
            .is_none());
        let saved = load_plate(&path, 1, &progress).unwrap();
        assert_eq!(saved.engineering_state, EngineeringState::Restored);
        assert_eq!(saved.mesh.faces, second.faces);
        assert_eq!(saved.mesh.segment_labels, second.segment_labels);
        assert_eq!(saved.mesh.segment_names, second.segment_names);
        assert_eq!(saved.mesh.face_colors, second.face_colors);
        assert_eq!(
            saved
                .mesh
                .active_group_layer(GroupLayer::Assembly)
                .unwrap()
                .groups(),
            &[group("转子", &[4, 9])]
        );
        let dto = serde_json::to_value(saved.mesh.to_dto().segments).unwrap();
        assert_eq!(dto[1]["paintGroup"], "转子");
        assert_eq!(dto[2]["paintGroup"], "转子");
        assert_eq!(dto[1]["paintFamily"], "使用蓝色");
        assert_eq!(dto[3]["paintFamily"], "使用蓝色");
        assert!(dto[2].get("paintFamily").is_none());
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
        let group_part = GroupLayer::Assembly.part_name(0);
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
            assert!(plate
                .mesh
                .active_group_layer(GroupLayer::Assembly)
                .is_none());
        }

        let mut entries: Vec<_> = parts
            .iter()
            .map(|(name, bytes)| (name.as_str(), bytes.clone()))
            .collect();
        mesh.segment_labels.swap(1, 3);
        mesh.rebuild_segments();
        assert!(mesh.active_group_layer(GroupLayer::Assembly).is_none());
        let saved_plate = entries
            .iter_mut()
            .find(|(name, _)| *name == "Metadata/cym/plate_1.bin")
            .unwrap();
        saved_plate.1 = encode_plate_state(&mesh);
        let mismatched = Fixture::new(&entries);
        let plate = load_plate(mismatched.path(), 0, &progress).unwrap();
        assert_eq!(plate.engineering_state, EngineeringState::Restored);
        assert_eq!(plate.mesh.segment_labels, mesh.segment_labels);
        assert!(plate
            .mesh
            .active_group_layer(GroupLayer::Assembly)
            .is_none());

        entries.retain(|(name, _)| !name.starts_with("Metadata/cym/") || *name == group_part);
        let plain = Fixture::new(&entries);
        let plate = load_plate(plain.path(), 0, &progress).unwrap();
        assert_eq!(plate.engineering_state, EngineeringState::Absent);
        assert!(plate.mesh.segment_names.is_empty());
        assert!(plate
            .mesh
            .active_group_layer(GroupLayer::Assembly)
            .is_none());
    }

    #[test]
    fn undo_restores_groups_when_it_restores_the_exact_partition() {
        let mut mesh = mesh();
        mesh.paint_groups = Some(PaintGroups::seal(&mesh, vec![group("Rotor", &[4, 9])]).unwrap());
        mesh.paint_families =
            Some(PaintGroups::seal(&mesh, vec![group("Blue", &[4, 12])]).unwrap());
        mesh.rebuild_segments();
        assert_eq!(mesh.segments[&4].paint_group.as_deref(), Some("Rotor"));
        assert_eq!(mesh.segments[&4].paint_family.as_deref(), Some("Blue"));
        mesh.merge_segments(4, &[9]).unwrap();
        assert!(mesh.segments[&4].paint_group.is_none());
        assert!(mesh.active_group_layer(GroupLayer::Assembly).is_none());
        let temp = tempfile::tempdir().unwrap();
        let path = temp.path().join("merged.3mf");
        let progress = |_, _: &str| {};
        write_project_3mf(
            &[ProjectPlate {
                name: "Merged".into(),
                mesh: &mesh,
            }],
            0,
            &path,
            None,
            None,
            ProjectWritePurpose::EngineeringSave,
            &progress,
        )
        .unwrap();
        let mut mesh = load_plate(&path, 0, &progress).unwrap().mesh;
        assert!(mesh.segments[&4].paint_group.is_none());
        assert!(mesh.segments[&4].paint_family.is_none());
        assert!(mesh.seek_edit(0).unwrap().labels_changed);
        mesh.rebuild_segments();
        assert_eq!(mesh.segments[&4].paint_group.as_deref(), Some("Rotor"));
        assert_eq!(mesh.segments[&9].paint_group.as_deref(), Some("Rotor"));
        assert_eq!(mesh.segments[&12].paint_family.as_deref(), Some("Blue"));
        assert!(mesh.seek_edit(1).unwrap().labels_changed);
        mesh.rebuild_segments();
        assert!(mesh.segments[&4].paint_group.is_none());
        assert!(mesh.segments[&4].paint_family.is_none());

        let mut package = Package::open(&path).unwrap();
        let family_part = GroupLayer::Family.part_name(0);
        let parts: Vec<_> = package
            .part_names()
            .into_iter()
            .map(|name| {
                let bytes = if name == family_part {
                    b"{ invalid json".to_vec()
                } else {
                    package.read(&name).unwrap()
                };
                (name, bytes)
            })
            .collect();
        let entries: Vec<_> = parts
            .iter()
            .map(|(name, bytes)| (name.as_str(), bytes.clone()))
            .collect();
        let broken = Fixture::new(&entries);
        let mut mesh = load_plate(broken.path(), 0, &progress).unwrap().mesh;
        assert!(mesh.seek_edit(0).unwrap().labels_changed);
        mesh.rebuild_segments();
        assert_eq!(mesh.segments[&9].paint_group.as_deref(), Some("Rotor"));
        assert!(mesh.segments[&4].paint_family.is_none());

        let no_history: Vec<_> = entries
            .into_iter()
            .filter(|(name, _)| !name.contains("history_1.bin"))
            .collect();
        let broken = Fixture::new(&no_history);
        let mesh = load_plate(broken.path(), 0, &progress).unwrap().mesh;
        assert!(mesh.paint_groups.is_none());
    }

    #[test]
    fn dormant_groups_can_follow_redo_and_require_a_retained_anchor() {
        let mut mesh = mesh();
        mesh.merge_segments(4, &[9]).unwrap();
        mesh.paint_families =
            Some(PaintGroups::seal(&mesh, vec![group("Blue", &[4, 12])]).unwrap());
        assert!(mesh.seek_edit(0).unwrap().labels_changed);
        mesh.rebuild_segments();
        let stamp = label_stamp(&mesh.segment_labels);
        let fingerprint = crate::export::project_state::fingerprint_of(&mesh.vertices, &mesh.faces);
        assert!(
            engineering_entry(0, &mesh, fingerprint, GroupLayer::Family, stamp, [0, 0])
                .unwrap()
                .is_none()
        );
        let (_, part) = engineering_entry(0, &mesh, fingerprint, GroupLayer::Family, stamp, [0, 1])
            .unwrap()
            .unwrap();
        let mut damaged: serde_json::Value = serde_json::from_slice(&part).unwrap();
        damaged["dormant"]["current_label_stamp"] = serde_json::json!("0");
        assert!(read_engineering(
            &mesh,
            &serde_json::to_vec(&damaged).unwrap(),
            fingerprint,
            stamp
        )
        .is_err());
        let reopened = read_engineering(&mesh, &part, fingerprint, stamp).unwrap();
        assert!(!reopened.matches_stamp(stamp));
        assert!(mesh.seek_edit(1).unwrap().labels_changed);
        assert!(reopened.matches_stamp(label_stamp(&mesh.segment_labels)));
    }
}
