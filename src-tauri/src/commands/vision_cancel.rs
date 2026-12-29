//! Cancellation belongs to the user action, including its later review calls.
use std::collections::HashMap;
use std::future::Future;
use std::sync::{LazyLock, Mutex};
use std::time::{Duration, Instant};

static CANCELLED: LazyLock<Mutex<HashMap<String, Instant>>> =
    LazyLock::new(|| Mutex::new(HashMap::new()));
// Covers all stages of a review, including a stop that beats the first IPC call.
const RETAIN: Duration = Duration::from_secs(30 * 60);

fn validate(id: &str) -> Result<(), String> {
    if id.is_empty() || id.len() > 64 || !id.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')
    {
        return Err("Invalid vision request ID.".into());
    }
    Ok(())
}

pub(super) fn cancel(id: String) -> Result<(), String> {
    validate(&id)?;
    let mut stops = CANCELLED
        .lock()
        .map_err(|_| "Cannot stop vision request.")?;
    stops.retain(|_, time| time.elapsed() < RETAIN);
    stops.insert(id, Instant::now());
    Ok(())
}

pub(super) fn check(id: Option<&str>) -> Result<(), String> {
    // Older callers have no cancellation handle. They never share a default ID.
    if let Some(id) = id {
        validate(id)?;
        let stops = CANCELLED
            .lock()
            .map_err(|_| "Cannot check vision request.")?;
        if stops.get(id).is_some_and(|t| t.elapsed() < RETAIN) {
            return Err("Vision request cancelled.".into());
        }
    }
    Ok(())
}

pub(super) async fn run<T>(
    id: Option<&str>,
    task: impl Future<Output = Result<T, String>>,
) -> Result<T, String> {
    if id.is_none() {
        return task.await;
    }
    let mut pending = std::pin::pin!(task);
    loop {
        check(id)?;
        // Poll the same future. Dropping it on cancellation also stops the HTTP body read.
        if let Ok(result) = tokio::time::timeout(Duration::from_millis(75), pending.as_mut()).await
        {
            check(id)?;
            return result;
        }
    }
}
