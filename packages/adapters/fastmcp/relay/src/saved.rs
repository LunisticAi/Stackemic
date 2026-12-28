//! The saved runtime target: a connection to a running runtime without a Python process.
//!
//! The resolver writes the file after a successful resolution. It names every path that
//! decides the result, with its `stat` state. The relay uses the target only while each state is
//! the same and the runtime confirms its identity. Every other case returns `None`, and the
//! resolver runs.

use std::collections::BTreeMap;
use std::ffi::{OsStr, OsString};
use std::fs;
use std::hash::{DefaultHasher, Hash, Hasher};
use std::path::{Path, PathBuf};
use std::time::Duration;

use serde_json::{Map, Value, json};

use crate::Options;
use crate::http::Http;
use crate::resolve::{Resolution, Target};

const VERSION: i64 = 1;
const READY_PATH: &str = "/_stackemic/runtime/ready";
const READY_TIMEOUT: Duration = Duration::from_secs(5);
const ISOLATED_ROOT: &str = "STACKEMIC_ISOLATED_RUNTIME_ROOT";
const CONTEXT_DESCRIPTOR: &str = "STACKEMIC_APPLICATION_CONTEXT_FD";

/// Where the target of this command is saved. `None` when this session cannot use one.
pub fn location(options: &Options) -> Option<PathBuf> {
    let environment: BTreeMap<OsString, OsString> = std::env::vars_os().collect();
    let working_directory = std::env::current_dir().ok()?;
    location_in(options, &environment, &working_directory)
}

fn location_in(
    options: &Options,
    environment: &BTreeMap<OsString, OsString>,
    working_directory: &Path,
) -> Option<PathBuf> {
    // The states need the inode data of a Unix file system.
    if !cfg!(unix) {
        return None;
    }
    let value = |name: &str| {
        environment
            .get(OsStr::new(name))
            .filter(|found| !found.is_empty())
    };
    if value(CONTEXT_DESCRIPTOR).is_some() {
        return None;
    }
    let cache = match value(ISOLATED_ROOT) {
        Some(root) => PathBuf::from(root),
        None if cfg!(target_os = "macos") => {
            Path::new(value("HOME")?).join("Library/Caches/stackemic")
        }
        None => Path::new(value("HOME")?).join(".cache/stackemic"),
    };
    let key = [0u8, 1].map(|half| {
        let mut hasher = DefaultHasher::new();
        half.hash(&mut hasher);
        (&options.app, &options.server, &options.python).hash(&mut hasher);
        for (name, setting) in environment {
            let text = name.to_string_lossy();
            // These settings select the runtime, the context, and the installed packages.
            if text.starts_with("STACKEMIC_") || text.starts_with("PYTHON") {
                (name, setting).hash(&mut hasher);
            }
        }
        if value("PYTHONPATH").is_some() {
            working_directory.hash(&mut hasher);
        }
        format!("{:016x}", hasher.finish())
    });
    Some(
        cache
            .join("mcp-targets")
            .join(format!("{}.json", key.concat())),
    )
}

/// Return the saved resolution when it is still correct and its runtime is ready.
pub fn load(path: &Path, http: &Http) -> Option<Resolution> {
    let saved = read_object(path)?;
    if saved.get("version")?.as_i64()? != VERSION || !states_match(saved.get("states")?) {
        return None;
    }
    let text = |key: &str| saved.get(key)?.as_str().map(str::to_string);
    let service = read_object(Path::new(&text("service_file")?))?;
    let runtime_id = text("runtime_id")?;
    if service.get("runtime_id")?.as_str()? != runtime_id {
        return None;
    }
    let base_url = service.get("url")?.as_str()?.trim_end_matches('/');
    let token = service.get("token")?.as_str()?;
    let context = match saved.get("context_file")? {
        Value::Null => json!({"headers": {}}),
        file => context(&read_object(Path::new(file.as_str()?))?)?,
    };
    let auth_contract = text("auth_contract")?;
    let mut headers = Vec::new();
    if auth_contract == "application-context" {
        headers.extend(text_entries(context.get("headers")?)?);
    }
    if let Some(request_id) = context.get("request_id") {
        headers.push(("x-request-id".to_string(), request_id.as_str()?.to_string()));
    }
    headers.push((text("workspace_header")?, workspace()?));
    headers.push((text("token_header")?, token.to_string()));
    headers.extend(text_entries(saved.get("headers")?)?);
    if !is_ready(http, base_url, token, &runtime_id) {
        return None;
    }
    Some(Resolution {
        server: text("server")?,
        auth_contract,
        target: Target {
            url: format!("{base_url}{}", text("endpoint_path")?),
            runtime_id,
            artifact_identity: text("artifact_identity")?,
            request_timeout_seconds: saved.get("request_timeout_seconds")?.as_f64()?,
            headers,
        },
        context,
    })
}

fn read_object(path: &Path) -> Option<Map<String, Value>> {
    match serde_json::from_slice(&fs::read(path).ok()?).ok()? {
        Value::Object(object) => Some(object),
        _ => None,
    }
}

fn text_entries(value: &Value) -> Option<Vec<(String, String)>> {
    value
        .as_object()?
        .iter()
        .map(|(name, item)| Some((name.clone(), item.as_str()?.to_string())))
        .collect()
}

/// Normalize the context as the resolver does. The resolver validated this state of the file.
fn context(raw: &Map<String, Value>) -> Option<Value> {
    let headers = match raw.get("headers") {
        None => Map::new(),
        Some(headers) => text_entries(headers)?
            .into_iter()
            .map(|(name, value)| (name.trim().to_ascii_lowercase(), Value::String(value)))
            .collect(),
    };
    let mut context = json!({"headers": headers});
    if let Some(request_id) = raw.get("request_id").filter(|value| !value.is_null()) {
        context["request_id"] = json!(request_id.as_str()?.trim());
    }
    Some(context)
}

fn workspace() -> Option<String> {
    let folder = fs::canonicalize(std::env::current_dir().ok()?).ok()?;
    folder.to_str().map(str::to_string)
}

fn is_ready(http: &Http, base_url: &str, token: &str, runtime_id: &str) -> bool {
    let headers = [("authorization".to_string(), format!("Bearer {token}"))];
    let Ok(response) = http.get(&format!("{base_url}{READY_PATH}"), &headers, READY_TIMEOUT) else {
        return false;
    };
    if response.status != 200 {
        return false;
    }
    let Ok(body) = response.read_all() else {
        return false;
    };
    serde_json::from_slice::<Value>(&body).is_ok_and(|ready| {
        ready["status"] == "ready"
            && ready["runtime_id"] == runtime_id
            && ready["schema_attestation"]["verified"] == true
    })
}

fn states_match(states: &Value) -> bool {
    states.as_object().is_some_and(|states| {
        !states.is_empty()
            && states
                .iter()
                .all(|(path, state)| path_state(Path::new(path)).as_deref() == state.as_str())
    })
}

/// The state format of `installation_state.path_state` in the Python package.
#[cfg(unix)]
fn path_state(path: &Path) -> Option<String> {
    use std::io::ErrorKind;
    use std::os::unix::fs::MetadataExt;

    match fs::metadata(path) {
        Ok(found) => Some(format!(
            "{}:{}:{}:{}:{}",
            found.dev(),
            found.ino(),
            found.mode(),
            found.size(),
            i128::from(found.mtime()) * 1_000_000_000 + i128::from(found.mtime_nsec()),
        )),
        Err(error) if matches!(error.kind(), ErrorKind::NotFound | ErrorKind::NotADirectory) => {
            Some("missing".to_string())
        }
        Err(_) => None,
    }
}

#[cfg(not(unix))]
fn path_state(_path: &Path) -> Option<String> {
    None
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;

    fn options(app: &str, server: Option<&str>) -> Options {
        Options {
            app: app.to_string(),
            server: server.map(str::to_string),
            python: PathBuf::from("/env/bin/python"),
            launcher: None,
            resolver_module: "resolver".to_string(),
        }
    }

    fn environment(entries: &[(&str, &str)]) -> BTreeMap<OsString, OsString> {
        entries
            .iter()
            .map(|(name, value)| (OsString::from(name), OsString::from(value)))
            .collect()
    }

    fn located(options: &Options, entries: &[(&str, &str)], folder: &str) -> Option<PathBuf> {
        location_in(options, &environment(entries), Path::new(folder))
    }

    #[test]
    fn location_is_stable_and_depends_on_what_selects_the_target() {
        let home = ("HOME", "/home/me");
        let first = located(&options("shop", None), &[home], "/a").unwrap();
        assert_eq!(
            located(&options("shop", None), &[home], "/b").unwrap(),
            first
        );
        assert_eq!(
            located(&options("shop", None), &[home, ("TERM", "xterm")], "/a").unwrap(),
            first
        );
        for other in [
            located(&options("blog", None), &[home], "/a"),
            located(&options("shop", Some("admin")), &[home], "/a"),
            located(
                &options("shop", None),
                &[home, ("STACKEMIC_RUNTIME_PROFILE", "dev")],
                "/a",
            ),
        ] {
            assert_ne!(other.unwrap(), first);
        }
    }

    #[test]
    fn a_relative_python_path_binds_the_target_to_its_folder() {
        let entries = [("HOME", "/home/me"), ("PYTHONPATH", ".")];
        assert_ne!(
            located(&options("shop", None), &entries, "/a"),
            located(&options("shop", None), &entries, "/b")
        );
    }

    #[test]
    fn location_uses_the_isolated_root_and_refuses_a_descriptor_context() {
        let isolated = located(
            &options("shop", None),
            &[(ISOLATED_ROOT, "/isolated")],
            "/a",
        );
        assert!(isolated.unwrap().starts_with("/isolated/mcp-targets"));
        assert_eq!(located(&options("shop", None), &[], "/a"), None);
        let descriptor = [("HOME", "/home/me"), (CONTEXT_DESCRIPTOR, "3")];
        assert_eq!(located(&options("shop", None), &descriptor, "/a"), None);
    }

    #[test]
    fn states_need_every_path_unchanged() {
        let present = path_state(Path::new("/")).unwrap();
        assert!(states_match(
            &json!({"/": present, "/no/such/path": "missing"})
        ));
        assert!(!states_match(&json!({"/": "missing"})));
        assert!(!states_match(&json!({"/no/such/path": present})));
        assert!(!states_match(&json!({})));
    }

    #[test]
    fn context_headers_are_normalized() {
        let raw = json!({"headers": {" Authorization ": "Bearer a"}, "request_id": " r1 "});
        assert_eq!(
            context(raw.as_object().unwrap()).unwrap(),
            json!({"headers": {"authorization": "Bearer a"}, "request_id": "r1"})
        );
        assert_eq!(context(&Map::new()).unwrap(), json!({"headers": {}}));
    }
}
