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
