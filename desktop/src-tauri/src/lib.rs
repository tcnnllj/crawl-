use serde::Serialize;
use std::{
    collections::VecDeque,
    io::{BufRead, BufReader, Read, Write},
    net::{SocketAddr, TcpStream},
    path::{Path, PathBuf},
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
const READY_PREFIX: &str = "MEDIACRAWLER_READY:";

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
    readiness_token: Option<String>,
    diagnostics: VecDeque<String>,
    shutting_down: bool,
}

#[derive(Clone)]
struct BackendRuntime {
    inner: Arc<Mutex<BackendState>>,
    launch: BackendLaunch,
}

#[derive(Clone)]
struct BackendLaunch {
    executable: PathBuf,
    arguments: Vec<String>,
    working_directory: PathBuf,
    environment: Vec<(String, String)>,
    engine_root: PathBuf,
    packaged: bool,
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
    fn new(app: &tauri::App) -> Result<Self, String> {
        let app_root = app
            .path()
            .app_local_data_dir()
            .map_err(|error| format!("无法解析用户数据目录：{error}"))?;
        let data_root = app_root.join("data");
        prepare_data_layout(&data_root)?;

        let launch = if cfg!(debug_assertions) {
            let product_root = find_development_root().ok_or("无法解析开发产品目录。")?;
            let engine_root = product_root
                .parent()
                .ok_or("无法解析开发爬虫目录。")?
                .join("MediaCrawler-main");
            BackendLaunch {
                executable: product_root.join(".venv").join(if cfg!(windows) {
                    "Scripts/python.exe"
                } else {
                    "bin/python"
                }),
                arguments: vec!["-m".into(), "backend.api".into()],
                working_directory: product_root,
                environment: vec![
                    (
                        "MEDIACRAWLER_DATA_ROOT".into(),
                        data_root.display().to_string(),
                    ),
                    (
                        "MEDIACRAWLER_ENGINE_ROOT".into(),
                        engine_root.display().to_string(),
                    ),
                ],
                engine_root,
                packaged: false,
            }
        } else {
            let resource_root = app
                .path()
                .resource_dir()
                .map_err(|error| format!("无法解析应用资源目录：{error}"))?;
            let engine_root = resource_root.join("engine");
            let executable = resource_root.join(if cfg!(windows) {
                "backend.exe"
            } else {
                "backend"
            });
            BackendLaunch {
                executable: executable.clone(),
                arguments: Vec::new(),
                working_directory: resource_root,
                environment: vec![
                    ("MEDIACRAWLER_RUNTIME_MODE".into(), "packaged".into()),
                    (
                        "MEDIACRAWLER_DATA_ROOT".into(),
                        data_root.display().to_string(),
                    ),
                    (
                        "MEDIACRAWLER_RESULTS_ROOT".into(),
                        data_root.join("results").display().to_string(),
                    ),
                    (
                        "MEDIACRAWLER_CRAWLER_WORK_ROOT".into(),
                        data_root.join("browser_profiles").display().to_string(),
                    ),
                    (
                        "MEDIACRAWLER_ENGINE_ROOT".into(),
                        engine_root.display().to_string(),
                    ),
                    (
                        "MEDIACRAWLER_CRAWLER_EXECUTABLE".into(),
                        executable.display().to_string(),
                    ),
                ],
                engine_root,
                packaged: true,
            }
        };
        Ok(Self {
            inner: Arc::new(Mutex::new(BackendState {
                child: None,
                status: BackendStatus::Disconnected,
                token: session_token()?,
                readiness_token: None,
                diagnostics: VecDeque::with_capacity(MAX_DIAGNOSTICS),
                shutting_down: false,
            })),
            launch,
        })
    }

    fn start(&self) -> Result<(), String> {
        {
            let state = self.inner.lock().expect("backend state poisoned");
            if start_is_owned(&state) {
                return Ok(());
            }
        }
        if TcpStream::connect_timeout(&address(), Duration::from_millis(150)).is_ok() {
            let mut state = self.inner.lock().expect("backend state poisoned");
            if start_is_owned(&state) {
                return Ok(());
            }
            state.status = BackendStatus::Error;
            append_diagnostic(&mut state, "端口 8765 已被其他进程占用。".into());
            return Err("端口 8765 已被占用。".into());
        }

        let engine_marker = self.launch.engine_root.join(if self.launch.packaged {
            "runtime-manifest.json"
        } else {
            "main.py"
        });
        if !self.launch.executable.is_file() || !engine_marker.is_file() {
            let mut state = self.inner.lock().expect("backend state poisoned");
            if start_is_owned(&state) {
                return Ok(());
            }
            state.status = BackendStatus::Error;
            append_diagnostic(&mut state, "本地服务或爬虫资源缺失。".into());
            return Err("本地服务或爬虫资源缺失。".into());
        }
        let token = session_token()?;
        let readiness_token = session_token()?;
        let mut command = Command::new(&self.launch.executable);
        command
            .args(&self.launch.arguments)
            .current_dir(&self.launch.working_directory)
            .env("MEDIACRAWLER_API_HOST", HOST)
            .env("MEDIACRAWLER_API_PORT", PORT.to_string())
            .env("MEDIACRAWLER_API_TOKEN", &token)
            .env("MEDIACRAWLER_READY_TOKEN", &readiness_token)
            .env("PYTHONUTF8", "1")
            .env("PYTHONDONTWRITEBYTECODE", "1")
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        for (key, value) in &self.launch.environment {
            command.env(key, value);
        }
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            command.creation_flags(0x08000000);
        }

        // Hold this lock through spawn and child registration so simultaneous restart requests
        // cannot leave an unowned sidecar behind.
        let (stdout, stderr, child_id) = {
            let mut state = self.inner.lock().expect("backend state poisoned");
            if !reserve_start(&mut state, token, readiness_token.clone()) {
                return Ok(());
            }
            let mut child = match command.spawn() {
                Ok(child) => child,
                Err(error) => {
                    state.readiness_token = None;
                    state.status = BackendStatus::Error;
                    append_diagnostic(&mut state, format!("本地服务启动失败：{error}"));
                    return Err("无法启动本地服务。".into());
                }
            };
            let stdout = child.stdout.take();
            let stderr = child.stderr.take();
            let child_id = child.id();
            state.child = Some(child);
            append_diagnostic(&mut state, "正在启动本地服务。".into());
            (stdout, stderr, child_id)
        };
        if let Some(stdout) = stdout {
            read_output(stdout, self.inner.clone(), Some(readiness_token));
        }
        if let Some(stderr) = stderr {
            read_output(stderr, self.inner.clone(), None);
        }
        self.monitor(child_id);
        Ok(())
    }

    fn monitor(&self, child_id: u32) {
        let inner = self.inner.clone();
        thread::spawn(move || {
            let deadline = Instant::now() + STARTUP_TIMEOUT;
            loop {
                if child_exited(&inner, Some(child_id)) {
                    return;
                }
                if matches!(
                    inner.lock().expect("backend state poisoned").status,
                    BackendStatus::Ready
                ) {
                    break;
                }
                if Instant::now() >= deadline {
                    let mut state = inner.lock().expect("backend state poisoned");
                    if current_child_id(&state) != Some(child_id) {
                        return;
                    }
                    if let Some(child) = state.child.as_mut() {
                        force_kill(child);
                    }
                    state.readiness_token = None;
                    state.status = BackendStatus::Error;
                    append_diagnostic(&mut state, "本地服务启动超时。".into());
                    return;
                }
                thread::sleep(Duration::from_millis(200));
            }
            loop {
                if child_exited(&inner, Some(child_id)) {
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
            let ready = matches!(state.status, BackendStatus::Ready) && child_running(&mut state);
            (state.token.clone(), ready)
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
            if child_exited(&self.inner, None) {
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
        state.readiness_token = None;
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
        let mut state = self.inner.lock().expect("backend state poisoned");
        let ready = matches!(state.status, BackendStatus::Ready) && child_running(&mut state);
        BackendSnapshot {
            status: state.status.as_str().into(),
            base_url: format!("http://{HOST}:{PORT}"),
            token: ready.then(|| state.token.clone()),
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

fn start_is_owned(state: &BackendState) -> bool {
    matches!(state.status, BackendStatus::Starting | BackendStatus::Ready)
}

fn reserve_start(state: &mut BackendState, token: String, readiness_token: String) -> bool {
    if start_is_owned(state) {
        return false;
    }
    state.token = token;
    state.readiness_token = Some(readiness_token);
    state.status = BackendStatus::Starting;
    state.shutting_down = false;
    true
}

fn current_child_id(state: &BackendState) -> Option<u32> {
    state.child.as_ref().map(|child| child.id())
}

fn child_exited(inner: &Arc<Mutex<BackendState>>, expected_child_id: Option<u32>) -> bool {
    let mut state = inner.lock().expect("backend state poisoned");
    if expected_child_id.is_some() && current_child_id(&state) != expected_child_id {
        return true;
    }
    !child_running(&mut state)
}

fn child_running(state: &mut BackendState) -> bool {
    let result = match state.child.as_mut() {
        Some(child) => child.try_wait(),
        None => return false,
    };
    match result {
        Ok(Some(status)) => {
            state.status = if state.shutting_down {
                BackendStatus::Disconnected
            } else {
                BackendStatus::Error
            };
            state.readiness_token = None;
            append_diagnostic(state, format!("本地服务已退出：{status}"));
            false
        }
        Ok(None) => true,
        Err(error) => {
            state.status = BackendStatus::Error;
            state.readiness_token = None;
            append_diagnostic(state, format!("无法读取本地服务状态：{error}"));
            false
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

fn read_output<R: Read + Send + 'static>(
    output: R,
    inner: Arc<Mutex<BackendState>>,
    readiness_token: Option<String>,
) {
    thread::spawn(move || {
        let mut reader = BufReader::new(output);
        let mut line = Vec::new();
        loop {
            line.clear();
            match reader.read_until(b'\n', &mut line) {
                Ok(0) | Err(_) => return,
                Ok(_) => {
                    if let (Some(readiness_token), Ok(line)) =
                        (readiness_token.as_deref(), std::str::from_utf8(&line))
                    {
                        accept_readiness(
                            &mut inner.lock().expect("backend state poisoned"),
                            line.trim_end_matches(['\r', '\n']),
                            readiness_token,
                        );
                    }
                }
            }
        }
    });
}

fn accept_readiness(state: &mut BackendState, line: &str, readiness_token: &str) {
    if !matches!(state.status, BackendStatus::Starting)
        || state.readiness_token.as_deref() != Some(readiness_token)
        || line.strip_prefix(READY_PREFIX) != Some(readiness_token)
    {
        return;
    }
    state.readiness_token = None;
    state.status = BackendStatus::Ready;
    append_diagnostic(state, "本地服务已就绪。".into());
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

fn prepare_data_layout(data_root: &Path) -> Result<(), String> {
    for directory in [
        data_root.to_path_buf(),
        data_root.join("tasks"),
        data_root.join("exports"),
        data_root.join("logs"),
        data_root.join("browser_profiles"),
        data_root.join("results"),
    ] {
        std::fs::create_dir_all(&directory)
            .map_err(|error| format!("无法创建用户数据目录 {}：{error}", directory.display()))?;
    }
    Ok(())
}

fn find_development_root() -> Option<PathBuf> {
    if let Some(root) = std::env::var_os("MEDIACRAWLER_DEV_ROOT").map(PathBuf::from) {
        return root.join("backend/api.py").is_file().then_some(root);
    }
    let current = std::env::current_dir().ok()?;
    for ancestor in current.ancestors() {
        if ancestor.join("backend/api.py").is_file() {
            return Some(ancestor.to_path_buf());
        }
        let candidate = ancestor.join("MediaCrawler-Desktop");
        if candidate.join("backend/api.py").is_file() {
            return Some(candidate);
        }
    }
    None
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
            let runtime = BackendRuntime::new(app)?;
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
    use super::{
        accept_readiness, append_diagnostic, prepare_data_layout, reserve_start, session_token,
        BackendState, BackendStatus, READY_PREFIX,
    };
    use std::collections::VecDeque;

    fn state(status: BackendStatus) -> BackendState {
        BackendState {
            child: None,
            status,
            token: "session-secret".into(),
            readiness_token: Some("ready-secret".into()),
            diagnostics: VecDeque::new(),
            shutting_down: false,
        }
    }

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
        let mut state = state(BackendStatus::Ready);
        append_diagnostic(&mut state, "Authorization: session-secret".into());
        assert_eq!(state.diagnostics.pop_front().unwrap(), "Authorization: ***");
    }

    #[test]
    fn start_reservation_keeps_the_first_owned_child_tokens() {
        let mut state = state(BackendStatus::Disconnected);
        state.readiness_token = None;
        assert!(reserve_start(
            &mut state,
            "first-session".into(),
            "first-ready".into(),
        ));
        assert!(!reserve_start(
            &mut state,
            "second-session".into(),
            "second-ready".into(),
        ));
        assert_eq!(state.token, "first-session");
        assert_eq!(state.readiness_token.as_deref(), Some("first-ready"));
        assert!(matches!(state.status, BackendStatus::Starting));
    }

    #[test]
    fn readiness_requires_the_current_child_secret_and_drops_raw_output() {
        let mut state = state(BackendStatus::Starting);
        accept_readiness(&mut state, "untrusted output", "ready-secret");
        accept_readiness(
            &mut state,
            &format!("{READY_PREFIX}wrong-secret"),
            "ready-secret",
        );
        assert!(matches!(state.status, BackendStatus::Starting));
        assert!(state.diagnostics.is_empty());

        accept_readiness(
            &mut state,
            &format!("{READY_PREFIX}ready-secret"),
            "ready-secret",
        );
        assert!(matches!(state.status, BackendStatus::Ready));
        assert_eq!(state.diagnostics.as_slices().0, ["本地服务已就绪。"]);

        state.status = BackendStatus::Starting;
        state.readiness_token = Some("new-secret".into());
        accept_readiness(
            &mut state,
            &format!("{READY_PREFIX}ready-secret"),
            "ready-secret",
        );
        assert!(matches!(state.status, BackendStatus::Starting));
    }

    #[test]
    fn data_layout_is_upgrade_safe() {
        let root =
            std::env::temp_dir().join(format!("mediacrawler-layout-{}", session_token().unwrap()));
        prepare_data_layout(&root).unwrap();
        std::fs::write(root.join("tasks/keep.txt"), "keep").unwrap();
        prepare_data_layout(&root).unwrap();
        assert_eq!(
            std::fs::read_to_string(root.join("tasks/keep.txt")).unwrap(),
            "keep"
        );
        for directory in ["exports", "logs", "browser_profiles", "results"] {
            assert!(root.join(directory).is_dir());
        }
        std::fs::remove_dir_all(root).unwrap();
    }
}
