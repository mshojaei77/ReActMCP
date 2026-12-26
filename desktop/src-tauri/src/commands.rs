//! Tauri commands exposed to the SolidJS frontend.

use std::sync::Arc;

use serde_json::Value;
use tauri::State;

use crate::{sidecar::RpcClient, AppState};

async fn current_client(state: &State<'_, Arc<AppState>>) -> Result<Arc<RpcClient>, String> {
    let guard = state.client.lock().await;
    guard
        .clone()
        .ok_or_else(|| "ReActor engine is not ready".to_string())
}

#[tauri::command]
pub async fn rpc(
    state: State<'_, Arc<AppState>>,
    method: String,
    params: Value,
) -> Result<Value, String> {
    let client = current_client(&state).await?;
    client.request(&method, params).await
}

#[tauri::command]
pub async fn shutdown_backend(state: State<'_, Arc<AppState>>) -> Result<(), String> {
    let client = {
        let mut guard = state.client.lock().await;
        guard.take()
    };
    if let Some(client) = client {
        client.shutdown().await;
    }
    Ok(())
}
