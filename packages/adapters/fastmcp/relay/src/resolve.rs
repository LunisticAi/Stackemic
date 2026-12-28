//! Calls the short-lived Python resolver and parses its one-line JSON result.

use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use serde_json::Value;

use crate::Options;

const INVALID_RESULT: &str = "Application runtime resolver returned an invalid result.";

#[derive(Clone, Debug, PartialEq)]
pub struct Target {
    pub url: String,
    pub runtime_id: String,
    pub artifact_identity: String,
    pub request_timeout_seconds: f64,
    pub headers: Vec<(String, String)>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Resolution {
    pub server: String,
    pub auth_contract: String,
    pub target: Target,
    pub context: Value,
}

/// Resolve the target for the first time. The resolver reads the credential context itself.
/// It writes the target to `save` for the next relay.
pub fn initial(options: &Options, save: Option<&Path>) -> Result<Resolution, String> {
    let mut command = base_command(options)?;
    if let Some(path) = save {
        command.arg("--save-target").arg(path);
    }
    if let Some(server) = &options.server {
        command.arg("--server").arg(server);
    }
    command.stdin(Stdio::null());
    run(command, None)
}

/// Resolve again after the runtime refused the cached target. The relay sends the stored context.
pub fn refresh(
    options: &Options,
    server: &str,
    auth_contract: &str,
    context: &Value,
) -> Result<Resolution, String> {
    let mut command = base_command(options)?;
    command
        .arg("--server")
        .arg(server)
        .arg("--expect-auth-contract")
        .arg(auth_contract)
        .arg("--context-stdin")
        .stdin(Stdio::piped());
    let payload = serde_json::to_vec(context).map_err(|_| INVALID_RESULT.to_string())?;
    run(command, Some(payload))
}

/// The interpreter of the environment. After an upgrade that removed it, the interpreter
/// beside the program that the launcher path leads to now.
fn interpreter(options: &Options) -> Result<PathBuf, String> {
    if options.python.is_file() {
        return Ok(options.python.clone());
    }
    options
        .launcher
        .as_ref()
        .and_then(|launcher| launcher.canonicalize().ok())
        .and_then(|program| Some(program.parent()?.join(options.python.file_name()?)))
        .filter(|python| python.is_file())
        .ok_or_else(|| {
            format!(
                "The Python environment of this MCP server was removed: '{}' does not exist. \
                 Restart the MCP client.",
                options.python.display()
            )
        })
}

fn base_command(options: &Options) -> Result<Command, String> {
    let mut command = Command::new(interpreter(options)?);
    command
        // The folder of the MCP client must not add or hide installed packages.
        .arg("-P")
        .arg("-m")
        .arg(&options.resolver_module)
        .arg("--app")
        .arg(&options.app);
    command.stdout(Stdio::piped()).stderr(Stdio::inherit());
    Ok(command)
}

fn run(mut command: Command, stdin_payload: Option<Vec<u8>>) -> Result<Resolution, String> {
    let mut child = command.spawn().map_err(|error| {
        format!(
            "Could not start the application runtime resolver: {:?}",
            error.kind()
        )
    })?;
    if let Some(mut stdin) = child.stdin.take() {
        if let Some(payload) = stdin_payload {
            // A resolver that exits early closes the pipe; its stdout still explains why.
            let _ = stdin.write_all(&payload);
        }
        drop(stdin);
    }
    let output = child.wait_with_output().map_err(|error| {
        format!(
            "Could not read the application runtime resolver: {:?}",
            error.kind()
        )
    })?;
    parse_output(&String::from_utf8_lossy(&output.stdout))
}

pub fn parse_output(stdout: &str) -> Result<Resolution, String> {
    let line = stdout
        .lines()
        .rev()
        .find(|line| !line.trim().is_empty())
        .ok_or_else(|| INVALID_RESULT.to_string())?;
    let value: Value = serde_json::from_str(line).map_err(|_| INVALID_RESULT.to_string())?;
    let object = value
        .as_object()
        .ok_or_else(|| INVALID_RESULT.to_string())?;
    if object.get("version").and_then(Value::as_i64) != Some(1) {
        return Err(INVALID_RESULT.to_string());
    }
    if let Some(error) = object.get("error") {
        return Err(error.as_str().unwrap_or(INVALID_RESULT).to_string());
    }
    parse_resolution(object).ok_or_else(|| INVALID_RESULT.to_string())
}

fn parse_resolution(object: &serde_json::Map<String, Value>) -> Option<Resolution> {
    let text = |map: &serde_json::Map<String, Value>, key: &str| -> Option<String> {
        map.get(key)?.as_str().map(str::to_string)
    };
    let target = object.get("target")?.as_object()?;
    let headers = target
        .get("headers")?
        .as_object()?
        .iter()
        .map(|(name, value)| Some((name.clone(), value.as_str()?.to_string())))
        .collect::<Option<Vec<_>>>()?;
    let context = object.get("context")?;
    if !context.is_object() {
        return None;
    }
    Some(Resolution {
        server: text(object, "server")?,
        auth_contract: text(object, "auth_contract")?,
        target: Target {
            url: text(target, "url")?,
            runtime_id: text(target, "runtime_id")?,
            artifact_identity: text(target, "artifact_identity")?,
            request_timeout_seconds: target.get("request_timeout_seconds")?.as_f64()?,
            headers,
        },
        context: context.clone(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    const SUCCESS: &str = r#"{"version":1,"server":"users","auth_contract":"application-context","target":{"url":"http://127.0.0.1:1/_stackemic/runtime/mcp/users","runtime_id":"r","artifact_identity":"a","request_timeout_seconds":30.0,"headers":{"x-stackemic-runtime-token":"t"}},"context":{"headers":{"authorization":"Bearer x"}}}"#;

    #[test]
    fn parses_a_success_line() {
        let resolution = parse_output(SUCCESS).unwrap();
        assert_eq!(resolution.server, "users");
        assert_eq!(resolution.auth_contract, "application-context");
        assert_eq!(resolution.target.runtime_id, "r");
        assert_eq!(resolution.target.request_timeout_seconds, 30.0);
        assert_eq!(
            resolution.target.headers,
            vec![("x-stackemic-runtime-token".to_string(), "t".to_string())]
        );
        assert_eq!(resolution.context["headers"]["authorization"], "Bearer x");
    }

    #[test]
    fn parses_an_error_line() {
        let error = parse_output(r#"{"version":1,"error":"runtime gone"}"#).unwrap_err();
        assert_eq!(error, "runtime gone");
    }

    #[test]
    fn rejects_an_unknown_version() {
        let error = parse_output(&SUCCESS.replace("\"version\":1", "\"version\":2")).unwrap_err();
        assert_eq!(error, INVALID_RESULT);
    }

    #[test]
    fn takes_the_last_non_empty_line() {
        let output = format!("noise\n{SUCCESS}\n\n");
        assert_eq!(parse_output(&output).unwrap().server, "users");
    }

    #[test]
    fn rejects_empty_output_and_missing_fields() {
        assert_eq!(parse_output("").unwrap_err(), INVALID_RESULT);
        assert_eq!(parse_output("[]").unwrap_err(), INVALID_RESULT);
        assert_eq!(
            parse_output(r#"{"version":1}"#).unwrap_err(),
            INVALID_RESULT
        );
    }

    #[test]
    fn reports_a_missing_interpreter() {
        let options = Options {
            app: "app".into(),
            server: None,
            python: "/nonexistent/python".into(),
            launcher: Some("/nonexistent/app-mcp".into()),
            resolver_module: "m".into(),
        };
        let error = initial(&options, None).unwrap_err();
        assert!(error.contains("'/nonexistent/python' does not exist"));
    }
}
