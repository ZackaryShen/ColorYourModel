use super::*;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::TcpListener;

fn test_endpoint(
    count: usize,
    reply: impl Fn(usize, &Value) -> (&'static str, String) + Send + 'static,
) -> (VisionConfig, std::thread::JoinHandle<()>) {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let config = VisionConfig {
        endpoint: format!("http://{}/test/v1", listener.local_addr().unwrap()),
        model: "local-test".into(),
        api_key: "sample-test-key".into(),
        allow_plain_http: false,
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
            assert!(headers.starts_with("POST /test/v1/chat/completions "));
            let length: usize = headers
                .lines()
                .filter_map(|line| line.split_once(':'))
                .find(|(key, _)| key.eq_ignore_ascii_case("content-length"))
                .unwrap()
                .1
                .trim()
                .parse()
                .unwrap();
            assert!(headers
                .to_ascii_lowercase()
                .contains("authorization: bearer sample-test-key"));
            let mut body = vec![0; length];
            reader.read_exact(&mut body).unwrap();
            let request: Value = serde_json::from_slice(&body).unwrap();
            assert_eq!(request["model"], "local-test");
            let (status, body) = reply(i, &request["messages"][0]["content"]);
            write!(stream,"HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",body.len()).unwrap();
        }
    });
    (config, server)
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
            "name":"黄色盒盖", "kind":"part", "color":"#E9B530",
            "evidence":{"image":1,"point":[0.48,0.25]},
            "partIds":[2], "contour":[], "anchor":null
        });
        let outline = json!({
            "name":"黑色面罩", "kind":"material", "color":"#1A1A1A",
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
            json!({"match":true,"referencePoint":[0.75,0.5],"alternatePoints":[[0.25,0.5]]}),
            Some([0.25, 0.5]),
        ),
        (json!({"match":false,"referencePoint":[0.25,0.5]}), None),
        (json!({"match":true,"referencePoint":[0.75,0.5]}), None),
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
        }
        server.join().unwrap();
    }
}
