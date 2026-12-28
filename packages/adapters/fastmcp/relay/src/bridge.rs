//! One stdio MCP session relayed to the application runtime.
//!
//! The relay keeps a cached runtime target. It asks the Python resolver for a new one only
//! when the runtime refuses the cached one: connection refused, HTTP 401, HTTP 409, or HTTP 404
//! for a known session.

use std::io::{self, BufRead, Write};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::thread::{self, JoinHandle};
use std::time::Duration;

use serde_json::{Value, json};

use crate::Options;
use crate::http::{Failure, Http, Response, classify_io};
use crate::jsonrpc::{self, INTERNAL_ERROR, PARSE_ERROR};
use crate::resolve::{self, Resolution, Target};
use crate::sse::{Messages, SseError};

const RESPONSE_GRACE_SECONDS: f64 = 5.0;
const CLOSE_TIMEOUT: Duration = Duration::from_secs(2);
const LISTEN_RETRY_SECONDS: [f64; 4] = [0.5, 1.0, 2.0, 5.0];
const INVALID_MESSAGE: &str = "Application runtime returned an invalid message.";

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner())
}

#[derive(Clone)]
struct Session {
    serial: u64,
    generation: u64,
    target: Target,
    session_id: Option<String>,
    protocol_version: Option<String>,
}

struct State {
    resolution: Resolution,
    generation: u64,
    session: Option<Session>,
    initialize: Option<Value>,
    initialized: Option<Value>,
    replays: u64,
    serials: u64,
}

impl State {
    fn bare_session(&mut self) -> Session {
        self.serials += 1;
        Session {
            serial: self.serials,
            generation: self.generation,
            target: self.resolution.target.clone(),
            session_id: None,
            protocol_version: None,
        }
    }
}

struct Exchange {
    session_id: Option<String>,
    messages: Vec<Value>,
}

enum Opened {
    Result(Value),
    /// The runtime refused the target; resolve again and try once more.
    Retry,
}

pub struct Bridge {
    options: Options,
    http: Http,
    client_name: String,
    server: String,
    auth_contract: String,
    context: Value,
    state: Mutex<State>,
    refresh: Mutex<()>,
    out: Mutex<()>,
    closed: (Mutex<bool>, Condvar),
}

impl Bridge {
    pub fn new(options: Options, http: Http, resolution: Resolution) -> Arc<Self> {
        Arc::new(Self {
            options,
            http,
            client_name: client_name(),
            server: resolution.server.clone(),
            auth_contract: resolution.auth_contract.clone(),
            context: resolution.context.clone(),
            state: Mutex::new(State {
                resolution,
                generation: 0,
                session: None,
                initialize: None,
                initialized: None,
                replays: 0,
                serials: 0,
            }),
            refresh: Mutex::new(()),
            out: Mutex::new(()),
            closed: (Mutex::new(false), Condvar::new()),
        })
    }

    pub fn run(self: &Arc<Self>) -> i32 {
        let mut workers: Vec<JoinHandle<()>> = Vec::new();
        let stdin = io::stdin();
        let mut reader = stdin.lock();
        let mut line = Vec::new();
        loop {
            line.clear();
            match reader.read_until(b'\n', &mut line) {
                Ok(0) | Err(_) => break,
                Ok(_) => {
                    if !line.iter().all(u8::is_ascii_whitespace) {
                        self.dispatch(&line, &mut workers);
                    }
                }
            }
        }
        // The client closed stdin: finish answering requests already forwarded.
        for worker in workers {
            let _ = worker.join();
        }
        *lock(&self.closed.0) = true;
        self.closed.1.notify_all();
        self.close_session();
        0
    }

    // Client messages ---------------------------------------------------------------------

    fn dispatch(self: &Arc<Self>, line: &[u8], workers: &mut Vec<JoinHandle<()>>) {
        let Ok(message) = serde_json::from_slice::<Value>(line) else {
            self.write(&jsonrpc::error_response(
                &Value::Null,
                jsonrpc::error(PARSE_ERROR, "Parse error"),
            ));
            return;
        };
        let method = message.get("method").and_then(Value::as_str);
        if method == Some("initialize") {
            self.forward_initialize(message);
            return;
        }
        if jsonrpc::request_ids(&message).is_empty() {
            // Notifications and responses are answered with 202 at once. Sending them in
            // order keeps `notifications/initialized` ahead of requests.
            if method == Some("notifications/initialized") {
                lock(&self.state).initialized = Some(message.clone());
            }
            self.forward(&message);
            return;
        }
        workers.retain(|worker| !worker.is_finished());
        let bridge = Arc::clone(self);
        workers.push(thread::spawn(move || bridge.forward(&message)));
    }

    fn forward_initialize(self: &Arc<Self>, mut message: Value) {
        if let Some(params) = message.get_mut("params").and_then(Value::as_object_mut)
            && !params.get("clientInfo").is_some_and(Value::is_object)
        {
            params.insert(
                "clientInfo".to_string(),
                json!({"name": self.client_name, "version": "1"}),
            );
        }
        let mut allow_retry = true;
        loop {
            let (seen, outcome) = {
                let mut state = lock(&self.state);
                let seen = state.generation;
                let outcome = self.open_session(&mut state, &message, allow_retry);
                if let Ok(Opened::Result(_)) = outcome {
                    state.initialize = Some(message.clone());
                    state.initialized = None;
                }
                (seen, outcome)
            };
            match outcome {
                Ok(Opened::Result(result)) => {
                    self.write(&result);
                    return;
                }
                Ok(Opened::Retry) => {
                    if let Err(detail) = self.refresh_target(seen) {
                        self.write_failure(&message, &detail);
                        return;
                    }
                    allow_retry = false;
                }
                Err(detail) => {
                    self.write_failure(&message, &detail);
                    return;
                }
            }
        }
    }

    fn forward(self: &Arc<Self>, message: &Value) {
        if let Err(detail) = self.try_forward(message) {
            self.write_failure(message, &detail);
        }
    }

    fn try_forward(self: &Arc<Self>, message: &Value) -> Result<(), String> {
        let session = self.current_session()?;
        if self.post(&session, message, true)? {
            return Ok(());
        }
        // The runtime refused the target: resolve again, replay the handshake, send once more.
        self.refresh_target(session.generation)?;
        let session = self.current_session()?;
        self.post(&session, message, false)?;
        Ok(())
    }

    // Runtime session ---------------------------------------------------------------------

    /// Resolve again unless another thread already did since generation `seen`.
    fn refresh_target(&self, seen: u64) -> Result<(), String> {
        let _only_one = lock(&self.refresh);
        if lock(&self.state).generation != seen {
            return Ok(());
        }
        let resolution = resolve::refresh(
            &self.options,
            &self.server,
            &self.auth_contract,
            &self.context,
        )?;
        let mut state = lock(&self.state);
        state.resolution = resolution;
        state.generation += 1;
        Ok(())
    }

    fn current_session(self: &Arc<Self>) -> Result<Session, String> {
        let mut state = lock(&self.state);
        let session = match (state.session.clone(), state.initialize.is_some()) {
            (Some(session), true) => session,
            _ => {
                let session = state.bare_session();
                state.session = Some(session.clone());
                return Ok(session);
            }
        };
        if session.generation == state.generation {
            return Ok(session);
        }
        self.replay_handshake(&mut state)?;
        let current = state
            .session
            .clone()
            .ok_or("The MCP session is not open.")?;
        if session.target.artifact_identity != current.target.artifact_identity {
            // New app content can change the tools; the client lists them again.
            self.write(&json!({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}));
        }
        Ok(current)
    }

    fn replay_handshake(self: &Arc<Self>, state: &mut State) -> Result<(), String> {
        let mut replay = state
            .initialize
            .clone()
            .ok_or("The MCP session is not open.")?;
        state.replays += 1;
        replay["id"] = json!(format!("stackemic-bridge-initialize-{}", state.replays));
        match self.open_session(state, &replay, false)? {
            Opened::Result(result) if result.get("error").is_none() => {}
            _ => {
                return Err(
                    "Application runtime rejected the replayed MCP session handshake.".into(),
                );
            }
        }
        if let Some(initialized) = state.initialized.clone() {
            let session = state
                .session
                .clone()
                .ok_or("The MCP session is not open.")?;
            self.post(&session, &initialized, false)?;
        }
        Ok(())
    }

    /// Send `initialize` and bind the bridge to the session it creates.
    fn open_session(
        self: &Arc<Self>,
        state: &mut State,
        initialize: &Value,
        allow_retry: bool,
    ) -> Result<Opened, String> {
        let fresh = Session {
            serial: 0,
            generation: state.generation,
            target: state.resolution.target.clone(),
            session_id: None,
            protocol_version: None,
        };
        let Some(exchange) = self.exchange(&fresh, initialize, allow_retry)? else {
            return Ok(Opened::Retry);
        };
        let request_id = initialize.get("id");
        let result = exchange
            .messages
            .into_iter()
            .find(|item| item.is_object() && item.get("id") == request_id)
            .ok_or("Application runtime did not answer MCP initialize.")?;
        let protocol_version = result
            .get("result")
            .and_then(|value| value.get("protocolVersion"))
            .and_then(Value::as_str)
            .map(str::to_string);
        state.serials += 1;
        let session = Session {
            serial: state.serials,
            generation: fresh.generation,
            target: fresh.target,
            session_id: exchange.session_id,
            protocol_version,
        };
        state.session = Some(session.clone());
        if session.session_id.is_some() {
            let bridge = Arc::clone(self);
            thread::spawn(move || bridge.listen(&session));
        }
        Ok(Opened::Result(result))
    }

    fn close_session(&self) {
        let session = lock(&self.state).session.take();
        let Some(session) = session else { return };
        if session.session_id.is_none() {
            return;
        }
        let _ = self
            .http
            .delete(
                &session.target.url,
                &headers(&session, Kind::Plain),
                CLOSE_TIMEOUT,
            )
            .and_then(Response::read_all);
    }

    fn session_is_current(&self, serial: u64) -> bool {
        lock(&self.state)
            .session
            .as_ref()
            .is_some_and(|session| session.serial == serial)
    }

    // HTTP exchange -----------------------------------------------------------------------

    /// Forward one message and stream the answer.
    ///
    /// Return false when the runtime refused the target before it handled the message. The
    /// message is safe to send again.
    fn post(
        self: &Arc<Self>,
        session: &Session,
        message: &Value,
        retry: bool,
    ) -> Result<bool, String> {
        let mut pending = jsonrpc::request_ids(message);
        let body = serde_json::to_vec(message).map_err(|error| error.to_string())?;
        let response = match self.http.post(
            &session.target.url,
            &headers(session, Kind::Post),
            &body,
            request_timeout(&session.target),
        ) {
            Ok(response) => response,
            Err(Failure::Refused) if retry => return Ok(false),
            Err(Failure::TimedOut) => {
                self.answer_each(&pending, jsonrpc::error(INTERNAL_ERROR, "timed out"));
                return Ok(true);
            }
            Err(Failure::Closed) => {
                self.answer_each(&pending, jsonrpc::interrupted_error());
                return Ok(true);
            }
            Err(failure) => return Err(failure.message()),
        };
        let status = response.status;
        if retry && refuses(status, session) {
            let _ = response.read_all();
            return Ok(false);
        }
        let outcome = {
            let mut emit = |item: Value| {
                self.write(&item);
                pending.retain(|request_id| !jsonrpc::answers(&item, request_id));
            };
            answer(response, message, &mut emit)
        };
        match outcome {
            Err(Failure::TimedOut) => {
                // The runtime did not answer in time; answer only what is still open.
                self.answer_each(&pending, jsonrpc::error(INTERNAL_ERROR, "timed out"));
                return Ok(true);
            }
            Ok(()) if status == 202 => return Ok(true),
            // The runtime closed the connection after it received the request, for example
            // because a replacement stopped it, or a message broke off.
            _ => {}
        }
        // Every forwarded request gets an answer: a request that the runtime did not answer
        // ends with a retryable error instead of a call that never returns.
        self.answer_each(&pending, jsonrpc::interrupted_error());
        Ok(true)
    }

    /// POST one message and collect every message of the answer. `None` means retry.
    fn exchange(
        &self,
        session: &Session,
        message: &Value,
        allow_retry: bool,
    ) -> Result<Option<Exchange>, String> {
        let body = serde_json::to_vec(message).map_err(|error| error.to_string())?;
        let response = match self.http.post(
            &session.target.url,
            &headers(session, Kind::Post),
            &body,
            request_timeout(&session.target),
        ) {
            Ok(response) => response,
            Err(Failure::Refused) if allow_retry => return Ok(None),
            Err(failure) => return Err(failure.message()),
        };
        if allow_retry && matches!(response.status, 401 | 409) {
            let _ = response.read_all();
            return Ok(None);
        }
        let session_id = response.header("mcp-session-id").map(str::to_string);
        let mut messages = Vec::new();
        answer(response, message, &mut |item| messages.push(item))
            .map_err(|failure| failure.message())?;
        Ok(Some(Exchange {
            session_id,
            messages,
        }))
    }

    /// Forward runtime-initiated messages from the session's GET stream.
    fn listen(self: &Arc<Self>, session: &Session) {
        let mut attempt = 0;
        while !self.is_closed() && self.session_is_current(session.serial) {
            if let Ok(response) = self
                .http
                .get_stream(&session.target.url, &headers(session, Kind::Stream))
            {
                if matches!(response.status, 404 | 405) {
                    let _ = response.read_all();
                    return;
                }
                if response.status >= 400 {
                    let _ = response.read_all();
                } else {
                    attempt = 0;
                    for item in Messages::new(response.reader()) {
                        let Ok(item) = item else { break };
                        if !self.session_is_current(session.serial) {
                            return;
                        }
                        self.write(&item);
                    }
                }
            }
            let delay = LISTEN_RETRY_SECONDS[attempt.min(LISTEN_RETRY_SECONDS.len() - 1)];
            attempt += 1;
            if self.wait_closed(Duration::from_secs_f64(delay)) {
                return;
            }
        }
    }

    fn is_closed(&self) -> bool {
        *lock(&self.closed.0)
    }

    fn wait_closed(&self, timeout: Duration) -> bool {
        let guard = lock(&self.closed.0);
        let (guard, _) = self
            .closed
            .1
            .wait_timeout_while(guard, timeout, |closed| !*closed)
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        *guard
    }

    // Output ------------------------------------------------------------------------------

    fn write(&self, message: &Value) {
        let Ok(mut data) = serde_json::to_vec(message) else {
            return;
        };
        data.push(b'\n');
        let _one_writer = lock(&self.out);
        let mut stdout = io::stdout().lock();
        // A client that closed its pipe is gone; there is nobody to report to.
        let _ = stdout.write_all(&data).and_then(|()| stdout.flush());
    }

    fn answer_each(&self, request_ids: &[Value], error: Value) {
        for request_id in request_ids {
            self.write(&jsonrpc::error_response(request_id, error.clone()));
        }
    }

    fn write_failure(&self, message: &Value, detail: &str) {
        let ids = jsonrpc::request_ids(message);
        if ids.is_empty() {
            eprintln!("Error: {detail}");
            return;
        }
        self.answer_each(&ids, jsonrpc::error(INTERNAL_ERROR, detail));
    }
}

/// Whether the status tells that the runtime refused the cached target.
fn refuses(status: u16, session: &Session) -> bool {
    matches!(status, 401 | 409) || (status == 404 && session.session_id.is_some())
}

/// Pass every message of the response to `emit`.
fn answer(response: Response, message: &Value, emit: &mut dyn FnMut(Value)) -> Result<(), Failure> {
    if response.status == 202 {
        response.read_all()?;
        return Ok(());
    }
    if response.status >= 400 {
        let status = response.status;
        let body = response.read_all()?;
        jsonrpc::error_responses(message, status, &body)
            .into_iter()
            .for_each(emit);
        return Ok(());
    }
    if response.is_event_stream() {
        for item in Messages::new(response.reader()) {
            match item {
                Ok(value) => emit(value),
                Err(SseError::Io(error)) => return Err(classify_io(&error)),
                Err(SseError::Invalid) => return Err(Failure::Other(INVALID_MESSAGE.to_string())),
            }
        }
        return Ok(());
    }
    let body = response.read_all()?;
    if body.iter().all(u8::is_ascii_whitespace) {
        return Ok(());
    }
    match serde_json::from_slice::<Value>(&body) {
        Ok(Value::Array(items)) => items.into_iter().for_each(emit),
        Ok(item) => emit(item),
        Err(_) => return Err(Failure::Other(INVALID_MESSAGE.to_string())),
    }
    Ok(())
}

#[derive(Clone, Copy)]
enum Kind {
    Plain,
    Post,
    Stream,
}

fn headers(session: &Session, kind: Kind) -> Vec<(String, String)> {
    let mut headers = session.target.headers.clone();
    let mut set = |name: &str, value: &str| {
        headers.retain(|(existing, _)| !existing.eq_ignore_ascii_case(name));
        headers.push((name.to_string(), value.to_string()));
    };
    match kind {
        Kind::Post => {
            set("content-type", "application/json");
            set("accept", "application/json, text/event-stream");
        }
        Kind::Stream => set("accept", "text/event-stream"),
        Kind::Plain => {}
    }
    if let Some(session_id) = &session.session_id {
        set("mcp-session-id", session_id);
    }
    if let Some(version) = &session.protocol_version {
        set("mcp-protocol-version", version);
    }
    headers
}

fn request_timeout(target: &Target) -> Duration {
    let seconds = target.request_timeout_seconds + RESPONSE_GRACE_SECONDS;
    Duration::from_secs_f64(seconds.clamp(RESPONSE_GRACE_SECONDS, 86_400.0))
}

/// `stackemic-stdio-` and 128 random bits in hexadecimal.
fn client_name() -> String {
    use std::collections::hash_map::RandomState;
    use std::hash::{BuildHasher, Hasher};
    use std::time::{SystemTime, UNIX_EPOCH};

    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |elapsed| elapsed.as_nanos());
    let mut name = String::from("stackemic-stdio-");
    for _ in 0..2 {
        let mut hasher = RandomState::new().build_hasher();
        hasher.write_u32(std::process::id());
        hasher.write_u128(nanos);
        name.push_str(&format!("{:016x}", hasher.finish()));
    }
    name
}

#[cfg(test)]
mod tests {
    use super::*;

    fn session(session_id: Option<&str>) -> Session {
        Session {
            serial: 1,
            generation: 0,
            target: Target {
                url: "http://127.0.0.1:1/mcp".into(),
                runtime_id: "r".into(),
                artifact_identity: "a".into(),
                request_timeout_seconds: 30.0,
                headers: vec![
                    ("Accept".into(), "wrong".into()),
                    ("x-token".into(), "t".into()),
                ],
            },
            session_id: session_id.map(str::to_string),
            protocol_version: session_id.map(|_| "2025-06-18".to_string()),
        }
    }

    #[test]
    fn client_name_has_32_hex_characters() {
        let name = client_name();
        let suffix = name.strip_prefix("stackemic-stdio-").unwrap();
        assert_eq!(suffix.len(), 32);
        assert!(
            suffix
                .bytes()
                .all(|byte| byte.is_ascii_hexdigit() && !byte.is_ascii_uppercase())
        );
        assert_ne!(name, client_name());
    }

    #[test]
    fn post_headers_replace_target_headers_and_add_session_headers() {
        let found = headers(&session(Some("s1")), Kind::Post);
        let get = |name: &str| {
            found
                .iter()
                .find(|(key, _)| key == name)
                .map(|(_, value)| value.as_str())
        };
        assert_eq!(get("accept"), Some("application/json, text/event-stream"));
        assert_eq!(get("content-type"), Some("application/json"));
        assert_eq!(get("mcp-session-id"), Some("s1"));
        assert_eq!(get("mcp-protocol-version"), Some("2025-06-18"));
        assert_eq!(get("x-token"), Some("t"));
        assert_eq!(
            found
                .iter()
                .filter(|(key, _)| key.eq_ignore_ascii_case("accept"))
                .count(),
            1
        );
    }

    #[test]
    fn stream_and_plain_headers() {
        let stream = headers(&session(None), Kind::Stream);
        assert!(stream.contains(&("accept".to_string(), "text/event-stream".to_string())));
        assert!(!stream.iter().any(|(key, _)| key == "mcp-session-id"));
        let plain = headers(&session(Some("s1")), Kind::Plain);
        assert!(plain.contains(&("Accept".to_string(), "wrong".to_string())));
    }

    #[test]
    fn refusal_statuses() {
        assert!(refuses(401, &session(None)));
        assert!(refuses(409, &session(None)));
        assert!(refuses(404, &session(Some("s1"))));
        assert!(!refuses(404, &session(None)));
        assert!(!refuses(500, &session(Some("s1"))));
    }

    #[test]
    fn request_timeout_adds_the_grace_period() {
        let target = session(None).target;
        assert_eq!(request_timeout(&target), Duration::from_secs(35));
    }
}
