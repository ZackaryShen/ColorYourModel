use base64::Engine;
use image::{imageops, ImageFormat};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::HashSet;
use std::io::Cursor;

use super::vision::{
    complete_semantic, decode_primary, parse_model_json, unit_point, validate_image, VisionConfig,
    VisionReference,
};
use super::vision_wall_evidence::recover_recess_wall_point;
use crate::mesh::model::MAX_SEGMENT_NAME_CHARS;

const OBSERVE: &str = r#"Only the input photographs are shown. Find the requested local surface relief, such as a shallow emblem, ridge, rim, or the solid inside of a recess. A focus phrase is a hypothesis. Report only a directly visible physical surface with a real boundary. Do not substitute a surrounding part, a feature on the opposite side, or the empty air through a hole. Return one observation for each requested feature. When the request specifies the inner wall of a recess, do not add observations for its floor or lip. Treat multiple facets of one requested wall as one observation unless the request lists them separately. Include a small feature nested in a larger one if both were requested. Give a point strictly inside each feature, on the actual material. First classify what is at that point: solid means the requested material itself, void means empty space, background or something seen through an opening, and uncertain means the requested material cannot be established. Omit void and uncertain observations. An apparent dark center can be an opening; darkness alone does not establish a floor. Prefer a clear, least occluded photograph. Select a geometric profile: triangle, slot (thin elongated depression), strip (raised line or band), panel (broad area with its own boundary), recess (interior cavity surface), recess-wall (only a side wall below a visible lip; use recess for a general cavity or its floor), or other. JSON only: {"observations":[{"name":"small triangle","profile":"triangle","image":1,"surface":"solid","point":[0.4,0.6]}]}. Coordinates are relative to the entire corresponding photo, normalized from the top left. Use one-based image numbers. Example values describe the format only. When none qualify, return {"observations":[]}."#;
const LOCATE: &str = r#"The image is the locked neutral model, with numbered editable components. Match the listed visible surface descriptions to approximate locations on the model. Geometry nearby can help, but use each requested surface's own interior, especially for nested relief. Color on the model is not material evidence. Give coordinates only when the corresponding local structure is visible. IDs in this list identify descriptions, not model part numbers. JSON only: {"locations":[{"id":1,"point":[0.4,0.6]}]}. Coordinates are relative to the complete model image from the top left."#;
const SELECT: &str = r#"Image 1 is the entire source photo and image 2 is its enlarged crop near the observed surface. Image 3 is the locked model. Image 4 shows candidate crops on that exact model, labeled with numeric candidate IDs. Orange denotes precisely the mesh surface that would be selected. Select the candidate matching the full visible boundary of the named source surface, using shape, position, neighboring edges and visible depth. For a nested detail select the small detail rather than its envelope. For a broad parent feature exclude a separately visible nested subfeature when indicated. For an elongated slot, follow its long boundaries. For a recess verify the solid internal wall or floor and exclude air and exterior trim. For recess-wall, candidates are inset surfaces; retain the complete requested wall rather than a bevel fragment or a different recess. Compare the orange coverage relative to the full nearby structure in the locked model. For recesses prefer the continuous concave floor or walls below the mouth of the recess. A tiny fragment of the named feature or a much larger surrounding patch is insufficient. Return exactly one JSON object with the displayed numeric ID: {"id":21} or {"id":null}."#;

const MAX_OBSERVATIONS: usize = 8;
const MAX_ATLAS_OPTIONS: usize = 24;
const VERIFY_PHOTO: &str = r#"This crop shows the original photograph only. Find the exact requested local feature and place a point inside its physical surface within the visible boundary. For a triangle, keep all three boundaries around the point. For a containing relief, use its material away from the nested emblem. For a slot or recess, locate a visible internal surface and avoid rim, background or air space. Independently classify the requested feature as solid, void, or uncertain. Solid requires visible material belonging to the requested feature itself. A dark center, a distant surface visible through a hole, or the neighboring material at an opening does not qualify as its surface. If the request describes empty space or you cannot tell whether there is a floor, return void or uncertain. Coordinates are normalized from the top left of the entire crop. Return JSON only: {"surface":"solid","point":[0.4,0.6]} or {"surface":"void","point":null} or {"surface":"uncertain","point":null}."#;
const VERIFY_WALL_PHOTO: &str = r#"Image 1 is the complete original photograph. Image 2 is a crop of it. Before deciding about a wall, identify the specific host component named by the ORIGINAL REQUEST in image 1. Its identity, described color, position and relationship to the rest of the object must be consistent. If the host is cropped out, occluded or cannot be distinguished from another part, mark hostVisible false. An adjacent panel or separate piece of the same color is not the host. Then find the visible solid wall belonging to the named recess of that host. A rim, another nearby depression, the background, and material visible through an opening do not qualify. If an individual side is requested, it must be the named side. Mark hostVisible independently even if the wall cannot be found. Return a JSON object with hostVisible (boolean), surface (solid, void or uncertain), and point (a pair of normalized coordinates in image 2 or null)."#;
const VERIFY_RIB_PHOTO: &str = r#"Only the complete source photograph is shown. Verify the named bank of repeated parallel ribs on its explicit image side, relative to the visible central structure. Left and right refer to the viewer's left and right in this photograph. Require clearly visible, repeated solid raised bars with the same direction and spacing. Do not use the other bank, flat shell, a lone edge, openings between ribs or background. If the named side or bank cannot be established, report bankVisible false with a null point. Otherwise choose a point on the solid face of an interior bar, away from the ends and gaps. Return JSON only with fields bankVisible (boolean), surface (solid, void or uncertain), and point (a normalized [x,y] pair in the complete original photograph or null)."#;

#[derive(Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ReliefObservation {
    pub name: String,
    pub profile: String,
    pub image: usize,
    pub point: [f64; 2],
    pub target_point: Option<[f64; 2]>,
    pub focus: String,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ReliefSelection {
    pub id: u32,
    pub point: [f64; 2],
}

fn clean_name(value: &Value) -> Option<String> {
    let name = value.as_str()?.trim();
    (!name.is_empty()
        && name.chars().count() <= MAX_SEGMENT_NAME_CHARS
        && !name.chars().any(char::is_control))
    .then(|| name.to_owned())
}

const WALL_TERMS: &[&str] = &[
    "内壁",
    "槽壁",
    "inner wall",
    "interior wall",
    "inside wall",
    "wall of the recess",
];
const FLOOR_TERMS: &[&str] = &["底部", "底壁", "底面", "底板", "底台", "floor", "bottom"];
const SLOT_TERMS: &[&str] = &[
    "横向凹槽",
    "横槽",
    "水平槽",
    "细长凹槽",
    "细槽",
    "narrow groove",
    "horizontal groove",
    "horizontal slot",
    "elongated slot",
];

fn observed_profile(name: &str, declared: Option<&str>) -> &'static str {
    let label = name.to_lowercase();
    if WALL_TERMS.iter().any(|term| label.contains(term)) {
        return "recess-wall";
    }
    if SLOT_TERMS.iter().any(|term| label.contains(term)) {
        return "slot";
    }
    match declared {
        Some("triangle") => "triangle",
        Some("slot") => "slot",
        Some("strip") => "strip",
        Some("panel") => "panel",
        Some("recess") => "recess",
        Some("recess-wall") => "recess-wall",
        _ => "other",
    }
}

fn named_profile(focus: &str, name: &str, declared: Option<&str>) -> Option<&'static str> {
    let text = focus.to_lowercase();
    let scope = text
        .split(['。', '.', '，', ',', '；', ';'])
        .next()
        .unwrap_or("");
    let excludes = ["排除", "不含", "不包含", "exclude ", "without "];
    let lists_features = [
        "分别",
        "、",
        "以及",
        "和",
        "与",
        " and ",
        "respectively",
        "as well as",
    ]
    .iter()
    .any(|term| scope.contains(term));
    let wall_only = !lists_features
        && WALL_TERMS.iter().any(|term| scope.contains(term))
        && !excludes.iter().any(|term| scope.contains(term))
        && !FLOOR_TERMS.iter().any(|term| text.contains(term));
    let profile = observed_profile(name, declared);
    if !wall_only {
        let slot_only = !lists_features
            && SLOT_TERMS.iter().any(|term| scope.contains(term))
            && !WALL_TERMS.iter().any(|term| scope.contains(term))
            && !excludes.iter().any(|term| scope.contains(term));
        return if slot_only {
            matches!(profile, "slot" | "recess-wall" | "recess" | "other").then_some("slot")
        } else {
            Some(profile)
        };
    }
    let label = name.to_lowercase();
    if FLOOR_TERMS.iter().any(|term| label.contains(term)) {
        return None;
    }
    matches!(profile, "recess-wall" | "recess" | "other").then_some("recess-wall")
}

fn generic_wall_request(focus: &str) -> bool {
    let focus = focus.to_lowercase();
    let scope = focus
        .split(['。', '.', '，', ',', '；', ';'])
        .next()
        .unwrap_or("");
    WALL_TERMS.iter().any(|term| scope.contains(term))
        && ![
            "左",
            "右",
            "前侧",
            "后侧",
            "后内壁",
            "前内壁",
            "上内壁",
            "下内壁",
            "分别",
            "以及",
            "和",
            "与",
            "left",
            "right",
            "front",
            "rear",
            "back",
            "upper",
            "lower",
            " and ",
        ]
        .iter()
        .any(|qualifier| scope.contains(qualifier))
}

// Air has no model face. Keep a request explicitly limited to it from shifting to the rim.
fn requests_only_void(focus: &str) -> bool {
    let text = focus.trim().to_lowercase();
    let exclusive = [
        "只看",
        "只识别",
        "仅看",
        "only inspect",
        "only look at",
        "only identify",
    ];
    let void = [
        "空气中心",
        "空气本身",
        "empty center",
        "empty space",
        "air itself",
    ];
    let surface = [
        "内壁", "槽壁", "边缘", "底面", "wall", "rim", "floor", "edge",
    ];
    let opening_clause = text
        .split(['。', '.', '！', '!', '？', '?'])
        .next()
        .unwrap_or("");
    exclusive
        .iter()
        .any(|word| opening_clause.starts_with(word))
        && void.iter().any(|word| opening_clause.contains(word))
        && !surface.iter().any(|word| text.contains(word))
}

// Only exclude a tagged opposite view when the request specifies one side explicitly.
fn compatible_view(focus: &str, view: &str) -> bool {
    let focus = focus.to_lowercase();
    let front = [
        "正面",
        "前面",
        "front face",
        "front of",
        "front side",
        "front panel",
    ]
    .iter()
    .any(|term| focus.contains(term));
    let back = [
        "背面",
        "后面",
        "back face",
        "back of",
        "back side",
        "rear face",
        "rear panel",
        "rear side",
    ]
    .iter()
    .any(|term| focus.contains(term));
    match view {
        "front" => !back || front,
        "back" => !front || back,
        _ => true,
    }
}

#[tauri::command]
pub async fn observe_semantic_reliefs(
    config: VisionConfig,
    references: Vec<VisionReference>,
    target_data_url: String,
    focus: String,
    language: String,
) -> Result<Vec<ReliefObservation>, String> {
    let focus = focus.trim();
    if focus.is_empty() || focus.chars().count() > 240 {
        return Err("Describe the local surface in 1 to 240 characters.".into());
    }
    if !(1..=5).contains(&references.len()) {
        return Err("Choose one to five reference photos.".into());
    }
    if requests_only_void(focus) {
        return Ok(Vec::new());
    }
    let language = if language == "zh" {
        "Simplified Chinese"
    } else {
        "English"
    };
    let mut instruction = format!("{OBSERVE}\nProvide at most {MAX_OBSERVATIONS} observations and name them in {language}. Requested features: {}.", json!(focus));
    let mut photos = Vec::with_capacity(references.len());
    let mut source_indices = Vec::with_capacity(references.len());
    for (idx, reference) in references.iter().enumerate() {
        let (photo, view) = reference.image_and_view();
        if !compatible_view(focus, view) {
            continue;
        }
        photos.push(photo);
        source_indices.push(idx + 1);
        instruction.push_str(&format!(" Image {} is tagged {view}.", photos.len()));
    }
    if photos.is_empty() {
        return Ok(Vec::new());
    }
    let raw = parse_model_json(&complete_semantic(&config, &instruction, &photos).await?)?;
    let raw = raw["observations"]
        .as_array()
        .ok_or("Invalid relief observations.")?;
    let mut names = HashSet::new();
    let mut observations = raw
        .iter()
        .filter_map(|item| {
            if item["surface"].as_str() != Some("solid") {
                return None;
            }
            let name = clean_name(&item["name"])?;
            let slot = usize::try_from(item["image"].as_u64()?).ok()?;
            let image = *source_indices.get(slot.checked_sub(1)?)?;
            let point = unit_point(&item["point"])?;
            if !names.insert(name.to_lowercase()) {
                return None;
            }
            let profile = named_profile(focus, &name, item["profile"].as_str())?.to_owned();
            Some(ReliefObservation {
                name,
                profile,
                image,
                point,
                target_point: None,
                focus: focus.to_owned(),
            })
        })
        .take(MAX_OBSERVATIONS)
        .collect::<Vec<_>>();
    if observations.is_empty() {
        return Ok(observations);
    }

    // A rough location is only a ranking hint. It can never define selected faces.
    let descriptions = observations
        .iter()
        .enumerate()
        .map(|(i, o)| json!({"id":i+1,"name":o.name,"profile":o.profile}))
        .collect::<Vec<_>>();
    let locator = format!("{LOCATE}\nDescriptions: {}", json!(descriptions));
    if let Ok(reply) = complete_semantic(&config, &locator, &[&target_data_url]).await {
        if let Ok(located) = parse_model_json(&reply) {
            for location in located["locations"]
                .as_array()
                .into_iter()
                .flatten()
                .take(MAX_OBSERVATIONS)
            {
                if let Some(id) = location["id"]
                    .as_u64()
                    .and_then(|id| usize::try_from(id).ok())
                    .and_then(|id| id.checked_sub(1))
                {
                    if let Some(entry) = observations.get_mut(id) {
                        entry.target_point = unit_point(&location["point"]);
                    }
                }
            }
        }
    }
    Ok(observations)
}

#[tauri::command]
pub async fn choose_semantic_relief(
    config: VisionConfig,
    reference: VisionReference,
    target_data_url: String,
    atlas_data_url: String,
    ids: Vec<u32>,
    observation: ReliefObservation,
) -> Result<Option<ReliefSelection>, String> {
    let valid_ids: HashSet<_> = ids.iter().copied().collect();
    if ids.is_empty()
        || ids.len() > MAX_ATLAS_OPTIONS
        || valid_ids.len() != ids.len()
        || valid_ids.contains(&0)
        || clean_name(&json!(observation.name)).is_none()
        || observation.focus.trim().is_empty()
        || observation.focus.chars().count() > 240
        || unit_point(&json!(observation.point)).is_none()
    {
        return Err("Invalid relief selection input.".into());
    }
    let (photo, view) = reference.image_and_view();
    if requests_only_void(&observation.focus) || !compatible_view(&observation.focus, view) {
        return Ok(None);
    }
    validate_image(photo)?;
    let photo_pixels = decode_primary(photo)?;
    let (w, h) = photo_pixels.dimensions();
    let [u, v] = observation.point;
    let span = match observation.profile.as_str() {
        "triangle" => 0.18,
        "slot" | "strip" | "panel" | "recess" | "recess-wall" | "rib-group" => 0.34,
        _ => 0.26,
    };
    let x0 = ((u - span * 0.5).max(0.0) * f64::from(w - 1)).floor() as u32;
    let y0 = ((v - span * 0.5).max(0.0) * f64::from(h - 1)).floor() as u32;
    let x1 = ((u + span * 0.5).min(1.0) * f64::from(w - 1)).ceil() as u32;
    let y1 = ((v + span * 0.5).min(1.0) * f64::from(h - 1)).ceil() as u32;
    if x1 <= x0 || y1 <= y0 {
        return Ok(None);
    }
    let crop = imageops::crop_imm(&photo_pixels, x0, y0, x1 - x0 + 1, y1 - y0 + 1).to_image();
    let scale = 560.0 / f64::from(crop.width().max(crop.height()));
    let crop = imageops::resize(
        &crop,
        (f64::from(crop.width()) * scale).round().max(1.0) as u32,
        (f64::from(crop.height()) * scale).round().max(1.0) as u32,
        imageops::FilterType::Lanczos3,
    );
    let mut jpeg = Cursor::new(Vec::new());
    crop.write_to(&mut jpeg, ImageFormat::Jpeg)
        .map_err(|_| "Unable to prepare the relief evidence crop.")?;
    let cropped = format!(
        "data:image/jpeg;base64,{}",
        base64::engine::general_purpose::STANDARD.encode(jpeg.into_inner())
    );
    let prompt = format!(
        "{SELECT}\nOriginal request: {}. Observed feature: {}. Profile: {}. Reference view tag: {view}. Displayed IDs: {}.",
        json!(observation.focus),
        json!(observation.name),
        json!(observation.profile),
        json!(ids)
    );
    let images = [photo, &cropped, &target_data_url, &atlas_data_url];
    let raw = complete_semantic(&config, &prompt, &images).await?;
    let answer = match parse_model_json(&raw) {
        Ok(answer) => answer,
        Err(_) => parse_model_json(
            &complete_semantic(
                &config,
                &format!("{prompt}\nReply in one line with only the JSON object."),
                &images,
            )
            .await?,
        )?,
    };
    let Some(id) = answer["id"].as_u64().and_then(|id| u32::try_from(id).ok()) else {
        return Ok(None);
    };
    if !valid_ids.contains(&id) {
        return Ok(None);
    }
    if observation.profile == "rib-group" {
        let verification = format!(
            "{VERIFY_RIB_PHOTO} Original request: {}. Bank to verify: {}.",
            json!(observation.focus),
            json!(observation.name)
        );
        let proof = parse_model_json(&complete_semantic(&config, &verification, &[photo]).await?)?;
        if proof["bankVisible"].as_bool() != Some(true)
            || proof["surface"].as_str() != Some("solid")
        {
            return Ok(None);
        }
        return Ok(unit_point(&proof["point"]).map(|point| ReliefSelection { id, point }));
    }
    let proof = if observation.profile == "recess-wall" {
        let verification = format!(
            "{VERIFY_WALL_PHOTO} ORIGINAL REQUEST: {}. Wall to verify: {}.",
            json!(observation.focus),
            json!(observation.name)
        );
        let proof = parse_model_json(
            &complete_semantic(&config, &verification, &[photo, &cropped]).await?,
        )?;
        if proof["hostVisible"].as_bool() != Some(true) {
            return Ok(None);
        }
        proof
    } else {
        let verification = format!(
            "{VERIFY_PHOTO}\nOriginal request: {}. Feature to verify: {}. The photograph is tagged {view}.",
            json!(observation.focus),
            json!(observation.name)
        );
        parse_model_json(&complete_semantic(&config, &verification, &[&cropped]).await?)?
    };
    if proof["surface"].as_str() != Some("solid") {
        return Ok(None);
    }
    let Some([cx, cy]) = unit_point(&proof["point"]) else {
        return Ok(None);
    };
    if !(0.015..=0.985).contains(&cx) || !(0.015..=0.985).contains(&cy) {
        return Ok(None);
    }
    let mut point = [
        (f64::from(x0) + cx * f64::from(x1 - x0)) / f64::from(w - 1),
        (f64::from(y0) + cy * f64::from(y1 - y0)) / f64::from(h - 1),
    ];
    if observation.profile == "recess-wall" && generic_wall_request(&observation.focus) {
        point = recover_recess_wall_point(&photo_pixels, observation.point, point).unwrap_or(point);
    }
    Ok(Some(ReliefSelection { id, point }))
}

#[cfg(test)]
mod tests {
    use super::{compatible_view, named_profile, observed_profile, requests_only_void};

    #[test]
    fn explicit_inner_wall_keeps_its_geometry_scope() {
        assert_eq!(
            observed_profile("出纸槽内壁", Some("recess")),
            "recess-wall"
        );
        assert_eq!(
            observed_profile("Inner wall of the cavity", Some("other")),
            "recess-wall"
        );
        assert_eq!(observed_profile("横向凹槽内表面", Some("slot")), "slot");
        assert_eq!(
            observed_profile("The cavity floor", Some("recess")),
            "recess"
        );
    }

    #[test]
    fn a_wall_only_request_excludes_a_floor_added_by_the_provider() {
        assert_eq!(
            named_profile(
                "识别顶盖中央凹位内壁。排除空气。",
                "出纸槽底壁",
                Some("recess")
            ),
            None
        );
        assert_eq!(
            named_profile("识别顶盖中央凹位内壁。", "黄色凹位", Some("recess")),
            Some("recess-wall")
        );
        assert_eq!(
            named_profile("识别出纸槽的内壁和底面。", "出纸槽底部", Some("recess")),
            Some("recess")
        );
        assert_eq!(
            named_profile("找盾形上方横向凹槽。", "横向凹槽内表面", Some("recess")),
            Some("slot")
        );
    }

    #[test]
    fn a_named_horizontal_slot_keeps_its_profile_in_a_multi_feature_request() {
        let focus = "识别背面的细长横槽以及盾形突面和左右两组斜肋。";
        assert_eq!(
            named_profile(focus, "细长横槽底面", Some("recess")),
            Some("slot")
        );
        assert_eq!(
            named_profile(focus, "盾形突面", Some("panel")),
            Some("panel")
        );
        assert_eq!(
            named_profile(focus, "左侧平行斜肋", Some("strip")),
            Some("strip")
        );
        assert_eq!(
            named_profile("只识别盾形上方细长横槽。", "底面", Some("recess")),
            Some("slot")
        );
    }

    #[test]
    fn a_chinese_enumeration_preserves_each_observed_profile() {
        let focus = "识别盒身后视实体表面：左侧斜肋组、右侧斜肋组、中央盾形凸台、倒三角标记、横向凹槽的实体槽底。分别报告。";
        for (name, profile) in [
            ("左侧斜肋组", "strip"),
            ("右侧斜肋组", "strip"),
            ("中央盾形凸台", "panel"),
            ("倒三角标记", "triangle"),
            ("横向凹槽槽底", "slot"),
        ] {
            assert_eq!(named_profile(focus, name, Some(profile)), Some(profile));
        }
        assert_eq!(
            named_profile("只识别盾形上方横向凹槽。排除左肋、右肋。", "倒三角标记", Some("triangle")),
            None
        );
    }

    #[test]
    fn an_explicit_request_for_air_cannot_be_rebound_to_a_wall() {
        assert!(requests_only_void(
            "只看顶盖开口的空气中心。识别中心本身是否有实际可涂表面。"
        ));
        assert!(requests_only_void(
            "Only inspect the empty center of the opening."
        ));
        assert!(!requests_only_void(
            "识别凹槽内壁。孔洞中央的空气不属于模型表面。"
        ));
        assert!(!requests_only_void("只看开口中间的空气与内壁。"));
        assert!(!requests_only_void("只看空洞中心是否有可涂表面。"));
    }

    #[test]
    fn explicitly_opposite_photo_tags_are_excluded() {
        assert!(!compatible_view("只识别背面的凸台", "front"));
        assert!(!compatible_view("The front face of the lid", "back"));
        assert!(compatible_view("The rear face of the lid", "back"));
        assert!(compatible_view("对照正面与背面", "front"));
        assert!(compatible_view("只识别背面的凸台", "oblique"));
        assert!(compatible_view("识别盒盖内壁", "front"));
    }
}
