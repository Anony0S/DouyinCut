use std::{
    ffi::OsString,
    fs,
    path::{Path, PathBuf},
    sync::Mutex,
    time::{SystemTime, UNIX_EPOCH},
};

use serde::{Deserialize, Serialize};
use tauri::{Manager, Url, WebviewWindow};

use crate::floating_island::FloatingWorkbenchAction;

const MAX_PARAM_LEN: usize = 256;
const PENDING_TTL_SECS: u64 = 60;
const ICON_BYTES: &[u8] = include_bytes!("../icons/icon.png");

pub fn app_user_model_id() -> &'static str {
    if cfg!(debug_assertions) {
        "com.douyincut.desktop.dev"
    } else {
        "com.douyincut.desktop"
    }
}

pub fn display_name() -> &'static str {
    if cfg!(debug_assertions) {
        "DouyinCut Dev"
    } else {
        "DouyinCut"
    }
}

pub fn protocol_scheme() -> &'static str {
    if cfg!(debug_assertions) {
        "douyincut-dev"
    } else {
        "douyincut"
    }
}

pub fn ensure_notification_icon(app: &tauri::AppHandle) -> Option<PathBuf> {
    let dir = app.path().app_local_data_dir().ok()?;
    ensure_icon_in_dir(&dir)
}

fn ensure_icon_in_dir(dir: &Path) -> Option<PathBuf> {
    fs::create_dir_all(dir).ok()?;
    let path = dir.join("notification-icon.png");
    let unchanged = fs::read(&path)
        .map(|existing| existing == ICON_BYTES)
        .unwrap_or(false);
    if !unchanged {
        fs::write(&path, ICON_BYTES).ok()?;
    }
    Some(path)
}

pub struct PendingNavigationHost {
    identifier: String,
    pending: Mutex<Option<FloatingWorkbenchAction>>,
}

impl PendingNavigationHost {
    pub fn new(identifier: String, initial: Option<FloatingWorkbenchAction>) -> Self {
        Self {
            identifier,
            pending: Mutex::new(initial),
        }
    }

    pub fn store(&self, action: FloatingWorkbenchAction) {
        if let Ok(mut guard) = self.pending.lock() {
            *guard = Some(action);
        }
    }

    pub fn take(&self) -> Option<FloatingWorkbenchAction> {
        let from_memory = self.pending.lock().ok().and_then(|mut guard| guard.take());
        if from_memory.is_some() {
            return from_memory;
        }
        take_staged_navigation(&self.identifier)
    }

    pub fn identifier(&self) -> &str {
        &self.identifier
    }
}

#[derive(Deserialize, Serialize)]
struct StagedNavigation {
    ts: u64,
    action: FloatingWorkbenchAction,
}

fn now_unix_secs() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_secs())
        .unwrap_or(0)
}

fn staged_navigation_path(identifier: &str) -> Option<PathBuf> {
    let base = std::env::var_os("LOCALAPPDATA")
        .map(PathBuf::from)
        .unwrap_or_else(std::env::temp_dir);
    Some(base.join(identifier).join("pending-navigation.json"))
}

pub fn stage_pending_navigation(identifier: &str, action: &FloatingWorkbenchAction) {
    let Some(path) = staged_navigation_path(identifier) else {
        return;
    };
    let _ = stage_pending_navigation_at(&path, action, now_unix_secs());
}

fn stage_pending_navigation_at(
    path: &Path,
    action: &FloatingWorkbenchAction,
    ts: u64,
) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(|error| error.to_string())?;
    }
    let payload = StagedNavigation {
        ts,
        action: action.clone(),
    };
    let data = serde_json::to_vec(&payload).map_err(|error| error.to_string())?;
    fs::write(path, data).map_err(|error| error.to_string())
}

pub fn take_staged_navigation(identifier: &str) -> Option<FloatingWorkbenchAction> {
    let path = staged_navigation_path(identifier)?;
    take_staged_navigation_at(&path, now_unix_secs())
}

fn take_staged_navigation_at(path: &Path, now: u64) -> Option<FloatingWorkbenchAction> {
    let bytes = fs::read(path).ok()?;
    let _ = fs::remove_file(path);
    let staged: StagedNavigation = serde_json::from_slice(&bytes).ok()?;
    if now.saturating_sub(staged.ts) > PENDING_TTL_SECS {
        return None;
    }
    Some(staged.action)
}

pub fn clear_staged_navigation(identifier: &str) {
    if let Some(path) = staged_navigation_path(identifier) {
        let _ = fs::remove_file(path);
    }
}

fn clean_param(value: &str) -> Option<String> {
    let trimmed = value.trim();
    if trimmed.is_empty() || trimmed.len() > MAX_PARAM_LEN {
        return None;
    }
    Some(trimmed.to_owned())
}

pub fn parse_navigation_url(raw: &str, expected_scheme: &str) -> Option<FloatingWorkbenchAction> {
    let url = Url::parse(raw.trim()).ok()?;
    if !url.scheme().eq_ignore_ascii_case(expected_scheme) {
        return None;
    }
    let host = url.host_str().unwrap_or("");
    let path = url.path().trim_matches('/');
    if !(host.eq_ignore_ascii_case("navigate")
        || (host.is_empty() && path.eq_ignore_ascii_case("navigate")))
    {
        return None;
    }

    let mut kind: Option<String> = None;
    let mut room_id: Option<String> = None;
    let mut session_id: Option<String> = None;
    let mut asset_id: Option<String> = None;
    let mut title: Option<String> = None;
    let mut scope: Option<String> = None;
    let mut section: Option<String> = None;

    for (key, value) in url.query_pairs() {
        match key.as_ref() {
            "kind" => kind = clean_param(&value),
            "roomId" => room_id = clean_param(&value),
            "sessionId" => session_id = clean_param(&value),
            "assetId" => asset_id = clean_param(&value),
            "title" => title = clean_param(&value),
            "scope" => scope = clean_param(&value),
            "section" => section = clean_param(&value),
            _ => {}
        }
    }

    match kind.as_deref()? {
        "restore" => Some(FloatingWorkbenchAction::Restore),
        "live-monitoring" => Some(FloatingWorkbenchAction::LiveMonitoring {
            room_id,
            session_id,
        }),
        "finecut" => Some(FloatingWorkbenchAction::Finecut { session_id }),
        "projects" => {
            if let Some(ref value) = scope {
                if !matches!(value.as_str(), "all" | "attention" | "live_clips" | "project") {
                    return None;
                }
            }
            Some(FloatingWorkbenchAction::Projects {
                asset_id,
                title,
                scope,
            })
        }
        "publish" => Some(FloatingWorkbenchAction::Publish),
        "settings" => {
            let section = section?;
            if !matches!(section.as_str(), "storage" | "update" | "about") {
                return None;
            }
            Some(FloatingWorkbenchAction::Settings {
                section: if section == "update" {
                    "about".into()
                } else {
                    section
                },
            })
        }
        _ => None,
    }
}

pub fn parse_cli_navigation() -> Option<FloatingWorkbenchAction> {
    parse_cli_navigation_from(std::env::args_os().skip(1), protocol_scheme())
}

pub fn parse_cli_navigation_from<I>(
    args: I,
    expected_scheme: &str,
) -> Option<FloatingWorkbenchAction>
where
    I: IntoIterator<Item = OsString>,
{
    let mut iter = args.into_iter();
    let prefix = format!("{expected_scheme}://");
    while let Some(arg) = iter.next() {
        let Some(text) = arg.to_str() else {
            continue;
        };
        if text == "--open-url" {
            if let Some(next) = iter.next().and_then(|value| value.into_string().ok()) {
                return parse_navigation_url(&next, expected_scheme);
            }
            return None;
        }
        if let Some(value) = text.strip_prefix("--open-url=") {
            return parse_navigation_url(value, expected_scheme);
        }
        if text.len() >= prefix.len() && text[..prefix.len()].eq_ignore_ascii_case(&prefix) {
            return parse_navigation_url(text, expected_scheme);
        }
    }
    None
}

pub fn handle_instance_activation(app: &tauri::AppHandle) {
    crate::session::restore_main_window(app);
    let Some(host) = app.try_state::<PendingNavigationHost>() else {
        return;
    };
    let Some(action) = take_staged_navigation(host.identifier()) else {
        return;
    };
    if matches!(action, FloatingWorkbenchAction::Restore) {
        return;
    }
    // Store first, then emit a lightweight wake event so the frontend consumes the
    // action atomically on either hot-start (listener ready) or cold-start (onMounted).
    host.store(action);
    if let Some(main) = app
        .get_webview_window("workbench")
        .or_else(|| app.get_webview_window("main"))
    {
        let _ = main.eval("window.dispatchEvent(new Event('douyincut-notification-wake'))");
    }
}

pub fn is_main_window_foreground(app: &tauri::AppHandle) -> bool {
    let Some(window) = app
        .get_webview_window("workbench")
        .or_else(|| app.get_webview_window("main"))
    else {
        return false;
    };
    window.is_visible().unwrap_or(false)
        && !window.is_minimized().unwrap_or(false)
        && window.is_focused().unwrap_or(false)
}

pub fn build_navigation_url(action: &FloatingWorkbenchAction, scheme: &str) -> Option<String> {
    let scheme = scheme.trim().to_ascii_lowercase();
    if scheme.is_empty()
        || !scheme
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'+' | b'-' | b'.'))
    {
        return None;
    }
    let mut url = Url::parse(&format!("{scheme}://navigate")).ok()?;
    {
        let mut pairs = url.query_pairs_mut();
        match action {
            FloatingWorkbenchAction::Restore => {
                pairs.append_pair("kind", "restore");
            }
            FloatingWorkbenchAction::LiveMonitoring { room_id, session_id } => {
                pairs.append_pair("kind", "live-monitoring");
                if let Some(id) = room_id.as_deref().and_then(clean_param) {
                    pairs.append_pair("roomId", &id);
                }
                if let Some(id) = session_id.as_deref().and_then(clean_param) {
                    pairs.append_pair("sessionId", &id);
                }
            }
            FloatingWorkbenchAction::Finecut { session_id } => {
                pairs.append_pair("kind", "finecut");
                if let Some(id) = session_id.as_deref().and_then(clean_param) {
                    pairs.append_pair("sessionId", &id);
                }
            }
            FloatingWorkbenchAction::Projects {
                asset_id,
                title,
                scope,
            } => {
                pairs.append_pair("kind", "projects");
                if let Some(id) = asset_id.as_deref().and_then(clean_param) {
                    pairs.append_pair("assetId", &id);
                }
                if let Some(value) = title.as_deref().and_then(clean_param) {
                    pairs.append_pair("title", &value);
                }
                if let Some(value) = scope.as_deref().and_then(clean_param) {
                    pairs.append_pair("scope", &value);
                }
            }
            FloatingWorkbenchAction::Publish => {
                pairs.append_pair("kind", "publish");
            }
            FloatingWorkbenchAction::Settings { section } => {
                pairs.append_pair("kind", "settings");
                if let Some(value) = clean_param(section) {
                    pairs.append_pair("section", &value);
                }
            }
        }
    }
    Some(url.into())
}

pub fn show_windows_toast(title: &str, body: &str, action: Option<&FloatingWorkbenchAction>) {
    #[cfg(windows)]
    {
        let title = title.chars().take(120).collect::<String>();
        let body = body.chars().take(240).collect::<String>();
        let aumid = app_user_model_id().to_owned();
        let scheme = protocol_scheme();
        let launch_url = if platform::protocol_handler_available(scheme) {
            action
                .and_then(|value| build_navigation_url(value, scheme))
                .or_else(|| Some(format!("{scheme}://navigate?kind=restore")))
                .unwrap_or_default()
        } else {
            String::new()
        };
        let _ = std::thread::Builder::new()
            .name("douyincut-toast".into())
            .spawn(move || {
                platform::send_toast(&aumid, &title, &body, &launch_url);
            });
    }
    #[cfg(not(windows))]
    {
        let _ = (title, body, action);
    }
}

#[tauri::command]
pub fn take_pending_notification_navigation(
    window: WebviewWindow,
    app: tauri::AppHandle,
) -> Result<Option<FloatingWorkbenchAction>, String> {
    if !matches!(window.label(), "main" | "workbench") {
        return Err("通知跳转仅允许在主工作台窗口读取。".into());
    }
    let Some(host) = app.try_state::<PendingNavigationHost>() else {
        return Ok(None);
    };
    Ok(host.take())
}

pub fn register_windows_notifications(app: &tauri::AppHandle) {
    #[cfg(windows)]
    {
        let aumid = app_user_model_id();
        let name = display_name();
        let scheme = protocol_scheme();
        let icon_path = ensure_notification_icon(app);
        let exe_path = std::env::current_exe().ok();
        if let Err(error) =
            platform::register(aumid, name, scheme, icon_path.as_deref(), exe_path.as_deref())
        {
            eprintln!("注册 Windows 通知标识失败：{error}");
        }
    }
    #[cfg(not(windows))]
    let _ = app;
}

#[cfg(windows)]
mod platform {
    use std::{
        os::windows::process::CommandExt,
        path::Path,
        process::{Command, Stdio},
        time::{Duration, Instant},
    };
    use windows_sys::Win32::{
        System::Registry::{
            RegCloseKey, RegCreateKeyExW, RegOpenKeyExW, RegQueryValueExW, RegSetValueExW, HKEY,
            HKEY_CURRENT_USER, KEY_QUERY_VALUE, KEY_SET_VALUE, REG_DWORD, REG_OPTION_NON_VOLATILE,
            REG_SZ,
        },
        UI::Shell::SetCurrentProcessExplicitAppUserModelID,
    };

    const TOAST_SCRIPT: &str = r#"
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$xml = [Windows.Data.Xml.Dom.XmlDocument]::new()
$xml.LoadXml('<toast><visual><binding template="ToastGeneric"><text></text><text></text></binding></visual></toast>')
if ($env:DOUYINCUT_TOAST_LAUNCH) {
  $xml.DocumentElement.SetAttribute('activationType', 'protocol')
  $xml.DocumentElement.SetAttribute('launch', $env:DOUYINCUT_TOAST_LAUNCH)
}
$texts = $xml.GetElementsByTagName('text')
$texts.Item(0).AppendChild($xml.CreateTextNode($env:DOUYINCUT_TOAST_TITLE)) | Out-Null
$texts.Item(1).AppendChild($xml.CreateTextNode($env:DOUYINCUT_TOAST_BODY)) | Out-Null
$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:DOUYINCUT_TOAST_APP).Show($toast)
"#;

    fn to_wide_nul(value: &str) -> Vec<u16> {
        value.encode_utf16().chain(Some(0)).collect()
    }

    fn set_reg_sz(subkey: &str, name: Option<&str>, value: &str) -> Result<(), String> {
        unsafe {
            let subkey_wide = to_wide_nul(subkey);
            let mut key: HKEY = std::ptr::null_mut();
            let status = RegCreateKeyExW(
                HKEY_CURRENT_USER,
                subkey_wide.as_ptr(),
                0,
                std::ptr::null(),
                REG_OPTION_NON_VOLATILE,
                KEY_SET_VALUE,
                std::ptr::null(),
                &mut key,
                std::ptr::null_mut(),
            );
            if status != 0 {
                return Err(format!("无法写入注册表项 {subkey}（错误码 {status}）"));
            }
            let name_wide = name.map(to_wide_nul);
            let value_wide = to_wide_nul(value);
            let set_status = RegSetValueExW(
                key,
                name_wide
                    .as_ref()
                    .map_or(std::ptr::null(), |wide| wide.as_ptr()),
                0,
                REG_SZ,
                value_wide.as_ptr() as *const u8,
                (value_wide.len() * 2) as u32,
            );
            RegCloseKey(key);
            if set_status != 0 {
                return Err(format!("无法写入注册表值 {subkey}（错误码 {set_status}）"));
            }
        }
        Ok(())
    }

    fn set_reg_dword(subkey: &str, name: &str, value: u32) -> Result<(), String> {
        unsafe {
            let subkey_wide = to_wide_nul(subkey);
            let mut key: HKEY = std::ptr::null_mut();
            let status = RegCreateKeyExW(
                HKEY_CURRENT_USER,
                subkey_wide.as_ptr(),
                0,
                std::ptr::null(),
                REG_OPTION_NON_VOLATILE,
                KEY_SET_VALUE,
                std::ptr::null(),
                &mut key,
                std::ptr::null_mut(),
            );
            if status != 0 {
                return Err(format!("无法写入注册表项 {subkey}（错误码 {status}）"));
            }
            let name_wide = to_wide_nul(name);
            let bytes = value.to_le_bytes();
            let set_status = RegSetValueExW(
                key,
                name_wide.as_ptr(),
                0,
                REG_DWORD,
                bytes.as_ptr(),
                bytes.len() as u32,
            );
            RegCloseKey(key);
            if set_status != 0 {
                return Err(format!("无法写入注册表值 {subkey}\\{name}（错误码 {set_status}）"));
            }
        }
        Ok(())
    }

    pub(super) fn register(
        aumid: &str,
        display_name: &str,
        scheme: &str,
        icon_path: Option<&Path>,
        exe_path: Option<&Path>,
    ) -> Result<(), String> {
        let wide_aumid = to_wide_nul(aumid);
        unsafe {
            let _ = SetCurrentProcessExplicitAppUserModelID(wide_aumid.as_ptr());
        }

        let aumid_key = format!("Software\\Classes\\AppUserModelId\\{aumid}");
        set_reg_sz(&aumid_key, Some("DisplayName"), display_name)?;
        set_reg_sz(&aumid_key, Some("IconBackgroundColor"), "0")?;
        set_reg_dword(&aumid_key, "ShowInSettings", 1)?;
        if let Some(icon) = icon_path.and_then(|path| path.to_str()) {
            set_reg_sz(&aumid_key, Some("IconUri"), icon)?;
        }

        if let Some(exe) = exe_path.and_then(|path| path.to_str()) {
            let scheme_key = format!("Software\\Classes\\{scheme}");
            set_reg_sz(&scheme_key, None, &format!("URL:{display_name} Protocol"))?;
            set_reg_sz(&scheme_key, Some("URL Protocol"), "")?;
            set_reg_sz(
                &format!("{scheme_key}\\DefaultIcon"),
                None,
                &format!("\"{exe}\",0"),
            )?;
            set_reg_sz(
                &format!("{scheme_key}\\shell\\open\\command"),
                None,
                &format!("\"{exe}\" --open-url \"%1\""),
            )?;
        }
        Ok(())
    }

    pub(super) fn protocol_handler_available(scheme: &str) -> bool {
        let subkey = to_wide_nul(&format!("Software\\Classes\\{scheme}\\shell\\open\\command"));
        unsafe {
            let mut key: HKEY = std::ptr::null_mut();
            if RegOpenKeyExW(HKEY_CURRENT_USER, subkey.as_ptr(), 0, KEY_QUERY_VALUE, &mut key) != 0
            {
                return false;
            }
            let mut kind: u32 = 0;
            let mut size: u32 = 0;
            let query = RegQueryValueExW(
                key,
                std::ptr::null(),
                std::ptr::null_mut(),
                &mut kind,
                std::ptr::null_mut(),
                &mut size,
            );
            if query != 0 || kind != REG_SZ || size < 2 {
                RegCloseKey(key);
                return false;
            }
            let mut buffer = vec![0u16; (size as usize).div_ceil(2)];
            let read = RegQueryValueExW(
                key,
                std::ptr::null(),
                std::ptr::null_mut(),
                &mut kind,
                buffer.as_mut_ptr() as *mut u8,
                &mut size,
            );
            RegCloseKey(key);
            if read != 0 {
                return false;
            }
            let len = buffer.iter().position(|&c| c == 0).unwrap_or(buffer.len());
            let command = String::from_utf16_lossy(&buffer[..len]);
            let trimmed = command.trim();
            let exe = if let Some(rest) = trimmed.strip_prefix('"') {
                rest.split('"').next().unwrap_or("")
            } else {
                trimmed.split_whitespace().next().unwrap_or("")
            };
            !exe.is_empty() && Path::new(exe).is_file()
        }
    }

    pub(super) fn send_toast(aumid: &str, title: &str, body: &str, launch_url: &str) {
        let mut child = match Command::new("powershell.exe")
            .args([
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                TOAST_SCRIPT,
            ])
            .env("DOUYINCUT_TOAST_APP", aumid)
            .env("DOUYINCUT_TOAST_TITLE", title)
            .env("DOUYINCUT_TOAST_BODY", body)
            .env("DOUYINCUT_TOAST_LAUNCH", launch_url)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .creation_flags(0x08000000)
            .spawn()
        {
            Ok(child) => child,
            Err(_) => return,
        };
        let deadline = Instant::now() + Duration::from_secs(15);
        loop {
            match child.try_wait() {
                Ok(Some(_)) | Err(_) => return,
                Ok(None) if Instant::now() >= deadline => {
                    let _ = child.kill();
                    let _ = child.wait();
                    return;
                }
                Ok(None) => std::thread::sleep(Duration::from_millis(50)),
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_live_monitoring_and_finecut_navigation_urls() {
        let live = parse_navigation_url(
            "douyincut://navigate?kind=live-monitoring&roomId=room_1&sessionId=sess_9",
            "douyincut",
        )
        .expect("live-monitoring url must parse");
        match live {
            FloatingWorkbenchAction::LiveMonitoring { room_id, session_id } => {
                assert_eq!(room_id.as_deref(), Some("room_1"));
                assert_eq!(session_id.as_deref(), Some("sess_9"));
            }
            other => panic!("unexpected action: {other:?}"),
        }

        let finecut = parse_navigation_url(
            "DOUYINCUT-DEV://navigate?kind=finecut&sessionId=fc_42",
            "douyincut-dev",
        )
        .expect("finecut url must parse");
        match finecut {
            FloatingWorkbenchAction::Finecut { session_id } => {
                assert_eq!(session_id.as_deref(), Some("fc_42"));
            }
            other => panic!("unexpected action: {other:?}"),
        }

        let projects = parse_navigation_url(
            "douyincut://navigate?kind=projects&scope=attention",
            "douyincut",
        )
        .expect("projects url must parse");
        match projects {
            FloatingWorkbenchAction::Projects {
                asset_id,
                title,
                scope,
            } => {
                assert_eq!(asset_id, None);
                assert_eq!(title, None);
                assert_eq!(scope.as_deref(), Some("attention"));
            }
            other => panic!("unexpected action: {other:?}"),
        }

        let about = parse_navigation_url(
            "douyincut://navigate?kind=settings&section=about",
            "douyincut",
        )
        .expect("settings about url must parse");
        assert!(matches!(
            about,
            FloatingWorkbenchAction::Settings { section } if section == "about"
        ));

        let legacy_update = parse_navigation_url(
            "douyincut://navigate?kind=settings&section=update",
            "douyincut",
        )
        .expect("legacy settings update url must normalize to about");
        assert!(matches!(
            legacy_update,
            FloatingWorkbenchAction::Settings { section } if section == "about"
        ));

        let built = build_navigation_url(
            &FloatingWorkbenchAction::Settings {
                section: "about".into(),
            },
            "douyincut",
        )
        .expect("build_navigation_url must succeed");
        assert_eq!(built, "douyincut://navigate?kind=settings&section=about");
    }

    #[test]
    fn rejects_invalid_scheme_host_kind_or_scope() {
        assert!(parse_navigation_url("https://navigate?kind=restore", "douyincut").is_none());
        assert!(parse_navigation_url("douyincut://other?kind=restore", "douyincut").is_none());
        assert!(parse_navigation_url("douyincut://navigate?kind=eval", "douyincut").is_none());
        assert!(
            parse_navigation_url("douyincut://navigate?kind=projects&scope=bad", "douyincut")
                .is_none()
        );
        assert!(parse_navigation_url(
            "douyincut://navigate?kind=settings&section=arbitrary",
            "douyincut"
        )
        .is_none());
    }

    #[test]
    fn extracts_cli_navigation_flag_and_direct_url() {
        let from_flag = parse_cli_navigation_from(
            [
                OsString::from("--open-url"),
                OsString::from("douyincut://navigate?kind=publish"),
            ],
            "douyincut",
        );
        assert!(matches!(from_flag, Some(FloatingWorkbenchAction::Publish)));

        let from_direct = parse_cli_navigation_from(
            [OsString::from("douyincut://navigate?kind=restore")],
            "douyincut",
        );
        assert!(matches!(from_direct, Some(FloatingWorkbenchAction::Restore)));

        let ignored =
            parse_cli_navigation_from([OsString::from("--autostart")], "douyincut");
        assert!(ignored.is_none());
    }

    #[test]
    fn stages_and_consumes_pending_navigation_once_and_expires_stale() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("pending-navigation.json");
        let action = FloatingWorkbenchAction::Finecut {
            session_id: Some("fc_1".into()),
        };

        stage_pending_navigation_at(&path, &action, 1000).unwrap();
        let loaded = take_staged_navigation_at(&path, 1010);
        assert!(matches!(
            loaded,
            Some(FloatingWorkbenchAction::Finecut { session_id }) if session_id.as_deref() == Some("fc_1")
        ));
        assert!(take_staged_navigation_at(&path, 1011).is_none());

        stage_pending_navigation_at(&path, &action, 1000).unwrap();
        assert!(take_staged_navigation_at(&path, 1000 + PENDING_TTL_SECS + 1).is_none());
    }
}
