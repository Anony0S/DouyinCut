use std::{
    collections::HashMap,
    fs,
    path::{Path, PathBuf},
    sync::Mutex,
    thread,
    time::Duration,
};

use serde_json::{json, Value};
use tauri::{
    webview::NewWindowResponse, LogicalPosition, LogicalSize, Manager, Url, Webview,
    WebviewBuilder, WebviewUrl, WebviewWindow, WindowBuilder, WindowEvent,
};

const CREATOR_UPLOAD_URL: &str = "https://creator.douyin.com/creator-micro/content/upload";
const WINDOW_PREFIX: &str = "douyin-creator-";
const ASSISTANT_PREFIX: &str = "publish-assistant-";
const CREATOR_WEB_PREFIX: &str = "creator-web-";
const ASSISTANT_PATH: &str = "/publish-assistant.html";
const PROFILES_DIR: &str = "creator-profiles";
const ASSISTANT_EXPANDED_WIDTH: f64 = 352.0;
const ASSISTANT_COLLAPSED_WIDTH: f64 = 44.0;
const MIN_CREATOR_WIDTH: f64 = 520.0;

#[derive(Default)]
pub struct CreatorWindowState {
    collapsed: Mutex<HashMap<String, bool>>,
}

impl CreatorWindowState {
    fn is_collapsed(&self, account_id: &str) -> bool {
        self.collapsed
            .lock()
            .ok()
            .and_then(|map| map.get(account_id).copied())
            .unwrap_or(false)
    }

    fn set_collapsed(&self, account_id: &str, collapsed: bool) {
        if let Ok(mut map) = self.collapsed.lock() {
            map.insert(account_id.to_owned(), collapsed);
        }
    }

    fn remove(&self, account_id: &str) {
        if let Ok(mut map) = self.collapsed.lock() {
            map.remove(account_id);
        }
    }
}

pub fn is_valid_account_id(account_id: &str) -> bool {
    account_id
        .strip_prefix("acc_")
        .is_some_and(|hex| (8..=32).contains(&hex.len()) && hex.bytes().all(|b| b.is_ascii_hexdigit()))
}

pub fn window_label(account_id: &str) -> Result<String, String> {
    if !is_valid_account_id(account_id) {
        return Err("抖音账号标识无效。".into());
    }
    Ok(format!("{WINDOW_PREFIX}{account_id}"))
}

fn assistant_label(account_id: &str) -> String {
    format!("{ASSISTANT_PREFIX}{account_id}")
}

fn creator_web_label(account_id: &str) -> String {
    format!("{CREATOR_WEB_PREFIX}{account_id}")
}

pub fn is_creator_window_label(label: &str) -> bool {
    label.starts_with(WINDOW_PREFIX)
}

pub fn is_assistant_webview_label(label: &str) -> bool {
    label
        .strip_prefix(ASSISTANT_PREFIX)
        .is_some_and(is_valid_account_id)
}

fn loopback(url: &Url) -> bool {
    url.scheme() == "http"
        && url.host_str() == Some("127.0.0.1")
        && url.port().is_some()
        && url.username().is_empty()
        && url.password().is_none()
}

pub fn is_assistant_webview(webview: &Webview) -> bool {
    is_assistant_webview_label(webview.label())
        && webview
            .url()
            .is_ok_and(|url| loopback(&url) && url.path() == ASSISTANT_PATH)
}

fn ensure_assistant_account_id(webview: &Webview) -> Result<String, String> {
    if !is_assistant_webview(webview) {
        return Err("该操作仅允许从抖音发布助手面板调用。".into());
    }
    webview
        .label()
        .strip_prefix(ASSISTANT_PREFIX)
        .filter(|id| is_valid_account_id(id))
        .map(str::to_owned)
        .ok_or_else(|| "抖音账号标识无效。".to_owned())
}

fn official_creator_url(url: &Url) -> bool {
    if url.as_str() == "about:blank" {
        return true;
    }
    if url.scheme() != "https" || url.port().is_some() {
        return false;
    }
    let Some(host) = url.host_str() else {
        return false;
    };
    const ALLOWED_DOMAINS: &[&str] = &[
        "douyin.com",
        "jinritemai.com",
        "bytedance.com",
        "snssdk.com",
        "oceanengine.com",
        "douyincdn.com",
    ];
    ALLOWED_DOMAINS
        .iter()
        .any(|domain| host == *domain || host.ends_with(&format!(".{domain}")))
}

fn format_window_title(account_name: &str) -> String {
    let trimmed = account_name.trim();
    if trimmed.is_empty() {
        "抖音创作者平台 · DouyinCut".into()
    } else {
        format!("抖音创作者平台 · {trimmed} · DouyinCut")
    }
}

fn profile_dir(app: &tauri::AppHandle, account_id: &str) -> Result<PathBuf, String> {
    if !is_valid_account_id(account_id) {
        return Err("抖音账号标识无效。".into());
    }
    let base = app
        .path()
        .app_local_data_dir()
        .map_err(|_| "无法定位抖音创作者账号数据目录。".to_owned())?;
    Ok(base.join(PROFILES_DIR).join(account_id))
}

fn assistant_url(
    source: &Url,
    account_id: &str,
    video_key: Option<&str>,
) -> Result<Url, String> {
    if !loopback(source) {
        return Err("发布助手仅允许从本机工作台打开。".into());
    }
    let mut url = source
        .join(ASSISTANT_PATH)
        .map_err(|error| error.to_string())?;
    {
        let mut query = url.query_pairs_mut();
        query.append_pair("account_id", account_id);
        if let Some(key) = video_key.map(str::trim).filter(|key| !key.is_empty()) {
            query.append_pair("video_key", key);
        }
    }
    Ok(url)
}

fn split_metrics(total_width: f64, total_height: f64, collapsed: bool) -> (f64, f64, f64) {
    let width = total_width.max(320.0);
    let height = total_height.max(240.0);
    let left_width = if collapsed {
        ASSISTANT_COLLAPSED_WIDTH.min(width * 0.25)
    } else {
        let max_left = (width - MIN_CREATOR_WIDTH).max(240.0);
        ASSISTANT_EXPANDED_WIDTH.min(max_left).min(width * 0.45)
    };
    let right_width = (width - left_width).max(160.0);
    (left_width.round(), right_width.round(), height.round())
}

fn layout_split_window(app: &tauri::AppHandle, account_id: &str) {
    let Ok(win_label) = window_label(account_id) else {
        return;
    };
    let Some(window) = app.get_window(&win_label) else {
        return;
    };
    let Ok(size) = window.inner_size() else {
        return;
    };
    let scale = window.scale_factor().unwrap_or(1.0);
    let logical_w = f64::from(size.width) / scale;
    let logical_h = f64::from(size.height) / scale;
    let collapsed = app
        .try_state::<CreatorWindowState>()
        .is_some_and(|state| state.is_collapsed(account_id));
    let (left_w, right_w, height) = split_metrics(logical_w, logical_h, collapsed);
    if let Some(assistant) = app.get_webview(&assistant_label(account_id)) {
        let _ = assistant.set_position(LogicalPosition::new(0.0, 0.0));
        let _ = assistant.set_size(LogicalSize::new(left_w, height));
    }
    if let Some(creator) = app.get_webview(&creator_web_label(account_id)) {
        let _ = creator.set_position(LogicalPosition::new(left_w, 0.0));
        let _ = creator.set_size(LogicalSize::new(right_w, height));
    }
}

#[tauri::command]
pub async fn open_douyin_creator_window(
    window: WebviewWindow,
    account_id: String,
    account_name: String,
    video_key: Option<String>,
) -> Result<(), String> {
    crate::window_preferences::ensure_settings_window(&window)?;
    let win_label = window_label(&account_id)?;
    let title = format_window_title(&account_name);
    let source = window.url().map_err(|error| error.to_string())?;
    let assistant_target = assistant_url(&source, &account_id, video_key.as_deref())?;
    let app = window.app_handle();

    if let Some(existing_window) = app.get_window(&win_label) {
        let _ = existing_window.set_title(&title);
        let _ = existing_window.unminimize();
        let _ = existing_window.show();
        if let Some(key) = video_key.as_deref().map(str::trim).filter(|k| !k.is_empty()) {
            if let Some(state) = app.try_state::<CreatorWindowState>() {
                if state.is_collapsed(&account_id) {
                    state.set_collapsed(&account_id, false);
                    layout_split_window(app, &account_id);
                }
            }
            if let Some(assistant) = app.get_webview(&assistant_label(&account_id)) {
                let script = format!(
                    "window.dispatchEvent(new CustomEvent('douyincut-publish-select', {{ detail: {{ videoKey: {} }} }}))",
                    serde_json::to_string(key).unwrap_or_else(|_| "\"\"".to_owned())
                );
                let _ = assistant.eval(&script);
            }
        }
        return existing_window
            .set_focus()
            .map_err(|error| format!("无法聚焦抖音创作者窗口：{error}"));
    }

    let profile = profile_dir(app, &account_id)?;
    fs::create_dir_all(&profile).map_err(|error| format!("无法准备账号数据目录：{error}"))?;

    let occupied_positions: Vec<(i32, i32)> = app
        .windows()
        .into_iter()
        .filter(|(label, other)| {
            is_creator_window_label(label)
                && other.is_visible().unwrap_or(false)
                && !other.is_minimized().unwrap_or(false)
                && !other.is_maximized().unwrap_or(false)
        })
        .filter_map(|(_, other)| other.outer_position().ok().map(|pos| (pos.x, pos.y)))
        .collect();

    let host_window = WindowBuilder::new(app, &win_label)
        .title(&title)
        .inner_size(
            crate::window_preferences::DEFAULT_CREATOR_LOGICAL_WIDTH,
            crate::window_preferences::DEFAULT_CREATOR_LOGICAL_HEIGHT,
        )
        .min_inner_size(
            crate::window_preferences::MIN_CREATOR_LOGICAL_WIDTH,
            crate::window_preferences::MIN_CREATOR_LOGICAL_HEIGHT,
        )
        .visible(false)
        .build()
        .map_err(|error| format!("无法创建抖音创作者窗口：{error}"))?;

    if let Some(appearance) = app.try_state::<crate::appearance_preferences::AppearanceHost>() {
        appearance.apply_to_raw_window(&host_window);
    }
    let should_maximize = if let Some(preferences) =
        app.try_state::<crate::window_preferences::WindowPreferencesHost>()
    {
        preferences.prepare_creator_window_startup(&host_window, &occupied_positions)
    } else {
        let _ = host_window.center();
        false
    };
    if let Some(state) = app.try_state::<CreatorWindowState>() {
        state.set_collapsed(&account_id, false);
    }

    let (initial_width, initial_height) = host_window
        .inner_size()
        .ok()
        .map(|size| {
            let scale = host_window.scale_factor().unwrap_or(1.0);
            (f64::from(size.width) / scale, f64::from(size.height) / scale)
        })
        .unwrap_or((
            crate::window_preferences::DEFAULT_CREATOR_LOGICAL_WIDTH,
            crate::window_preferences::DEFAULT_CREATOR_LOGICAL_HEIGHT,
        ));
    let (left_w, right_w, height) = split_metrics(initial_width, initial_height, false);
    let assistant_origin = assistant_target.origin();
    let assistant_builder = WebviewBuilder::new(
        assistant_label(&account_id),
        WebviewUrl::External(assistant_target),
    )
    .on_navigation(move |target| target.origin() == assistant_origin && target.path() == ASSISTANT_PATH)
    .on_new_window(|_, _| NewWindowResponse::Deny);

    let assistant_webview = host_window
        .add_child(
            assistant_builder,
            LogicalPosition::new(0.0, 0.0),
            LogicalSize::new(left_w, height),
        )
        .map_err(|error| format!("无法初始化发布助手栏：{error}"))?;

    if let Some(preferences) = app.try_state::<crate::window_preferences::WindowPreferencesHost>() {
        let _ = assistant_webview.set_zoom(preferences.ui_zoom_factor());
    }

    let creator_target = Url::parse(CREATOR_UPLOAD_URL).expect("valid creator upload URL");
    let creator_builder = WebviewBuilder::new(
        creator_web_label(&account_id),
        WebviewUrl::External(creator_target),
    )
    .data_directory(profile)
    .incognito(false)
    .on_navigation(official_creator_url)
    .on_new_window(|url, _| {
        if official_creator_url(&url) {
            NewWindowResponse::Allow
        } else {
            NewWindowResponse::Deny
        }
    });

    if let Err(error) = host_window.add_child(
        creator_builder,
        LogicalPosition::new(left_w, 0.0),
        LogicalSize::new(right_w, height),
    ) {
        let _ = host_window.destroy();
        return Err(format!("无法加载抖音创作者页面：{error}"));
    }

    let resize_app = app.clone();
    let resize_account = account_id.clone();
    host_window.on_window_event(move |event| match event {
        WindowEvent::Resized(_) | WindowEvent::ScaleFactorChanged { .. } => {
            layout_split_window(&resize_app, &resize_account);
        }
        WindowEvent::Destroyed => {
            if let Some(state) = resize_app.try_state::<CreatorWindowState>() {
                state.remove(&resize_account);
            }
        }
        _ => {}
    });

    layout_split_window(app, &account_id);
    host_window
        .show()
        .map_err(|error| format!("无法显示抖音创作者窗口：{error}"))?;
    if should_maximize {
        let _ = host_window.maximize();
        layout_split_window(app, &account_id);
    }
    let _ = host_window.set_focus();
    Ok(())
}

#[tauri::command]
pub async fn reset_douyin_creator_profile(
    window: WebviewWindow,
    account_id: String,
) -> Result<(), String> {
    crate::window_preferences::ensure_settings_window(&window)?;
    let win_label = window_label(&account_id)?;
    let app = window.app_handle();
    if let Some(existing) = app.get_window(&win_label) {
        if let Some(preferences) =
            app.try_state::<crate::window_preferences::WindowPreferencesHost>()
        {
            preferences.capture_creator_window(&existing);
            preferences.flush_if_dirty();
        }
        let _ = existing.destroy();
    }
    let profile = profile_dir(app, &account_id)?;
    tauri::async_runtime::spawn_blocking(move || {
        if !profile.exists() {
            return Ok(());
        }
        let mut last_error = None;
        for _ in 0..12 {
            match fs::remove_dir_all(&profile) {
                Ok(()) => return Ok(()),
                Err(error) => {
                    last_error = Some(error);
                    thread::sleep(Duration::from_millis(200));
                }
            }
        }
        Err(format!(
            "无法清理账号浏览器缓存，请关闭相关窗口后重试：{}",
            last_error.map(|e| e.to_string()).unwrap_or_default()
        ))
    })
    .await
    .map_err(|error| error.to_string())?
}

#[tauri::command]
pub fn creator_assistant_set_collapsed(webview: Webview, collapsed: bool) -> Result<bool, String> {
    let account_id = ensure_assistant_account_id(&webview)?;
    let app = webview.app_handle();
    if let Some(state) = app.try_state::<CreatorWindowState>() {
        state.set_collapsed(&account_id, collapsed);
    }
    layout_split_window(app, &account_id);
    Ok(collapsed)
}

#[tauri::command]
pub fn creator_assistant_notify_updated(webview: Webview) -> Result<(), String> {
    let _account_id = ensure_assistant_account_id(&webview)?;
    let app = webview.app_handle();
    let script = "window.dispatchEvent(new Event('douyincut-publish-updated'))";
    for label in ["workbench", "main"] {
        if let Some(main_webview) = app.get_webview(label) {
            let _ = main_webview.eval(script);
        }
    }
    Ok(())
}

#[cfg(windows)]
async fn call_cdp(webview: &Webview, method: &str, params: Value) -> Result<Value, String> {
    use std::sync::Arc;
    use tokio::sync::oneshot;
    use webview2_com::CallDevToolsProtocolMethodCompletedHandler;
    use windows_core::PCWSTR;

    let method_wide: Vec<u16> = method.encode_utf16().chain(Some(0)).collect();
    let params_json = params.to_string();
    let params_wide: Vec<u16> = params_json.encode_utf16().chain(Some(0)).collect();
    let (tx, rx) = oneshot::channel::<Result<String, String>>();
    let tx = Arc::new(Mutex::new(Some(tx)));

    webview
        .with_webview(move |platform| {
            let send = |tx_ref: &Arc<Mutex<Option<oneshot::Sender<Result<String, String>>>>>, result: Result<String, String>| {
                if let Ok(mut guard) = tx_ref.lock() {
                    if let Some(sender) = guard.take() {
                        let _ = sender.send(result);
                    }
                }
            };
            let core = match unsafe { platform.controller().CoreWebView2() } {
                Ok(core) => core,
                Err(error) => {
                    send(&tx, Err(format!("无法访问 WebView2 实例：{error}")));
                    return;
                }
            };
            let callback_tx = Arc::clone(&tx);
            let handler = CallDevToolsProtocolMethodCompletedHandler::create(Box::new(
                move |status, result_json| {
                    if let Ok(mut guard) = callback_tx.lock() {
                        if let Some(sender) = guard.take() {
                            match status {
                                Ok(()) => {
                                    let _ = sender.send(Ok(result_json));
                                }
                                Err(error) => {
                                    let _ = sender
                                        .send(Err(format!("页面控制命令执行失败：{error}")));
                                }
                            }
                        }
                    }
                    Ok(())
                },
            ));
            let call_res = unsafe {
                core.CallDevToolsProtocolMethod(
                    PCWSTR(method_wide.as_ptr()),
                    PCWSTR(params_wide.as_ptr()),
                    &handler,
                )
            };
            if let Err(error) = call_res {
                send(&tx, Err(format!("调用页面控制协议失败：{error}")));
            }
        })
        .map_err(|error| format!("无法调度页面控制命令：{error}"))?;

    let raw = tokio::time::timeout(Duration::from_secs(10), rx)
        .await
        .map_err(|_| "页面响应超时，请确认右侧创作者页面已加载完成。".to_owned())?
        .map_err(|_| "页面控制通道已断开。".to_owned())??;

    if raw.trim().is_empty() {
        return Ok(json!({}));
    }
    serde_json::from_str::<Value>(&raw).map_err(|error| format!("解析页面返回失败：{error}"))
}

#[cfg(not(windows))]
async fn call_cdp(_webview: &Webview, _method: &str, _params: Value) -> Result<Value, String> {
    Err("页面辅助填写仅支持 Windows 桌面端。".into())
}

fn paired_creator_webview(webview: &Webview) -> Result<Webview, String> {
    let account_id = ensure_assistant_account_id(webview)?;
    webview
        .app_handle()
        .get_webview(&creator_web_label(&account_id))
        .ok_or_else(|| "右侧抖音创作者页面未打开，请重新打开发布窗口。".to_owned())
}

fn validate_video_file_path(raw_path: &str) -> Result<PathBuf, String> {
    let path = Path::new(raw_path.trim());
    if !path.is_absolute() {
        return Err("视频路径必须是绝对路径。".into());
    }
    if !path.is_file() {
        return Err("视频文件已移动或删除，请先刷新扫描。".into());
    }
    let ext = path
        .extension()
        .and_then(|e| e.to_str())
        .map(|s| s.to_ascii_lowercase())
        .unwrap_or_default();
    if !matches!(ext.as_str(), "mp4" | "mov" | "mkv" | "m4v") {
        return Err("不支持的视频文件格式。".into());
    }
    path.canonicalize()
        .map(|p| {
            // Strip Windows extended-length prefix \\?\ because Chromium/WebView2 file inputs expect normal paths.
            let text = p.to_string_lossy();
            if let Some(stripped) = text.strip_prefix(r"\\?\") {
                PathBuf::from(stripped)
            } else {
                p
            }
        })
        .map_err(|error| format!("无法读取视频路径：{error}"))
}

#[tauri::command]
pub async fn creator_assistant_inject_video(
    webview: Webview,
    path: String,
) -> Result<Value, String> {
    let creator = paired_creator_webview(&webview)?;
    let file_path = validate_video_file_path(&path)?;
    let locate_script = r#"(() => {
  const collect = (root, out) => {
    if (!root) return;
    for (const el of root.querySelectorAll('input[type="file"]')) out.push(el);
    for (const el of root.querySelectorAll('*')) {
      if (el.shadowRoot) collect(el.shadowRoot, out);
    }
  };
  const inputs = [];
  collect(document, inputs);
  if (!inputs.length) return undefined;
  const score = (el) => {
    const accept = (el.getAttribute('accept') || '').toLowerCase();
    const cls = (el.className || '').toString().toLowerCase();
    const parentText = ((el.parentElement && el.parentElement.innerText) || '').toLowerCase();
    let s = 0;
    if (accept.includes('video') || accept.includes('.mp4') || accept.includes('.mov')) s += 20;
    if (accept.includes('image') && !accept.includes('video')) s -= 30;
    if (cls.includes('upload') || parentText.includes('上传视频') || parentText.includes('拖拽')) s += 5;
    const rect = el.getBoundingClientRect();
    if (rect.width > 0 || rect.height > 0) s += 2;
    return s;
  };
  inputs.sort((a, b) => score(b) - score(a));
  const best = inputs[0];
  if (score(best) < 0) return undefined;
  return best;
})()"#;

    let eval_res = call_cdp(
        &creator,
        "Runtime.evaluate",
        json!({
            "expression": locate_script,
            "returnByValue": false,
            "includeCommandLineAPI": false
        }),
    )
    .await?;

    let object_id = eval_res
        .pointer("/result/objectId")
        .and_then(Value::as_str)
        .map(str::to_owned);

    let Some(object_id) = object_id else {
        return Ok(json!({
            "ok": false,
            "reason": "当前右侧页面未找到视频上传框（请确认已登录并停留在「发布视频」上传页），已为你复制视频路径。"
        }));
    };

    call_cdp(
        &creator,
        "DOM.setFileInputFiles",
        json!({
            "objectId": object_id,
            "files": [file_path.to_string_lossy().to_string()]
        }),
    )
    .await?;

    Ok(json!({
        "ok": true,
        "message": "已自动选入视频文件，右侧页面正在开始上传。"
    }))
}

pub fn close_all_creator_windows(app: &tauri::AppHandle) {
    if let Some(preferences) = app.try_state::<crate::window_preferences::WindowPreferencesHost>() {
        let mut focused = None;
        for (label, window) in app.windows() {
            if is_creator_window_label(&label) {
                if window.is_focused().unwrap_or(false) {
                    focused = Some(window);
                } else {
                    preferences.capture_creator_window(&window);
                }
            }
        }
        if let Some(window) = focused {
            preferences.capture_creator_window(&window);
        }
        preferences.flush_if_dirty();
    }
    for (label, window) in app.windows() {
        if is_creator_window_label(&label) {
            let _ = window.destroy();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn account_id_validation_blocks_path_traversal() {
        assert!(is_valid_account_id("acc_0123456789abcdef"));
        assert!(is_valid_account_id("acc_0123456789abcdef0123456789abcdef"));
        assert!(!is_valid_account_id("acc_short"));
        assert!(!is_valid_account_id("../other"));
        assert!(!is_valid_account_id("acc_01234567/.."));
        assert!(!is_valid_account_id("other_0123456789abcdef"));
        assert_eq!(
            window_label("acc_0123456789abcdef").unwrap(),
            "douyin-creator-acc_0123456789abcdef"
        );
        assert!(is_assistant_webview_label("publish-assistant-acc_0123456789abcdef"));
        assert!(!is_assistant_webview_label("publish-assistant-../bad"));
        assert!(window_label("../bad").is_err());
    }

    #[test]
    fn creator_navigation_only_allows_official_https_domains() {
        assert!(official_creator_url(&Url::parse(CREATOR_UPLOAD_URL).unwrap()));
        assert!(official_creator_url(&Url::parse("https://www.douyin.com/").unwrap()));
        assert!(official_creator_url(&Url::parse("https://sso.douyin.com/login").unwrap()));
        assert!(official_creator_url(&Url::parse("https://buyin.jinritemai.com/").unwrap()));
        assert!(official_creator_url(&Url::parse("about:blank").unwrap()));
        for blocked in [
            "http://creator.douyin.com/",
            "https://douyin.com.example.com/",
            "https://example.com/",
            "http://127.0.0.1:5173/",
        ] {
            assert!(!official_creator_url(&Url::parse(blocked).unwrap()), "{blocked}");
        }
    }

    #[test]
    fn split_metrics_preserve_minimum_creator_width() {
        let (left, right, height) = split_metrics(1460.0, 880.0, false);
        assert_eq!(left, 352.0);
        assert_eq!(right, 1108.0);
        assert_eq!(height, 880.0);

        let (left_c, right_c, _) = split_metrics(1460.0, 880.0, true);
        assert_eq!(left_c, 44.0);
        assert_eq!(right_c, 1416.0);
    }

    #[test]
    fn assistant_url_is_loopback_and_carries_account_and_optional_video() {
        let source = Url::parse("http://127.0.0.1:8765/#/publish").unwrap();
        let url = assistant_url(&source, "acc_0123456789abcdef", Some(r"d:\exports\demo.mp4")).unwrap();
        assert_eq!(url.path(), ASSISTANT_PATH);
        assert!(url.query().unwrap().contains("account_id=acc_0123456789abcdef"));
        assert!(url.query().unwrap().contains("video_key="));
        assert!(assistant_url(&Url::parse("https://example.com").unwrap(), "acc_0123456789abcdef", None).is_err());
    }

    #[test]
    fn title_includes_account_name_when_provided() {
        assert_eq!(
            format_window_title("女装主号"),
            "抖音创作者平台 · 女装主号 · DouyinCut"
        );
        assert_eq!(format_window_title("  "), "抖音创作者平台 · DouyinCut");
    }
}
