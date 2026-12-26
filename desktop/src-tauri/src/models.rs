//! Rust side of the versioned JSON-RPC contract.

use serde_json::Value;

#[derive(Debug, Clone, serde::Serialize, serde::Deserialize)]
pub struct Request {
    pub protocol_version: u8,
    pub id: String,
    pub method: String,
    #[serde(default)]
    pub params: Value,
}

#[derive(Debug, Clone, serde::Serialize, serde::Deserialize)]
pub struct ErrorBody {
    pub code: String,
    pub message: String,
    #[serde(default)]
    pub data: Option<Value>,
}

#[derive(Debug, Clone, serde::Serialize, serde::Deserialize)]
pub struct Response {
    pub protocol_version: u8,
    pub id: String,
    #[serde(default)]
    pub result: Value,
    #[serde(default)]
    pub error: Option<ErrorBody>,
}

impl Response {
    pub fn result_or_error(&self) -> Result<&Value, String> {
        match &self.error {
            Some(error) => Err(format!("{}: {}", error.code, error.message)),
            None => Ok(&self.result),
        }
    }
}
