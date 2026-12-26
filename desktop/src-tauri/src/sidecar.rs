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

#[cfg(windows)]
use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};

use serde_json::{json, Value};
use tauri::{AppHandle, Emitter, Manager};
use tokio::{
    io::{AsyncBufReadExt, AsyncWriteExt, BufReader},
    process::{Child, ChildStderr, ChildStdin, ChildStdout, Command},
    sync::{oneshot, Mutex},
    time::sleep,
};

use crate::models::{Request, Response};

pub const EVENT_CHANNEL: &str = "reactor://event";

#[cfg(windows)]
struct ChildJob {
    handle: OwnedHandle,
}

#[cfg(windows)]
impl ChildJob {
    fn new() -> Result<Self, String> {
        use windows_sys::Win32::System::JobObjects::{
            CreateJobObjectW, JobObjectExtendedLimitInformation, SetInformationJobObject,
            JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        };

        let raw = unsafe { CreateJobObjectW(std::ptr::null(), std::ptr::null()) };
        if raw.is_null() {
            return Err(format!(
                "create backend job object: {}",
                std::io::Error::last_os_error()
            ));
        }
        let handle = unsafe { OwnedHandle::from_raw_handle(raw as _) };
        let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        let applied = unsafe {
            SetInformationJobObject(
                handle.as_raw_handle() as _,
                JobObjectExtendedLimitInformation,
                (&limits as *const JOBOBJECT_EXTENDED_LIMIT_INFORMATION).cast(),
                std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
            )
        };
        if applied == 0 {
            return Err(format!(
                "configure backend job object: {}",
                std::io::Error::last_os_error()
            ));
        }
        Ok(Self { handle })
    }

    fn assign(&self, child: &Child) -> Result<(), String> {
        use windows_sys::Win32::System::JobObjects::AssignProcessToJobObject;

        let process = child
            .raw_handle()
            .ok_or_else(|| "backend process exited before job assignment".to_string())?;
        let assigned =
            unsafe { AssignProcessToJobObject(self.handle.as_raw_handle() as _, process as _) };
        if assigned == 0 {
            return Err(format!(
                "assign backend process to job object: {}",
                std::io::Error::last_os_error()
            ));
        }
        Ok(())
    }
}

#[cfg(not(windows))]
struct ChildJob;

#[cfg(not(windows))]
impl ChildJob {
    fn new() -> Result<Self, String> {
        Ok(Self)
    }

    fn assign(&self, _child: &Child) -> Result<(), String> {
        Ok(())
    }
}

#[derive(Clone)]
pub struct SpawnSpec {
    pub program: String,
    pub args: Vec<String>,
    pub cwd: PathBuf,
    pub env: Vec<(String, String)>,
    pub clear_env: bool,
}

impl SpawnSpec {
    pub fn bundled(resource_dir: PathBuf, data_dir: PathBuf) -> Result<Self, String> {
        let cwd = resource_dir.join("resources").join("reactor-backend");
        let program = cwd.join("reactor-backend.exe");
        if !program.is_file() {
            return Err("bundled Python backend is missing".into());
        }
        let system_root = std::env::var("SYSTEMROOT")
            .map(PathBuf::from)
            .map_err(|_| "Windows system directory is unavailable".to_string())?;
        let system_root_string = system_root.to_string_lossy().to_string();
        let system_path = std::env::join_paths([system_root.join("System32"), system_root.clone()])
            .map_err(|_| "Windows system PATH could not be constructed".to_string())?;
        let process_path = std::env::var_os("PATH").unwrap_or(system_path);
        let env = vec![
            (
                "REACTOR_DATA_DIR".to_string(),
                data_dir.to_string_lossy().to_string(),
            ),
            (
                "REACTOR_CONFIG".to_string(),
                data_dir.join("reactor.yaml").to_string_lossy().to_string(),
            ),
            ("PYTHONUTF8".to_string(), "1".to_string()),
            ("PYTHONNOUSERSITE".to_string(), "1".to_string()),
            ("SYSTEMROOT".to_string(), system_root_string.clone()),
            ("WINDIR".to_string(), system_root_string),
            (
                "PATH".to_string(),
                process_path.to_string_lossy().to_string(),
            ),
            (
                "TEMP".to_string(),
                std::env::temp_dir().to_string_lossy().to_string(),
            ),
            (
                "TMP".to_string(),
                std::env::temp_dir().to_string_lossy().to_string(),
            ),
        ];
        Ok(Self {
            program: program.to_string_lossy().to_string(),
            args: Vec::new(),
            cwd,
            env,
            clear_env: true,
        })
    }

    pub fn for_app(app: &AppHandle) -> Result<Self, String> {
        if cfg!(debug_assertions) {
            return Ok(Self::dev());
        }
        let resource_dir = app
            .path()
            .resource_dir()
            .map_err(|error| format!("resolve packaged resources: {error}"))?;
        let data_dir = app
            .path()
            .app_data_dir()
            .map_err(|error| format!("resolve per-user data directory: {error}"))?;
        Self::bundled(resource_dir, data_dir)
    }

    pub fn dev() -> Self {
        let manifest = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
        let root = manifest.join("../..").canonicalize().unwrap_or(manifest);
        let data_dir = std::env::var("REACTOR_DATA_DIR").unwrap_or_else(|_| {
            std::env::var("LOCALAPPDATA").unwrap_or_else(|_| ".".into()) + "/ReActor"
        });
        let env = vec![
            (
                "PYTHONPATH".to_string(),
                root.join("src").to_string_lossy().to_string(),
            ),
            ("REACTOR_DATA_DIR".to_string(), data_dir),
            ("REACTOR_DEV_MODE".to_string(), "1".to_string()),
            ("PYTHONUTF8".to_string(), "1".to_string()),
            (
                "REACTOR_CONFIG".to_string(),
                std::env::var("REACTOR_CONFIG")
                    .unwrap_or_else(|_| root.join("reactmcp.yaml").to_string_lossy().to_string()),
            ),
        ];
        let project_python = root.join(".venv").join("Scripts").join("python.exe");
        let default_python = if project_python.is_file() {
            project_python.to_string_lossy().to_string()
        } else {
            "python".to_string()
        };
        Self {
            program: std::env::var("REACTOR_PYTHON").unwrap_or(default_python),
            args: vec!["-m".into(), "reactmcp.desktop.entrypoint".into()],
            cwd: root,
            env,
            clear_env: false,
        }
    }
}

struct Inner {
    stdin: Mutex<Option<ChildStdin>>,
    pending: Mutex<HashMap<String, oneshot::Sender<Result<Value, String>>>>,
    child: Mutex<Option<Child>>,
    job: ChildJob,
    shutdown_flag: AtomicBool,
}

pub struct RpcClient {
    inner: Arc<Inner>,
    shutting: AtomicBool,
}

impl RpcClient {
    pub async fn spawn(spec: SpawnSpec, app: AppHandle) -> Result<Self, String> {
        let job = ChildJob::new()?;
        let (mut child, stdout, stderr) = spawn_process(&spec, &job).await?;
        let stdin = child
            .stdin
            .take()
            .ok_or_else(|| "sidecar stdin unavailable".to_string())?;
        let inner = Arc::new(Inner {
            stdin: Mutex::new(Some(stdin)),
            pending: Mutex::new(HashMap::new()),
            child: Mutex::new(Some(child)),
            job,
            shutdown_flag: AtomicBool::new(false),
        });

        let supervisor_inner = inner.clone();
        let supervisor_app = app.clone();
        tauri::async_runtime::spawn(async move {
            supervise(
                supervisor_inner,
                spec,
                supervisor_app,
                Some(stdout),
                Some(stderr),
            )
            .await;
        });

        let client = Self {
            inner,
            shutting: AtomicBool::new(false),
        };
        let handshake = tokio::time::timeout(
            Duration::from_secs(10),
            client.request("system.hello", json!({})),
        )
        .await;
        match handshake {
            Ok(Ok(result)) if result.get("protocol_version").and_then(Value::as_u64) == Some(1) => {
                Ok(client)
            }
            Ok(Ok(_)) => {
                client.force_stop().await;
                Err("sidecar handshake returned an incompatible protocol version".into())
            }
            Ok(Err(error)) => {
                client.force_stop().await;
                Err(format!("sidecar handshake failed: {error}"))
            }
            Err(_) => {
                client.force_stop().await;
                Err("sidecar handshake timed out".into())
            }
        }
    }

    pub async fn request(&self, method: &str, params: Value) -> Result<Value, String> {
        self.request_internal(method, params, false).await
    }

    async fn request_internal(
        &self,
        method: &str,
        params: Value,
        allow_shutdown: bool,
    ) -> Result<Value, String> {
        if self.shutting.load(Ordering::SeqCst) && !allow_shutdown {
            return Err("sidecar is shutting down".into());
        }
        let id = uuid::Uuid::new_v4().to_string();
        let payload = serde_json::to_string(&Request {
            protocol_version: 1,
            id: id.clone(),
            method: method.to_string(),
            params,
        })
        .map_err(|e| format!("serialize request: {e}"))?;
        if payload.len() + 1 > 1_000_000 {
            return Err("request exceeds the IPC message limit".into());
        }
        let (tx, rx) = oneshot::channel();
        {
            let mut pending = self.inner.pending.lock().await;
            if pending.len() >= 128 {
                return Err("too many pending sidecar requests".into());
            }
            pending.insert(id.clone(), tx);
        }

        let write = async {
            let mut stdin_guard = self.inner.stdin.lock().await;
            let stdin = stdin_guard.as_mut().ok_or_else(|| {
                std::io::Error::new(std::io::ErrorKind::BrokenPipe, "sidecar stdin is closed")
            })?;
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

    async fn force_stop(&self) {
        self.shutting.store(true, Ordering::SeqCst);
        self.inner.shutdown_flag.store(true, Ordering::SeqCst);
        if let Some(mut stdin) = self.inner.stdin.lock().await.take() {
            let _ = stdin.shutdown().await;
        }
        if let Some(mut child) = self.inner.child.lock().await.take() {
            let _ = child.kill().await;
            let _ = child.wait().await;
        }
        fail_pending(&self.inner, "sidecar stopped").await;
    }

    pub async fn shutdown(&self) {
        if self.shutting.swap(true, Ordering::SeqCst) {
            return;
        }
        self.inner.shutdown_flag.store(true, Ordering::SeqCst);
        let _ = tokio::time::timeout(
            Duration::from_secs(3),
            self.request_internal("system.shutdown", json!({}), true),
        )
        .await;
        if let Some(mut stdin) = self.inner.stdin.lock().await.take() {
            let _ = stdin.shutdown().await;
        }
        let child = self.inner.child.lock().await.take();
        if let Some(mut child) = child {
            if tokio::time::timeout(Duration::from_secs(5), child.wait())
                .await
                .is_err()
            {
                let _ = child.kill().await;
                let _ = child.wait().await;
            }
        }
        fail_pending(&self.inner, "sidecar stopped").await;
    }
}

async fn fail_pending(inner: &Inner, message: &str) {
    let pending = std::mem::take(&mut *inner.pending.lock().await);
    for (_, sender) in pending {
        let _ = sender.send(Err(message.to_string()));
    }
}

async fn spawn_process(
    spec: &SpawnSpec,
    job: &ChildJob,
) -> Result<(Child, ChildStdout, ChildStderr), String> {
    let mut command = Command::new(&spec.program);
    if spec.clear_env {
        command.env_clear();
    }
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
    if let Err(error) = job.assign(&child) {
        let _ = child.kill().await;
        let _ = child.wait().await;
        return Err(error);
    }
    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| "sidecar stdout unavailable".to_string())?;
    let stderr = child
        .stderr
        .take()
        .ok_or_else(|| "sidecar stderr unavailable".to_string())?;
    Ok((child, stdout, stderr))
}

async fn supervise(
    inner: Arc<Inner>,
    spec: SpawnSpec,
    app: AppHandle,
    first_stdout: Option<ChildStdout>,
    first_stderr: Option<ChildStderr>,
) {
    let mut pending_first = first_stdout;
    let mut pending_stderr = first_stderr;
    let mut attempts: u32 = 0;

    loop {
        let (stdout, stderr) =
            if let (Some(stdout), Some(stderr)) = (pending_first.take(), pending_stderr.take()) {
                (stdout, stderr)
            } else {
                match spawn_process(&spec, &inner.job).await {
                    Ok((mut child, stdout, stderr)) => {
                        if let Some(stdin) = child.stdin.take() {
                            *inner.stdin.lock().await = Some(stdin);
                        }
                        *inner.child.lock().await = Some(child);
                        (stdout, stderr)
                    }
                    Err(error) => {
                        emit_error(&app, &error);
                        if attempts >= 3 {
                            break;
                        }
                        attempts += 1;
                        sleep(Duration::from_millis(500 * u64::from(attempts))).await;
                        continue;
                    }
                }
            };

        // Drain backend diagnostics so a full stderr pipe cannot block the
        // protocol. User-facing errors travel through the redacted IPC path.
        let stderr_task = tauri::async_runtime::spawn(async move {
            let mut reader = stderr;
            let mut sink = tokio::io::sink();
            let _ = tokio::io::copy(&mut reader, &mut sink).await;
        });
        let process_started = std::time::Instant::now();
        let mut reader = BufReader::new(stdout);
        loop {
            match read_frame(&mut reader, 1_000_000).await {
                Ok(Some(line)) => match serde_json::from_slice::<Value>(&line) {
                    Ok(value) if value.get("type").and_then(|v| v.as_str()) == Some("response") => {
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
                    Err(_) => {
                        emit_error(&app, "sidecar sent an invalid protocol frame");
                        break;
                    }
                },
                Ok(None) => break,
                Err(_) => {
                    emit_error(
                        &app,
                        "sidecar frame exceeded the protocol limit or ended early",
                    );
                    break;
                }
            }
        }

        fail_pending(&inner, "sidecar exited before replying").await;
        if let Some(mut child) = inner.child.lock().await.take() {
            if child.try_wait().ok().flatten().is_none() {
                let _ = child.kill().await;
            }
            let _ = child.wait().await;
        }
        let _ = stderr_task.await;
        if inner.shutdown_flag.load(Ordering::SeqCst) {
            break;
        }
        if process_started.elapsed() >= Duration::from_secs(60) {
            attempts = 0;
        }
        if attempts >= 3 {
            emit_error(&app, "sidecar stopped repeatedly; giving up");
            break;
        }
        attempts += 1;
        sleep(Duration::from_millis(500 * u64::from(attempts))).await;
    }

    let _ = app.emit(
        EVENT_CHANNEL,
        json!({"type":"event","event":"system.error","payload":{"message":"sidecar stopped"}}),
    );
}

async fn read_frame(
    reader: &mut BufReader<ChildStdout>,
    limit: usize,
) -> std::io::Result<Option<Vec<u8>>> {
    let mut line = Vec::new();
    loop {
        let (consumed, finished) = {
            let buffer = reader.fill_buf().await?;
            if buffer.is_empty() {
                if line.is_empty() {
                    return Ok(None);
                }
                return Err(std::io::Error::new(
                    std::io::ErrorKind::UnexpectedEof,
                    "incomplete sidecar frame",
                ));
            }
            let consumed = buffer
                .iter()
                .position(|byte| *byte == b'\n')
                .map_or(buffer.len(), |index| index + 1);
            if line.len().saturating_add(consumed) > limit {
                return Err(std::io::Error::new(
                    std::io::ErrorKind::InvalidData,
                    "sidecar frame too large",
                ));
            }
            line.extend_from_slice(&buffer[..consumed]);
            (consumed, buffer[consumed - 1] == b'\n')
        };
        reader.consume(consumed);
        if finished {
            return Ok(Some(line));
        }
    }
}

fn emit_error(app: &AppHandle, message: &str) {
    let _ = app.emit(
        EVENT_CHANNEL,
        json!({"type":"event","event":"system.error","payload":{"message":message}}),
    );
}

#[cfg(all(test, windows))]
mod tests {
    use super::ChildJob;
    use std::{
        process::Stdio,
        time::{Duration, Instant},
    };
    use tokio::{process::Command, time::timeout};

    #[tokio::test]
    async fn closing_the_job_terminates_its_child_process() {
        let job = ChildJob::new().expect("job object");
        let mut child = Command::new(r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe")
            .args(["-NoProfile", "-Command", "Start-Sleep -Seconds 30"])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .expect("sleep child");
        job.assign(&child).expect("assign child to job");
        assert!(child.try_wait().expect("check child").is_none());

        let started = Instant::now();
        drop(job);

        let _status = match timeout(Duration::from_secs(3), child.wait()).await {
            Ok(status) => status.expect("wait for child"),
            Err(_) => {
                let _ = child.kill().await;
                let _ = child.wait().await;
                panic!("job did not terminate child");
            }
        };
        assert!(started.elapsed() < Duration::from_secs(3));
    }
}

#[cfg(test)]
mod spawn_spec_tests {
    use super::SpawnSpec;

    #[cfg(windows)]
    #[test]
    fn bundled_backend_uses_resource_and_user_data_paths() {
        let root =
            std::env::temp_dir().join(format!("ReActor Tests_日本語-{}", uuid::Uuid::new_v4()));
        let resource_dir = root.join("installed resources");
        let backend_dir = resource_dir.join("resources").join("reactor-backend");
        let data_dir = root.join("user data with spaces_用户");
        std::fs::create_dir_all(&backend_dir).expect("create fake resource directory");
        std::fs::write(backend_dir.join("reactor-backend.exe"), b"test executable")
            .expect("create fake executable");

        let spec =
            SpawnSpec::bundled(resource_dir, data_dir.clone()).expect("resolve bundled backend");

        assert_eq!(
            spec.program,
            backend_dir
                .join("reactor-backend.exe")
                .to_string_lossy()
                .to_string()
        );
        assert_eq!(spec.cwd, backend_dir);
        assert!(spec.env.contains(&(
            "REACTOR_DATA_DIR".to_string(),
            data_dir.to_string_lossy().to_string()
        )));
        assert!(spec.env.contains(&(
            "REACTOR_CONFIG".to_string(),
            data_dir.join("reactor.yaml").to_string_lossy().to_string()
        )));
        assert!(spec
            .env
            .contains(&("PYTHONUTF8".to_string(), "1".to_string())));
        assert!(spec.clear_env);
        assert!(spec.env.iter().any(|(key, _)| key == "SYSTEMROOT"));
        if let Some(inherited_path) = std::env::var_os("PATH") {
            let expected_path = inherited_path.to_string_lossy().into_owned();
            assert!(spec
                .env
                .iter()
                .any(|(key, value)| { key == "PATH" && value == &expected_path }));
        }
        assert!(spec
            .env
            .iter()
            .all(|(key, _)| !matches!(key.as_str(), "AI_API_KEY" | "OPENROUTER_API_KEY")));
        std::fs::remove_dir_all(root).expect("remove fake resource directory");
    }

    #[cfg(windows)]
    #[test]
    fn bundled_backend_refuses_to_start_without_its_executable() {
        let root =
            std::env::temp_dir().join(format!("ReActor Tests_日本語-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(root.join("resources").join("reactor-backend"))
            .expect("create fake resource directory");

        assert!(SpawnSpec::bundled(root.clone(), root.join("data")).is_err());

        std::fs::remove_dir_all(root).expect("remove fake resource directory");
    }
}
