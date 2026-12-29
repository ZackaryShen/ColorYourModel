use super::*;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::TcpListener;
use std::sync::Mutex;
#[cfg(unix)]
use std::os::unix::fs::PermissionsExt;
#[cfg(unix)]
use tempfile::NamedTempFile;

static ASTRA_TEST_LOCK: Mutex<()> = Mutex::new(());

fn test_endpoint(
    count: usize,
    reply: impl Fn(usize, &Value) -> (&'static str, String) + Send + 'static,
) -> (VisionConfig, std::thread::JoinHandle<()>) {
    test_endpoint_for("local-test", count, move |i, request| {
        reply(i, &request["messages"][0]["content"])
    })
}

fn test_endpoint_for(
    model: &'static str,
    count: usize,
    reply: impl Fn(usize, &Value) -> (&'static str, String) + Send + 'static,
) -> (VisionConfig, std::thread::JoinHandle<()>) {
    test_protocol("openai-compatible", model, count, reply)
}

fn test_protocol(
    protocol: &'static str,
    model: &'static str,
    count: usize,
    reply: impl Fn(usize, &Value) -> (&'static str, String) + Send + 'static,
) -> (VisionConfig, std::thread::JoinHandle<()>) {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let config = VisionConfig {
        request_id: None,
        provider_type: protocol.into(),
        endpoint: format!("http://{}/test/v1", listener.local_addr().unwrap()),
        model: model.into(),
        api_key: "sample-test-key".into(),
        allow_plain_http: false,
        command: None,
    };
    let server = std::thread::spawn(move || {
        for i in 0..count {
            let (mut stream, _) = listener.accept().unwrap();
            stream
                .set_read_timeout(Some(Duration::from_secs(5)))
                .unwrap();
            let mut reader = BufReader::new(&stream);
            let mut headers = String::new();
            loop {
                let start = headers.len();
                assert_ne!(reader.read_line(&mut headers).unwrap(), 0);
                if headers[start..].trim().is_empty() {
                    break;
                }
            }
            let lower = headers.to_ascii_lowercase();
            if protocol == "anthropic" {
                assert!(headers.starts_with("POST /test/v1/messages "));
                assert!(lower.contains("x-api-key: sample-test-key"));
                assert!(lower.contains("anthropic-version: 2026-10-21"));
                assert!(!lower.contains("authorization:"));
            } else {
                assert!(headers.starts_with("POST /test/v1/chat/completions "));
                assert!(lower.contains("authorization: bearer sample-test-key"));
                assert!(!lower.contains("x-api-key:"));
            }
            let length: usize = headers
                .lines()
                .filter_map(|line| line.split_once(':'))
                .find(|(key, _)| key.eq_ignore_ascii_case("content-length"))
                .unwrap()
                .1
                .trim()
                .parse()
                .unwrap();
            let mut body = vec![0; length];
            reader.read_exact(&mut body).unwrap();
            let request: Value = serde_json::from_slice(&body).unwrap();
            assert_eq!(request["model"], model);
            let (status, body) = reply(i, &request);
            write!(stream,"HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",body.len()).unwrap();
        }
    });
    (config, server)
}

#[cfg(unix)]
#[test]
fn astra_adapter_passes_images_to_codex_and_reads_last_message() {
    let _lock = ASTRA_TEST_LOCK.lock().unwrap();
    let script = NamedTempFile::new().unwrap();
    std::fs::write(
        script.path(),
        b"#!/bin/sh\nout=\nprev=\nfor arg in \"$@\"; do\n  if [ \"$prev\" = \"-o\" ]; then out=\"$arg\"; fi\n  prev=\"$arg\"\ndone\nprintf '{\"patches\":[],\"message\":\"astra\"}' > \"$out\"\nprintf '{\"type\":\"turn.completed\"}\\n'\n",
    )
    .unwrap();
    let mut permissions = std::fs::metadata(script.path()).unwrap().permissions();
    permissions.set_mode(0o700);
    std::fs::set_permissions(script.path(), permissions).unwrap();
    let (image, _) = probe_image(7).unwrap();
    let config = VisionConfig {
        request_id: None,
        provider_type: "astra".into(),
        endpoint: String::new(),
        model: "gpt-6.3-astra".into(),
        api_key: String::new(),
        allow_plain_http: false,
        command: Some(script.path().to_string_lossy().into_owned()),
    };
    let result = tokio::runtime::Runtime::new()
        .unwrap()
        .block_on(complete_astra(&config, "Reply with JSON", &[&image]))
        .unwrap();
    assert!(result.contains("astra"));
}

#[cfg(unix)]
#[test]
fn astra_adapter_reaps_a_cancelled_child() {
    let _lock = ASTRA_TEST_LOCK.lock().unwrap();
    let script = NamedTempFile::new().unwrap();
    std::fs::write(
        script.path(),
        b"#!/bin/sh\nsleep 5\n",
    )
    .unwrap();
    let mut permissions = std::fs::metadata(script.path()).unwrap().permissions();
    permissions.set_mode(0o700);
    std::fs::set_permissions(script.path(), permissions).unwrap();
    let (image, _) = probe_image(9).unwrap();
    let config = VisionConfig {
        request_id: Some("cancel-one".into()),
        provider_type: "astra".into(),
        endpoint: String::new(),
        model: "gpt-6.3-astra".into(),
        api_key: String::new(),
        allow_plain_http: false,
        command: Some(script.path().to_string_lossy().into_owned()),
    };
    let runtime = tokio::runtime::Runtime::new().unwrap();
    runtime.block_on(async {
        let task = tokio::spawn(async move { complete_astra(&config, "Reply", &[&image]).await });
        tokio::time::sleep(Duration::from_millis(100)).await;
        cancel_reference_vision("cancel-one".into()).await.unwrap();
        let error = task.await.unwrap().unwrap_err();
        assert_eq!(error, "Vision request cancelled.");
    });
}

fn completion(text: &str) -> String {
    json!({"choices":[{"message":{"content":text}}]}).to_string()
}

fn read_tiles(uri: &str) -> String {
    let png = base64::engine::general_purpose::STANDARD
        .decode(uri.split_once(',').unwrap().1)
        .unwrap();
    let img = image::load_from_memory(&png).unwrap().to_rgb8();
    (0..4)
        .map(|i| {
            let p = img.get_pixel(i * 64 + 32, 32).0;
            PALETTE.iter().find(|(_, rgb)| p == *rgb).unwrap().0
        })
        .collect::<Vec<_>>()
        .join(" ")
}

#[test]
fn only_pixel_dependent_answers_pass_the_loopback_probe() {
    let (config, server) = test_endpoint(2, |i, parts| {
        assert_eq!(parts.as_array().unwrap().len(), 2);
        let answer = if i == 0 {
            read_tiles(parts[1]["image_url"]["url"].as_str().unwrap())
        } else {
            "I only support text.".to_owned()
        };
        ("200 OK", completion(&answer))
    });
    tokio::runtime::Runtime::new().unwrap().block_on(async {
        assert!(probe_reference_vision(config.clone()).await.unwrap());
        assert!(!probe_reference_vision(config).await.unwrap());
    });
    server.join().unwrap();
}

#[test]
fn loopback_sends_ordered_reference_views_and_omits_provider_error_body() {
    let (reference, _) = probe_image(1).unwrap();
    let (target, _) = probe_image(21).unwrap();
    let (side, _) = probe_image(6).unwrap();
    let side_copy = side.clone();
    let (ref_copy, target_copy) = (reference.clone(), target.clone());
    let (config, server) = test_endpoint(2, move |i, parts| {
        assert_eq!(parts.as_array().unwrap().len(), 4);
        let prompt = parts[0]["text"].as_str().unwrap();
        assert!(prompt
            .contains("Image 1 view: front. Image 2 view: side. Image 3 is the target model."));
        assert_eq!(parts[1]["image_url"]["url"], ref_copy);
        assert_eq!(parts[2]["image_url"]["url"], side_copy);
        assert_eq!(parts[3]["image_url"]["url"], target_copy);
        if i == 0 {
            (
                "200 OK",
                completion(r#"{"patches":[],"message":"reference not usable"}"#),
            )
        } else {
            ("403 Forbidden", "private provider response".to_owned())
        }
    });
    let views = || {
        vec![
            VisionReference {
                data_url: reference.clone(),
                view: ReferenceView::Front,
            },
            VisionReference {
                data_url: side.clone(),
                view: ReferenceView::Side,
            },
        ]
    };
    tokio::runtime::Runtime::new().unwrap().block_on(async {
        let response = analyze_reference_vision(config.clone(), views(), target.clone())
            .await
            .unwrap();
        assert_eq!(response["message"], "reference not usable");
        let err = analyze_reference_vision(config, views(), target)
            .await
            .unwrap_err();
        assert!(err.contains("403"));
        assert!(!err.contains("private"));
    });
    server.join().unwrap();
}

#[test]
fn endpoint_preserves_prefix_and_requires_opt_in_for_non_loopback_http() {
    let endpoint = |v: &str| chat_url(v, false).map(|url| url.to_string());
    assert_eq!(
        endpoint("http://127.0.0.1:8080/v1/").unwrap(),
        "http://127.0.0.1:8080/v1/chat/completions"
    );
    assert_eq!(
        endpoint("https://example.org/proxy/v1/chat/completions").unwrap(),
        "https://example.org/proxy/v1/chat/completions"
    );
    assert!(endpoint("http://example.org/v1").is_err());
    assert_eq!(
        chat_url("http://gateway.example.test/v1", true)
            .unwrap()
            .as_str(),
        "http://gateway.example.test/v1/chat/completions"
    );
    assert!(chat_url("ftp://gateway.example.test/v1", true).is_err());
    assert!(chat_url("http://user:secret@gateway.example.test/v1", true).is_err());
    assert!(endpoint("https://user:secret@example.org/v1").is_err());
    assert!(endpoint("https://example.org/?token=abc").is_err());
    assert!(endpoint(&format!("https://example.org/{}", "a".repeat(1990))).is_err());
}

#[test]
fn accepts_structured_json_inside_a_markdown_fence() {
    assert_eq!(
        parse_analysis(" ```json\n{\"patches\":[],\"message\":\"unusable\"}\n``` ").unwrap()
            ["patches"],
        json!([])
    );
    assert!(parse_analysis("I see two eyes").is_err());
}

#[test]
fn accepts_a_complete_contour_answer_after_model_commentary() {
    let answer = r#"{"patches":[],"message":"no visible eye {left}"}"#;
    for suffix in [answer.to_owned(), format!("```json\n{answer}\n```")] {
        assert_eq!(
            parse_analysis(&format!("The near eye is covered.\n\n{suffix}")).unwrap()["message"],
            "no visible eye {left}"
        );
    }
    for bad in [
        format!("{answer}\n{answer}"),
        format!("Partial answer: {{\n{answer}"),
        format!("[\n{answer}\n]"),
        format!("Explanation only mentions {answer}"),
        format!("The near eye is covered.\n{answer}\n{answer}"),
        "The near eye is covered.\n{\"patches\":[]}".into(),
    ] {
        assert!(parse_analysis(&bad).is_err());
    }
}

#[test]
fn reviews_primary_markings_before_returning_candidates() {
    let primary = mark_primary(
        image::RgbImage::from_pixel(256, 64, image::Rgb([42; 3])),
        &[],
    )
    .unwrap();
    let (extra, _) = probe_image(2).unwrap();
    let (target, _) = probe_image(3).unwrap();
    let target_copy = target.clone();
    let candidate = r#"{"side":"left","referenceAnchor":[0.561,0.398],"contour":[[0.53,0.36],[0.64,0.39],[0.57,0.46]]}"#;
    let other = r#"{"side":"right","referenceAnchor":[0.438,0.398],"contour":[[0.38,0.38],[0.48,0.38],[0.43,0.46]]}"#;
    let (config, server) = test_endpoint(4, move |i, parts| {
        if i % 2 == 0 {
            assert_eq!(parts.as_array().unwrap().len(), 4);
            return (
                "200 OK",
                completion(&format!(
                    "{{\"patches\":[{candidate},{other}],\"message\":\"Two suggested outlines\"}}"
                )),
            );
        }
        let prompt = parts[0]["text"].as_str().unwrap();
        assert!(prompt.contains("same physical subject"));
        assert_eq!(parts.as_array().unwrap().len(), 3);
        let marked = parts[1]["image_url"]["url"].as_str().unwrap();
        assert_eq!(
            image::load_from_memory(
                &base64::engine::general_purpose::STANDARD
                    .decode(marked.split_once(',').unwrap().1)
                    .unwrap()
            )
            .unwrap()
            .width(),
            256
        );
        assert_eq!(parts[2]["image_url"]["url"], target_copy);
        (
            "200 OK",
            completion(if i == 1 {
                r#"{"confirmed":[]}"#
            } else {
                r#"{"confirmed":[2]}"#
            }),
        )
    });
    let views = || {
        vec![
            VisionReference {
                data_url: primary.clone(),
                view: ReferenceView::Front,
            },
            VisionReference {
                data_url: extra.clone(),
                view: ReferenceView::Oblique,
            },
        ]
    };
    tokio::runtime::Runtime::new().unwrap().block_on(async {
        let covered = analyze_reference_vision(config.clone(), views(), target.clone())
            .await
            .unwrap();
        assert_eq!(covered["patches"], json!([]));
        let partial = analyze_reference_vision(config, views(), target)
            .await
            .unwrap();
        assert_eq!(partial["patches"].as_array().unwrap().len(), 1);
        assert_eq!(partial["patches"][0]["side"], "right");
    });
    server.join().unwrap();
}

#[test]
fn rejects_bright_warm_polygons_even_when_the_reviewer_confirms() {
    let mut img = image::RgbImage::from_pixel(96, 96, image::Rgb([205, 145, 115]));
    for y in 0..96 {
        for x in 48..96 {
            // The valid patch is still reddish, but it has the darkness expected of fur.
            img.put_pixel(x, y, image::Rgb([90, 44, 25]));
        }
    }
    let mut png = Cursor::new(Vec::new());
    img.write_to(&mut png, image::ImageFormat::Png).unwrap();
    let primary = format!(
        "data:image/png;base64,{}",
        base64::engine::general_purpose::STANDARD.encode(png.into_inner())
    );
    let (target, _) = probe_image(2).unwrap();
    let (config, server) = test_endpoint(2, |i, _| {
        (
            "200 OK",
            completion(if i == 0 {
                r#"{"patches":[
                    {"side":"right","referenceAnchor":[0.25,0.45],"contour":[[0.12,0.3],[0.4,0.3],[0.4,0.6],[0.12,0.6]]},
                    {"side":"left","referenceAnchor":[0.75,0.45],"contour":[[0.62,0.3],[0.9,0.3],[0.9,0.6],[0.62,0.6]]}
                ],"message":"Two outlines"}"#
            } else {
                r#"{"confirmed":[1]}"#
            }),
        )
    });
    tokio::runtime::Runtime::new().unwrap().block_on(async {
        let result = analyze_reference_vision(
            config,
            vec![VisionReference {
                data_url: primary,
                view: ReferenceView::Front,
            }],
            target,
        )
        .await
        .unwrap();
        assert_eq!(result["patches"].as_array().unwrap().len(), 1);
        assert_eq!(result["patches"][0]["side"], "left");
    });
    server.join().unwrap();
}

#[test]
fn rejects_a_mid_grey_patch_without_a_dark_interior() {
    let mut img = image::RgbImage::from_pixel(96, 96, image::Rgb([128; 3]));
    for y in 28..68 {
        for x in 12..40 {
            img.put_pixel(x, y, image::Rgb([80; 3]));
        }
    }
    let primary = mark_primary(img, &[]).unwrap();
    let (target, _) = probe_image(2).unwrap();
    let (config, server) = test_endpoint(1, |_, _| {
        (
            "200 OK",
            completion(
                r#"{"patches":[
                {"side":"right","referenceAnchor":[0.25,0.45],"contour":[[0.15,0.32],[0.39,0.32],[0.39,0.67],[0.15,0.67]]}
            ],"message":"One outline"}"#,
            ),
        )
    });
    tokio::runtime::Runtime::new().unwrap().block_on(async {
        let response = analyze_reference_vision(
            config,
            vec![VisionReference {
                data_url: primary,
                view: ReferenceView::Front,
            }],
            target,
        )
        .await
        .unwrap();
        assert_eq!(response["patches"], json!([]));
    });
    server.join().unwrap();
}

#[test]
fn retains_a_medium_grey_patch_that_is_dark_relative_to_the_face() {
    let mut img = image::RgbImage::from_pixel(96, 96, image::Rgb([235; 3]));
    for y in 28..68 {
        for x in 12..40 {
            img.put_pixel(x, y, image::Rgb([99; 3]));
        }
    }
    let patch = json!({
        "side":"right",
        "referenceAnchor":[0.25,0.45],
        "contour":[[0.15,0.32],[0.39,0.32],[0.39,0.67],[0.15,0.67]]
    });
    assert!(!contradicts_dark_marking(&img, &patch));
}

#[test]
fn rejects_a_coloured_visor_but_retains_a_dark_patch_with_a_coloured_eye() {
    let patch = json!({
        "side":"right",
        "referenceAnchor":[0.5,0.5],
        "contour":[[0.2,0.2],[0.8,0.2],[0.8,0.8],[0.2,0.8]]
    });
    let mut img = image::RgbImage::from_pixel(100, 100, image::Rgb([235; 3]));
    for y in 20..80 {
        for x in 20..80 {
            let rgb = if x < 44 {
                [242, 149, 20]
            } else if x < 55 {
                [32; 3]
            } else {
                [235; 3]
            };
            img.put_pixel(x, y, image::Rgb(rgb));
        }
    }
    assert!(contradicts_dark_marking(&img, &patch));
    for y in 20..80 {
        for x in 20..80 {
            let rgb = if (43..57).contains(&x) && (43..57).contains(&y) {
                [242, 149, 20]
            } else {
                [32; 3]
            };
            img.put_pixel(x, y, image::Rgb(rgb));
        }
    }
    assert!(!contradicts_dark_marking(&img, &patch));
}

#[test]
fn semantic_review_uses_target_ids_and_keeps_only_grounded_regions() {
    let (front, _) = probe_image(10).unwrap();
    let (side, _) = probe_image(11).unwrap();
    let (target, _) = probe_image(12).unwrap();
    let expected = [front.clone(), side.clone(), target.clone()];
    let (config, server) = test_endpoint(1, move |_, parts| {
        let parts = parts.as_array().unwrap();
        let prompt = parts[0]["text"].as_str().unwrap();
        assert!(prompt
            .contains("Image 1 view: front. Image 2 view: side. Image 3 is the target model."));
        assert!(prompt.contains("[2,7]"));
        assert!(prompt.contains("盒盖和面罩"));
        for (index, data_url) in expected.iter().enumerate() {
            assert_eq!(parts[index + 1]["image_url"]["url"], *data_url);
        }
        let part = json!({
            "name":"黄色盒盖", "kind":"part", "color":null,
            "evidence":{"image":1,"point":[0.48,0.25]},
            "partIds":[2], "contour":[], "anchor":null
        });
        let outline = json!({
            "name":"黑色面罩", "kind":"material", "color":null,
            "evidence":{"image":2,"point":[0.43,0.52]},
            "partIds":[7],
            "contour":[[0.15,0.3],[0.7,0.3],[0.7,0.9],[0.15,0.9]],
            "anchor":[0.4,0.5]
        });
        let mut unlisted_id = part.clone();
        unlisted_id["partIds"] = json!([99]);
        let mut nonexistent_reference = outline.clone();
        nonexistent_reference["evidence"]["image"] = json!(3);
        let mut crossed_outline = outline.clone();
        crossed_outline["contour"] = json!([[0.15, 0.3], [0.7, 0.9], [0.7, 0.3], [0.15, 0.9]]);
        let mut wrong_side = outline.clone();
        wrong_side["anchor"] = json!([0.05, 0.05]);
        (
            "200 OK",
            completion(&json!({
                "subject":"纸巾盒", "category":"物件", "message":"",
                "regions":[part, outline, unlisted_id, nonexistent_reference, crossed_outline, wrong_side]
            }).to_string())
        )
    });
    let references = vec![
        VisionReference {
            data_url: front,
            view: ReferenceView::Front,
        },
        VisionReference {
            data_url: side,
            view: ReferenceView::Side,
        },
    ];
    let answer = tokio::runtime::Runtime::new()
        .unwrap()
        .block_on(super::super::vision_semantic::analyze_semantic_reference(
            config,
            references,
            target,
            vec![2, 7],
            "zh".into(),
            "盒盖和面罩".into(),
            None,
            None,
            None,
        ))
        .unwrap();
    assert_eq!(answer["subject"], "纸巾盒");
    assert_eq!(answer["rejected"], 4);
    let regions = answer["regions"].as_array().unwrap();
    assert_eq!(regions.len(), 2);
    assert_eq!(regions[0]["partIds"], json!([2]));
    assert_eq!(regions[1]["anchor"], json!([0.4, 0.5]));
    server.join().unwrap();
}

#[test]
fn authored_review_skips_occluded_whole_candidate_and_keeps_its_local_detail() {
    let (photo, _) = probe_image(14).unwrap();
    let (target, _) = probe_image(15).unwrap();
    let (config, server) = test_endpoint(2, |step, parts| {
        let prompt = parts[0]["text"].as_str().unwrap();
        let reply = if step == 0 {
            assert!(prompt.contains("whole-part suggestion in this view: [2]"));
            json!({"subject":"object","category":"part","message":"","regions":[
                {"name":"hidden cap","kind":"part","color":null,"partIds":[1],
                 "contour":[],"anchor":null,"evidence":{"image":1,"point":[0.4,0.6]}},
                {"name":"panel edge","kind":"detail","color":null,"partIds":[1],
                 "contour":[[0.1,0.1],[0.5,0.1],[0.5,0.5],[0.1,0.5]],"anchor":[0.2,0.2],
                 "evidence":{"image":1,"point":[0.4,0.6]}}
            ]})
        } else {
            assert!(prompt.contains("Verify the painted detail"));
            json!({"match":true,"referencePoint":[0.4,0.6],"verifiedName":"panel edge"})
        };
        ("200 OK", completion(&reply.to_string()))
    });
    let result = tokio::runtime::Runtime::new().unwrap().block_on(
        super::super::vision_semantic::analyze_semantic_reference(
            config,
            vec![VisionReference { data_url: photo, view: ReferenceView::Front }],
            target,
            vec![1, 2],
            "en".into(),
            String::new(),
            None,
            Some(true),
            Some(vec![2]),
        ),
    ).unwrap();
    assert_eq!(result["rejected"], 1);
    assert_eq!(result["regions"].as_array().unwrap().len(), 1);
    assert_eq!(result["regions"][0]["name"], "panel edge");
    server.join().unwrap();
}

#[test]
fn authored_review_rejects_the_enclosing_part_when_a_requested_detail_is_absent() {
    let (photo, _) = probe_image(16).unwrap();
    let (target, _) = probe_image(17).unwrap();
    let (config, server) = test_endpoint(3, |step, parts| {
        let reply = if step == 0 {
            assert_eq!(parts.as_array().unwrap().len(), 2);
            json!({"observations":[{"image":1,"point":[0.4,0.6]}]})
        } else if step == 1 {
            json!({"subject":"case","category":"product","message":"","regions":[
                {"name":"white shell","kind":"part","color":null,"partIds":[1],
                 "contour":[],"anchor":null,"evidence":{"image":1,"point":[0.4,0.6]}}
            ]})
        } else {
            assert!(parts[0]["text"].as_str().unwrap().contains("triangular recess"));
            json!({"match":true,"matchesRequestedFeature":false,"referencePoint":[0.4,0.6],
                   "verifiedName":"white shell"})
        };
        ("200 OK", completion(&reply.to_string()))
    });
    let result = tokio::runtime::Runtime::new().unwrap().block_on(
        super::super::vision_semantic::analyze_semantic_reference(
            config,
            vec![VisionReference { data_url: photo, view: ReferenceView::Front }],
            target,
            vec![1],
            "en".into(),
            "Find the triangular recess on the rear shell".into(),
            None,
            Some(true),
            Some(vec![1]),
        ),
    ).unwrap();
    assert_eq!(result["rejected"], 1);
    assert_eq!(result["regions"], json!([]));
    server.join().unwrap();
}

#[test]
fn authored_focus_with_no_visible_photo_surface_stops_before_model_matching() {
    let (photo, _) = probe_image(18).unwrap();
    let (target, _) = probe_image(19).unwrap();
    let photo_copy = photo.clone();
    let (config, server) = test_endpoint(1, move |_, parts| {
        assert_eq!(parts.as_array().unwrap().len(), 2);
        assert_eq!(parts[1]["image_url"]["url"], photo_copy);
        ("200 OK", completion("{\"observations\":[]}"))
    });
    let result = tokio::runtime::Runtime::new().unwrap().block_on(
        super::super::vision_semantic::analyze_semantic_reference(
            config,
            vec![VisionReference { data_url: photo, view: ReferenceView::Front }],
            target,
            vec![1],
            "en".into(),
            "Find the empty center of the opening".into(),
            None,
            Some(true),
            Some(vec![1]),
        ),
    ).unwrap();
    assert_eq!(result["regions"], json!([]));
    server.join().unwrap();
}

#[test]
fn relief_photo_observation_cannot_use_the_model_to_invent_a_source_feature() {
    let (photo, _) = probe_image(22).unwrap();
    let (target, _) = probe_image(23).unwrap();
    let photo_copy = photo.clone();
    let (config, server) = test_endpoint(1, move |_, parts| {
        assert_eq!(parts.as_array().unwrap().len(), 2);
        assert_eq!(parts[1]["image_url"]["url"], photo_copy);
        ("200 OK", completion(r#"{"observations":[
            {"name":"Air through the opening","profile":"recess","image":1,"point":[0.5,0.5],"surface":"void"},
            {"name":"Unsupported solid claim","profile":"recess","image":1,"point":[0.51,0.51]}
        ]}"#))
    });
    let observations = tokio::runtime::Runtime::new().unwrap().block_on(
        super::super::vision_relief::observe_semantic_reliefs(
            config,
            vec![VisionReference { data_url: photo, view: ReferenceView::Front }],
            target,
            "The recess on the unseen rear cover".into(),
            "en".into(),
        ),
    ).unwrap();
    assert!(observations.is_empty());
    server.join().unwrap();
}

#[test]
fn recess_wall_requires_the_requested_host_in_the_full_source_photo() {
    use super::super::vision_relief::{choose_semantic_relief, ReliefObservation};

    for host_visible in [Some(false), None, Some(true)] {
        let (photo, _) = probe_image(18).unwrap();
        let (target, _) = probe_image(19).unwrap();
        let (atlas, _) = probe_image(20).unwrap();
        let full_photo = photo.clone();
        let (config, server) = test_endpoint(2, move |request, parts| {
            if request == 0 {
                return ("200 OK", completion(r#"{"id":1}"#));
            }
            let mut proof = json!({"surface":"solid", "point":[0.5,0.5]});
            if let Some(visible) = host_visible {
                proof["hostVisible"] = json!(visible);
            }
            if host_visible == Some(true) {
                assert_eq!(parts.as_array().unwrap().len(), 3);
                assert_eq!(parts[1]["image_url"]["url"], full_photo);
                assert_ne!(parts[2]["image_url"]["url"], full_photo);
            }
            ("200 OK", completion(&proof.to_string()))
        });
        let result = tokio::runtime::Runtime::new().unwrap().block_on(choose_semantic_relief(
            config,
            VisionReference { data_url: photo, view: ReferenceView::Back },
            target,
            atlas,
            vec![1],
            ReliefObservation {
                name: "Inner wall".into(),
                profile: "recess-wall".into(),
                image: 1,
                point: [0.5, 0.5],
                target_point: None,
                focus: "Find the inner wall of the recess in the yellow top cover".into(),
            },
        )).unwrap();
        server.join().unwrap();
        assert_eq!(result.is_some(), host_visible == Some(true));
    }
}

#[test]
fn a_generic_recess_wall_can_move_the_proof_off_the_rim_without_changing_its_mesh_id() {
    use super::super::vision_relief::{choose_semantic_relief, ReliefObservation};

    let photo = image::RgbImage::from_fn(280, 280, |x, y| {
        let rgb = if (146..190).contains(&x) && (97..134).contains(&y) {
            [130, 89, 8]
        } else if (87..222).contains(&x) && (53..160).contains(&y) {
            [234, 168, 12]
        } else {
            [210, 210, 210]
        };
        image::Rgb(rgb)
    });
    let mut buffer = std::io::Cursor::new(Vec::new());
    photo.write_to(&mut buffer, image::ImageFormat::Png).unwrap();
    let uri = format!("data:image/png;base64,{}", base64::engine::general_purpose::STANDARD.encode(buffer.into_inner()));
    for explicitly_left in [false, true] {
        let (config, server) = test_endpoint(2, move |request, _| {
            let answer = if request == 0 { r#"{"id":17}"# }
                else { r#"{"hostVisible":true,"surface":"solid","point":[0.26,0.50]}"# };
            ("200 OK", completion(answer))
        });
        let focus = if explicitly_left { "Find the left inner wall of the recess." }
            else { "Find the inner wall of the recess." };
        let response = tokio::runtime::Runtime::new().unwrap().block_on(choose_semantic_relief(
            config, VisionReference { data_url: uri.clone(), view: ReferenceView::Front },
            uri.clone(), uri.clone(), vec![17], ReliefObservation {
                name: "Inner wall".into(), profile: "recess-wall".into(), image: 1,
                point: [0.50, 0.40], target_point: None, focus: focus.into(),
            },
        )).unwrap();
        server.join().unwrap();
        assert_eq!(json!(response)["id"], 17);
        let point = json!(response)["point"].clone();
        let x = point[0].as_f64().unwrap();
        let y = point[1].as_f64().unwrap();
        if explicitly_left {
            assert!(x < 0.45, "a directional request cannot be re-anchored to a different wall");
        } else {
            assert!((0.53..0.66).contains(&x) && (0.36..0.46).contains(&y), "{point:?} remains off the bounded wall");
        }
    }
}

#[test]
fn a_rib_group_requires_photo_only_bank_evidence_and_original_coordinates() {
    use super::super::vision_relief::{choose_semantic_relief, ReliefObservation};

    for visible in [false, true] {
        let (photo, _) = probe_image(19).unwrap();
        let full = photo.clone();
        let (config, server) = test_endpoint(2, move |request, parts| {
            if request == 0 {
                return ("200 OK", completion(r#"{"id":501}"#));
            }
            if visible {
                assert_eq!(parts.as_array().unwrap().len(), 2);
                assert_eq!(parts[1]["image_url"]["url"], full);
            }
            ("200 OK", completion(&json!({"bankVisible":visible,"surface":"solid","point":[0.30,0.58]}).to_string()))
        });
        let answer = tokio::runtime::Runtime::new().unwrap().block_on(choose_semantic_relief(
            config, VisionReference { data_url: photo.clone(), view: ReferenceView::Back },
            photo.clone(), photo, vec![501], ReliefObservation {
                name: "Left group of parallel ribs".into(), profile: "rib-group".into(), image: 1,
                point: [0.40, 0.48], target_point: None,
                focus: "Check the rear slot, center panel and the two banks of ribs".into(),
            },
        )).unwrap();
        server.join().unwrap();
        if visible {
            assert_eq!(json!(answer)["point"], json!([0.30,0.58]));
        } else {
            assert!(answer.is_none());
        }
    }
}

#[test]
fn semantic_shape_guide_is_neither_reference_evidence_nor_the_locked_model_view() {
    let (photo, _) = probe_image(20).unwrap();
    let (guide, _) = probe_image(21).unwrap();
    let (target, _) = probe_image(22).unwrap();
    let expected = [photo.clone(), guide.clone(), target.clone()];
    let (config, server) = test_endpoint(1, move |_, parts| {
        let items = parts.as_array().unwrap();
        let prompt = items[0]["text"].as_str().unwrap();
        assert!(prompt.contains("Image 1 view: front."));
        assert!(prompt.contains("Image 2 shows additional views of the same target model"));
        assert!(prompt.contains("Image 3 is the target model."));
        assert!(prompt.contains("continuous base material"));
        for (i, image) in expected.iter().enumerate() {
            assert_eq!(items[i + 1]["image_url"]["url"], *image);
        }
        let invalid = json!({
            "name":"dark faceplate", "kind":"part", "color":"#191919",
            "evidence":{"image":2,"point":[0.5,0.5]},
            "partIds":[1], "contour":[], "anchor":null
        });
        (
            "200 OK",
            completion(
                &json!({
                    "subject":"faceplate", "category":"part", "message":"", "regions":[invalid]
                })
                .to_string(),
            ),
        )
    });
    let result = tokio::runtime::Runtime::new()
        .unwrap()
        .block_on(super::super::vision_semantic::analyze_semantic_reference(
            config,
            vec![VisionReference {
                data_url: photo,
                view: ReferenceView::Front,
            }],
            target,
            vec![1],
            "en".into(),
            "find the inner stripe".into(),
            Some(guide),
            None,
            None,
        ))
        .unwrap();
    assert_eq!(result["regions"], json!([]));
    assert_eq!(result["rejected"], 1);
    server.join().unwrap();
}

#[test]
fn guided_part_requires_a_shape_match_and_color_at_the_reviewed_point() {
    let pixels = image::RgbImage::from_fn(32, 32, |x, _| {
        image::Rgb(if x < 16 {
            [24, 24, 24]
        } else {
            [236, 236, 236]
        })
    });
    let mut png = Cursor::new(Vec::new());
    pixels.write_to(&mut png, image::ImageFormat::Png).unwrap();
    let photo = format!(
        "data:image/png;base64,{}",
        base64::engine::general_purpose::STANDARD.encode(png.into_inner())
    );
    let (guide, _) = probe_image(31).unwrap();
    let (target, _) = probe_image(32).unwrap();
    for (verification, expected_point) in [
        (
            json!({"match":true,"referencePoint":[0.75,0.5],"alternatePoints":[[0.25,0.5]],"verifiedName":"dark ribbed top cover"}),
            Some([0.25, 0.5]),
        ),
        (json!({"match":false,"referencePoint":[0.25,0.5]}), None),
        (
            json!({"match":true,"referencePoint":[0.75,0.5],"verifiedName":"dark ribbed top cover"}),
            None,
        ),
    ] {
        let photo_copy = photo.clone();
        let guide_copy = guide.clone();
        let (config, server) = test_endpoint(2, move |index, parts| {
            let reply = if index == 0 {
                assert_eq!(
                    parts.as_array().unwrap().len(),
                    3,
                    "automatic whole-part analysis needs the photo and the two-sided guide only"
                );
                assert_eq!(parts[1]["image_url"]["url"], photo_copy);
                assert_eq!(parts[2]["image_url"]["url"], guide_copy);
                json!({
                    "subject":"toy", "category":"part", "message":"",
                    "regions":[{
                        "name":"faceplate", "color":"#181818",
                        "evidence":{"image":1,"point":[0.75,0.5]}
                    }]
                })
            } else {
                assert_eq!(parts[1]["image_url"]["url"], photo_copy);
                assert_eq!(parts[2]["image_url"]["url"], guide_copy);
                let prompt = parts[0]["text"].as_str().unwrap();
                assert!(!prompt.contains("faceplate"));
                assert!(!prompt.contains("#181818"));
                verification.clone()
            };
            ("200 OK", completion(&reply.to_string()))
        });
        let result = tokio::runtime::Runtime::new()
            .unwrap()
            .block_on(super::super::vision_semantic::analyze_semantic_reference(
                config,
                vec![VisionReference {
                    data_url: photo.clone(),
                    view: ReferenceView::Front,
                }],
                target.clone(),
                vec![1],
                "en".into(),
                String::new(),
                Some(guide.clone()),
                None,
                None,
            ))
            .unwrap();
        assert_eq!(
            unit_point(&result["regions"][0]["evidence"]["point"]),
            expected_point
        );
        assert_eq!(result["rejected"], u64::from(expected_point.is_none()));
        if expected_point.is_some() {
            assert_eq!(result["regions"][0]["kind"], "part");
            assert_eq!(result["regions"][0]["partIds"], json!([1]));
            assert_eq!(result["regions"][0]["name"], "dark ribbed top cover");
        }
        server.join().unwrap();
    }
}

#[test]
fn raised_part_outline_rejects_a_different_shape_with_the_same_paint() {
    let guide = image::RgbImage::from_fn(128, 128, |x, y| {
        let inside = (7..57).contains(&(x % 64)) && (20..44).contains(&(y % 64));
        image::Rgb(if inside { [215; 3] } else { [52, 60, 70] })
    });
    let image = image::RgbImage::from_fn(160, 100, |x, y| {
        let lid = (5..75).contains(&x) && (35..65).contains(&y);
        let pointed_shell = x.abs_diff(120) + y.abs_diff(50) * 2 < 33;
        image::Rgb(if lid || pointed_shell {
            [232, 189, 24]
        } else {
            [31, 29, 32]
        })
    });
    let shape = super::super::vision_shape::GuideOutlines::from_image(&guide).unwrap();
    assert_eq!(shape.matching_witness(&image, [0.25, 0.5], None), Some([0.25, 0.5]));
    assert!(shape.matching_witness(&image, [0.75, 0.5], None).is_none());
}

#[test]
fn assembled_part_moves_an_edge_witness_inside_its_verified_color_region() {
    let guide = image::RgbImage::from_fn(128, 128, |x, y| {
        let inside = (7..57).contains(&(x % 64)) && (20..44).contains(&(y % 64));
        image::Rgb(if inside { [215; 3] } else { [52, 60, 70] })
    });
    let photo = image::RgbImage::from_fn(160, 100, |x, y| {
        let part = (5..75).contains(&x) && (35..65).contains(&y);
        image::Rgb(if part { [232, 189, 24] } else { [31, 29, 32] })
    });
    let encode = |image: &image::RgbImage| {
        let mut png = Cursor::new(Vec::new());
        image.write_to(&mut png, image::ImageFormat::Png).unwrap();
        format!("data:image/png;base64,{}", base64::engine::general_purpose::STANDARD.encode(png.into_inner()))
    };
    let edge = [0.2, 0.36];
    let (config, server) = test_endpoint(2, move |index, _| {
        let reply = if index == 0 {
            json!({"subject":"object","category":"part","message":"","regions":[{
                "name":"top panel","kind":"part","color":"#E8BD18",
                "partIds":[1],"contour":[],"anchor":null,"evidence":{"image":1,"point":edge}
            }]})
        } else {
            json!({"match":true,"referencePoint":edge,"verifiedName":"yellow top cover"})
        };
        ("200 OK", completion(&reply.to_string()))
    });
    let (target, _) = probe_image(32).unwrap();
    let result = tokio::runtime::Runtime::new().unwrap().block_on(
        super::super::vision_semantic::analyze_semantic_reference(
            config,
            vec![VisionReference { data_url: encode(&photo), view: ReferenceView::Back }],
            target,
            vec![1],
            "en".into(),
            String::new(),
            Some(encode(&guide)),
            Some(true),
            None,
        ),
    ).unwrap();
    server.join().unwrap();
    assert_eq!(result["rejected"], 0);
    let [x, y] = unit_point(&result["regions"][0]["evidence"]["point"]).unwrap();
    assert!((x - edge[0]).abs() < 0.02 && y > edge[1] && y < 0.42, "edge witness was not moved locally into the verified material: {x}, {y}");
}

#[test]
fn whole_part_witness_prefers_nearby_base_color_over_a_cast_shadow() {
    let guide = image::RgbImage::from_fn(128, 128, |x, y| {
        let inside = (7..57).contains(&(x % 64)) && (20..44).contains(&(y % 64));
        image::Rgb(if inside { [215; 3] } else { [52, 60, 70] })
    });
    let photo = image::RgbImage::from_fn(160, 100, |x, y| {
        let color = if !(5..75).contains(&x) || !(35..65).contains(&y) {
            [31, 29, 32]
        } else if (49..52).contains(&y) {
            [162, 94, 0]
        } else {
            [219, 155, 20]
        };
        image::Rgb(color)
    });
    let outlines = super::super::vision_shape::GuideOutlines::from_image(&guide).unwrap();
    let [x, y] = outlines.matching_witness(&photo, [0.25, 0.5], Some([212, 160, 23])).unwrap();
    assert_eq!(photo.get_pixel((x * 159.0).round() as u32, (y * 99.0).round() as u32).0, [219, 155, 20]);
    assert!((0.47..=0.54).contains(&y));
}

#[test]
fn semantic_deepseek_retries_without_the_optional_setting_when_rejected() {
    let (config, server) = test_endpoint_for("deepseek-flash", 3, |index, request| {
        if index == 0 {
            assert_eq!(request["thinking"], json!({"type":"disabled"}));
            ("400 Bad Request", String::new())
        } else {
            assert!(request.get("thinking").is_none());
            ("200 OK", completion("ok"))
        }
    });
    tokio::runtime::Runtime::new().unwrap().block_on(async {
        assert_eq!(complete_semantic(&config, "test", &[]).await.unwrap(), "ok");
        assert_eq!(complete(&config, "test", &[]).await.unwrap(), "ok");
    });
    server.join().unwrap();
}

#[test]
fn detached_part_tries_a_different_photo_after_the_primary_match_is_rejected() {
    let (rear, _) = probe_image(51).unwrap();
    let (front, _) = probe_image(52).unwrap();
    let (guide, _) = probe_image(53).unwrap();
    let ordered = [rear.clone(), front.clone(), guide.clone()];
    let (config, server) = test_endpoint(4, move |index, request| {
        let proposal = |name| {
            json!({
                "subject":"object", "category":"part", "message":"",
                "regions":[{"name":name,"color":null,"evidence":{"image":1,"point":[0.4,0.6]}}]
            })
        };
        let reply = match index {
            0 => {
                assert_eq!(request.as_array().unwrap().len(), 4);
                assert_eq!(request[1]["image_url"]["url"], ordered[0]);
                assert_eq!(request[2]["image_url"]["url"], ordered[1]);
                assert_eq!(request[3]["image_url"]["url"], ordered[2]);
                proposal("white rear panel")
            }
            1 => {
                assert_eq!(request[1]["image_url"]["url"], ordered[0]);
                json!({"match":false})
            }
            2 => {
                assert_eq!(request.as_array().unwrap().len(), 3);
                assert_eq!(request[1]["image_url"]["url"], ordered[1]);
                proposal("ribbed plate")
            }
            _ => {
                assert_eq!(request[1]["image_url"]["url"], ordered[1]);
                json!({"match":true,"verifiedName":"ribbed top cover","referencePoint":[0.4,0.6]})
            }
        };
        ("200 OK", completion(&reply.to_string()))
    });
    let result = tokio::runtime::Runtime::new()
        .unwrap()
        .block_on(super::super::vision_semantic::analyze_semantic_reference(
            config,
            vec![
                VisionReference {
                    data_url: rear,
                    view: ReferenceView::Back,
                },
                VisionReference {
                    data_url: front,
                    view: ReferenceView::Front,
                },
            ],
            guide.clone(),
            vec![1],
            "en".into(),
            String::new(),
            Some(guide),
            None,
            None,
        ))
        .unwrap();
    assert_eq!(result["regions"][0]["evidence"]["image"], 2);
    assert_eq!(result["regions"][0]["name"], "ribbed top cover");
    assert_eq!(result["regions"][0]["partIds"], json!([1]));
    server.join().unwrap();
}

#[test]
fn unguided_analysis_rejects_color_mismatches_and_whole_component_details() {
    let pixels = image::RgbImage::from_fn(64, 48, |x, _| {
        image::Rgb(if x < 32 {
            [0, 140, 45]
        } else {
            [230, 225, 218]
        })
    });
    let mut png = Cursor::new(Vec::new());
    pixels.write_to(&mut png, image::ImageFormat::Png).unwrap();
    let photo = format!(
        "data:image/png;base64,{}",
        base64::engine::general_purpose::STANDARD.encode(png.into_inner())
    );
    let (target, _) = probe_image(41).unwrap();
    let (config, server) = test_endpoint(1, |_, _| {
        let proposal = |name, kind, color, part, x| {
            json!({
                "name":name,"kind":kind,"color":color,"partIds":[part],"contour":[],"anchor":null,
                "evidence":{"image":1,"point":[x,0.5]}
            })
        };
        let answer = json!({
            "subject":"object","category":"part","message":"",
            "regions":[
                proposal("Green badge", "part", "#008C2D", 1, 0.25),
                proposal("White shell", "part", "#E6E1DA", 2, 0.75),
                proposal("Black mask", "part", "#171717", 3, 0.25),
                proposal("Green etching", "detail", "#008C2D", 1, 0.25)
            ]
        });
        ("200 OK", completion(&answer.to_string()))
    });
    let result = tokio::runtime::Runtime::new()
        .unwrap()
        .block_on(super::super::vision_semantic::analyze_semantic_reference(
            config,
            vec![VisionReference {
                data_url: photo,
                view: ReferenceView::Front,
            }],
            target,
            vec![1, 2, 3],
            "en".into(),
            String::new(),
            None,
            None,
            None,
        ))
        .unwrap();
    assert_eq!(result["regions"].as_array().unwrap().len(), 2);
    assert_eq!(result["regions"][0]["name"], "Green badge");
    assert_eq!(result["regions"][1]["name"], "White shell");
    assert_eq!(result["rejected"], 2);
    server.join().unwrap();
}

#[test]
fn isolated_detail_returns_source_evidence_for_geometry_registration() {
    let (photo, _) = probe_image(61).unwrap();
    let (guide, _) = probe_image(62).unwrap();
    let (target, _) = probe_image(63).unwrap();
    let (config, server) = test_endpoint(1, |_, content| {
        let prompt = content[0]["text"].as_str().unwrap();
        assert!(prompt
            .contains("The software aligns the reference material to the locked target relief"));
        (
            "200 OK",
            completion(
                &json!({
                    "subject":"visor","category":"part","message":"",
                    "regions":[{
                        "name":"Orange rim","kind":"detail","color":"#F0871D","partIds":[1],
                        "evidence":{"image":1,"point":[0.35,0.55]},"contour":[],"anchor":null
                    },{
                        "name":"Unknown pigment","kind":"detail","color":null,"partIds":[1],
                        "evidence":{"image":1,"point":[0.8,0.4]},"contour":[],"anchor":null
                    }]
                })
                .to_string(),
            ),
        )
    });
    let result = tokio::runtime::Runtime::new()
        .unwrap()
        .block_on(super::super::vision_semantic::analyze_semantic_reference(
            config,
            vec![VisionReference {
                data_url: photo,
                view: ReferenceView::Front,
            }],
            target,
            vec![1],
            "en".into(),
            "Find the orange rim".into(),
            Some(guide),
            None,
            None,
        ))
        .unwrap();
    assert_eq!(result["rejected"], 1);
    assert_eq!(result["regions"][0]["projection"], "registered-detail");
    assert_eq!(
        result["regions"][0]["evidence"]["point"],
        json!([0.35, 0.55])
    );
    server.join().unwrap();
}

#[test]
fn isolated_assembly_validates_the_black_whole_part_name_against_the_photo() {
    for has_dark_base in [false, true] {
        let photo = image::DynamicImage::ImageRgb8(image::RgbImage::from_fn(80, 80, |x, y| {
            if has_dark_base && (47..64).contains(&x) && (34..56).contains(&y) {
                image::Rgb([39, 36, 34])
            } else {
                image::Rgb([245, 241, 238])
            }
        }));
        let mut bytes = Cursor::new(Vec::new());
        photo.write_to(&mut bytes, image::ImageFormat::Png).unwrap();
        let photo = format!(
            "data:image/png;base64,{}",
            base64::engine::general_purpose::STANDARD.encode(bytes.into_inner())
        );
        let (guide, _) = probe_image(61).unwrap();
        let (target, _) = probe_image(62).unwrap();
        let (config, server) = test_endpoint(2, |index, _| {
            let answer = if index == 0 {
                json!({"subject":"model","category":"part","message":"","regions":[{
                    "name":"White panel","kind":"part","color":"#F5F1EE","partIds":[1],
                    "evidence":{"image":1,"point":[0.5,0.5]},"contour":[],"anchor":null
                }]})
            } else {
                json!({
                    "match":true,"verifiedName":"黑色面罩","referencePoint":[0.5,0.5],
                    "alternatePoints":[[0.58,0.55],[0.7,0.55]]
                })
            };
            ("200 OK", completion(&answer.to_string()))
        });
        let result = tokio::runtime::Runtime::new()
            .unwrap()
            .block_on(super::super::vision_semantic::analyze_semantic_reference(
                config,
                vec![VisionReference { data_url: photo, view: ReferenceView::Oblique }],
                target, vec![1], "zh".into(), String::new(), Some(guide), Some(true), Some(vec![1]),
            ))
            .unwrap();
        server.join().unwrap();
        if has_dark_base {
            assert_eq!(result["regions"][0]["color"], "#272422");
            assert_eq!(result["regions"][0]["evidence"]["point"], json!([0.7, 0.55]));
        } else {
            assert_eq!(result["regions"], json!([]));
        }
    }
}

#[test]
fn authored_layout_rejects_a_proposal_for_the_neighboring_part() {
    let white = image::DynamicImage::ImageRgb8(image::RgbImage::from_fn(30, 30, |x, _| {
        if x < 15 {
            image::Rgb([25, 25, 25])
        } else {
            image::Rgb([250, 250, 250])
        }
    }));
    let mut bytes = std::io::Cursor::new(Vec::new());
    white.write_to(&mut bytes, image::ImageFormat::Png).unwrap();
    let photo = format!(
        "data:image/png;base64,{}",
        base64::Engine::encode(
            &base64::engine::general_purpose::STANDARD,
            bytes.into_inner()
        )
    );
    let (target, _) = probe_image(74).unwrap();
    let (config, server) = test_endpoint(2, |index, content| {
        let reply = match index {
            0 => json!({
                "subject":"Assembled model","category":"object","message":"",
                "regions":[{
                    "name":"Black front mask","kind":"part","color":"#191919","partIds":[1],
                    "evidence":{"image":1,"point":[0.4,0.4]},"contour":[],"anchor":null
                }]
            }),
            _ => {
                let prompt = content[0]["text"].as_str().unwrap();
                assert!(prompt.contains("independently identify"));
                assert!(!prompt.contains("Black front mask"));
                json!({"match":true,"verifiedName":"White shell","referencePoint":[0.6,0.5],"alternatePoints":[]})
            }
        };
        ("200 OK", completion(&reply.to_string()))
    });
    let result = tokio::runtime::Runtime::new()
        .unwrap()
        .block_on(super::super::vision_semantic::analyze_semantic_reference(
            config,
            vec![VisionReference {
                data_url: photo,
                view: ReferenceView::Front,
            }],
            target,
            vec![1],
            "en".into(),
            String::new(),
            None,
            Some(true),
            None,
        ))
        .unwrap();
    assert_eq!(result["regions"], json!([]));
    assert_eq!(result["rejected"], 1);
    server.join().unwrap();
}

#[cfg(windows)]
#[path = "vision_windows_tests.rs"]
mod windows;

#[path = "vision_transport_tests.rs"]
mod transport;
