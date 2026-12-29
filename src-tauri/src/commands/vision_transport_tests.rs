use super::*;

#[test]
fn messages_protocol_reads_png_and_jpeg_without_chat_fields() {
    let (mut config, server) = test_protocol("anthropic", "deepseek-flash", 2, |n, request| {
        assert_eq!(request["max_tokens"], 8192);
        assert_eq!(request["stream"], false);
        for key in ["thinking", "tools", "apiKey", "requestId"] {
            assert!(request.get(key).is_none());
        }
        let content = request["messages"][0]["content"].as_array().unwrap();
        assert_eq!(content[0]["type"], "image");
        assert_eq!(content[0]["source"]["type"], "base64");
        assert_eq!(content[0]["source"]["media_type"], "image/png");
        let png = content[0]["source"]["data"].as_str().unwrap();
        assert!(!png.starts_with("data:"));
        let answer = if n == 0 {
            assert_eq!(content.len(), 2);
            read_tiles(&format!("data:image/png;base64,{png}"))
        } else {
            assert_eq!(content.len(), 3);
            assert_eq!(content[1]["source"]["media_type"], "image/jpeg");
            let data = content[1]["source"]["data"].as_str().unwrap();
            let jpeg = base64::engine::general_purpose::STANDARD
                .decode(data)
                .unwrap();
            assert_eq!(
                image::guess_format(&jpeg).unwrap(),
                image::ImageFormat::Jpeg
            );
            assert_eq!(content[2]["type"], "text");
            assert!(content[2]["text"]
                .as_str()
                .unwrap()
                .contains("test question"));
            "part".to_string()
        };
        (
            "200 OK",
            json!({"stop_reason":"end_turn","content":[
                {"type":"thinking","thinking":"unrelated"},
                {"type":"text","text":answer},{"type":"text","text":if n==0{""}else{" two"}}
            ]})
            .to_string(),
        )
    });
    config.request_id = Some("messages-test".into());
    let (png, _) = probe_image(13).unwrap();
    let mut bytes = Cursor::new(Vec::new());
    image::RgbImage::new(4, 4)
        .write_to(&mut bytes, image::ImageFormat::Jpeg)
        .unwrap();
    let jpeg = format!(
        "data:image/jpeg;base64,{}",
        base64::engine::general_purpose::STANDARD.encode(bytes.into_inner())
    );
    tokio::runtime::Runtime::new().unwrap().block_on(async {
        assert!(probe_reference_vision(config.clone()).await.unwrap());
        config.endpoint.push_str("/messages/");
        assert_eq!(
            complete_semantic(&config, "test question", &[&png, &jpeg])
                .await
                .unwrap(),
            "part two"
        );
    });
    server.join().unwrap();
}

#[test]
fn refuses_incomplete_tool_or_error_payloads_without_echoing_provider_data() {
    let (mut config, server) = test_protocol("anthropic", "sonnet", 5, |n, _| {
        if n == 4 {
            return ("401 Unauthorized", "private body".to_owned());
        }
        (
            "200 OK",
            json!({"stop_reason":(["refusal","tool_use","max_tokens","pause_turn"][n]),
            "content":[{"type":"text","text":"private body"}]})
            .to_string(),
        )
    });
    tokio::runtime::Runtime::new().unwrap().block_on(async {
        for n in 0..5 {
            let err = complete(&config, "test", &[]).await.unwrap_err();
            assert!(!err.contains("private"));
            assert!(!err.contains("sample-test-key"));
            if n == 4 {
                assert!(err.contains("401"))
            }
        }
        config.api_key.clear();
        assert!(complete(&config, "test", &[])
            .await
            .unwrap_err()
            .contains("API key"));
        config.provider_type = "not-configured".into();
        assert!(complete(&config, "test", &[])
            .await
            .unwrap_err()
            .contains("protocol"));
    });
    server.join().unwrap();
}

#[test]
fn stop_cancels_body_while_a_peer_completes_and_late_calls_stay_stopped() {
    let (mut peer, peer_server) = test_endpoint(1, |_, _| ("200 OK", completion("ready")));
    peer.request_id = Some("live-peer".into());
    let mut stopped = peer.clone();
    stopped.request_id = Some("stop-body".into());
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    stopped.endpoint = format!("http://{}/v1", listener.local_addr().unwrap());
    let (tx, rx) = tokio::sync::oneshot::channel();
    let server = std::thread::spawn(move || {
        let (mut stream, _) = listener.accept().unwrap();
        stream
            .set_read_timeout(Some(Duration::from_secs(6)))
            .unwrap();
        let mut reader = BufReader::new(&stream);
        let mut header = String::new();
        while !header.ends_with("\r\n\r\n") {
            assert!(reader.read_line(&mut header).unwrap() > 0);
        }
        let n = header
            .to_lowercase()
            .lines()
            .find_map(|line| {
                line.strip_prefix("content-length: ")
                    .map(|s| s.parse::<usize>().unwrap())
            })
            .unwrap();
        reader.read_exact(&mut vec![0; n]).unwrap();
        write!(
            stream,
            "HTTP/1.1 200 OK\r\nContent-Length: 5000\r\nConnection: close\r\n\r\n{{"
        )
        .unwrap();
        tx.send(()).unwrap();
        let mut buf = [0; 1];
        match stream.read(&mut buf) {
            Ok(0) => {}
            Err(e) if e.kind() == std::io::ErrorKind::ConnectionReset => {}
            _ => panic!("HTTP body remained open after stopping"),
        }
    });
    tokio::runtime::Runtime::new().unwrap().block_on(async {
        let cfg = stopped.clone();
        let pending = tokio::spawn(async move { complete(&cfg, "test", &[]).await });
        tokio::time::timeout(Duration::from_secs(5), rx)
            .await
            .unwrap()
            .unwrap();
        cancel_reference_vision("stop-body".into()).await.unwrap();
        assert_eq!(complete(&peer, "peer", &[]).await.unwrap(), "ready");
        let err = tokio::time::timeout(Duration::from_secs(3), pending)
            .await
            .unwrap()
            .unwrap()
            .unwrap_err();
        assert_eq!(err, "Vision request cancelled.");
        assert_eq!(complete(&stopped, "later", &[]).await.unwrap_err(), err);
        for invalid in ["", "a b", &"a".repeat(65)] {
            assert!(cancel_reference_vision(invalid.to_owned()).await.is_err());
        }
    });
    server.join().unwrap();
    peer_server.join().unwrap();
}

#[test]
fn probe_separates_edge_tiles_from_the_background_and_keeps_the_order() {
    for seed in [1, 6, 9, 21] {
        let (uri, expected) = probe_image(seed).unwrap();
        assert_eq!(read_tiles(&uri), expected);
        let bytes = base64::engine::general_purpose::STANDARD
            .decode(uri.split_once(',').unwrap().1)
            .unwrap();
        let rgb = image::load_from_memory(&bytes).unwrap().to_rgb8();
        for x in [0, 63, 64, 127, 128, 191, 192, 255] {
            assert_eq!(rgb.get_pixel(x, 32).0, [128; 3]);
        }
    }
}

#[test]
#[ignore = "Live user-selected Codex CLI, sends four generated colour probes"]
fn live_astra_cli_reads_generated_tiles() {
    let config = VisionConfig {
        request_id: Some("live-generated-tiles".into()),
        provider_type: "astra".into(),
        endpoint: String::new(),
        model: "gpt-6.3-astra".into(),
        api_key: String::new(),
        command: None,
        allow_plain_http: false,
    };
    let result = tokio::runtime::Runtime::new().unwrap().block_on(async {
        let mut matched = Vec::new();
        // Includes white and black tiles at both outer edges, plus a non-white control.
        for seed in [1, 6, 9, 21] {
            matched.push(probe_tiles(&config, seed).await.unwrap());
        }
        matched
    });
    assert_eq!(result, vec![true; 4]);
}
