//! JSON-RPC helpers: request identifiers, response matching, and error objects.

use serde_json::{Value, json};

pub const INTERNAL_ERROR: i64 = -32603;
pub const PARSE_ERROR: i64 = -32700;
pub const INTERRUPTED_MESSAGE: &str =
    "The application runtime stopped before it answered this request. Retry the request.";

/// The identifiers of the requests in `message`: items with a `method` and a non-null `id`.
pub fn request_ids(message: &Value) -> Vec<Value> {
    let single = std::slice::from_ref(message);
    let items = message.as_array().map_or(single, Vec::as_slice);
    items
        .iter()
        .filter_map(|item| {
            let object = item.as_object()?;
            if !object.contains_key("method") {
                return None;
            }
            object.get("id").filter(|id| !id.is_null()).cloned()
        })
        .collect()
}

/// Whether `item` is the response to the request `request_id`.
pub fn answers(item: &Value, request_id: &Value) -> bool {
    let Some(object) = item.as_object() else {
        return false;
    };
    !object.contains_key("method")
        && (object.contains_key("result") || object.contains_key("error"))
        && object.get("id") == Some(request_id)
}

pub fn error(code: i64, message: &str) -> Value {
    json!({"code": code, "message": message})
}

pub fn error_response(request_id: &Value, error: Value) -> Value {
    json!({"jsonrpc": "2.0", "id": request_id, "error": error})
}

/// The retryable error for a request that the runtime received but did not answer.
pub fn interrupted_error() -> Value {
    json!({
        "code": INTERNAL_ERROR,
        "message": INTERRUPTED_MESSAGE,
        "data": {"code": "application_runtime_request_interrupted", "retryable": true},
    })
}

/// The responses that explain an HTTP error status for the requests in `message`.
pub fn error_responses(message: &Value, status: u16, body: &[u8]) -> Vec<Value> {
    let payload: Option<Value> = if body.iter().all(u8::is_ascii_whitespace) {
        None
    } else {
        serde_json::from_slice(body).ok()
    };
    let mut ids = request_ids(message);
    let mut responses = Vec::new();
    if let Some(object) = payload.as_ref().and_then(Value::as_object)
        && object.contains_key("error")
        && let Some(id) = object.get("id").filter(|id| ids.contains(id)).cloned()
    {
        responses.push(Value::Object(object.clone()));
        ids.retain(|request_id| *request_id != id);
    }
    let mut failure = error(
        INTERNAL_ERROR,
        &format!("Application runtime returned HTTP {status}."),
    );
    if let Some(object) = payload.as_ref().and_then(Value::as_object)
        && object.get("retryable") == Some(&Value::Bool(true))
        && let (Some(code), Some(text)) = (
            object.get("code").and_then(Value::as_str),
            object.get("error").and_then(Value::as_str),
        )
    {
        // A runtime error the client may retry, such as a runtime that is stopping.
        failure = json!({
            "code": INTERNAL_ERROR,
            "message": text,
            "data": {"code": code, "retryable": true},
        });
    }
    responses.extend(ids.iter().map(|id| error_response(id, failure.clone())));
    responses
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn request_ids_of_a_single_request() {
        let message = json!({"jsonrpc": "2.0", "id": 7, "method": "tools/list"});
        assert_eq!(request_ids(&message), vec![json!(7)]);
    }

    #[test]
    fn request_ids_skip_notifications_and_responses() {
        assert!(request_ids(&json!({"method": "notifications/initialized"})).is_empty());
        assert!(request_ids(&json!({"id": 1, "result": {}})).is_empty());
        assert!(request_ids(&json!({"id": null, "method": "x"})).is_empty());
        assert!(request_ids(&json!("text")).is_empty());
    }

    #[test]
    fn request_ids_of_a_batch() {
        let message = json!([
            {"id": 1, "method": "a"},
            {"method": "notify"},
            {"id": "two", "method": "b"},
            {"id": 3, "result": {}},
        ]);
        assert_eq!(request_ids(&message), vec![json!(1), json!("two")]);
    }

    #[test]
    fn answers_matches_results_and_errors_by_id() {
        assert!(answers(&json!({"id": 1, "result": {}}), &json!(1)));
        assert!(answers(&json!({"id": "a", "error": {}}), &json!("a")));
        assert!(!answers(&json!({"id": 2, "result": {}}), &json!(1)));
        assert!(!answers(
            &json!({"id": 1, "method": "ping", "result": {}}),
            &json!(1)
        ));
        assert!(!answers(&json!({"id": 1}), &json!(1)));
        assert!(!answers(&json!(5), &json!(1)));
    }

    #[test]
    fn error_has_code_and_message() {
        assert_eq!(
            error(PARSE_ERROR, "Parse error"),
            json!({"code": -32700, "message": "Parse error"})
        );
    }

    #[test]
    fn interrupted_error_is_retryable() {
        let value = interrupted_error();
        assert_eq!(value["code"], INTERNAL_ERROR);
        assert_eq!(value["message"], INTERRUPTED_MESSAGE);
        assert_eq!(
            value["data"],
            json!({"code": "application_runtime_request_interrupted", "retryable": true})
        );
    }

    #[test]
    fn error_responses_forward_a_runtime_jsonrpc_error() {
        let message = json!({"id": 1, "method": "tools/call"});
        let body = br#"{"jsonrpc":"2.0","id":1,"error":{"code":-32000,"message":"nope"}}"#;
        let responses = error_responses(&message, 400, body);
        assert_eq!(
            responses,
            vec![json!({"jsonrpc": "2.0", "id": 1, "error": {"code": -32000, "message": "nope"}})]
        );
    }

    #[test]
    fn error_responses_answer_the_other_ids_of_a_batch() {
        let message = json!([{"id": 1, "method": "a"}, {"id": 2, "method": "b"}]);
        let body = br#"{"jsonrpc":"2.0","id":1,"error":{"code":-1,"message":"x"}}"#;
        let responses = error_responses(&message, 500, body);
        assert_eq!(responses.len(), 2);
        assert_eq!(responses[0]["id"], 1);
        assert_eq!(responses[1]["id"], 2);
        assert_eq!(
            responses[1]["error"]["message"],
            "Application runtime returned HTTP 500."
        );
    }

    #[test]
    fn error_responses_ignore_an_error_for_an_unknown_id() {
        let message = json!({"id": 1, "method": "a"});
        let body = br#"{"jsonrpc":"2.0","id":9,"error":{"code":-1,"message":"x"}}"#;
        let responses = error_responses(&message, 500, body);
        assert_eq!(responses.len(), 1);
        assert_eq!(responses[0]["id"], 1);
        assert_eq!(
            responses[0]["error"]["message"],
            "Application runtime returned HTTP 500."
        );
    }

    #[test]
    fn error_responses_keep_a_retryable_runtime_error() {
        let message = json!({"id": 3, "method": "a"});
        let body = br#"{"retryable":true,"code":"runtime_stopping","error":"stopping"}"#;
        let responses = error_responses(&message, 503, body);
        assert_eq!(
            responses,
            vec![json!({"jsonrpc": "2.0", "id": 3, "error": {
                "code": -32603,
                "message": "stopping",
                "data": {"code": "runtime_stopping", "retryable": true},
            }})]
        );
    }

    #[test]
    fn error_responses_use_the_generic_message_for_a_malformed_retryable_body() {
        let message = json!({"id": 3, "method": "a"});
        for body in [
            &br#"{"retryable":true,"code":1,"error":"x"}"#[..],
            b"not json",
            b"",
            b"  \n",
        ] {
            let responses = error_responses(&message, 502, body);
            assert_eq!(responses.len(), 1);
            assert_eq!(
                responses[0]["error"]["message"],
                "Application runtime returned HTTP 502."
            );
            assert!(responses[0]["error"].get("data").is_none());
        }
    }

    #[test]
    fn error_responses_of_a_notification_are_empty() {
        assert!(error_responses(&json!({"method": "notifications/x"}), 500, b"").is_empty());
    }
}
