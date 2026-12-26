mod commands;
mod models;
mod sidecar;

use std::sync::Arc;

use sidecar::RpcClient;
use tauri::{Emitter, Manager};
use windows_instance::InstanceGuard;

mod windows_instance;

pub struct AppState {
    pub client: tokio::sync::Mutex<Option<Arc<RpcClient>>>,
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let _instance_guard = match InstanceGuard::acquire() {
        Ok(Some(guard)) => guard,
        Ok(None) => return,
        Err(_) => return,
    };
    tauri::Builder::default()
        .setup(|app| {
            let state = Arc::new(AppState {
                client: tokio::sync::Mutex::new(None),
            });
            app.manage(state);

            let handle = app.handle().clone();
            tauri::async_runtime::spawn(async move {
                let spec = match sidecar::SpawnSpec::for_app(&handle) {
                    Ok(spec) => spec,
                    Err(error) => {
                        let _ = handle.emit(
                            sidecar::EVENT_CHANNEL,
                            serde_json::json!({
                                "type": "event",
                                "event": "system.error",
                                "payload": {
                                    "message": format!("backend resources unavailable: {error}")
                                }
                            }),
                        );
                        return;
                    }
                };
                let mut last_error = None;
                for attempt in 0..3u64 {
                    match RpcClient::spawn(spec.clone(), handle.clone()).await {
                        Ok(client) => {
                            *handle.state::<Arc<AppState>>().client.lock().await =
                                Some(Arc::new(client));
                            return;
                        }
                        Err(error) => {
                            last_error = Some(error);
                            if attempt < 2 {
                                tokio::time::sleep(std::time::Duration::from_millis(
                                    500 * (attempt + 1),
                                ))
                                .await;
                            }
                        }
                    }
                }
                if let Some(error) = last_error {
                    let _ = handle.emit(
                        sidecar::EVENT_CHANNEL,
                        serde_json::json!({
                            "type": "event",
                            "event": "system.error",
                            "payload": {"message": format!("sidecar failed to start: {error}")}
                        }),
                    );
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
