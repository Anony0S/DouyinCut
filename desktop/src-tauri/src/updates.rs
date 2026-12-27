pub(crate) mod files;
use reqwest::{blocking::Client, redirect::Policy, StatusCode, Url};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::{
    collections::VecDeque,
    fs::{self, File},
    io::{Read, Write},
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc, Mutex,
    },
    time::{Duration, Instant},
};
use tauri::Manager;

const RELEASE_API: &str = "https://api.github.com/repos/Anony0S/DouyinCut/releases/latest";
const DOWNLOAD_ROOT: &str = "https://github.com/Anony0S/DouyinCut/releases/download/";
const MAX_INSTALLER_SIZE: u64 = 2 * 1024 * 1024 * 1024;
const PERIODIC_CHECK_INTERVAL: Duration = Duration::from_secs(6 * 60 * 60);
const MIN_AUTO_CHECK_GAP: Duration = Duration::from_secs(60 * 60);
const SPEED_WINDOW: Duration = Duration::from_secs(2);
const SPEED_MIN_SAMPLE_GAP: Duration = Duration::from_millis(100);
const SPEED_WARMUP: Duration = Duration::from_millis(250);
const SPEED_STALL_TIMEOUT: Duration = Duration::from_millis(2500);

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum CheckOrigin {
    Manual,
    Automatic,
}

#[derive(Default)]
pub(crate) struct SpeedSampler {
    samples: VecDeque<(Instant, u64)>,
}

impl SpeedSampler {
    pub(crate) fn reset(&mut self) {
        self.samples.clear();
    }

    pub(crate) fn record(&mut self, bytes: u64, now: Instant) -> u64 {
        if let Some(last) = self.samples.back_mut() {
            if bytes < last.1 {
                self.samples.clear();
                self.samples.push_back((now, bytes));
                return 0;
            }
            if now.saturating_duration_since(last.0) < SPEED_MIN_SAMPLE_GAP {
                last.1 = bytes;
            } else {
                self.samples.push_back((now, bytes));
            }
        } else {
            self.samples.push_back((now, bytes));
        }
        while self.samples.len() > 2
            && self
                .samples
                .front()
                .is_some_and(|first| now.saturating_duration_since(first.0) > SPEED_WINDOW)
        {
            self.samples.pop_front();
        }
        self.current(now)
    }

    pub(crate) fn current(&self, now: Instant) -> u64 {
        let (Some(first), Some(last)) = (self.samples.front(), self.samples.back()) else {
            return 0;
        };
        if now.saturating_duration_since(last.0) > SPEED_STALL_TIMEOUT {
            return 0;
        }
        let elapsed = now.saturating_duration_since(first.0);
        if elapsed < SPEED_WARMUP {
            return 0;
        }
        let delta = last.1.saturating_sub(first.1);
        if delta == 0 {
            return 0;
        }
        ((delta as f64) / elapsed.as_secs_f64()).round() as u64
    }
}

#[derive(Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct UpdateStatus {
    phase: String,
    current_version: String,
    latest_version: Option<String>,
    notes: String,
    has_update: bool,
    downloaded_bytes: u64,
    total_bytes: u64,
    download_speed_bps: u64,
    plan_ready: bool,
    message: String,
    automatic: bool,
    incremental: bool,
    changed_files: usize,
    full_bytes: u64,
}

impl Default for UpdateStatus {
    fn default() -> Self {
        Self {
            phase: "idle".into(),
            automatic: true,
            incremental: false,
            changed_files: 0,
            full_bytes: 0,
            current_version: env!("DOUYINCUT_VERSION").into(),
            latest_version: None,
            notes: String::new(),
            has_update: false,
            downloaded_bytes: 0,
            total_bytes: 0,
            download_speed_bps: 0,
            plan_ready: false,
            message: String::new(),
        }
    }
}

#[derive(Clone)]
struct Candidate {
    assets: Option<files::Assets>,
    version: String,
    url: String,
    checksum_url: String,
    filename: String,
    size: u64,
}

#[derive(Default)]
struct UpdateState {
    stopping: bool,
    download_done: Option<std::sync::mpsc::Receiver<()>>,
    status: UpdateStatus,
    candidate: Option<Candidate>,
    stage: Option<files::Stage>,
    verified: Option<(PathBuf, String, u64)>,
    speed: SpeedSampler,
    check_seq: u64,
    last_check_at: Option<Instant>,
    suppressed_auto_version: Option<String>,
    notified_ready_version: Option<String>,
}

#[derive(Default)]
pub struct UpdateHost {
    state: Mutex<UpdateState>,
    cancelled: AtomicBool,
    stop_notify: Arc<tokio::sync::Notify>,
}

impl UpdateHost {
    pub fn begin_shutdown(&self) {
        if let Ok(mut state) = self.state.lock() {
            state.stopping = true;
        }
        self.cancelled.store(true, Ordering::SeqCst);
        self.stop_notify.notify_waiters();
    }

    pub fn shutdown(&self) {
        let done = {
            let mut state = self.state.lock().unwrap_or_else(|e| e.into_inner());
            state.stopping = true;
            self.cancelled.store(true, Ordering::SeqCst);
            self.stop_notify.notify_waiters();
            state.download_done.take()
        };
        // Exit runs on the UI thread. Let the async worker release its files
        // without holding the state lock it needs to report cancellation.
        if let Some(done) = done {
            let _ = done.recv_timeout(Duration::from_secs(10));
        }
        self.change(|s| {
            s.stage = None;
            s.speed.reset();
            s.status.download_speed_bps = 0;
        });
    }

    fn change(&self, change: impl FnOnce(&mut UpdateState)) {
        if let Ok(mut state) = self.state.lock() {
            change(&mut state);
        }
    }

    pub(crate) fn record_download_progress(&self, bytes: u64) {
        let now = Instant::now();
        self.change(|state| {
            state.status.downloaded_bytes = bytes;
            state.status.download_speed_bps = state.speed.record(bytes, now);
        });
    }
}

fn notify_workbench_status_changed(app: &tauri::AppHandle) {
    if let Some(main) = app
        .get_webview_window("workbench")
        .or_else(|| app.get_webview_window("main"))
    {
        let _ = main.eval("window.dispatchEvent(new Event('douyincut-update-status-changed'))");
    }
}

#[derive(Deserialize)]
struct Release {
    tag_name: String,
    draft: bool,
    prerelease: bool,
    body: Option<String>,
    assets: Vec<Asset>,
}

#[derive(Deserialize)]
struct Asset {
    name: String,
    browser_download_url: String,
    size: u64,
}

fn trusted_url(url: &Url) -> bool {
    url.scheme() == "https"
        && url.port_or_known_default() == Some(443)
        && url.username().is_empty()
        && url.password().is_none()
        && matches!(
            url.host_str(),
            Some(
                "api.github.com"
                    | "github.com"
                    | "release-assets.githubusercontent.com"
                    | "objects.githubusercontent.com"
            )
        )
}

fn redirects() -> Policy {
    Policy::custom(|attempt| {
        if attempt.previous().len() >= 5 || !trusted_url(attempt.url()) {
            attempt.error("更新下载重定向到了不受信任的地址")
        } else {
            attempt.follow()
        }
    })
}

fn client(timeout: Duration) -> Result<Client, String> {
    Client::builder()
        .user_agent(concat!("DouyinCut/", env!("DOUYINCUT_VERSION")))
        .connect_timeout(Duration::from_secs(10))
        .timeout(timeout)
        .redirect(redirects())
        .build()
        .map_err(|error| format!("无法建立更新连接：{error}"))
}

fn read_limited(response: reqwest::blocking::Response, max: u64) -> Result<Vec<u8>, String> {
    let mut bytes = Vec::new();
    response
        .take(max + 1)
        .read_to_end(&mut bytes)
        .map_err(|e| format!("读取更新响应失败：{e}"))?;
    if bytes.len() as u64 > max {
        return Err("更新响应过大".into());
    }
    Ok(bytes)
}

fn release_candidate(
    release: Release,
    current: &str,
) -> Result<(UpdateStatus, Option<Candidate>), String> {
    if release.draft || release.prerelease {
        return Err("更新源未返回正式发行版".into());
    }
    let version = release
        .tag_name
        .strip_prefix('v')
        .ok_or("标签缺少 v 前缀")?;
    let latest = semver::Version::parse(version)
        .map_err(|_| "Release 标签必须为 v加三段式版本号，例如 v0.2.137")?;
    if !latest.pre.is_empty() || !latest.build.is_empty() {
        return Err("正式版标签不能包含预发布或构建后缀".into());
    }
    let current = semver::Version::parse(current).map_err(|_| "当前应用版本无效")?;
    let mut status = UpdateStatus {
        latest_version: Some(version.into()),
        notes: release
            .body
            .unwrap_or_default()
            .chars()
            .take(16000)
            .collect(),
        ..UpdateStatus::default()
    };
    if latest <= current {
        status.message = format!("当前版本 {} 已是最新版本", current);
        return Ok((status, None));
    }
    let filename = format!("DouyinCut-{version}-setup.exe");
    let checksum_name = format!("{filename}.sha256");
    let find_asset = |name: &str| -> Result<&Asset, String> {
        let matches: Vec<_> = release.assets.iter().filter(|a| a.name == name).collect();
        if matches.len() != 1 {
            return Err(format!("该版本缺少唯一的发布附件 {name}，请联系发布者"));
        }
        let asset = matches[0];
        // Reject foreign repositories, arbitrary executable URLs and query strings.
        let expected = format!("{DOWNLOAD_ROOT}{}/{name}", release.tag_name);
        if asset.browser_download_url != expected {
            return Err("发布附件地址不属于指定仓库和版本".into());
        }
        Ok(asset)
    };
    if find_asset(&format!("{checksum_name}.sig"))?.size != 64 {
        return Err("安装包签名大小无效".into());
    }
    let prefix = format!("DouyinCut-{version}");
    let assets = (|| {
        let manifest = find_asset(&format!("{prefix}.json")).ok()?;
        let sig = find_asset(&format!("{prefix}.json.sig")).ok()?;
        let pack = find_asset(&format!("{prefix}.pack")).ok()?;
        if !(1..=8388608).contains(&manifest.size)
            || sig.size != 64
            || !(1..MAX_INSTALLER_SIZE).contains(&pack.size)
        {
            return None;
        }
        Some(files::Assets {
            prefix: format!("{DOWNLOAD_ROOT}v{version}/{prefix}"),
            size: pack.size,
        })
    })();
    status.incremental = assets.is_some();
    let installer = find_asset(&filename)?;
    let checksum = find_asset(&checksum_name)?;
    if installer.size == 0
        || installer.size > MAX_INSTALLER_SIZE
        || checksum.size == 0
        || checksum.size > 1024
    {
        return Err("发布附件大小无效".into());
    }
    status.phase = "available".into();
    status.has_update = true;
    status.full_bytes = installer.size;
    if assets.is_none() {
        status.total_bytes = installer.size;
        status.plan_ready = true;
    }
    status.message = format!("发现新版本 {version}");
    let candidate = Candidate {
        assets,
        version: version.into(),
        url: installer.browser_download_url.clone(),
        checksum_url: checksum.browser_download_url.clone(),
        filename,
        size: installer.size,
    };
    Ok((status, Some(candidate)))
}

fn check_release() -> Result<(UpdateStatus, Option<Candidate>), String> {
    files::key()?;
    let response = client(Duration::from_secs(30))?
        .get(RELEASE_API)
        .header("Accept", "application/vnd.github+json")
        .send()
        .map_err(|e| format!("无法连接 GitHub，请检查网络后重试：{e}"))?;
    match response.status() {
        StatusCode::NOT_FOUND => {
            return Ok((
                UpdateStatus {
                    message: "仓库尚未发布正式版本".into(),
                    ..UpdateStatus::default()
                },
                None,
            ))
        }
        StatusCode::FORBIDDEN | StatusCode::TOO_MANY_REQUESTS => {
            return Err("GitHub 暂时限制了请求，请稍后再试".into())
        }
        status if !status.is_success() => {
            return Err(format!("检查更新失败：GitHub HTTP {status}"))
        }
        _ => {}
    }
    let release: Release = serde_json::from_slice(&read_limited(response, 1024 * 1024)?)
        .map_err(|e| format!("Release 数据无效：{e}"))?;
    release_candidate(release, env!("DOUYINCUT_VERSION"))
}

fn ensure_available(state: &UpdateState) -> Result<(), String> {
    // Rechecks and both download modes share this guard under the state lock.
    if state.status.phase == "ready" {
        return Err("更新已就绪，可离线安装".into());
    }
    if state.stopping {
        return Err("应用正在退出".into());
    }
    if matches!(
        state.status.phase.as_str(),
        "checking" | "downloading" | "installing"
    ) {
        Err("已有更新操作正在进行".into())
    } else {
        Ok(())
    }
}

#[tauri::command]
pub fn get_update_status(host: tauri::State<'_, UpdateHost>) -> Result<UpdateStatus, String> {
    let state = host.state.lock().map_err(|_| "更新状态不可用")?;
    let mut status = state.status.clone();
    if status.phase == "downloading" {
        status.download_speed_bps = state.speed.current(Instant::now());
    } else {
        status.download_speed_bps = 0;
    }
    Ok(status)
}

fn should_start_auto_download(state: &UpdateState) -> bool {
    let Some(candidate) = state.candidate.as_ref() else {
        return false;
    };
    state.status.automatic
        && !state.stopping
        && state.status.phase == "available"
        && state.status.has_update
        && candidate.assets.is_some()
        && state.suppressed_auto_version.as_deref() != Some(candidate.version.as_str())
}

fn apply_check_outcome(
    state: &mut UpdateState,
    origin: CheckOrigin,
    seq: u64,
    now: Instant,
    result: Result<(UpdateStatus, Option<Candidate>), String>,
) -> Result<(UpdateStatus, bool), String> {
    if state.stopping || seq != state.check_seq {
        return Ok((state.status.clone(), false));
    }
    if matches!(state.status.phase.as_str(), "downloading" | "ready" | "installing") {
        return Ok((state.status.clone(), false));
    }
    state.last_check_at = Some(now);
    match result {
        Ok((mut status, candidate)) => {
            let automatic = state.status.automatic;
            status.automatic = automatic;
            if let Some(ref next_candidate) = candidate {
                if state
                    .suppressed_auto_version
                    .as_deref()
                    .is_some_and(|suppressed| suppressed != next_candidate.version)
                {
                    state.suppressed_auto_version = None;
                }
            } else {
                state.suppressed_auto_version = None;
            }
            state.status = status.clone();
            state.candidate = candidate;
            state.verified = None;
            state.stage = None;
            state.speed.reset();
            let auto_download = origin == CheckOrigin::Automatic && should_start_auto_download(state);
            Ok((status, auto_download))
        }
        Err(message) => {
            if origin == CheckOrigin::Automatic {
                // Silent background check failures must not wipe an existing valid update candidate.
                return Ok((state.status.clone(), false));
            }
            state.speed.reset();
            state.status.download_speed_bps = 0;
            state.status.phase = "error".into();
            state.status.message = message.clone();
            Err(message)
        }
    }
}

async fn run_check(app: tauri::AppHandle, origin: CheckOrigin) -> Result<UpdateStatus, String> {
    let host = app.state::<UpdateHost>();
    let seq = {
        let mut state = host.state.lock().map_err(|_| "更新状态不可用")?;
        if origin == CheckOrigin::Automatic {
            if state.stopping
                || !state.status.automatic
                || matches!(
                    state.status.phase.as_str(),
                    "checking" | "downloading" | "ready" | "installing"
                )
            {
                return Ok(state.status.clone());
            }
            if state
                .last_check_at
                .is_some_and(|last| last.elapsed() < MIN_AUTO_CHECK_GAP)
            {
                return Ok(state.status.clone());
            }
            state.check_seq += 1;
            state.check_seq
        } else {
            ensure_available(&state)?;
            state.check_seq += 1;
            state.speed.reset();
            state.status.download_speed_bps = 0;
            state.status.phase = "checking".into();
            state.status.message = "正在检查 GitHub Releases…".into();
            state.check_seq
        }
    };
    if origin == CheckOrigin::Manual {
        notify_workbench_status_changed(&app);
    }
    let result = tauri::async_runtime::spawn_blocking(check_release)
        .await
        .map_err(|e| e.to_string())
        .and_then(|result| result);
    let outcome = {
        let mut state = host.state.lock().map_err(|_| "更新状态不可用")?;
        apply_check_outcome(&mut state, origin, seq, Instant::now(), result)
    };
    notify_workbench_status_changed(&app);
    match outcome {
        Ok((status, auto_download)) => {
            if auto_download {
                let _ = begin(app, false, true);
            }
            Ok(status)
        }
        Err(message) => Err(message),
    }
}

#[tauri::command]
pub async fn check_for_update(app: tauri::AppHandle) -> Result<UpdateStatus, String> {
    run_check(app, CheckOrigin::Manual).await
}

fn parse_checksum(bytes: &[u8], filename: &str) -> Result<String, String> {
    let text = std::str::from_utf8(bytes).map_err(|_| "校验文件不是 UTF-8 文本")?;
    let parts: Vec<_> = text.split_whitespace().collect();
    if parts.len() != 2
        || parts[1].trim_start_matches('*') != filename
        || parts[0].len() != 64
        || !parts[0].bytes().all(|b| b.is_ascii_hexdigit())
    {
        return Err("SHA-256 校验文件格式或文件名不匹配".into());
    }
    Ok(parts[0].to_ascii_lowercase())
}

fn copy_verified(
    source: &mut impl Read,
    target: &mut impl Write,
    size: u64,
    expected: &str,
    cancelled: &AtomicBool,
    mut progress: impl FnMut(u64),
) -> Result<(), String> {
    let mut hasher = Sha256::new();
    let mut received = 0;
    let mut buffer = [0u8; 64 * 1024];
    loop {
        if cancelled.load(Ordering::SeqCst) {
            return Err("下载已取消".into());
        }
        let count = source
            .read(&mut buffer)
            .map_err(|e| format!("下载安装包失败：{e}"))?;
        if count == 0 {
            break;
        }
        received += count as u64;
        if received > size {
            return Err("安装包超出声明的大小".into());
        }
        hasher.update(&buffer[..count]);
        target
            .write_all(&buffer[..count])
            .map_err(|e| format!("保存安装包失败：{e}"))?;
        progress(received);
    }
    if received != size {
        return Err("安装包不完整，请重新下载".into());
    }
    if format!("{:x}", hasher.finalize()) != expected {
        return Err("安装包 SHA-256 校验失败，请重新下载".into());
    }
    if cancelled.load(Ordering::SeqCst) {
        return Err("下载已取消".into());
    }
    Ok(())
}

// Dropping the in-flight HTTP future interrupts a stalled connection as well as
// a flowing transfer. Cancellation never leaves a worker writing into a retry.
async fn cancellable<T>(
    cancelled: &AtomicBool,
    operation: impl std::future::Future<Output = Result<T, reqwest::Error>>,
) -> Result<T, String> {
    tokio::pin!(operation);
    loop {
        if cancelled.load(Ordering::SeqCst) {
            return Err("下载已取消".into());
        }
        tokio::select! {
            result = &mut operation => return result.map_err(|e| format!("更新下载连接失败：{}", e.without_url())),
            _ = tokio::time::sleep(Duration::from_millis(100)) => {}
        }
    }
}

fn http_client() -> Result<reqwest::Client, String> {
    reqwest::Client::builder()
        .user_agent(concat!("DouyinCut/", env!("DOUYINCUT_VERSION")))
        .connect_timeout(Duration::from_secs(10))
        .read_timeout(Duration::from_secs(30))
        .timeout(Duration::from_secs(15 * 60))
        .redirect(redirects())
        .build()
        .map_err(|e| e.to_string())
}
async fn download(
    host: &UpdateHost,
    candidate: &Candidate,
    cache: &Path,
    key: &ed25519_dalek::VerifyingKey,
) -> Result<(), String> {
    let http = http_client()?;
    let checksum_bytes =
        files::checksum(&http, &candidate.checksum_url, &host.cancelled, key).await?;
    let checksum = parse_checksum(&checksum_bytes, &candidate.filename)?;
    fs::create_dir_all(cache).map_err(|e| format!("创建更新缓存失败：{e}"))?;
    let partial = cache.join("setup.exe.part");
    if partial.exists() {
        fs::remove_file(&partial).map_err(|e| e.to_string())?
    }
    let target = cache.join("setup.exe");
    // This directory is exclusively owned by the updater; never touch work data.
    let result = async {
        let mut response = cancellable(&host.cancelled, http.get(&candidate.url).send())
            .await?
            .error_for_status()
            .map_err(|e| format!("下载安装包失败：{}", e.without_url()))?;
        if response
            .content_length()
            .is_some_and(|length| length != candidate.size)
        {
            return Err("安装包长度与 Release 声明不一致".into());
        }
        let mut file = File::create_new(&partial).map_err(|e| format!("无法写入更新缓存：{e}"))?;
        let mut hasher = Sha256::new();
        let mut received = 0;
        while let Some(chunk) = cancellable(&host.cancelled, response.chunk()).await? {
            received += chunk.len() as u64;
            if received > candidate.size {
                return Err("安装包超出声明的大小".into());
            }
            hasher.update(&chunk);
            file.write_all(&chunk)
                .map_err(|e| format!("保存安装包失败：{e}"))?;
            host.record_download_progress(received);
        }
        host.change(|state| {
            state.speed.reset();
            state.status.download_speed_bps = 0;
            state.status.message = "正在校验更新文件…".into();
        });
        if received != candidate.size {
            return Err("安装包不完整，请重新下载".into());
        }
        if format!("{:x}", hasher.finalize()) != checksum {
            return Err("安装包 SHA-256 校验失败，请重新下载".into());
        }
        if host.cancelled.load(Ordering::SeqCst) {
            return Err("下载已取消".into());
        }
        file.sync_all().map_err(|e| e.to_string())?;
        drop(file);
        if target.exists() {
            fs::remove_file(&target).map_err(|e| e.to_string())?;
        }
        fs::rename(&partial, &target).map_err(|e| e.to_string())?;
        let mut state = host.state.lock().map_err(|e| e.to_string())?;
        if host.cancelled.load(Ordering::SeqCst) {
            return Err("下载已取消".into());
        }
        state.speed.reset();
        state.status.download_speed_bps = 0;
        state.verified = Some((target, checksum, candidate.size));
        state.status.phase = "ready".into();
        state.status.message = "安装包已下载并校验，可退出应用并安装".into();
        Ok(())
    }
    .await;
    if result.is_err() {
        let _ = fs::remove_file(&partial);
    }
    result
}

fn preference(app: &tauri::AppHandle) -> Result<PathBuf, String> {
    Ok(app
        .path()
        .app_config_dir()
        .map_err(|e| e.to_string())?
        .join("manual-updates"))
}
pub fn startup(app: &tauri::AppHandle) {
    if let Ok(exe) = std::env::current_exe() {
        if let Some(root) = exe.parent() {
            files::recover_stages(root);
        }
    }
    let enabled = preference(app).is_ok_and(|p| matches!(p.try_exists(), Ok(false)));
    app.state::<UpdateHost>()
        .change(|s| s.status.automatic = enabled);
    if !cfg!(debug_assertions) && files::key().is_ok() {
        let app = app.clone();
        let stop_notify = Arc::clone(&app.state::<UpdateHost>().stop_notify);
        tauri::async_runtime::spawn(async move {
            if enabled {
                let _ = run_check(app.clone(), CheckOrigin::Automatic).await;
            }
            loop {
                tokio::select! {
                    _ = stop_notify.notified() => break,
                    _ = tokio::time::sleep(PERIODIC_CHECK_INTERVAL) => {}
                }
                let stopping = app
                    .state::<UpdateHost>()
                    .state
                    .lock()
                    .map(|state| state.stopping)
                    .unwrap_or(true);
                if stopping {
                    break;
                }
                let _ = run_check(app.clone(), CheckOrigin::Automatic).await;
            }
        });
    }
}
#[tauri::command]
pub fn set_automatic_updates(app: tauri::AppHandle, enabled: bool) -> Result<(), String> {
    let path = preference(&app)?;
    {
        let host = app.state::<UpdateHost>();
        let mut state = host.state.lock().map_err(|e| e.to_string())?;
        save_automatic(&path, enabled)?;
        state.status.automatic = enabled;
    }
    notify_workbench_status_changed(&app);
    Ok(())
}

fn save_automatic(path: &Path, enabled: bool) -> Result<(), String> {
    if enabled {
        if path.try_exists().map_err(|e| e.to_string())? {
            fs::remove_file(path).map_err(|e| e.to_string())?
        }
    } else {
        fs::create_dir_all(path.parent().unwrap()).map_err(|e| e.to_string())?;
        if !path.try_exists().map_err(|e| e.to_string())? {
            File::create_new(path).map_err(|e| e.to_string())?;
        }
    }

    Ok(())
}
#[tauri::command]
pub fn download_update(app: tauri::AppHandle) -> Result<(), String> {
    begin(app, false, false)
}
#[tauri::command]
pub fn download_full_update(app: tauri::AppHandle) -> Result<(), String> {
    begin(app, true, false)
}
fn prepare_download(
    host: &UpdateHost,
    full: bool,
    automatic: bool,
    finished: std::sync::mpsc::Receiver<()>,
) -> Result<Option<Candidate>, String> {
    let mut state = host.state.lock().map_err(|_| "更新状态不可用")?;
    ensure_available(&state)?;
    if automatic && !should_start_auto_download(&state) {
        return Ok(None);
    }
    let mut candidate = state.candidate.clone().ok_or("请先检查更新")?;
    if full || !state.status.incremental {
        candidate.assets = None;
    }
    if !automatic {
        state.suppressed_auto_version = None;
    }
    state.stage = None;
    state.speed.reset();
    state.status.download_speed_bps = 0;
    state.status.incremental = candidate.assets.is_some();
    state.status.changed_files = 0;
    state.status.plan_ready = !state.status.incremental;
    state.status.total_bytes = if state.status.incremental {
        0
    } else {
        candidate.size
    };
    state.download_done = Some(finished);
    host.cancelled.store(false, Ordering::SeqCst);
    state.verified = None;
    state.status.phase = "downloading".into();
    state.status.downloaded_bytes = 0;
    state.status.message = if state.status.incremental {
        "正在验签并比对本地文件…"
    } else {
        "正在下载完整安装包…"
    }
    .into();
    Ok(Some(candidate))
}
fn take_ready_notification_version(
    state: &mut UpdateState,
    version: &str,
    main_foreground: bool,
) -> Option<String> {
    if state.stopping
        || main_foreground
        || state.status.phase != "ready"
        || state.status.latest_version.as_deref() != Some(version)
        || state.notified_ready_version.as_deref() == Some(version)
    {
        return None;
    }
    state.notified_ready_version = Some(version.to_owned());
    Some(version.to_owned())
}

fn begin(app: tauri::AppHandle, full: bool, automatic: bool) -> Result<(), String> {
    if !cfg!(all(windows, target_arch = "x86_64")) {
        return Err("在线更新仅支持 Windows x64".into());
    }
    let cache = app
        .path()
        .app_cache_dir()
        .map_err(|e| e.to_string())?
        .join("updates");
    let host = app.state::<UpdateHost>();
    let (done, finished) = std::sync::mpsc::channel();
    let Some(candidate) = prepare_download(&host, full, automatic, finished)? else {
        return Ok(());
    };
    notify_workbench_status_changed(&app);
    tauri::async_runtime::spawn(async move {
        let host = app.state::<UpdateHost>();
        let plan_app = app.clone();
        let result = if let Some(assets) = candidate.assets.as_ref() {
            files::download(&host, assets, &candidate.version, move || {
                notify_workbench_status_changed(&plan_app);
            })
            .await
        } else {
            match files::key() {
                Ok(key) => download(&host, &candidate, &cache, &key).await,
                Err(e) => Err(e),
            }
        };
        let mut notify_version: Option<String> = None;
        if let Err(message) = result {
            host.change(|s| {
                s.speed.reset();
                s.status.download_speed_bps = 0;
                if host.cancelled.load(Ordering::SeqCst) {
                    s.status.phase = "available".into();
                    s.status.message = "下载已取消".into();
                    s.suppressed_auto_version = Some(candidate.version.clone());
                } else {
                    s.status.phase = "error".into();
                    s.status.message = message;
                    if automatic {
                        s.suppressed_auto_version = Some(candidate.version.clone());
                    }
                }
            });
        } else if !cfg!(debug_assertions) {
            let main_foreground = crate::notifications::is_main_window_foreground(&app);
            host.change(|s| {
                notify_version =
                    take_ready_notification_version(s, &candidate.version, main_foreground);
            });
        }
        notify_workbench_status_changed(&app);
        let _ = done.send(());
        if let Some(version) = notify_version {
            crate::notifications::show_windows_toast(
                &format!("DouyinCut v{version} 更新已就绪"),
                "点击查看更新，确认后可退出并安装。",
                Some(&crate::floating_island::FloatingWorkbenchAction::Settings {
                    section: "about".into(),
                }),
            );
        }
    });
    Ok(())
}

#[tauri::command]
pub fn cancel_update_download(host: tauri::State<'_, UpdateHost>) {
    cancel_active_download(&host);
}

fn cancel_active_download(host: &UpdateHost) {
    host.change(|state| {
        if state.status.phase == "downloading" {
            host.cancelled.store(true, Ordering::SeqCst);
        }
    });
}

fn installer_args(pid: u32, install_dir: &Path) -> Vec<String> {
    vec![
        format!("/UPDATEPID={pid}"),
        format!("/DIR={}", install_dir.display()),
        "/SP-".into(),
        "/SILENT".into(),
        "/NORESTART".into(),
        "/CLOSEAPPLICATIONS=NO".into(),
    ]
}

#[tauri::command]
pub async fn install_update(
    window: tauri::WebviewWindow,
    app: tauri::AppHandle,
) -> Result<(), String> {
    let url = window.url().map_err(|e| e.to_string())?;
    if cfg!(debug_assertions)
        || window.label() != "workbench"
        || url.scheme() != "http"
        || url.host_str() != Some("127.0.0.1")
        || app.try_state::<crate::session::SessionHost>().is_none()
    {
        return Err("请在已安装的 Windows 应用中执行安装更新；开发模式只支持检查和下载".into());
    }
    let (package, stage) = {
        let host = app.state::<UpdateHost>();
        let mut state = host.state.lock().map_err(|_| "更新状态不可用")?;
        if state.status.phase != "ready" {
            return Err("请先下载并校验安装包".into());
        }
        let verified = (state.verified.clone(), state.stage.take());
        state.speed.reset();
        state.status.download_speed_bps = 0;
        state.status.phase = "installing".into();
        verified
    };
    notify_workbench_status_changed(&app);
    let result = tauri::async_runtime::spawn_blocking({
        let app = app.clone();
        move || -> Result<(), String> {
            if let Some(stage) = stage {
                let (stage, mut helper) = files::launch_checked(
                    &app.state::<UpdateHost>(),
                    stage,
                    &files::key()?,
                    |stage| {
                        let cache = app
                            .path()
                            .app_cache_dir()
                            .map_err(|e| e.to_string())?
                            .join("updates");
                        files::launch(stage, &cache)
                    },
                )?;
                if let Err(message) = app.state::<crate::session::SessionHost>().shutdown() {
                    let _ = helper.kill();
                    let _ = helper.wait();
                    crate::session::show_error(&message);
                    app.exit(1);
                    return Err(message);
                }
                let sent = helper.stdin.take().ok_or("无法授权安装")?.write_all(&[1]);
                if sent.is_ok() {
                    stage.temp.handoff();
                } else {
                    crate::session::show_error("未能开始安装，请重新启动应用");
                }
                app.exit(0);
                return Ok(());
            }
            let (path, checksum, size) = package.ok_or("安装包尚未校验")?;
            // Verify once more before execution, including after a cancelled exit prompt.
            let validation = (|| {
                let mut file = File::open(&path).map_err(|e| format!("无法读取安装包：{e}"))?;
                copy_verified(
                    &mut file,
                    &mut std::io::sink(),
                    size,
                    &checksum,
                    &AtomicBool::new(false),
                    |_| {},
                )
            })();
            if let Err(message) = validation {
                app.state::<UpdateHost>()
                    .change(|state| state.verified = None);
                return Err(message);
            }
            let application = std::env::current_exe().map_err(|e| e.to_string())?;
            let install_dir = application.parent().ok_or("无法定位安装目录")?;
            // Launch first: if Windows refuses the installer, keep the runtime usable.
            // Inno Setup waits for this PID before writing files, shows only the
            // progress bar (/SILENT), and relaunches DouyinCut once updated.
            let mut installer = std::process::Command::new(&path)
                .args(installer_args(std::process::id(), install_dir))
                .spawn()
                .map_err(|e| format!("无法启动安装程序：{e}"))?;
            if let Err(message) = app.state::<crate::session::SessionHost>().shutdown() {
                let _ = installer.kill();
                let _ = installer.wait();
                crate::session::show_error(&format!("已取消安装更新：{message}"));
                app.exit(1);
                return Err(message);
            }
            app.exit(0);
            Ok(())
        }
    })
    .await
    .map_err(|e| e.to_string())
    .and_then(|result| result);
    if let Err(message) = &result {
        app.state::<UpdateHost>().change(|state| {
            // A launch failure is retryable. A changed/missing package must be downloaded again.
            state.status.phase = if state.verified.is_some() || state.stage.is_some() {
                "ready"
            } else {
                "error"
            }
            .into();
            state.status.message = message.clone();
        });
        notify_workbench_status_changed(&app);
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Cursor;

    #[test]
    fn opt_out_persists_until_reenabled() {
        let root = tempfile::tempdir().unwrap();
        let marker = root.path().join("manual-updates");
        assert!(!marker.exists());
        for enabled in [false, false, true, true] {
            save_automatic(&marker, enabled).unwrap();
            assert_eq!(marker.exists(), !enabled);
        }
    }

    #[test]
    fn incremental_metadata_is_bound_to_release_and_full_is_available_independently() {
        let mut r = release("1.4.0");
        for suffix in ["json", "json.sig", "pack"] {
            let name = format!("DouyinCut-1.4.0.{suffix}");
            r.assets.push(Asset {
                browser_download_url: format!("{DOWNLOAD_ROOT}v1.4.0/{name}"),
                name,
                size: 64,
            });
        }
        let mut full = release("1.4.0");
        full.assets.push(r.assets.pop().unwrap());
        assert!(!release_candidate(full, "0.1.0").unwrap().0.incremental);
        r.assets.push(Asset {
            name: "DouyinCut-1.4.0.pack".into(),
            browser_download_url: format!("{DOWNLOAD_ROOT}v1.4.0/DouyinCut-1.4.0.pack"),
            size: 64,
        });
        assert!(release_candidate(r, "0.1.0").unwrap().0.incremental);
    }

    fn release(version: &str) -> Release {
        let filename = format!("DouyinCut-{version}-setup.exe");
        Release {
            tag_name: format!("v{version}"),
            draft: false,
            prerelease: false,
            body: Some("更新说明".into()),
            assets: [
                filename.clone(),
                format!("{filename}.sha256"),
                format!("{filename}.sha256.sig"),
            ]
            .into_iter()
            .map(|name| Asset {
                browser_download_url: format!("{DOWNLOAD_ROOT}v{version}/{name}"),
                size: if name.ends_with(".sig") { 64 } else { 12 },
                name,
            })
            .collect(),
        }
    }

    #[test]
    fn installer_args_use_silent_progress_mode_for_in_app_update() {
        let args = installer_args(
            4242,
            Path::new(r"C:\Users\Test\AppData\Local\Programs\DouyinCut"),
        );
        assert!(args.contains(&"/UPDATEPID=4242".to_owned()));
        assert!(args.contains(&r"/DIR=C:\Users\Test\AppData\Local\Programs\DouyinCut".to_owned()));
        assert!(args.contains(&"/SILENT".to_owned()));
        assert!(args.contains(&"/SP-".to_owned()));
        assert!(args.contains(&"/NORESTART".to_owned()));
        assert!(args.contains(&"/CLOSEAPPLICATIONS=NO".to_owned()));
    }

    #[test]
    fn semantic_versions_and_stable_releases_only() {
        assert!(
            release_candidate(release("0.2.140"), "0.2.99")
                .unwrap()
                .0
                .has_update
        );
        assert!(
            !release_candidate(release("0.2.99"), "0.2.140")
                .unwrap()
                .0
                .has_update
        );
        assert!(
            !release_candidate(release("0.2.140"), "0.2.140")
                .unwrap()
                .0
                .has_update
        );
        for version in ["0.3.0-beta.1", "0.3.0+build", "not-a-version"] {
            assert!(release_candidate(release(version), "0.2.140").is_err());
        }
        let mut preview = release("0.3.0");
        preview.prerelease = true;
        assert!(release_candidate(preview, "0.2.140").is_err());
    }

    #[test]
    fn rejects_missing_foreign_duplicate_and_oversized_assets() {
        let mut missing = release("0.3.0");
        missing.assets.pop();
        assert!(release_candidate(missing, "0.2.140").is_err());
        let mut foreign = release("0.3.0");
        foreign.assets[0].browser_download_url = "https://evil.example/setup.exe".into();
        assert!(release_candidate(foreign, "0.2.140").is_err());
        let mut duplicate = release("0.3.0");
        duplicate.assets.push(Asset {
            name: duplicate.assets[0].name.clone(),
            browser_download_url: duplicate.assets[0].browser_download_url.clone(),
            size: 12,
        });
        assert!(release_candidate(duplicate, "0.2.140").is_err());
        let mut large = release("0.3.0");
        large.assets[0].size = MAX_INSTALLER_SIZE + 1;
        assert!(release_candidate(large, "0.2.140").is_err());
        assert!(!trusted_url(&Url::parse("http://github.com/file").unwrap()));
        assert!(!trusted_url(
            &Url::parse("https://github.com.evil.example/file").unwrap()
        ));
        assert!(trusted_url(
            &Url::parse("https://release-assets.githubusercontent.com/file").unwrap()
        ));
    }

    #[test]
    fn checksum_is_bound_to_exact_filename() {
        let hash = "a".repeat(64);
        assert_eq!(
            parse_checksum(format!("{hash}  app.exe\n").as_bytes(), "app.exe").unwrap(),
            hash
        );
        assert!(parse_checksum(format!("{hash}  other.exe").as_bytes(), "app.exe").is_err());
        assert!(parse_checksum(b"bad app.exe", "app.exe").is_err());
    }

    #[test]
    fn validates_stream_length_hash_and_cancellation() {
        let content = b"installer";
        let checksum = format!("{:x}", Sha256::digest(content));
        let run = |bytes: &[u8], size, hash: &str, cancelled| {
            let mut out = Vec::new();
            copy_verified(
                &mut Cursor::new(bytes),
                &mut out,
                size,
                hash,
                &AtomicBool::new(cancelled),
                |_| {},
            )
        };
        assert!(run(content, 9, &checksum, false).is_ok());
        assert!(run(content, 10, &checksum, false).is_err());
        assert!(run(content, 8, &checksum, false).is_err());
        assert!(run(content, 9, &"0".repeat(64), false).is_err());
        assert!(run(content, 9, &checksum, true).is_err());
    }

    #[tokio::test]
    async fn cancels_a_stalled_network_operation() {
        let cancelled = AtomicBool::new(false);
        let operation = std::future::pending::<Result<(), reqwest::Error>>();
        let (result, _) = tokio::join!(
            tokio::time::timeout(Duration::from_secs(1), cancellable(&cancelled, operation)),
            async {
                tokio::time::sleep(Duration::from_millis(20)).await;
                cancelled.store(true, Ordering::SeqCst);
            }
        );
        assert_eq!(result.unwrap().unwrap_err(), "下载已取消");
    }

    #[tokio::test]
    async fn downloads_http_stream_and_never_keeps_a_corrupt_installer() {
        use std::net::TcpListener;
        // The initial URL comes from release_candidate in production. This local
        // fixture exercises real HTTP bodies and filesystem cleanup without GitHub.
        for corrupted in [false, true] {
            let listener = TcpListener::bind("127.0.0.1:0").unwrap();
            let url = format!("http://{}", listener.local_addr().unwrap());
            let content = b"fixture installer";
            let hash = if corrupted {
                "0".repeat(64)
            } else {
                format!("{:x}", Sha256::digest(content))
            };
            let checksum = format!("{hash}  fixture.exe\n");
            use ed25519_dalek::Signer;
            let signer = ed25519_dalek::SigningKey::from_bytes(&[9; 32]);
            let signature = signer.sign(checksum.as_bytes()).to_bytes();
            let server = std::thread::spawn(move || {
                for body in [checksum.as_bytes(), &signature, content] {
                    let (mut stream, _) = listener.accept().unwrap();
                    stream
                        .set_read_timeout(Some(Duration::from_secs(5)))
                        .unwrap();
                    let mut request = [0; 4096];
                    stream.read(&mut request).unwrap();
                    write!(
                        stream,
                        "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                        body.len()
                    )
                    .unwrap();
                    stream.write_all(body).unwrap();
                }
            });
            let cache = std::env::temp_dir().join(format!(
                "douyincut-update-test-{}-{}-{corrupted}",
                std::process::id(),
                std::time::SystemTime::now()
                    .duration_since(std::time::UNIX_EPOCH)
                    .unwrap()
                    .as_nanos()
            ));
            let candidate = Candidate {
                assets: None,
                version: String::new(),
                url: format!("{url}/installer"),
                checksum_url: format!("{url}/checksum"),
                filename: "fixture.exe".into(),
                size: content.len() as u64,
            };
            let host = UpdateHost::default();
            let result = download(&host, &candidate, &cache, &signer.verifying_key()).await;
            server.join().unwrap();
            assert_eq!(result.is_ok(), !corrupted);
            assert!(!cache.join("setup.exe.part").exists());
            if corrupted {
                assert!(!cache.join("setup.exe").exists());
                assert!(host.state.lock().unwrap().verified.is_none());
            } else {
                assert_eq!(fs::read(cache.join("setup.exe")).unwrap(), content);
                let state = host.state.lock().unwrap();
                assert_eq!(state.status.phase, "ready");
                assert_eq!(state.status.downloaded_bytes, content.len() as u64);
                assert!(state.verified.is_some());
            }
            fs::remove_dir_all(cache).unwrap();
        }
    }

    #[test]
    fn serializes_updates_and_preserves_ready_download_on_busy_request() {
        let mut state = UpdateState::default();
        for phase in ["checking", "downloading", "installing"] {
            state.status.phase = phase.into();
            assert!(ensure_available(&state).is_err());
        }
        state.status.phase = "ready".into();
        assert!(ensure_available(&state).is_err());
    }

    #[test]
    fn speed_sampler_warms_up_measures_continuously_and_decays_on_stall() {
        let mut sampler = SpeedSampler::default();
        let t0 = Instant::now();
        assert_eq!(sampler.record(0, t0), 0);
        assert_eq!(sampler.record(100_000, t0 + Duration::from_millis(120)), 0);
        let rate = sampler.record(1_000_000, t0 + Duration::from_millis(1000));
        assert!((900_000..=1_100_000).contains(&rate), "unexpected rate {rate}");
        let steady = sampler.record(2_000_000, t0 + Duration::from_millis(2000));
        assert!((900_000..=1_100_000).contains(&steady), "unexpected steady rate {steady}");
        assert_eq!(sampler.current(t0 + Duration::from_millis(5000)), 0);
        sampler.reset();
        assert_eq!(sampler.current(t0 + Duration::from_millis(2100)), 0);
    }

    #[test]
    fn automatic_check_failure_preserves_candidate_and_respects_cancel_suppression() {
        let mut state = UpdateState::default();
        let now = Instant::now();
        let mut r = release("1.5.0");
        for suffix in ["json", "json.sig", "pack"] {
            let name = format!("DouyinCut-1.5.0.{suffix}");
            r.assets.push(Asset {
                browser_download_url: format!("{DOWNLOAD_ROOT}v1.5.0/{name}"),
                name,
                size: 64,
            });
        }
        let found = release_candidate(r, "0.1.0").unwrap();
        state.check_seq = 1;
        let (status, auto_dl) =
            apply_check_outcome(&mut state, CheckOrigin::Automatic, 1, now, Ok(found.clone()))
                .unwrap();
        assert_eq!(status.phase, "available");
        assert!(auto_dl);

        // Transient network error during a later automatic check must preserve the candidate.
        state.check_seq = 2;
        let (kept, auto_dl_err) = apply_check_outcome(
            &mut state,
            CheckOrigin::Automatic,
            2,
            now + Duration::from_secs(10),
            Err("network down".into()),
        )
        .unwrap();
        assert_eq!(kept.phase, "available");
        assert_eq!(kept.latest_version.as_deref(), Some("1.5.0"));
        assert!(!auto_dl_err);

        // Cancelling 1.5.0 suppresses automatic redownload of 1.5.0, but a higher 1.6.0 clears it.
        state.suppressed_auto_version = Some("1.5.0".into());
        state.check_seq = 3;
        let (_, auto_dl_same) = apply_check_outcome(
            &mut state,
            CheckOrigin::Automatic,
            3,
            now + Duration::from_secs(20),
            Ok(found),
        )
        .unwrap();
        assert!(!auto_dl_same);

        let mut r2 = release("1.6.0");
        for suffix in ["json", "json.sig", "pack"] {
            let name = format!("DouyinCut-1.6.0.{suffix}");
            r2.assets.push(Asset {
                browser_download_url: format!("{DOWNLOAD_ROOT}v1.6.0/{name}"),
                name,
                size: 64,
            });
        }
        let newer = release_candidate(r2, "0.1.0").unwrap();
        state.check_seq = 4;
        let (_, auto_dl_newer) = apply_check_outcome(
            &mut state,
            CheckOrigin::Automatic,
            4,
            now + Duration::from_secs(30),
            Ok(newer),
        )
        .unwrap();
        assert!(auto_dl_newer);
        assert!(state.suppressed_auto_version.is_none());
    }

    #[test]
    fn ready_notification_deduplicates_per_version_and_skips_foreground() {
        let mut state = UpdateState::default();
        state.status.phase = "ready".into();
        state.status.latest_version = Some("2.0.0".into());

        assert!(take_ready_notification_version(&mut state, "2.0.0", true).is_none());
        assert_eq!(
            take_ready_notification_version(&mut state, "2.0.0", false).as_deref(),
            Some("2.0.0")
        );
        assert!(take_ready_notification_version(&mut state, "2.0.0", false).is_none());
        state.status.latest_version = Some("2.1.0".into());
        assert_eq!(
            take_ready_notification_version(&mut state, "2.1.0", false).as_deref(),
            Some("2.1.0")
        );
    }
}
