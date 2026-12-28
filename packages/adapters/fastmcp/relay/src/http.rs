//! Plain HTTP/1.1 to the loopback runtime. No proxy, no redirects, no connection reuse.

use std::io::{self, BufReader, Read};
use std::time::Duration;

use ureq::Agent;

pub const LOOPBACK_ERROR: &str = "Application runtime MCP endpoint must be a loopback http URL.";

#[derive(Debug, PartialEq)]
pub enum Failure {
    /// Nothing listens at the target: the runtime stopped or moved.
    Refused,
    TimedOut,
    /// The connection ended before the message was fully exchanged.
    Closed,
    Other(String),
}

impl Failure {
    pub fn message(&self) -> String {
        match self {
            Failure::Refused => "Application runtime refused the connection.".to_string(),
            Failure::TimedOut => "timed out".to_string(),
            Failure::Closed => "Application runtime closed the connection.".to_string(),
            Failure::Other(message) => message.clone(),
        }
    }
}

pub struct Response {
    pub status: u16,
    headers: Vec<(String, String)>,
    body: Box<dyn Read + Send>,
}

impl Response {
    pub fn header(&self, name: &str) -> Option<&str> {
        self.headers
            .iter()
            .find(|(key, _)| key.eq_ignore_ascii_case(name))
            .map(|(_, value)| value.as_str())
    }

    pub fn is_event_stream(&self) -> bool {
        self.header("content-type")
            .and_then(|value| value.split(';').next())
            .is_some_and(|value| value.trim().eq_ignore_ascii_case("text/event-stream"))
    }

    pub fn reader(self) -> BufReader<Box<dyn Read + Send>> {
        BufReader::new(self.body)
    }

    pub fn read_all(mut self) -> Result<Vec<u8>, Failure> {
        let mut bytes = Vec::new();
        self.body
            .read_to_end(&mut bytes)
            .map_err(|error| classify_io(&error))?;
        Ok(bytes)
    }
}

pub struct Http {
    agent: Agent,
}

impl Http {
    pub fn new() -> Self {
        let agent = Agent::config_builder()
            .proxy(None)
            .max_redirects(0)
            .max_redirects_will_error(false)
            .http_status_as_error(false)
            .max_idle_connections(0)
            .max_idle_connections_per_host(0)
            .build()
            .into();
        Self { agent }
    }

    pub fn post(
        &self,
        url: &str,
        headers: &[(String, String)],
        body: &[u8],
        timeout: Duration,
    ) -> Result<Response, Failure> {
        validate(url)?;
        let mut request = self
            .agent
            .post(url)
            .config()
            .timeout_global(Some(timeout))
            .build();
        for (name, value) in headers {
            request = request.header(name.as_str(), value.as_str());
        }
        request
            .send(body)
            .map(into_response)
            .map_err(|error| classify(&error))
    }

    pub fn get(
        &self,
        url: &str,
        headers: &[(String, String)],
        timeout: Duration,
    ) -> Result<Response, Failure> {
        self.open(url, headers, Some(timeout))
    }

    /// Open the session stream. It has no read timeout.
    pub fn get_stream(&self, url: &str, headers: &[(String, String)]) -> Result<Response, Failure> {
        self.open(url, headers, None)
    }

    fn open(
        &self,
        url: &str,
        headers: &[(String, String)],
        timeout: Option<Duration>,
    ) -> Result<Response, Failure> {
        validate(url)?;
        let mut request = self.agent.get(url).config().timeout_global(timeout).build();
        for (name, value) in headers {
            request = request.header(name.as_str(), value.as_str());
        }
        request
            .call()
            .map(into_response)
            .map_err(|error| classify(&error))
    }

    pub fn delete(
        &self,
        url: &str,
        headers: &[(String, String)],
        timeout: Duration,
    ) -> Result<Response, Failure> {
        validate(url)?;
        let mut request = self
            .agent
            .delete(url)
            .config()
            .timeout_global(Some(timeout))
            .build();
        for (name, value) in headers {
            request = request.header(name.as_str(), value.as_str());
        }
        request
            .call()
            .map(into_response)
            .map_err(|error| classify(&error))
    }
}

fn into_response(response: ureq::http::Response<ureq::Body>) -> Response {
    let status = response.status().as_u16();
    let headers = response
        .headers()
        .iter()
        .filter_map(|(name, value)| {
            Some((name.as_str().to_string(), value.to_str().ok()?.to_string()))
        })
        .collect();
    Response {
        status,
        headers,
        body: Box::new(response.into_body().into_reader()),
    }
}

/// Accept only an `http` URL with a host.
pub fn validate(url: &str) -> Result<(), Failure> {
    let invalid = || Failure::Other(LOOPBACK_ERROR.to_string());
    let (scheme, rest) = url.split_once("://").ok_or_else(invalid)?;
    if !scheme.eq_ignore_ascii_case("http") {
        return Err(invalid());
    }
    let authority = rest.split(['/', '?', '#']).next().unwrap_or("");
    let host_and_port = authority.rsplit('@').next().unwrap_or("");
    let host = if host_and_port.starts_with('[') {
        host_and_port
            .split(']')
            .next()
            .unwrap_or("")
            .trim_start_matches('[')
    } else {
        host_and_port.split(':').next().unwrap_or("")
    };
    if host.is_empty() {
        return Err(invalid());
    }
    Ok(())
}

fn classify(error: &ureq::Error) -> Failure {
    match error {
        ureq::Error::Io(io_error) => classify_io(io_error),
        ureq::Error::Timeout(_) => Failure::TimedOut,
        ureq::Error::ConnectionFailed => Failure::Refused,
        other => Failure::Other(other.to_string()),
    }
}

pub fn classify_io(error: &io::Error) -> Failure {
    use io::ErrorKind::{
        BrokenPipe, ConnectionAborted, ConnectionRefused, ConnectionReset, TimedOut, UnexpectedEof,
        WouldBlock,
    };
    match error.kind() {
        ConnectionRefused => Failure::Refused,
        TimedOut | WouldBlock => Failure::TimedOut,
        ConnectionReset | ConnectionAborted | BrokenPipe | UnexpectedEof => Failure::Closed,
        _ => match error
            .get_ref()
            .and_then(|inner| inner.downcast_ref::<ureq::Error>())
        {
            Some(inner) => classify(inner),
            None => Failure::Other(error.to_string()),
        },
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;

    fn closed_port_url() -> String {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        drop(listener);
        format!("http://127.0.0.1:{port}/mcp")
    }

    #[test]
    fn a_post_to_a_closed_loopback_port_is_refused() {
        let outcome = Http::new().post(&closed_port_url(), &[], b"{}", Duration::from_secs(5));
        assert_eq!(outcome.err(), Some(Failure::Refused));
    }

    #[test]
    fn a_get_to_a_closed_loopback_port_is_refused() {
        let outcome = Http::new().get_stream(&closed_port_url(), &[]);
        assert_eq!(outcome.err(), Some(Failure::Refused));
    }

    #[test]
    fn validate_accepts_http_urls_with_a_host() {
        assert!(validate("http://127.0.0.1:8080/mcp").is_ok());
        assert!(validate("HTTP://localhost/mcp?x=1").is_ok());
        assert!(validate("http://[::1]:9/mcp").is_ok());
    }

    #[test]
    fn validate_rejects_other_schemes_and_missing_hosts() {
        for url in [
            "https://127.0.0.1/mcp",
            "ftp://h/",
            "http:///path",
            "http://:80/",
            "nonsense",
            "",
        ] {
            assert_eq!(
                validate(url),
                Err(Failure::Other(LOOPBACK_ERROR.to_string())),
                "{url}"
            );
        }
    }

    #[test]
    fn io_errors_are_classified() {
        let kind = |kind| classify_io(&io::Error::from(kind));
        assert_eq!(kind(io::ErrorKind::ConnectionRefused), Failure::Refused);
        assert_eq!(kind(io::ErrorKind::TimedOut), Failure::TimedOut);
        assert_eq!(kind(io::ErrorKind::UnexpectedEof), Failure::Closed);
        assert!(matches!(
            kind(io::ErrorKind::PermissionDenied),
            Failure::Other(_)
        ));
    }
}
