use super::VisionCredential;
use windows_sys::Win32::{
    Foundation::{GetLastError, ERROR_NOT_FOUND},
    Security::Credentials::{
        CredDeleteW, CredFree, CredReadW, CredWriteW, CREDENTIALW, CRED_MAX_CREDENTIAL_BLOB_SIZE,
        CRED_PERSIST_LOCAL_MACHINE, CRED_TYPE_GENERIC,
    },
};

fn target(service: &str, account: &str) -> Vec<u16> {
    // Windows compares targets case-insensitively. URL paths and provider IDs can differ by case.
    let encoded: String = account.bytes().map(|b| format!("{b:02x}")).collect();
    format!("{service}:{encoded}")
        .encode_utf16()
        .chain([0])
        .collect()
}

pub(super) fn load(service: &str, account: &str) -> Result<Option<VisionCredential>, String> {
    let name = target(service, account);
    let mut raw = std::ptr::null_mut();
    // SAFETY: name is NUL-terminated. On success the blob belongs to raw until CredFree.
    unsafe {
        if CredReadW(name.as_ptr(), CRED_TYPE_GENERIC, 0, &mut raw) == 0 {
            return if GetLastError() == ERROR_NOT_FOUND {
                Ok(None)
            } else {
                Err("Could not access Windows Credential Manager.".into())
            };
        }
        let blob = (*raw).CredentialBlob;
        let size = (*raw).CredentialBlobSize;
        let saved = if !blob.is_null() && (1..=CRED_MAX_CREDENTIAL_BLOB_SIZE).contains(&size) {
            serde_json::from_slice(std::slice::from_raw_parts(blob, size as usize)).ok()
        } else {
            None
        };
        CredFree(raw.cast());
        saved
            .map(Some)
            .ok_or_else(|| "Could not read the saved vision credential.".into())
    }
}

pub(super) fn save(
    service: &str,
    account: &str,
    credential: VisionCredential,
) -> Result<(), String> {
    let mut name = target(service, account);
    if credential.api_key.is_empty() && credential.verified_model.is_none() {
        // SAFETY: name is NUL-terminated and lives through the call.
        if unsafe {
            CredDeleteW(name.as_ptr(), CRED_TYPE_GENERIC, 0) == 0
                && GetLastError() != ERROR_NOT_FOUND
        } {
            return Err("Could not remove the saved vision credential.".into());
        }
        return Ok(());
    }
    let mut bytes = serde_json::to_vec(&credential)
        .map_err(|_| "Could not encode the vision credential.".to_owned())?;
    if bytes.len() > CRED_MAX_CREDENTIAL_BLOB_SIZE as usize {
        return Err("Vision credential exceeds the Windows Credential Manager size limit.".into());
    }
    let entry = CREDENTIALW {
        Type: CRED_TYPE_GENERIC,
        TargetName: name.as_mut_ptr(),
        CredentialBlobSize: bytes.len() as u32,
        CredentialBlob: bytes.as_mut_ptr(),
        Persist: CRED_PERSIST_LOCAL_MACHINE,
        ..Default::default()
    };
    // SAFETY: name and bytes are live for the synchronous call. The size was checked above.
    if unsafe { CredWriteW(&entry, 0) } == 0 {
        return Err("Could not save the vision credential in Windows Credential Manager.".into());
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn credential(key: &str) -> VisionCredential {
        VisionCredential {
            api_key: key.into(),
            verified_model: (!key.is_empty()).then(|| "模型".into()),
        }
    }

    #[test]
    fn windows_credential_roundtrip_and_failed_replacement() {
        let dir = tempfile::tempdir().unwrap();
        let service = format!(
            "cym.test.{}",
            dir.path().file_name().unwrap().to_string_lossy()
        );
        let account = "test|https://example.invalid/Case";
        assert!(load(&service, account).unwrap().is_none());
        save(&service, account, credential("fixture")).unwrap();
        let saved = load(&service, account);
        let other = load(&service, &account.to_lowercase());
        let replacement = save(&service, account, credential("replacement"));
        let failed = save(
            &service,
            account,
            credential(&"x".repeat(CRED_MAX_CREDENTIAL_BLOB_SIZE as usize)),
        );
        let retained = load(&service, account);
        save(&service, account, credential("")).unwrap();
        save(&service, account, credential("")).unwrap();
        assert!(load(&service, account).unwrap().is_none());
        assert_eq!(
            saved.unwrap().unwrap().verified_model.as_deref(),
            Some("模型")
        );
        assert!(other.unwrap().is_none());
        replacement.unwrap();
        assert!(failed.is_err());
        assert_eq!(retained.unwrap().unwrap().api_key, "replacement");
    }
}
