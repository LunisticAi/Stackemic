//! Server-sent events reader that yields one JSON message per event.

use std::io::{self, BufRead};

use serde_json::Value;

#[derive(Debug)]
pub enum SseError {
    Io(io::Error),
    Invalid,
}

/// Iterator over the JSON messages of an event stream.
///
/// An event is the `data:` lines before a blank line, joined with newlines. An
/// unterminated last event counts. Events without data and blank payloads are skipped.
pub struct Messages<R: BufRead> {
    reader: R,
    done: bool,
}

impl<R: BufRead> Messages<R> {
    pub fn new(reader: R) -> Self {
        Self {
            reader,
            done: false,
        }
    }
}

fn parse(data: &[String]) -> Option<Result<Value, SseError>> {
    let payload = data.join("\n");
    if payload.trim().is_empty() {
        return None;
    }
    Some(serde_json::from_str(&payload).map_err(|_| SseError::Invalid))
}

impl<R: BufRead> Iterator for Messages<R> {
    type Item = Result<Value, SseError>;

    fn next(&mut self) -> Option<Self::Item> {
        if self.done {
            return None;
        }
        let mut data: Vec<String> = Vec::new();
        loop {
            let mut raw = Vec::new();
            match self.reader.read_until(b'\n', &mut raw) {
                Err(error) => {
                    self.done = true;
                    return Some(Err(SseError::Io(error)));
                }
                Ok(0) => {
                    self.done = true;
                    return parse(&data);
                }
                Ok(_) => {}
            }
            let Ok(text) = String::from_utf8(raw) else {
                self.done = true;
                return Some(Err(SseError::Invalid));
            };
            let line = text.trim_end_matches(['\r', '\n']);
            if line.is_empty() {
                if data.is_empty() {
                    continue;
                }
                let event = parse(&data);
                data.clear();
                if let Some(result) = event {
                    if result.is_err() {
                        self.done = true;
                    }
                    return Some(result);
                }
                continue;
            }
            let (field, value) = line.split_once(':').unwrap_or((line, ""));
            if field == "data" {
                data.push(value.strip_prefix(' ').unwrap_or(value).to_string());
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn read(text: &str) -> Vec<Result<Value, SseError>> {
        Messages::new(text.as_bytes()).collect()
    }

    fn values(text: &str) -> Vec<Value> {
        read(text).into_iter().map(|item| item.unwrap()).collect()
    }

    #[test]
    fn one_event() {
        assert_eq!(values("data: {\"a\":1}\n\n"), vec![json!({"a": 1})]);
    }

    #[test]
    fn several_events() {
        assert_eq!(
            values("data: {\"a\":1}\n\ndata: {\"a\":2}\n\n"),
            vec![json!({"a": 1}), json!({"a": 2})]
        );
    }

    #[test]
    fn data_without_a_leading_space() {
        assert_eq!(values("data:{\"a\":1}\n\n"), vec![json!({"a": 1})]);
    }

    #[test]
    fn only_one_leading_space_is_removed() {
        assert_eq!(values("data:  [1]\n\n"), vec![json!([1])]);
    }

    #[test]
    fn multi_line_data_is_joined_with_newlines() {
        assert_eq!(values("data: {\"a\":\ndata: 1}\n\n"), vec![json!({"a": 1})]);
    }

    #[test]
    fn other_fields_are_ignored() {
        assert_eq!(
            values("event: message\nid: 4\n: comment\nretry: 10\ndata: {\"a\":1}\n\n"),
            vec![json!({"a": 1})]
        );
    }

    #[test]
    fn crlf_line_endings() {
        assert_eq!(values("data: {\"a\":1}\r\n\r\n"), vec![json!({"a": 1})]);
    }

    #[test]
    fn stream_that_ends_without_a_blank_line() {
        assert_eq!(values("data: {\"a\":1}"), vec![json!({"a": 1})]);
        assert_eq!(values("data: {\"a\":1}\n"), vec![json!({"a": 1})]);
    }

    #[test]
    fn blank_lines_and_empty_events_are_skipped() {
        assert_eq!(
            values("\n\nevent: ping\n\ndata:\n\ndata:  \n\ndata: [2]\n\n"),
            vec![json!([2])]
        );
    }

    #[test]
    fn empty_stream() {
        assert!(read("").is_empty());
    }

    #[test]
    fn invalid_json_is_an_error_and_ends_the_stream() {
        let items = read("data: nope\n\ndata: {}\n\n");
        assert_eq!(items.len(), 1);
        assert!(matches!(items[0], Err(SseError::Invalid)));
    }

    #[test]
    fn invalid_utf8_is_an_error() {
        let bytes: &[u8] = b"data: \xff\n\n";
        let items: Vec<_> = Messages::new(bytes).collect();
        assert!(matches!(items[0], Err(SseError::Invalid)));
    }
}
