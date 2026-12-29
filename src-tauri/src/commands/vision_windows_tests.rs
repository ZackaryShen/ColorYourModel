use super::*;

// Compile a real .exe so quoting, image files and cancellation exercise CreateProcess.
const MOCK_CLI: &str = r##"
use std::{env, fs, os::windows::fs::OpenOptionsExt, thread, time::Duration};
fn main() {
    let args: Vec<_> = env::args().collect();
    let value = |key: &str| &args[args.iter().position(|arg| arg == key).unwrap() + 1];
    assert!(fs::read(value("-i")).unwrap().starts_with(b"\x89PNG"));
    if std::io::read_to_string(std::io::stdin()).unwrap().contains("WAIT_FOR_CANCEL") {
        let marker = env::current_exe().unwrap().with_extension("running");
        let _lock = fs::OpenOptions::new().write(true).create_new(true).share_mode(0).open(marker).unwrap();
        thread::sleep(Duration::from_secs(30));
    }
    fs::write(value("-o"), r#"{"patches":[],"message":"astra"}"#).unwrap();
    println!("{}", r#"{"type":"turn.completed"}"#);
}
"##;

#[test]
fn windows_astra_reads_image_and_reaps_cancelled_cli() {
    let _lock = ASTRA_TEST_LOCK.lock().unwrap();
    let tmp = tempfile::tempdir().unwrap();
    let src = tmp.path().join("fixture.rs");
    let exe = tmp.path().join("视觉 mock.exe");
    std::fs::write(&src, MOCK_CLI).unwrap();
    assert!(Command::new("rustc")
        .arg(&src)
        .arg("-o")
        .arg(&exe)
        .status()
        .unwrap()
        .success());

    let (image, _) = probe_image(7).unwrap();
    let id = "windows-astra-test".to_owned();
    let config = VisionConfig {
        provider_type: "astra".into(),
        endpoint: String::new(),
        model: "gpt-6.3-astra".into(),
        api_key: String::new(),
        allow_plain_http: false,
        command: Some(exe.to_string_lossy().into_owned()),
        request_id: Some(id.clone()),
    };
    tokio::runtime::Runtime::new().unwrap().block_on(async {
        let reply = complete_astra(&config, "Reply with JSON", &[&image])
            .await
            .unwrap();
        assert!(reply.contains("astra"));
        let child =
            tokio::spawn(
                async move { complete_astra(&config, "WAIT_FOR_CANCEL", &[&image]).await },
            );
        let marker = exe.with_extension("running");
        let deadline = std::time::Instant::now() + Duration::from_secs(10);
        while !marker.exists() && std::time::Instant::now() < deadline && !child.is_finished() {
            tokio::time::sleep(Duration::from_millis(50)).await;
        }
        cancel_reference_vision(id).await.unwrap();
        let result = tokio::time::timeout(Duration::from_secs(10), child)
            .await
            .unwrap()
            .unwrap();
        assert_eq!(result.unwrap_err(), "Vision request cancelled.");
        // File sharing was disabled. Deletion succeeds only after the child released its handle.
        std::fs::remove_file(marker).unwrap();
    });
}
