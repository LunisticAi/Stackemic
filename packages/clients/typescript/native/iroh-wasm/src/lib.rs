//! Iroh in the browser for the Stackemic light member.
//!
//! The endpoint dials through relays and never accepts a connection: a light member serves
//! nothing, so every incoming connection is refused.

use std::net::SocketAddr;
use std::rc::Rc;

use iroh::endpoint::{Connection, ConnectionError, RecvStream, SendStream, VarInt, presets};
use iroh::{
    Endpoint, EndpointAddr, EndpointId, RelayMap, RelayMode, RelayUrl, SecretKey, TransportAddr,
};
use js_sys::{Array, Object, Reflect, Uint8Array};
use tokio::sync::Mutex;
use wasm_bindgen::prelude::*;

fn fail(context: &str, error: impl std::fmt::Display) -> JsError {
    JsError::new(&format!("{context}: {error}"))
}

fn set(target: &Object, key: &str, value: JsValue) {
    // Reflect::set on a fresh plain object cannot fail.
    let _ = Reflect::set(target, &JsValue::from_str(key), &value);
}

fn code(value: u32) -> VarInt {
    VarInt::from_u32(value)
}

/// One Iroh endpoint: it dials, and it refuses every incoming connection.
#[wasm_bindgen]
pub struct WasmEndpoint {
    endpoint: Endpoint,
}

#[wasm_bindgen]
impl WasmEndpoint {
    /// Bind an endpoint from a 32-byte secret key, the ALPNs, and the relay URLs. The endpoint
    /// can still be without a home relay: `online` waits for it.
    pub async fn bind(
        secret_key: Vec<u8>,
        alpns: Vec<Uint8Array>,
        relays: Vec<String>,
    ) -> Result<WasmEndpoint, JsError> {
        let bytes: [u8; 32] = secret_key
            .try_into()
            .map_err(|_| JsError::new("secret key must be 32 bytes"))?;
        let mut urls = Vec::with_capacity(relays.len());
        for relay in &relays {
            urls.push(
                relay
                    .parse::<RelayUrl>()
                    .map_err(|error| fail("bad relay URL", error))?,
            );
        }
        let mode = RelayMode::Custom(RelayMap::from_iter(urls));
        let endpoint = Endpoint::builder(presets::Minimal)
            .secret_key(SecretKey::from_bytes(&bytes))
            .alpns(alpns.iter().map(Uint8Array::to_vec).collect())
            .relay_mode(mode)
            .bind()
            .await
            .map_err(|error| fail("bind failed", error))?;
        let refusing = endpoint.clone();
        wasm_bindgen_futures::spawn_local(async move {
            while let Some(incoming) = refusing.accept().await {
                incoming.refuse();
            }
        });
        Ok(WasmEndpoint { endpoint })
    }

    pub fn node_id(&self) -> String {
        self.endpoint.id().to_string()
    }

    /// Wait until the endpoint reaches a home relay, without a time limit.
    pub async fn online(&self) {
        self.endpoint.online().await;
    }

    /// The address of this endpoint: `{node_id, relay_url, direct_addresses}`.
    pub fn address(&self) -> JsValue {
        let addr = self.endpoint.addr();
        let out = Object::new();
        let mut relay = JsValue::NULL;
        let direct = Array::new();
        for transport in addr.addrs.iter() {
            match transport {
                TransportAddr::Relay(url) => relay = JsValue::from_str(&url.to_string()),
                TransportAddr::Ip(ip) => {
                    direct.push(&JsValue::from_str(&ip.to_string()));
                }
                _ => {}
            }
        }
        set(&out, "node_id", JsValue::from_str(&addr.id.to_string()));
        set(&out, "relay_url", relay);
        set(&out, "direct_addresses", direct.into());
        out.into()
    }

    pub async fn connect(
        &self,
        node_id: String,
        relay_url: Option<String>,
        direct_addresses: Vec<String>,
        alpn: Vec<u8>,
    ) -> Result<WasmConnection, JsError> {
        let id: EndpointId = node_id
            .parse()
            .map_err(|error| fail("bad node ID", error))?;
        let mut addr = EndpointAddr::new(id);
        if let Some(url) = relay_url {
            let url: RelayUrl = url.parse().map_err(|error| fail("bad relay URL", error))?;
            addr = addr.with_relay_url(url);
        }
        for direct in direct_addresses {
            let ip: SocketAddr = direct.parse().map_err(|error| fail("bad address", error))?;
            addr = addr.with_ip_addr(ip);
        }
        let connection = self
            .endpoint
            .connect(addr, &alpn)
            .await
            .map_err(|error| fail("connect failed", error))?;
        connection.set_max_concurrent_bi_streams(code(128));
        Ok(WasmConnection { connection })
    }

    pub async fn close(&self) {
        self.endpoint.close().await;
    }
}

#[wasm_bindgen]
pub struct WasmConnection {
    connection: Connection,
}

#[wasm_bindgen]
impl WasmConnection {
    pub fn remote_node_id(&self) -> String {
        self.connection.remote_id().to_string()
    }

    pub async fn open_stream(&self) -> Result<WasmStream, JsError> {
        let (send, recv) = self
            .connection
            .open_bi()
            .await
            .map_err(|error| fail("open stream failed", error))?;
        Ok(WasmStream {
            send: Rc::new(Mutex::new(send)),
            recv: Rc::new(Mutex::new(recv)),
        })
    }

    pub fn close(&self, code_value: u32, reason: Vec<u8>) {
        self.connection.close(code(code_value), &reason);
    }

    /// Wait for the end of the connection: `{code, reason}` from an application close, and
    /// `{code: 1006, reason: <error text>}` for any other end.
    pub async fn closed(&self) -> JsValue {
        let out = Object::new();
        match self.connection.closed().await {
            ConnectionError::ApplicationClosed(close) => {
                set(
                    &out,
                    "code",
                    JsValue::from_f64(f64::from(
                        u32::try_from(u64::from(close.error_code)).unwrap_or(1006),
                    )),
                );
                set(
                    &out,
                    "reason",
                    JsValue::from_str(&String::from_utf8_lossy(&close.reason)),
                );
            }
            other => {
                set(&out, "code", JsValue::from_f64(1006.0));
                set(&out, "reason", JsValue::from_str(&other.to_string()));
            }
        }
        out.into()
    }
}

#[wasm_bindgen]
pub struct WasmStream {
    send: Rc<Mutex<SendStream>>,
    recv: Rc<Mutex<RecvStream>>,
}

#[wasm_bindgen]
impl WasmStream {
    pub async fn write_all(&self, data: Vec<u8>) -> Result<(), JsError> {
        self.send
            .lock()
            .await
            .write_all(&data)
            .await
            .map_err(|error| fail("write failed", error))
    }

    /// Up to `limit` bytes, or `undefined` when the peer finished the stream.
    pub async fn read(&self, limit: usize) -> Result<Option<Vec<u8>>, JsError> {
        let mut buffer = vec![0u8; limit];
        let read = self
            .recv
            .lock()
            .await
            .read(&mut buffer)
            .await
            .map_err(|error| fail("read failed", error))?;
        Ok(read.map(|size| {
            buffer.truncate(size);
            buffer
        }))
    }

    pub async fn read_exact(&self, size: usize) -> Result<Vec<u8>, JsError> {
        let mut buffer = vec![0u8; size];
        self.recv
            .lock()
            .await
            .read_exact(&mut buffer)
            .await
            .map_err(|error| fail("read failed", error))?;
        Ok(buffer)
    }

    pub async fn finish(&self) -> Result<(), JsError> {
        self.send
            .lock()
            .await
            .finish()
            .map_err(|error| fail("finish failed", error))
    }

    pub async fn reset(&self, code_value: u32) -> Result<(), JsError> {
        self.send
            .lock()
            .await
            .reset(code(code_value))
            .map_err(|error| fail("reset failed", error))
    }

    pub async fn stop(&self, code_value: u32) -> Result<(), JsError> {
        self.recv
            .lock()
            .await
            .stop(code(code_value))
            .map_err(|error| fail("stop failed", error))
    }
}
