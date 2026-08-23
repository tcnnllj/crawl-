use serde::Serialize;
use std::{
    collections::VecDeque,
    io::{BufRead, BufReader, Read, Write},
    net::{SocketAddr, TcpStream},
    path::PathBuf,
    process::{Child, Command, Stdio},
    sync::{Arc, Mutex},
    thread,
    time::{Duration, Instant},
};
use tauri::{Manager, WindowEvent};

const HOST: &str = "127.0.0.1";
const PORT: u16 = 8765;
const STARTUP_TIMEOUT: Duration = Duration::from_secs(10);
const SHUTDOWN_TIMEOUT: Duration = Duration::from_secs(8);
const MAX_DIAGNOSTICS: usize = 100;

#[derive(Clone, Copy)]
enum BackendStatus {
    Starting,
    Ready,
    Disconnected,
    Error,
}

impl BackendStatus {
    fn as_str(self) -> &'static str {
        match self {
            Self::Starting => "starting",
            Self::Ready => "ready",
            Self::Disconnected => "disconnected",
            Self::Error => "error",
        }
    }
}

struct BackendState {
    child: Option<Child>,
    status: BackendStatus,
    token: String,
    diagnostics: VecDeque<String>,
    shutting_down: bool,
}

#[derive(Clone)]
struct BackendRuntime {
    inner: Arc<Mutex<BackendState>>,
    product_root: PathBuf,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct BackendSnapshot {
    status: String,
    base_url: String,
    token: Option<String>,
    diagnostics: Vec<String>,
}

impl BackendRuntime {
    fn new() -> Result<Self, String> {
        let product_root = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .and_then(|path| path.parent())
            .ok_or("无法解析产品目录。")?
            .to_path_buf();
        Ok(Self {
            inner: Arc::new(Mutex::new(BackendState {
                child: None,
                status: BackendStatus::Disconnected,
                token: session_token()?,
                diagnostics: VecDeque::with_capacity(MAX_DIAGNOSTICS),
                shutting_down: false,
            })),
            product_root,
        })
    }

    fn start(&self) -> Result<(), String> {
        {
            let state = self.inner.lock().expect("backend state poisoned");
            if matches!(state.status, BackendStatus::Starting | BackendStatus::Ready) {
                return Ok(());
            }
        }
        if TcpStream::connect_timeout(&address(), Duration::from_millis(150)).is_ok() {
            let mut state = self.inner.lock().expect("backend state poisoned");
            state.status = BackendStatus::Error;
            append_diagnostic(&mut state, "端口 8765 已被其他进程占用。".into());
            return Err("端口 8765 已被占用。".into());
        }

        let python = self.product_root.join(".venv").join(if cfg!(windows) {
            "Scripts/python.exe"
        } else {
            "bin/python"
        });
        if !python.is_file() {
            let mut state = self.inner.lock().expect("backend state poisoned");
            state.status = BackendStatus::Error;
            append_diagnostic(&mut state, "未找到产品 Python 环境。".into());
            return Err("未找到产品 Python 环境。".into());
        }
        let token = self
            .inner
            .lock()
            .expect("backend state poisoned")
            .token
            .clone();
        let mut command = Command::new(python);
        command
            .args(["-m", "backend.api"])
            .current_dir(&self.product_root)
            .env("MEDIACRAWLER_API_HOST", HOST)
            .env("MEDIACRAWLER_API_PORT", PORT.to_string())
            .env("MEDIACRAWLER_API_TOKEN", &token)
            .env("PYTHONUTF8", "1")
            .env("PYTHONDONTWRITEBYTECODE", "1")
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            command.creation_flags(0x08000000);
        }

        let mut child = match command.spawn() {
            Ok(child) => child,
            Err(error) => {
                let mut state = self.inner.lock().expect("backend state poisoned");
                state.status = BackendStatus::Error;
                append_diagnostic(&mut state, format!("本地服务启动失败：{error}"));
                return Err("无法启动本地服务。".into());
            }
        };
        if let Some(stdout) = child.stdout.take() {
            read_output(stdout, self.inner.clone());
        }
        if let Some(stderr) = child.stderr.take() {
            read_output(stderr, self.inner.clone());
        }
        {
            let mut state = self.inner.lock().expect("backend state poisoned");
            state.child = Some(child);
            state.status = BackendStatus::Starting;
            state.shutting_down = false;
            append_diagnostic(&mut state, "正在启动本地服务。".into());
        }
        self.monitor();
        Ok(())
    }

    fn monitor(&self) {
        let inner = self.inner.clone();
        thread::spawn(move || {
            let deadline = Instant::now() + STARTUP_TIMEOUT;
            loop {
                if child_exited(&inner) {
                    return;
                }
                if health_ready() {
                    let mut state = inner.lock().expect("backend state poisoned");
                    state.status = BackendStatus::Ready;
                    append_diagnostic(&mut state, "本地服务已就绪。".into());
                    break;
                }
                if Instant::now() >= deadline {
                    let mut state = inner.lock().expect("backend state poisoned");
                    if let Some(child) = state.child.as_mut() {
                        force_kill(child);
                    }
                    state.status = BackendStatus::Error;
                    append_diagnostic(&mut state, "本地服务启动超时。".into());
                    return;
                }
                thread::sleep(Duration::from_millis(200));
            }
            loop {
                if child_exited(&inner) {
                    return;
                }
                thread::sleep(Duration::from_millis(300));
            }
        });
    }

    fn stop(&self) -> bool {
        let (token, ready) = {
            let mut state = self.inner.lock().expect("backend state poisoned");
            state.shutting_down = true;
            (
                state.token.clone(),
                matches!(state.status, BackendStatus::Ready),
            )
        };
        if ready {
            let _ = http_request("POST", "/api/shutdown", Some(&token));
        }
        let deadline = Instant::now()
            + if ready {
                SHUTDOWN_TIMEOUT
            } else {
                Duration::ZERO
            };
        while Instant::now() < deadline {
            if child_exited(&self.inner) {
                self.finish_stop(false);
                return false;
            }
            thread::sleep(Duration::from_millis(100));
        }
        let forced = {
            let mut state = self.inner.lock().expect("backend state poisoned");
            if let Some(child) = state.child.as_mut() {
                if child.try_wait().ok().flatten().is_none() {
                    force_kill(child);
                    true
                } else {
                    false
                }
            } else {
                false
            }
        };
        self.finish_stop(forced);
        forced
    }

    fn finish_stop(&self, forced: bool) {
        let mut state = self.inner.lock().expect("backend state poisoned");
        state.child.take();
        state.status = BackendStatus::Disconnected;
        if forced {
            append_diagnostic(&mut state, "本地服务已强制停止。".into());
        }
    }

    fn restart(&self) -> Result<(), String> {
        self.stop();
        self.start()
    }

    fn snapshot(&self) -> BackendSnapshot {
        let state = self.inner.lock().expect("backend state poisoned");
        BackendSnapshot {
            status: state.status.as_str().into(),
            base_url: format!("http://{HOST}:{PORT}"),
            token: matches!(state.status, BackendStatus::Ready).then(|| state.token.clone()),
            diagnostics: state.diagnostics.iter().cloned().collect(),
        }
    }

    fn begin_shutdown(&self) -> bool {
        let mut state = self.inner.lock().expect("backend state poisoned");
        if state.shutting_down {
            return false;
        }
        state.shutting_down = true;
        true
    }
}

fn child_exited(inner: &Arc<Mutex<BackendState>>) -> bool {
    let mut state = inner.lock().expect("backend state poisoned");
    let result = match state.child.as_mut() {
        Some(child) => child.try_wait(),
        None => return true,
    };
    match result {
        Ok(Some(status)) => {
            state.status = if state.shutting_down {
                BackendStatus::Disconnected
            } else {
                BackendStatus::Error
            };
            append_diagnostic(&mut state, format!("本地服务已退出：{status}"));
            true
        }
        Ok(None) => false,
        Err(error) => {
            state.status = BackendStatus::Error;
            append_diagnostic(&mut state, format!("无法读取本地服务状态：{error}"));
            true
        }
    }
}

fn append_diagnostic(state: &mut BackendState, message: String) {
    if state.diagnostics.len() == MAX_DIAGNOSTICS {
        state.diagnostics.pop_front();
    }
    state
        .diagnostics
        .push_back(message.replace(&state.token, "***"));
}

fn read_output<R: Read + Send + 'static>(output: R, inner: Arc<Mutex<BackendState>>) {
    thread::spawn(move || {
        for line in BufReader::new(output).lines().map_while(Result::ok) {
            append_diagnostic(&mut inner.lock().expect("backend state poisoned"), line);
        }
    });
}

#[cfg(windows)]
fn force_kill(child: &mut Child) {
    use std::os::windows::process::CommandExt;

    let status = Command::new("taskkill")
        .args(["/PID", &child.id().to_string(), "/T", "/F"])
        .creation_flags(0x08000000)
        .status();
    if !status.is_ok_and(|value| value.success()) {
        let _ = child.kill();
    }
    let _ = child.wait();
}

#[cfg(not(windows))]
fn force_kill(child: &mut Child) {
    let _ = child.kill();
    let _ = child.wait();
}

fn address() -> SocketAddr {
    SocketAddr::from(([127, 0, 0, 1], PORT))
}

fn health_ready() -> bool {
    http_request("GET", "/api/health", None).is_ok_and(|response| {
        response.starts_with("HTTP/1.1 200")
            && response.contains("\"service\":\"mediacrawler-desktop\"")
    })
}

fn http_request(method: &str, path: &str, token: Option<&str>) -> std::io::Result<String> {
    let mut stream = TcpStream::connect_timeout(&address(), Duration::from_millis(500))?;
    stream.set_read_timeout(Some(Duration::from_secs(1)))?;
    stream.set_write_timeout(Some(Duration::from_secs(1)))?;
    let authorization = token
        .map(|value| format!("Authorization: Bearer {value}\r\n"))
        .unwrap_or_default();
    write!(
        stream,
        "{method} {path} HTTP/1.1\r\nHost: {HOST}:{PORT}\r\n{authorization}Content-Length: 0\r\nConnection: close\r\n\r\n"
    )?;
    let mut response = String::new();
    stream.read_to_string(&mut response)?;
    Ok(response)
}

fn session_token() -> Result<String, String> {
    let mut bytes = [0_u8; 32];
    getrandom::fill(&mut bytes).map_err(|_| "无法生成本地服务令牌。")?;
    Ok(bytes.iter().map(|byte| format!("{byte:02x}")).collect())
}

#[tauri::command]
fn backend_status(runtime: tauri::State<'_, BackendRuntime>) -> BackendSnapshot {
    runtime.snapshot()
}

#[tauri::command]
fn restart_backend(runtime: tauri::State<'_, BackendRuntime>) -> Result<(), String> {
    runtime.restart()
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .setup(|app| {
            let runtime = BackendRuntime::new()?;
            let _ = runtime.start();
            app.manage(runtime);
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![backend_status, restart_backend])
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                let runtime = window.state::<BackendRuntime>().inner().clone();
                if runtime.begin_shutdown() {
                    api.prevent_close();
                    let app = window.app_handle().clone();
                    let window = window.clone();
                    thread::spawn(move || {
                        runtime.stop();
                        let _ = window.close();
                        app.exit(0);
                    });
                }
            }
        })
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}

#[cfg(test)]
mod tests {
    use super::{append_diagnostic, session_token, BackendState, BackendStatus};
    use std::collections::VecDeque;

    #[test]
    fn token_is_random_hex() {
        let first = session_token().unwrap();
        let second = session_token().unwrap();
        assert_eq!(first.len(), 64);
        assert_ne!(first, second);
        assert!(first.bytes().all(|byte| byte.is_ascii_hexdigit()));
    }

    #[test]
    fn diagnostics_redact_session_token() {
        let mut state = BackendState {
            child: None,
            status: BackendStatus::Ready,
            token: "session-secret".into(),
            diagnostics: VecDeque::new(),
            shutting_down: false,
        };
        append_diagnostic(&mut state, "Authorization: session-secret".into());
        assert_eq!(state.diagnostics.pop_front().unwrap(), "Authorization: ***");
    }
}
