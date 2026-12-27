mod placement;
use placement::{screens, Layout, Placement, Tracking};
use serde::{Deserialize, Serialize};
use std::{
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc, Mutex,
    },
    thread,
    time::Duration,
};
use tauri::{
    webview::NewWindowResponse, window::Color, Manager, PhysicalPosition, Url, WebviewUrl,
    WebviewWindow, WebviewWindowBuilder,
};

pub const LABEL: &str = "activity-island";
const PATH: &str = "/activity-island.html";
const WINDOW_LOGICAL_WIDTH: f64 = 456.0;
const WINDOW_LOGICAL_HEIGHT: f64 = 580.0;
const HIT_PADDING: f64 = 6.0;
const FOCUS_LOSS_DELAY_MS: u64 = 260;
const BACKGROUND_DELAY_MS: u64 = 90;

#[derive(Clone, Copy, Debug, Deserialize)]
pub struct HitRegion {
    pub x: f64,
    pub y: f64,
    pub width: f64,
    pub height: f64,
}

impl HitRegion {
    fn contains(self, px: f64, py: f64, padding: f64) -> bool {
        self.width > 0.0
            && self.height > 0.0
            && px >= self.x - padding
            && px <= self.x + self.width + padding
            && py >= self.y - padding
            && py <= self.y + self.height + padding
    }
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(tag = "kind", rename_all = "kebab-case")]
pub enum FloatingWorkbenchAction {
    Restore,
    LiveMonitoring {
        #[serde(rename = "roomId")]
        room_id: Option<String>,
        #[serde(rename = "sessionId")]
        session_id: Option<String>,
    },
    Finecut {
        #[serde(rename = "sessionId")]
        session_id: Option<String>,
    },
    Projects {
        #[serde(rename = "assetId")]
        asset_id: Option<String>,
        title: Option<String>,
        scope: Option<String>,
    },
    Publish,
    Settings {
        section: String,
    },
}

#[derive(Clone, Copy, Debug, Serialize, PartialEq)]
#[serde(rename_all = "camelCase")]
pub struct FloatingClientState {
    pub main_in_background: bool,
    pub visible: bool,
    layout: Option<Layout>,
}

#[derive(Clone, Copy, Debug)]
struct DragAnchor {
    dx: f64,
    dy: f64,
    width: f64,
}

#[derive(Default)]
struct FloatingState {
    base_url: Option<Url>,
    init_script: Option<String>,
    ready: bool,
    main_in_background: bool,
    has_activity: bool,
    keep_open: bool,
    visible: bool,
    ignoring_cursor: bool,
    drag: Option<DragAnchor>,
    hit_regions: Vec<HitRegion>,
    generation: u64,
    tracking: Tracking,
    placement: Option<Placement>,
    client: Option<FloatingClientState>,
    snoozed_until: u64,
    watch_needed: bool,
    watching: bool,
    check_pending: bool,
}

#[derive(Default)]
pub struct FloatingIslandHost {
    state: Mutex<FloatingState>,
    poller_active: Arc<AtomicBool>,
}

fn loopback(url: &Url) -> bool {
    url.scheme() == "http"
        && matches!(url.host_str(), Some("127.0.0.1") | Some("localhost"))
        && url.port().is_some()
        && url.username().is_empty()
        && url.password().is_none()
}

pub fn is_floating_window(window: &WebviewWindow) -> bool {
    window.label() == LABEL
        && window
            .url()
            .is_ok_and(|url| loopback(&url) && url.path() == PATH)
}

fn main_window(app: &tauri::AppHandle) -> Option<WebviewWindow> {
    app.get_webview_window("workbench").or_else(|| {
        cfg!(debug_assertions)
            .then(|| app.get_webview_window("main"))
            .flatten()
    })
}

fn floating_url(base: &Url) -> Result<Url, String> {
    if !loopback(base) {
        return Err("悬浮任务栏仅支持本机工作台来源。".into());
    }
    base.join(PATH).map_err(|error| error.to_string())
}

#[cfg(windows)]
fn overlay_styles(style: isize, ignore: bool) -> isize {
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        WS_EX_APPWINDOW, WS_EX_LAYERED, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_EX_TOPMOST,
        WS_EX_TRANSPARENT,
    };
    let base = (style & !(WS_EX_APPWINDOW as isize))
        | (WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TOPMOST) as isize;
    let pass_through = (WS_EX_LAYERED | WS_EX_TRANSPARENT) as isize;
    if ignore {
        base | pass_through
    } else {
        base & !pass_through
    }
}

// The window is shown with SW_SHOWNOACTIVATE. Changing cursor behavior
// through Tao would reapply its initial hidden state on pointer entry.
#[cfg(windows)]
fn set_overlay_cursor_ignored(window: &WebviewWindow, ignore: bool) {
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        GetWindowLongPtrW, SetWindowLongPtrW, GWL_EXSTYLE,
    };
    let Ok(hwnd) = window.hwnd() else {
        return;
    };
    unsafe {
        let style = GetWindowLongPtrW(hwnd.0, GWL_EXSTYLE);
        let next = overlay_styles(style, ignore);
        if next != style {
            SetWindowLongPtrW(hwnd.0, GWL_EXSTYLE, next);
        }
    }
}

#[cfg(not(windows))]
fn set_overlay_cursor_ignored(window: &WebviewWindow, ignore: bool) {
    let _ = window.set_ignore_cursor_events(ignore);
}

#[cfg(windows)]
fn show_window_no_activate(window: &WebviewWindow) {
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        SetWindowPos, ShowWindow, HWND_TOPMOST, SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOSIZE,
        SWP_SHOWWINDOW, SW_SHOWNOACTIVATE,
    };
    if let Ok(hwnd) = window.hwnd() {
        unsafe {
            ShowWindow(hwnd.0, SW_SHOWNOACTIVATE);
            SetWindowPos(
                hwnd.0,
                HWND_TOPMOST,
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW,
            );
        }
    } else {
        let _ = window.show();
    }
}

#[cfg(not(windows))]
fn show_window_no_activate(window: &WebviewWindow) {
    let _ = window.show();
}

pub fn hide_window(window: &tauri::Window) {
    // SW_SHOWNOACTIVATE bypasses Tao's cached visibility. Pair it with a
    // native hide, otherwise a window initially built hidden can stay on top.
    #[cfg(windows)]
    if let Ok(hwnd) = window.hwnd() {
        use windows_sys::Win32::UI::WindowsAndMessaging::{ShowWindow, SW_HIDE};
        unsafe { ShowWindow(hwnd.0, SW_HIDE) };
        return;
    }
    let _ = window.hide();
}

#[cfg(windows)]
fn set_window_pos_no_activate(window: &WebviewWindow, x: i32, y: i32) {
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        SetWindowPos, SWP_NOACTIVATE, SWP_NOSIZE, SWP_NOZORDER,
    };
    if let Ok(hwnd) = window.hwnd() {
        unsafe {
            SetWindowPos(
                hwnd.0,
                std::ptr::null_mut(),
                x,
                y,
                0,
                0,
                SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE,
            );
        }
    } else {
        let _ = window.set_position(PhysicalPosition::new(x, y));
    }
}

#[cfg(not(windows))]
fn set_window_pos_no_activate(window: &WebviewWindow, x: i32, y: i32) {
    let _ = window.set_position(PhysicalPosition::new(x, y));
}

#[cfg(windows)]
fn cursor_position() -> Option<(i32, i32)> {
    use windows_sys::Win32::{Foundation::POINT, UI::WindowsAndMessaging::GetCursorPos};
    let mut pt = POINT { x: 0, y: 0 };
    unsafe { (GetCursorPos(&mut pt) != 0).then_some((pt.x, pt.y)) }
}

#[cfg(not(windows))]
fn cursor_position() -> Option<(i32, i32)> {
    None
}

#[cfg(windows)]
fn is_owned_modal_dialog_foreground(main: &WebviewWindow) -> bool {
    use windows_sys::Win32::{
        System::Threading::GetCurrentProcessId,
        UI::WindowsAndMessaging::{
            GetForegroundWindow, GetWindow, GetWindowThreadProcessId, GW_OWNER,
        },
    };
    let Ok(main_hwnd) = main.hwnd() else {
        return false;
    };
    unsafe {
        let fg = GetForegroundWindow();
        if fg.is_null() {
            return false;
        }
        let mut pid = 0u32;
        GetWindowThreadProcessId(fg, &mut pid);
        if pid != GetCurrentProcessId() {
            return false;
        }
        GetWindow(fg, GW_OWNER) == main_hwnd.0
    }
}

#[cfg(not(windows))]
fn is_owned_modal_dialog_foreground(_main: &WebviewWindow) -> bool {
    false
}

fn dispatch_floating_state(window: &WebviewWindow, state: FloatingClientState) {
    if let Ok(detail) = serde_json::to_string(&state) {
        let script = format!(
            "window.dispatchEvent(new CustomEvent('douyincut-floating-state', {{ detail: {detail} }}))"
        );
        let _ = window.eval(&script);
    }
}

fn dispatch_main_floating_active(app: &tauri::AppHandle, active: bool, returning: bool) {
    if let Some(main) = main_window(app) {
        let script = format!(
            "window.dispatchEvent(new CustomEvent('douyincut-floating-active', {{ detail: {{ active: {active}, returning: {returning} }} }}))"
        );
        let _ = main.eval(&script);
    }
}

fn ensure_floating_window(app: &tauri::AppHandle) -> Option<WebviewWindow> {
    if let Some(existing) = app.get_webview_window(LABEL) {
        return Some(existing);
    }
    let host = app.try_state::<FloatingIslandHost>()?;
    let (url, init_script) = {
        let state = host.state.lock().ok()?;
        let base = state.base_url.as_ref()?;
        let url = floating_url(base).ok()?;
        (url, state.init_script.clone())
    };
    let origin = url.origin();
    let mut builder = WebviewWindowBuilder::new(app, LABEL, WebviewUrl::External(url))
        .title("DouyinCut 动态任务栏")
        .decorations(false)
        .transparent(true)
        .shadow(false)
        .always_on_top(true)
        .skip_taskbar(true)
        .resizable(false)
        .focusable(false)
        .visible(false)
        .inner_size(WINDOW_LOGICAL_WIDTH, WINDOW_LOGICAL_HEIGHT)
        .background_color(Color(0, 0, 0, 0))
        .on_navigation(move |target| target.origin() == origin && target.path() == PATH)
        .on_new_window(|_, _| NewWindowResponse::Deny);
    if let Some(script) = init_script {
        builder = builder.initialization_script(script);
    }
    let window = builder
        .build()
        .map_err(|error| eprintln!("无法创建桌面悬浮任务栏：{error}"))
        .ok()?;
    set_overlay_cursor_ignored(&window, true);
    if let Some(appearance) = app.try_state::<crate::appearance_preferences::AppearanceHost>() {
        appearance.apply_to_window(&window);
    }
    if let Ok(mut state) = host.state.lock() {
        state.ignoring_cursor = true;
    }
    Some(window)
}

fn start_hit_test_poller(app: &tauri::AppHandle) {
    let Some(host) = app.try_state::<FloatingIslandHost>() else {
        return;
    };
    if host.poller_active.swap(true, Ordering::SeqCst) {
        return;
    }
    let app_handle = app.clone();
    let poller_active = Arc::clone(&host.poller_active);
    thread::spawn(move || {
        while poller_active.load(Ordering::SeqCst) {
            thread::sleep(Duration::from_millis(16));
            if !poller_active.load(Ordering::SeqCst) {
                break;
            }
            let Some(window) = app_handle.get_webview_window(LABEL) else {
                poller_active.store(false, Ordering::SeqCst);
                break;
            };
            let Some(host) = app_handle.try_state::<FloatingIslandHost>() else {
                poller_active.store(false, Ordering::SeqCst);
                break;
            };
            let (visible, dragging, regions, was_ignoring) = {
                let Ok(state) = host.state.lock() else {
                    break;
                };
                (
                    state.visible,
                    state.drag.is_some(),
                    state.hit_regions.clone(),
                    state.ignoring_cursor,
                )
            };
            if !visible {
                poller_active.store(false, Ordering::SeqCst);
                break;
            }
            let should_ignore = if dragging {
                false
            } else if let (Some((cx, cy)), Ok(origin)) =
                (cursor_position(), window.inner_position())
            {
                let scale = window.scale_factor().unwrap_or(1.0);
                let lx = f64::from(cx - origin.x) / scale;
                let ly = f64::from(cy - origin.y) / scale;
                !regions
                    .iter()
                    .any(|region| region.contains(lx, ly, HIT_PADDING))
            } else {
                false
            };

            if should_ignore != was_ignoring {
                if let Ok(mut state) = host.state.lock() {
                    if !state.visible {
                        poller_active.store(false, Ordering::SeqCst);
                        break;
                    }
                    state.ignoring_cursor = should_ignore;
                }
                let apply_app = app_handle.clone();
                let _ = app_handle.run_on_main_thread(move || {
                    if let Some(win) = apply_app.get_webview_window(LABEL) {
                        set_overlay_cursor_ignored(&win, should_ignore);
                        if should_ignore {
                            let _ = win.eval(
                                "window.dispatchEvent(new Event('douyincut-floating-pointer-leave'))",
                            );
                        }
                    }
                });
            }
        }
    });
}

// Creating a WebView2 window inside a synchronous window event or IPC
// handler can block its message loop. Only prepare at startup or on opt-in.
fn prepare_floating_window(app: &tauri::AppHandle) {
    if let Some(appearance) = app.try_state::<crate::appearance_preferences::AppearanceHost>() {
        let prefs = appearance.activity_preferences();
        if prefs.enabled && prefs.floating {
            ensure_floating_window(app);
        }
    }
}

fn now_ms() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as u64
}

fn snooze_deadline(minutes: u32, now: u64) -> Result<u64, String> {
    match minutes {
        0 => Ok(0),
        15 | 60 => Ok(now + u64::from(minutes) * 60_000),
        _ => Err("请选择隐藏 15 分钟或 1 小时。".to_owned()),
    }
}

// The WebView may throttle timers while hidden. Keep one slow native check
// alive only while the capsule could be shown, even during fullscreen/snooze.
fn watch_desktop(app: tauri::AppHandle) {
    thread::spawn(move || loop {
        thread::sleep(Duration::from_millis(500));
        let Some(host) = app.try_state::<FloatingIslandHost>() else {
            break;
        };
        {
            let Ok(mut state) = host.state.lock() else {
                break;
            };
            if !state.watch_needed {
                state.watching = false;
                break;
            }
            if state.drag.is_some() || state.check_pending || state.snoozed_until > now_ms() {
                continue;
            }
            state.check_pending = true;
        }
        let handle = app.clone();
        if app
            .run_on_main_thread(move || {
                let Some(host) = handle.try_state::<FloatingIslandHost>() else {
                    return;
                };
                if let Ok(mut state) = host.state.lock() {
                    state.check_pending = false;
                    if !state.watch_needed || state.drag.is_some() {
                        return;
                    }
                }
                sync_visibility(&handle);
            })
            .is_err()
        {
            break;
        }
    });
}

fn sync_visibility(app: &tauri::AppHandle) {
    let Some(host) = app.try_state::<FloatingIslandHost>() else {
        return;
    };
    let Some(window) = app.get_webview_window(LABEL) else {
        return;
    };
    let prefs = app
        .try_state::<crate::appearance_preferences::AppearanceHost>()
        .map(|appearance| appearance.activity_preferences())
        .unwrap_or_default();
    let enabled = prefs.enabled && prefs.floating;
    // Monitor queries can re-enter the event loop. Read the current focus and
    // activity state after the query so a restore cannot reshow the overlay.
    let monitors = if enabled {
        screens(&window)
    } else {
        Vec::new()
    };
    let saved = app
        .try_state::<crate::window_preferences::WindowPreferencesHost>()
        .and_then(|p| p.floating_island_position());
    let Ok(mut state) = host.state.lock() else {
        return;
    };
    let background = enabled && state.ready && state.main_in_background;
    let candidate = background
        && (!prefs.floating_only_active
            || state.has_activity
            || state.keep_open
            || state.drag.is_some());
    if !enabled || state.snoozed_until <= now_ms() {
        state.snoozed_until = 0;
    }
    let mut show = candidate && state.snoozed_until == 0;
    let mut move_to = None;
    if show && state.drag.is_none() {
        if let Some((placement, fullscreen)) =
            state
                .tracking
                .locate(&monitors, saved, prefs.floating_follow)
        {
            show &= !(prefs.floating_hide_fullscreen && fullscreen);
            if show && (!state.visible || state.placement != Some(placement)) {
                state.placement = Some(placement);
                move_to = Some(placement.origin);
            }
        }
    }
    let was_visible = state.visible;
    state.visible = show;
    if !show {
        state.drag = None;
        state.ignoring_cursor = true;
    }
    state.watch_needed = candidate;
    let start_watch = candidate && !state.watching;
    state.watching |= start_watch;
    let client = FloatingClientState {
        main_in_background: background,
        visible: show,
        layout: state.placement.map(|p| p.layout),
    };
    let previous = state.client.replace(client);
    let ready = state.ready;
    drop(state);

    if let Some((x, y)) = move_to {
        set_window_pos_no_activate(&window, x, y);
    }
    if ready && previous != Some(client) {
        dispatch_floating_state(&window, client);
    }
    if show && !was_visible {
        set_overlay_cursor_ignored(&window, true);
        show_window_no_activate(&window);
        start_hit_test_poller(app);
    } else if !show && was_visible {
        host.poller_active.store(false, Ordering::SeqCst);
        hide_window(&window.as_ref().window());
        set_overlay_cursor_ignored(&window, true);
    }
    if previous.map(|p| p.main_in_background) != Some(background) {
        dispatch_main_floating_active(app, background, enabled && !background && was_visible);
    }
    if start_watch {
        watch_desktop(app.clone());
    }
}

fn schedule_background_check(app: &tauri::AppHandle, delay_ms: u64) {
    let Some(host) = app.try_state::<FloatingIslandHost>() else {
        return;
    };
    let generation = {
        let Ok(mut state) = host.state.lock() else {
            return;
        };
        state.generation = state.generation.wrapping_add(1);
        state.generation
    };
    let app_handle = app.clone();
    thread::spawn(move || {
        if delay_ms > 0 {
            thread::sleep(Duration::from_millis(delay_ms));
        }
        let check_app = app_handle.clone();
        let _ = app_handle.run_on_main_thread(move || {
            let Some(host) = check_app.try_state::<FloatingIslandHost>() else {
                return;
            };
            let current_gen = host.state.lock().map(|state| state.generation).unwrap_or(0);
            if current_gen != generation {
                return;
            }
            let Some(main) = main_window(&check_app) else {
                return;
            };
            let visible = main.is_visible().unwrap_or(false);
            let minimized = main.is_minimized().unwrap_or(false);
            let focused = main.is_focused().unwrap_or(false);
            let in_background = if !visible || minimized {
                true
            } else if focused {
                false
            } else {
                !is_owned_modal_dialog_foreground(&main)
            };
            if let Ok(mut state) = host.state.lock() {
                if state.generation != generation {
                    return;
                }
                state.main_in_background = in_background;
            }
            sync_visibility(&check_app);
        });
    });
}

pub fn register_main_window(
    app: &tauri::AppHandle,
    base_url: Url,
    init_script: Option<String>,
    started_hidden: bool,
) {
    let Some(host) = app.try_state::<FloatingIslandHost>() else {
        return;
    };
    if let Ok(mut state) = host.state.lock() {
        state.base_url = Some(base_url);
        state.init_script = init_script;
        state.main_in_background = started_hidden;
        state.generation = state.generation.wrapping_add(1);
    }
    prepare_floating_window(app);
    sync_visibility(app);
}

pub fn on_main_window_focus(app: &tauri::AppHandle, focused: bool) {
    let Some(host) = app.try_state::<FloatingIslandHost>() else {
        return;
    };
    if focused {
        if let Ok(mut state) = host.state.lock() {
            state.generation = state.generation.wrapping_add(1);
            state.main_in_background = false;
        }
        sync_visibility(app);
    } else {
        schedule_background_check(app, FOCUS_LOSS_DELAY_MS);
    }
}

pub fn on_main_window_backgrounded(app: &tauri::AppHandle) {
    schedule_background_check(app, BACKGROUND_DELAY_MS);
}

pub fn on_preferences_changed(app: &tauri::AppHandle) {
    let Some(host) = app.try_state::<FloatingIslandHost>() else {
        return;
    };
    prepare_floating_window(app);
    if let Some(main) = main_window(app) {
        let visible = main.is_visible().unwrap_or(false);
        let minimized = main.is_minimized().unwrap_or(false);
        let focused = main.is_focused().unwrap_or(false);
        let in_background =
            !visible || minimized || (!focused && !is_owned_modal_dialog_foreground(&main));
        if let Ok(mut state) = host.state.lock() {
            state.main_in_background = in_background;
        }
    }
    sync_visibility(app);
}

pub fn reset_position_if_present(app: &tauri::AppHandle) {
    if let Some(host) = app.try_state::<FloatingIslandHost>() {
        if let Ok(mut state) = host.state.lock() {
            state.tracking = Tracking::default();
        }
        sync_visibility(app);
    }
}

pub fn close_floating_window(app: &tauri::AppHandle) {
    if let Some(host) = app.try_state::<FloatingIslandHost>() {
        host.poller_active.store(false, Ordering::SeqCst);
        if let Ok(mut state) = host.state.lock() {
            state.visible = false;
            state.ready = false;
            state.watch_needed = false;
            state.client = None;
            state.drag = None;
            state.main_in_background = false;
        }
    }
    if let Some(window) = app.get_webview_window(LABEL) {
        let _ = window.destroy();
    }
}

#[tauri::command]
pub fn floating_island_ready(
    window: WebviewWindow,
    host: tauri::State<'_, FloatingIslandHost>,
) -> Result<FloatingClientState, String> {
    if !is_floating_window(&window) {
        return Err("悬浮任务栏命令仅适用于悬浮窗口。".into());
    }
    {
        let mut state = host
            .state
            .lock()
            .map_err(|_| "悬浮任务栏状态不可用。".to_owned())?;
        state.ready = true;
    }
    sync_visibility(window.app_handle());
    let state = host
        .state
        .lock()
        .map_err(|_| "悬浮任务栏状态不可用。".to_owned())?;
    state
        .client
        .ok_or_else(|| "悬浮任务栏状态不可用。".to_owned())
}

#[tauri::command]
pub fn floating_island_set_state(
    window: WebviewWindow,
    host: tauri::State<'_, FloatingIslandHost>,
    has_activity: bool,
    keep_open: bool,
) -> Result<(), String> {
    if !is_floating_window(&window) {
        return Err("悬浮任务栏命令仅适用于悬浮窗口。".into());
    }
    let changed = {
        let mut state = host
            .state
            .lock()
            .map_err(|_| "悬浮任务栏状态不可用。".to_owned())?;
        let changed = state.has_activity != has_activity || state.keep_open != keep_open;
        state.has_activity = has_activity;
        state.keep_open = keep_open;
        changed
    };
    if changed {
        sync_visibility(window.app_handle());
    }
    Ok(())
}

#[tauri::command]
pub fn floating_island_set_hit_regions(
    window: WebviewWindow,
    host: tauri::State<'_, FloatingIslandHost>,
    regions: Vec<HitRegion>,
) -> Result<(), String> {
    if !is_floating_window(&window) {
        return Err("悬浮任务栏命令仅适用于悬浮窗口。".into());
    }
    let mut state = host
        .state
        .lock()
        .map_err(|_| "悬浮任务栏状态不可用。".to_owned())?;
    state.hit_regions = regions;
    Ok(())
}

#[tauri::command]
pub fn floating_island_drag_start(
    window: WebviewWindow,
    host: tauri::State<'_, FloatingIslandHost>,
    center_x: f64,
    width: f64,
) -> Result<(), String> {
    if !is_floating_window(&window) {
        return Err("悬浮任务栏命令仅适用于悬浮窗口。".into());
    }
    let Some((cx, cy)) = cursor_position() else {
        return Ok(());
    };
    let mut state = host
        .state
        .lock()
        .map_err(|_| "悬浮任务栏状态不可用。".to_owned())?;
    let Some(p) = state.placement.filter(|_| state.visible) else {
        return Ok(());
    };
    // Measure from the rendered pill rather than the center of the transparent
    // window so an already docked pill does not jump when pulled away.
    state.drag = Some(DragAnchor {
        dx: f64::from(p.origin.0 - cx) / p.screen.scale + center_x.clamp(0.0, WINDOW_LOGICAL_WIDTH),
        dy: f64::from(p.point.1 - cy) / p.screen.scale,
        width: width.clamp(1.0, WINDOW_LOGICAL_WIDTH),
    });
    state.ignoring_cursor = false;
    drop(state);
    set_overlay_cursor_ignored(&window, false);
    Ok(())
}

fn move_drag(window: &WebviewWindow, host: &FloatingIslandHost, snap: bool) -> Result<(), String> {
    let Some((cx, cy)) = cursor_position() else {
        return Ok(());
    };
    let monitors = screens(window);
    let mut state = host
        .state
        .lock()
        .map_err(|_| "悬浮任务栏状态不可用。".to_owned())?;
    let Some(anchor) = state.drag else {
        return Ok(());
    };
    let Some(screen) = monitors
        .into_iter()
        .find(|s| s.contains((cx, cy)))
        .or_else(|| state.placement.map(|p| p.screen))
    else {
        return Ok(());
    };
    let point = (
        cx + (anchor.dx * screen.scale).round() as i32,
        cy + (anchor.dy * screen.scale).round() as i32,
    );
    let placement = screen.place(point, snap.then_some(anchor.width));
    let moved = state.placement.map(|p| p.origin) != Some(placement.origin);
    state.placement = Some(placement);
    let update = state
        .client
        .as_mut()
        .filter(|client| client.layout != Some(placement.layout))
        .map(|client| {
            client.layout = Some(placement.layout);
            *client
        });
    drop(state);
    if moved {
        set_window_pos_no_activate(window, placement.origin.0, placement.origin.1);
    }
    if let Some(client) = update {
        dispatch_floating_state(window, client);
    }
    Ok(())
}

#[tauri::command]
pub fn floating_island_drag_move(
    window: WebviewWindow,
    host: tauri::State<'_, FloatingIslandHost>,
) -> Result<(), String> {
    if !is_floating_window(&window) {
        return Err("悬浮任务栏命令仅适用于悬浮窗口。".into());
    }
    move_drag(&window, &host, false)
}

#[tauri::command]
pub fn floating_island_drag_end(
    window: WebviewWindow,
    host: tauri::State<'_, FloatingIslandHost>,
) -> Result<(), String> {
    if !is_floating_window(&window) {
        return Err("悬浮任务栏命令仅适用于悬浮窗口。".into());
    }
    let app = window.app_handle();
    let snap = app
        .state::<crate::appearance_preferences::AppearanceHost>()
        .activity_preferences()
        .floating_snap;
    move_drag(&window, &host, snap)?;
    let mut state = host
        .state
        .lock()
        .map_err(|_| "悬浮任务栏状态不可用。".to_owned())?;
    if state.drag.take().is_none() {
        return Ok(());
    }
    state.tracking.moved();
    let position = state.placement.map(|p| p.point);
    drop(state);
    if let Some((x, y)) = position {
        app.state::<crate::window_preferences::WindowPreferencesHost>()
            .set_floating_island_position(x, y);
    }
    sync_visibility(app);
    Ok(())
}

#[tauri::command]
pub fn floating_island_snooze(
    window: WebviewWindow,
    host: tauri::State<'_, FloatingIslandHost>,
    minutes: Option<u32>,
) -> Result<u64, String> {
    if !is_floating_window(&window) {
        crate::window_preferences::ensure_settings_window(&window)?;
    }
    let now = now_ms();
    let mut state = host
        .state
        .lock()
        .map_err(|_| "悬浮任务栏状态不可用。".to_owned())?;
    if let Some(minutes) = minutes {
        state.snoozed_until = snooze_deadline(minutes, now)?;
    }
    let until = state.snoozed_until;
    drop(state);
    if minutes.is_some() {
        sync_visibility(window.app_handle());
    }
    Ok(if until > now { until } else { 0 })
}

pub(crate) fn navigate_workbench(
    app: &tauri::AppHandle,
    action: &FloatingWorkbenchAction,
) -> Result<bool, String> {
    let Some(main) = main_window(app) else {
        return Ok(false);
    };
    let detail = serde_json::to_string(action).map_err(|error| error.to_string())?;
    let script = format!(
        "window.dispatchEvent(new CustomEvent('douyincut-activity-navigate', {{ detail: {detail} }}))"
    );
    main.eval(&script).map_err(|error| error.to_string())?;
    Ok(true)
}

#[tauri::command]
pub fn floating_island_open_workbench(
    window: WebviewWindow,
    action: FloatingWorkbenchAction,
) -> Result<(), String> {
    if !is_floating_window(&window) {
        return Err("悬浮任务栏命令仅适用于悬浮窗口。".into());
    }
    let app = window.app_handle();
    on_main_window_focus(app, true);
    crate::session::restore_main_window(app);
    if !matches!(action, FloatingWorkbenchAction::Restore) {
        let _ = navigate_workbench(app, &action)?;
    }
    Ok(())
}

#[tauri::command]
pub fn floating_island_reset_position(window: WebviewWindow) -> Result<(), String> {
    if !is_floating_window(&window) {
        return Err("悬浮任务栏命令仅适用于悬浮窗口。".into());
    }
    if let Some(preferences) = window
        .app_handle()
        .try_state::<crate::window_preferences::WindowPreferencesHost>()
    {
        preferences.clear_floating_island_position()?;
    }
    reset_position_if_present(window.app_handle());
    Ok(())
}

#[tauri::command]
pub async fn floating_island_update_options(
    window: WebviewWindow,
    appearance: tauri::State<'_, crate::appearance_preferences::AppearanceHost>,
    floating: Option<bool>,
    floating_only_active: Option<bool>,
) -> Result<(), String> {
    if !is_floating_window(&window) {
        return Err("悬浮任务栏命令仅适用于悬浮窗口。".into());
    }
    appearance.update_floating_options(floating, floating_only_active)?;
    appearance.apply_to_app(window.app_handle(), None);
    on_preferences_changed(window.app_handle());
    Ok(())
}

#[tauri::command]
pub fn reset_floating_island_position(
    window: WebviewWindow,
    preferences: tauri::State<'_, crate::window_preferences::WindowPreferencesHost>,
) -> Result<(), String> {
    crate::window_preferences::ensure_settings_window(&window)?;
    preferences.clear_floating_island_position()?;
    reset_position_if_present(window.app_handle());
    Ok(())
}

#[tauri::command]
pub fn notify_floating_island_refresh(
    window: WebviewWindow,
    host: tauri::State<'_, FloatingIslandHost>,
) -> Result<(), String> {
    crate::window_preferences::ensure_settings_window(&window)?;
    let in_background = host
        .state
        .lock()
        .map(|state| state.main_in_background)
        .unwrap_or(false);
    if in_background {
        if let Some(floating) = window.app_handle().get_webview_window(LABEL) {
            let _ = floating.eval("window.dispatchEvent(new Event('douyincut-floating-refresh'))");
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[cfg(windows)]
    #[test]
    fn pointer_entry_preserves_overlay_styles() {
        use windows_sys::Win32::UI::WindowsAndMessaging::{
            WS_EX_APPWINDOW, WS_EX_LAYERED, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_EX_TOPMOST,
            WS_EX_TRANSPARENT,
        };
        let outside = overlay_styles(WS_EX_APPWINDOW as isize, true);
        let inside = overlay_styles(outside, false);
        let fixed = (WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_NOACTIVATE) as isize;
        assert_eq!(inside, fixed);
        assert_eq!(
            outside,
            fixed | (WS_EX_LAYERED | WS_EX_TRANSPARENT) as isize
        );
        assert_eq!(overlay_styles(inside, true), outside);
    }

    #[test]
    fn dev_server_can_resolve_island_before_webview_navigation() {
        let config: serde_json::Value =
            serde_json::from_str(include_str!("../tauri.conf.json")).unwrap();
        let dev_url = Url::parse(config["build"]["devUrl"].as_str().unwrap()).unwrap();
        let target = floating_url(&dev_url).unwrap();
        assert_eq!(target.origin(), dev_url.origin());
        assert_eq!(target.path(), "/activity-island.html");
        assert!(floating_url(&Url::parse("about:blank").unwrap()).is_err());
    }

    #[test]
    fn floating_url_uses_fixed_same_origin_page() {
        let base = Url::parse("http://127.0.0.1:8765/#/live-monitoring").unwrap();
        let target = floating_url(&base).unwrap();
        assert_eq!(target.origin(), base.origin());
        assert_eq!(target.path(), PATH);
        assert!(floating_url(&Url::parse("https://example.com").unwrap()).is_err());
    }

    #[test]
    fn temporary_hide_supports_resume_and_fixed_durations() {
        assert_eq!(snooze_deadline(15, 100).unwrap(), 900100);
        assert_eq!(snooze_deadline(60, 100).unwrap(), 3600100);
        assert_eq!(snooze_deadline(0, 100).unwrap(), 0);
        assert!(snooze_deadline(1, 100).is_err());
    }

    #[test]
    fn hit_region_checks_padding() {
        let region = HitRegion {
            x: 100.0,
            y: 8.0,
            width: 152.0,
            height: 28.0,
        };
        assert!(region.contains(150.0, 20.0, HIT_PADDING));
        assert!(region.contains(96.0, 4.0, HIT_PADDING));
        assert!(!region.contains(80.0, 20.0, HIT_PADDING));
        assert!(!region.contains(150.0, 50.0, HIT_PADDING));
    }
}
