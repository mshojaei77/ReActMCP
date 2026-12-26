//! Sidecar supervisor: process lifecycle, correlated requests, event dispatch.

use std::{
    collections::HashMap,
    path::PathBuf,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
    time::Duration,
};

use serde_json::{json, Value};
use tauri::{AppHandle, Emitter};
use tokio::{
    io::{AsyncBufReadExt, AsyncWriteExt, BufReader, ChildStdin},
    process::{Child, Command},
    sync::{oneshot, Mutex},
    time::sleep,
};

use crate::models::{Request, Response};

pub const EVENT_CHANNEL: &str = "reactor://event";

#[derive(Clone)]
pub struct SpawnSpec {
    pub program: String,
    pub args: Vec<String>,
    pub cwd: PathBuf,
    pub env: Vec<(String, String)>,
}

impl SpawnSpec {
    pub fn dev() -> Self {
        let manifest = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
        let root = manifest.join("../..").canonicalize().unwrap_or(manifest);
        let data_dir = std::env::var("REACTOR_DATA_DIR").unwrap_or_else(|_| {
            std::env::var("LOCALAPPDATA").unwrap_or_else(|_| ".".into()) + "/ReActor"
        });
        let mut env = vec![
            (
                "PYTHONPATH".to_string(),
                root.join("src").to_string_lossy().to_string(),
            ),
            ("REACTOR_DATA_DIR".to_string(), data_dir),
        ];
        if let Ok(config) = std::env::var("REACTOR_CONFIG") {
            env.push(("REACTOR_CONFIG".to_string(), config));
        }
        Self {
            program: std::env::var("REACTOR_PYTHON").unwrap_or_else(|_| "python".into()),
            args: vec!["-m".into(), "reactmcp.desktop.entrypoint".into()],
            cwd: root,
            env,
        }
    }
}

struct Inner {
    stdin: Mutex<Option<ChildStdin>>,
    pending: Mutex<HashMap<String, oneshot::Sender<Result<Value, String>>>>,
    child: Mutex<Option<Child>>,
    shutdown_flag: AtomicBool,
}

pub struct RpcClient {
    inner: Arc<Inner>,
    shutting: AtomicBool,
}

impl RpcClient {
    pub async fn spawn(spec: SpawnSpec, app: AppHandle) -> Result<Self, String> {
        let (child, stdout) = spawn_process(&spec).await?;
        let stdin = child
            .stdin
            .take()
            .ok_or_else(|| "sidecar stdin unavailable".to_string())?;
        let inner = Arc::new(Inner {
            stdin: Mutex::new(Some(stdin)),
            pending: Mutex::new(HashMap::new()),
            child: Mutex::new(Some(child)),
            shutdown_flag: AtomicBool::new(false),
        });

        let supervisor_inner = inner.clone();
        tauri::async_runtime::spawn(async move {
            supervise(supervisor_inner, spec, app, Some(stdout)).await;
        });

        let client = Self {
            inner,
            shutting: AtomicBool::new(false),
        };
        match tokio::time::timeout(Duration::from_secs(10), client.request("system.hello", json!({}))).await {
            Ok(Ok(_)) => {}
            Ok(Err(error)) => {
                let _ = app.emit(
                    EVENT_CHANNEL,
                    json!({"type":"event","event":"system.error","payload":{"message":format!("sidecar handshake failed: {error}")}}),
                );
            }
            Err(_) => {
                let _ = app.emit(
                    EVENT_CHANNEL,
                    json!({"type":"event","event":"system.error","payload":{"message":"sidecar handshake timed out"}}),
                );
            }
        }
        Ok(client)
    }

    pub async fn request(&self, method: &str, params: Value) -> Result<Value, String> {
        if self.shutting.load(Ordering::SeqCst) {
            return Err("sidecar is shutting down".into());
        }
        let id = uuid::Uuid::new_v4().to_string();
        let (tx, rx) = oneshot::channel();
        self.inner.pending.lock().await.insert(id.clone(), tx);

        let payload = serde_json::to_string(&Request {
            protocol_version: 1,
            id: id.clone(),
            method: method.to_string(),
            params,
        })
        .map_err(|e| format!("serialize request: {e}"))?;

        let write = async {
            let mut stdin_guard = self.inner.stdin.lock().await;
            let stdin = stdin_guard
                .as_mut()
                .ok_or_else(|| "sidecar stdin is closed".to_string())?;
            stdin.write_all(payload.as_bytes()).await?;
            stdin.write_all(b"\n").await?;
            stdin.flush().await
        };
        let response = match tokio::time::timeout(Duration::from_secs(3), write).await {
            Ok(Ok(())) => match tokio::time::timeout(Duration::from_secs(30), rx).await {
                Ok(Ok(result)) => result,
                Ok(Err(_)) => Err("sidecar closed the response channel".into()),
                Err(_) => Err("request timed out".into()),
            },
            Ok(Err(error)) => Err(format!("write request: {error}")),
            Err(_) => Err("write request timed out".into()),
        };
        if response.is_err() {
            self.inner.pending.lock().await.remove(&id);
        }
        response
    }

    pub async fn shutdown(&self) {
        self.shutting.store(true, Ordering::SeqCst);
        self.inner.shutdown_flag.store(true, Ordering::SeqCst);
        let _ = self.request("system.shutdown", json!({})).await;
        sleep(Duration::from_millis(300)).await;
        if let Some(child) = self.inner.child.lock().await.take() {
            let _ = child.kill().await;
        }
        if let Some(mut stdin) = self.inner.stdin.lock().await.take() {
            let _ = stdin.shutdown().await;
        }
    }
}

async fn spawn_process(spec: &SpawnSpec) -> Result<(Child, tokio::io::ChildStdout), String> {
    let mut command = Command::new(&spec.program);
    command
        .args(&spec.args)
        .current_dir(&spec.cwd)
        .stdin(std::process::Stdio::piped())
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::piped());
    for (key, value) in &spec.env {
        command.env(key, value);
    }
    let mut child = command.spawn().map_err(|e| format!("spawn sidecar: {e}"))?;
    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| "sidecar stdout unavailable".to_string())?;
    Ok((child, stdout))
}

async fn supervise(
    inner: Arc<Inner>,
    spec: SpawnSpec,
    app: AppHandle,
    first_stdout: Option<tokio::io::ChildStdout>,
) {
    let mut pending_first = first_stdout;
    let mut attempts: u32 = 0;

    loop {
        let (stdout, mut child) = if let Some(stdout) = pending_first.take() {
            let child = inner
                .child
                .lock()
                .await
                .take()
                .ok_or_else(|| "sidecar child missing".to_string())?;
            (stdout, child)
        } else {
            match spawn_process(&spec).await {
                Ok((mut child, stdout)) => {
                    if let Some(stdin) = child.stdin.take() {
                        *inner.stdin.lock().await = Some(stdin);
                    }
                    *inner.child.lock().await = Some(child);
                    (stdout, child)
                }
                Err(error) => {
                    emit_error(&app, &error);
                    if attempts >= 3 {
                        break;
                    }
                    attempts += 1;
                    sleep(Duration::from_millis(500 * attempts)).await;
                    continue;
                }
            }
        };

        let mut reader = BufReader::new(stdout);
        let mut line = String::new();
        loop {
            line.clear();
            match reader.read_line(&mut line).await {
                Ok(0) => break,
                Ok(_) => {
                    attempts = 0;
                    let trimmed = line.trim();
                    if trimmed.is_empty() {
                        continue;
                    }
                    match serde_json::from_str::<Value>(trimmed) {
                        Ok(value)
                            if value.get("type").and_then(|v| v.as_str()) == Some("response") =>
                        {
                            let id = value
                                .get("id")
                                .and_then(|v| v.as_str())
                                .unwrap_or_default()
                                .to_string();
                            let tx = inner.pending.lock().await.remove(&id);
                            if let Some(tx) = tx {
                                let parsed: Result<Response, String> =
                                    serde_json::from_value(value.clone()).map_err(|e| e.to_string());
                                let response = match parsed {
                                    Ok(response) => response,
                                    Err(error) => {
                                        let _ = tx.send(Err(format!("invalid response: {error}")));
                                        continue;
                                    }
                                };
                                let result = response.result_or_error().cloned().map_err(|message| {
                                    format!(
                                        "{}: {}",
                                        response
                                            .error
                                            .as_ref()
                                            .map(|e| e.code.as_str())
                                            .unwrap_or("ERROR"),
                                        message
                                    )
                                });
                                let _ = tx.send(result);
                            }
                        }
                        Ok(value) => {
                            let _ = app.emit(EVENT_CHANNEL, value);
                        }
                        Err(error) => eprintln!("[reactor] bad sidecar line: {error}"),
                    }
                }
                Err(error) => {
                    eprintln!("[reactor] sidecar read error: {error}");
                    break;
                }
            }
        }

        if let Some(child) = inner.child.lock().await.take() {
            let _ = child.kill().await;
        }
        if inner.shutdown_flag.load(Ordering::SeqCst) {
            break;
        }
        if attempts >= 3 {
            emit_error(&app, "sidecar stopped repeatedly; giving up");
            break;
        }
        attempts += 1;
        sleep(Duration::from_millis(500 * attempts)).await;
    }

    let _ = app.emit(
        EVENT_CHANNEL,
        json!({"type":"event","event":"system.error","payload":{"message":"sidecar stopped"}}),
    );
}

fn emit_error(app: &AppHandle, message: &str) {
    let _ = app.emit(
        EVENT_CHANNEL,
        json!({"type":"event","event":"system.error","payload":{"message":message}}),
    );
}