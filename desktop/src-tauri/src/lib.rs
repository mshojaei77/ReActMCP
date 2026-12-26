mod commands;
mod models;
mod sidecar;

use std::sync::Arc;

use sidecar::RpcClient;

pub struct AppState {
    pub client: tokio::sync::Mutex<Option<Arc<RpcClient>>>,
    pub app: tauri::AppHandle,
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .setup(|app| {
            let state = Arc::new(AppState {
                client: tokio::sync::Mutex::new(None),
                app: app.handle().clone(),
            });
            app.manage(state);

            let handle = app.handle().clone();
            tauri::async_runtime::spawn(async move {
                let spec = sidecar::SpawnSpec::dev();
                match RpcClient::spawn(spec, handle.clone()).await {
                    Ok(client) => {
                        *handle.state::<Arc<AppState>>().client.lock().await = Some(Arc::new(client));
                    }
                    Err(error) => {
                        let _ = handle.emit(
                            sidecar::EVENT_CHANNEL,
                            serde_json::json!({
                                "type": "event",
                                "event": "system.error",
                                "payload": {"message": format!("sidecar failed to start: {error}")}
                            }),
                        );
                    }
                }
            });
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            commands::rpc,
            commands::shutdown_backend
        ])
        .run(tauri::generate_context!())
        .expect("error while running ReActor");
}