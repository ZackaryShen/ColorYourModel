use serde::{Deserialize, Serialize};

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct VisionCredential {
    api_key: String,
    verified_model: Option<String>,
}

fn account(provider_id: &str, endpoint: &str) -> Result<String, String> {
    let url = super::vision::provider_url(endpoint, true, provider_id == "anthropic")?;
    if provider_id.is_empty()
        || provider_id.len() > 64
        || !provider_id
            .bytes()
            .enumerate()
            .all(|(index, c)| c.is_ascii_alphanumeric() || (index > 0 && c == b'-'))
        || url.as_str().len() > 2048
    {
        return Err("Invalid vision credential account.".into());
    }
    Ok(format!("{provider_id}|{url}"))
}

#[tauri::command]
pub(crate) async fn load_vision_credential(
    app: tauri::AppHandle,
    provider_id: String,
    endpoint: String,
) -> Result<Option<VisionCredential>, String> {
    let account = account(&provider_id, &endpoint)?;
    let service = format!("{}.vision", app.config().identifier);
    tauri::async_runtime::spawn_blocking(move || {
        #[cfg(target_os = "macos")]
        {
            use security_framework::passwords::get_generic_password;
            const ITEM_NOT_FOUND: i32 = -25300;
            match get_generic_password(&service, &account) {
                Ok(raw) => serde_json::from_slice(&raw)
                    .map(Some)
                    .map_err(|_| "Could not read the saved vision credential.".into()),
                Err(err) if err.code() == ITEM_NOT_FOUND => Ok(None),
                Err(_) => Err("Could not unlock the vision credential in Keychain.".into()),
            }
        }
        #[cfg(windows)]
        {
            windows_store::load(&service, &account)
        }
        #[cfg(not(any(target_os = "macos", windows)))]
        {
            let _ = (service, account);
            Ok(None)
        }
    })
    .await
    .map_err(|_| "Could not access the credential store.".to_owned())?
}

#[tauri::command]
pub(crate) async fn save_vision_credential(
    app: tauri::AppHandle,
    provider_id: String,
    endpoint: String,
    credential: VisionCredential,
) -> Result<(), String> {
    let account = account(&provider_id, &endpoint)?;
    let service = format!("{}.vision", app.config().identifier);
    tauri::async_runtime::spawn_blocking(move || {
        #[cfg(target_os = "macos")]
        {
            use security_framework::passwords::{delete_generic_password, set_generic_password};
            const ITEM_NOT_FOUND: i32 = -25300;
            if credential.api_key.is_empty() && credential.verified_model.is_none() {
                let result = delete_generic_password(&service, &account);
                return match result {
                    Ok(()) => Ok(()),
                    Err(err) if err.code() == ITEM_NOT_FOUND => Ok(()),
                    Err(_) => Err("Could not remove the saved vision credential.".into()),
                };
            }
            let bytes = serde_json::to_vec(&credential)
                .map_err(|_| "Could not encode the vision credential.".to_owned())?;
            set_generic_password(&service, &account, &bytes)
                .map_err(|_| "Could not save the vision credential to Keychain.".into())
        }
        #[cfg(windows)]
        {
            windows_store::save(&service, &account, credential)
        }
        #[cfg(not(any(target_os = "macos", windows)))]
        {
            let _ = (service, account, credential);
            Err("System storage for vision credentials is available on macOS and Windows.".into())
        }
    })
    .await
    .map_err(|_| "Could not access the credential store.".to_owned())?
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn credential_account_is_bound_to_provider_and_endpoint() {
        let account_a = account("custom", "https://example.org/v1").unwrap();
        assert_eq!(
            account_a,
            account("custom", "https://example.org/v1/").unwrap()
        );
        assert_ne!(
            account_a,
            account("openai", "https://example.org/v1").unwrap()
        );
        assert_ne!(
            account_a,
            account("custom", "http://example.org/v1").unwrap()
        );
        assert_ne!(
            account_a,
            account("custom", "https://example.org/v2").unwrap()
        );
        assert!(account("custom", "https://user:abc@example.org/v1").is_err());
        assert!(account("custom-abc", "https://example.org/v1").is_ok());
        assert!(account("-custom", "https://example.org/v1").is_err());
    }
}

#[cfg(windows)]
#[path = "vision_windows_credentials.rs"]
mod windows_store;
