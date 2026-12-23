use serde_json::{json, Value};
use std::{fs, io, path::PathBuf, sync::Mutex};
use tauri::{LogicalSize, Manager, PhysicalPosition, PhysicalSize};

const DEFAULT_MAIN_LOGICAL_WIDTH: f64 = 1440.0;
const DEFAULT_MAIN_LOGICAL_HEIGHT: f64 = 810.0;
const MIN_MAIN_LOGICAL_WIDTH: f64 = 900.0;
const MIN_MAIN_LOGICAL_HEIGHT: f64 = 650.0;

const DEFAULT_PRODUCT_LOGICAL_WIDTH: f64 = 820.0;
const DEFAULT_PRODUCT_LOGICAL_HEIGHT: f64 = 650.0;
const MIN_PRODUCT_LOGICAL_WIDTH: f64 = 440.0;
const MIN_PRODUCT_LOGICAL_HEIGHT: f64 = 420.0;

const DEFAULT_LIVE_SEARCH_LOGICAL_WIDTH: f64 = 1160.0;
const DEFAULT_LIVE_SEARCH_LOGICAL_HEIGHT: f64 = 740.0;
const MIN_LIVE_SEARCH_LOGICAL_WIDTH: f64 = 840.0;
const MIN_LIVE_SEARCH_LOGICAL_HEIGHT: f64 = 520.0;

pub const DEFAULT_CREATOR_LOGICAL_WIDTH: f64 = 1460.0;
pub const DEFAULT_CREATOR_LOGICAL_HEIGHT: f64 = 880.0;
pub const MIN_CREATOR_LOGICAL_WIDTH: f64 = 980.0;
pub const MIN_CREATOR_LOGICAL_HEIGHT: f64 = 640.0;

const VALID_UI_ZOOMS: [u16; 5] = [85, 90, 100, 110, 125];
const DEFAULT_UI_ZOOM: u16 = 100;

pub const AUTOSTART_ARG: &str = "--autostart";

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum StartupMode {
    #[default]
    Restore,
    Maximized,
    Default,
}

impl StartupMode {
    pub fn parse(value: &str) -> Option<Self> {
        match value {
            "restore" => Some(Self::Restore),
            "maximized" => Some(Self::Maximized),
            "default" => Some(Self::Default),
            _ => None,
        }
    }

    pub fn key(self) -> &'static str {
        match self {
            Self::Restore => "restore",
            Self::Maximized => "maximized",
            Self::Default => "default",
        }
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum CloseBehavior {
    #[default]
    Tray,
    Exit,
}

impl CloseBehavior {
    pub fn parse(value: &str) -> Option<Self> {
        match value {
            "tray" => Some(Self::Tray),
            "exit" => Some(Self::Exit),
            _ => None,
        }
    }

    pub fn key(self) -> &'static str {
        match self {
            Self::Tray => "tray",
            Self::Exit => "exit",
        }
    }
}

pub fn parse_ui_zoom(value: u16) -> Option<u16> {
    VALID_UI_ZOOMS.contains(&value).then_some(value)
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct WindowRect {
    pub x: i32,
    pub y: i32,
    pub width: u32,
    pub height: u32,
}

impl WindowRect {
    fn from_value(value: &Value) -> Option<Self> {
        let obj = value.as_object()?;
        let x = i32::try_from(obj.get("x")?.as_i64()?).ok()?;
        let y = i32::try_from(obj.get("y")?.as_i64()?).ok()?;
        let width = u32::try_from(obj.get("width")?.as_u64()?).ok()?;
        let height = u32::try_from(obj.get("height")?.as_u64()?).ok()?;
        if width < 200 || height < 200 {
            return None;
        }
        Some(Self {
            x,
            y,
            width,
            height,
        })
    }

    fn to_value(self) -> Value {
        json!({
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
        })
    }
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
struct SavedMainWindow {
    bounds: Option<WindowRect>,
    maximized: bool,
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
struct SavedProductWindow {
    bounds: Option<WindowRect>,
    always_on_top: bool,
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
struct SavedLiveSearchWindow {
    bounds: Option<WindowRect>,
    maximized: bool,
    always_on_top: bool,
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
struct SavedCreatorWindow {
    bounds: Option<WindowRect>,
    maximized: bool,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct WindowPosition {
    pub x: i32,
    pub y: i32,
}

impl WindowPosition {
    fn from_value(value: &Value) -> Option<Self> {
        let obj = value.as_object()?;
        let x = i32::try_from(obj.get("x")?.as_i64()?).ok()?;
        let y = i32::try_from(obj.get("y")?.as_i64()?).ok()?;
        Some(Self { x, y })
    }

    fn to_value(self) -> Value {
        json!({
            "x": self.x,
            "y": self.y,
        })
    }
}

#[derive(Clone, Debug)]
struct Preferences {
    startup_mode: StartupMode,
    close_behavior: CloseBehavior,
    ui_zoom: u16,
    launch_at_login: bool,
    start_minimized_to_tray: bool,
    tray_notice_shown: bool,
    main_window: SavedMainWindow,
    product_window: SavedProductWindow,
    live_search_window: SavedLiveSearchWindow,
    creator_window: SavedCreatorWindow,
    floating_island_position: Option<WindowPosition>,
    dirty: bool,
    pending_maximize: bool,
}

impl Default for Preferences {
    fn default() -> Self {
        Self {
            startup_mode: StartupMode::default(),
            close_behavior: CloseBehavior::default(),
            ui_zoom: DEFAULT_UI_ZOOM,
            launch_at_login: false,
            start_minimized_to_tray: false,
            tray_notice_shown: false,
            main_window: SavedMainWindow::default(),
            product_window: SavedProductWindow::default(),
            live_search_window: SavedLiveSearchWindow::default(),
            creator_window: SavedCreatorWindow::default(),
            floating_island_position: None,
            dirty: false,
            pending_maximize: false,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct MonitorRect {
    x: i32,
    y: i32,
    width: u32,
    height: u32,
}

fn fit_bounds_to_monitors(
    saved: WindowRect,
    min_width: u32,
    min_height: u32,
    monitors: &[MonitorRect],
) -> Option<WindowRect> {
    let best_monitor = monitors
        .iter()
        .filter_map(|monitor| {
            let left = i64::from(saved.x).max(i64::from(monitor.x));
            let top = i64::from(saved.y).max(i64::from(monitor.y));
            let right = (i64::from(saved.x) + i64::from(saved.width))
                .min(i64::from(monitor.x) + i64::from(monitor.width));
            let bottom = (i64::from(saved.y) + i64::from(saved.height))
                .min(i64::from(monitor.y) + i64::from(monitor.height));
            let visible_w = right - left;
            let visible_h = bottom - top;
            let titlebar_reachable = i64::from(saved.y) >= i64::from(monitor.y) - 16
                && i64::from(saved.y) <= i64::from(monitor.y) + i64::from(monitor.height) - 48;
            if visible_w >= 120 && visible_h >= 80 && titlebar_reachable {
                Some((*monitor, visible_w * visible_h))
            } else {
                None
            }
        })
        .max_by_key(|(_, area)| *area)
        .map(|(monitor, _)| monitor)?;

    let effective_min_w = min_width.min(best_monitor.width);
    let effective_min_h = min_height.min(best_monitor.height);
    let width = saved.width.clamp(effective_min_w, best_monitor.width);
    let height = saved.height.clamp(effective_min_h, best_monitor.height);

    // Keep exact coordinates when already reachable (preserves Windows Aero Snap -7px frame offsets).
    let max_x = best_monitor.x + best_monitor.width.saturating_sub(120) as i32;
    let min_x = best_monitor.x - width.saturating_sub(120) as i32;
    let max_y = best_monitor.y + best_monitor.height.saturating_sub(48) as i32;
    let min_y = best_monitor.y - 16;

    let x = saved.x.clamp(min_x, max_x);
    let y = saved.y.clamp(min_y, max_y);

    Some(WindowRect {
        x,
        y,
        width,
        height,
    })
}

fn cascade_bounds_if_occupied(
    bounds: WindowRect,
    monitors: &[MonitorRect],
    occupied_positions: &[(i32, i32)],
    scale_factor: f64,
) -> WindowRect {
    if occupied_positions.is_empty()
        || !occupied_positions
            .iter()
            .any(|&(ox, oy)| (ox - bounds.x).abs() <= 4 && (oy - bounds.y).abs() <= 4)
    {
        return bounds;
    }
    let scale = if scale_factor.is_finite() && scale_factor > 0.0 {
        scale_factor
    } else {
        1.0
    };
    let step = (28.0 * scale).round().max(16.0) as i32;
    let mut candidate = bounds;
    for _ in 0..8 {
        let next = WindowRect {
            x: candidate.x + step,
            y: candidate.y + step,
            width: candidate.width,
            height: candidate.height,
        };
        let Some(fitted) = fit_bounds_to_monitors(next, candidate.width, candidate.height, monitors)
        else {
            break;
        };
        candidate = WindowRect {
            x: fitted.x,
            y: fitted.y,
            width: bounds.width,
            height: bounds.height,
        };
        if !occupied_positions
            .iter()
            .any(|&(ox, oy)| (ox - candidate.x).abs() <= 4 && (oy - candidate.y).abs() <= 4)
        {
            return candidate;
        }
    }
    candidate
}

fn default_size_for_work_area(
    default_w: f64,
    default_h: f64,
    min_w: f64,
    min_h: f64,
    scale_factor: f64,
    work_area: Option<MonitorRect>,
) -> (f64, f64) {
    let scale = if scale_factor.is_finite() && scale_factor > 0.0 {
        scale_factor
    } else {
        1.0
    };
    let Some(area) = work_area else {
        return (default_w, default_h);
    };
    let work_w = (f64::from(area.width) / scale).floor();
    let work_h = (f64::from(area.height) / scale).floor();
    let max_w = (work_w - 32.0).max(min_w).min(work_w).max(320.0);
    let max_h = (work_h - 32.0).max(min_h).min(work_h).max(240.0);
    (default_w.min(max_w), default_h.min(max_h))
}

#[cfg(windows)]
mod autostart {
    use super::AUTOSTART_ARG;
    use std::{ffi::OsStr, os::windows::ffi::OsStrExt, path::Path};
    use windows_sys::Win32::{
        Foundation::ERROR_FILE_NOT_FOUND,
        System::Registry::{
            RegCloseKey, RegCreateKeyExW, RegDeleteValueW, RegOpenKeyExW, RegQueryValueExW,
            RegSetValueExW, HKEY, HKEY_CURRENT_USER, KEY_QUERY_VALUE, KEY_SET_VALUE,
            REG_EXPAND_SZ, REG_OPTION_NON_VOLATILE, REG_SZ,
        },
    };

    const RUN_SUBKEY: &str = "Software\\Microsoft\\Windows\\CurrentVersion\\Run";
    const VALUE_NAME: &str = "DouyinCut";

    pub fn is_supported() -> bool {
        cfg!(not(debug_assertions))
    }

    pub fn format_command(exe_path: &Path) -> String {
        format!("\"{}\" {}", exe_path.display(), AUTOSTART_ARG)
    }

    fn to_wide_nul(value: &str) -> Vec<u16> {
        OsStr::new(value).encode_wide().chain(Some(0)).collect()
    }

    pub fn read_command() -> Option<String> {
        if !is_supported() {
            return None;
        }
        unsafe {
            let subkey = to_wide_nul(RUN_SUBKEY);
            let name = to_wide_nul(VALUE_NAME);
            let mut key: HKEY = std::ptr::null_mut();
            if RegOpenKeyExW(
                HKEY_CURRENT_USER,
                subkey.as_ptr(),
                0,
                KEY_QUERY_VALUE,
                &mut key,
            ) != 0
            {
                return None;
            }
            let mut value_type: u32 = 0;
            let mut byte_len: u32 = 0;
            let status = RegQueryValueExW(
                key,
                name.as_ptr(),
                std::ptr::null_mut(),
                &mut value_type,
                std::ptr::null_mut(),
                &mut byte_len,
            );
            if status != 0 || byte_len < 2 || (value_type != REG_SZ && value_type != REG_EXPAND_SZ)
            {
                RegCloseKey(key);
                return None;
            }
            let word_len = (byte_len as usize).div_ceil(2);
            let mut buffer = vec![0u16; word_len];
            let mut actual_bytes = (buffer.len() * 2) as u32;
            let status = RegQueryValueExW(
                key,
                name.as_ptr(),
                std::ptr::null_mut(),
                &mut value_type,
                buffer.as_mut_ptr() as *mut u8,
                &mut actual_bytes,
            );
            RegCloseKey(key);
            if status != 0 {
                return None;
            }
            let valid_words = ((actual_bytes as usize) / 2).min(buffer.len());
            let trimmed_len = buffer[..valid_words]
                .iter()
                .position(|&ch| ch == 0)
                .unwrap_or(valid_words);
            let command = String::from_utf16_lossy(&buffer[..trimmed_len])
                .trim()
                .to_owned();
            (!command.is_empty()).then_some(command)
        }
    }

    pub fn is_enabled() -> bool {
        read_command().is_some()
    }

    pub fn set_enabled(exe_path: &Path, enabled: bool) -> Result<(), String> {
        if !is_supported() {
            return Ok(());
        }
        unsafe {
            let subkey = to_wide_nul(RUN_SUBKEY);
            let name = to_wide_nul(VALUE_NAME);
            let mut key: HKEY = std::ptr::null_mut();
            if enabled {
                let status = RegCreateKeyExW(
                    HKEY_CURRENT_USER,
                    subkey.as_ptr(),
                    0,
                    std::ptr::null(),
                    REG_OPTION_NON_VOLATILE,
                    KEY_SET_VALUE,
                    std::ptr::null(),
                    &mut key,
                    std::ptr::null_mut(),
                );
                if status != 0 {
                    return Err(format!("无法写入开机自启配置（错误码 {status}）。"));
                }
                let command = format_command(exe_path);
                let wide = to_wide_nul(&command);
                let status = RegSetValueExW(
                    key,
                    name.as_ptr(),
                    0,
                    REG_SZ,
                    wide.as_ptr() as *const u8,
                    (wide.len() * 2) as u32,
                );
                RegCloseKey(key);
                if status != 0 {
                    return Err(format!("无法保存开机自启项（错误码 {status}）。"));
                }
            } else {
                let status = RegOpenKeyExW(
                    HKEY_CURRENT_USER,
                    subkey.as_ptr(),
                    0,
                    KEY_SET_VALUE,
                    &mut key,
                );
                if status == ERROR_FILE_NOT_FOUND {
                    return Ok(());
                }
                if status != 0 {
                    return Err(format!("无法打开开机自启配置（错误码 {status}）。"));
                }
                let delete_status = RegDeleteValueW(key, name.as_ptr());
                RegCloseKey(key);
                if delete_status != 0 && delete_status != ERROR_FILE_NOT_FOUND {
                    return Err(format!("无法移除开机自启项（错误码 {delete_status}）。"));
                }
            }
        }
        Ok(())
    }

    pub fn refresh_path_if_enabled() {
        if !is_supported() {
            return;
        }
        let Ok(exe_path) = std::env::current_exe() else {
            return;
        };
        if let Some(existing) = read_command() {
            let expected = format_command(&exe_path);
            if existing != expected {
                let _ = set_enabled(&exe_path, true);
            }
        }
    }
}

#[cfg(not(windows))]
mod autostart {
    use std::path::Path;

    pub fn is_supported() -> bool {
        false
    }

    pub fn format_command(exe_path: &Path) -> String {
        format!("\"{}\" {}", exe_path.display(), super::AUTOSTART_ARG)
    }

    pub fn is_enabled() -> bool {
        false
    }

    pub fn set_enabled(_exe_path: &Path, _enabled: bool) -> Result<(), String> {
        Ok(())
    }

    pub fn refresh_path_if_enabled() {}
}

pub fn close_behavior_supported() -> bool {
    cfg!(all(windows, not(debug_assertions)))
}

pub struct WindowPreferencesHost {
    path: PathBuf,
    launched_by_autostart: bool,
    preferences: Mutex<Preferences>,
}

impl WindowPreferencesHost {
    pub fn load(path: PathBuf, launched_by_autostart: bool) -> io::Result<Self> {
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent)?;
        }
        autostart::refresh_path_if_enabled();
        let saved = fs::read(&path)
            .ok()
            .and_then(|bytes| serde_json::from_slice::<Value>(&bytes).ok())
            .unwrap_or(Value::Null);

        let startup_mode = saved
            .get("startup_mode")
            .and_then(Value::as_str)
            .and_then(StartupMode::parse)
            .unwrap_or_default();
        let close_behavior = saved
            .get("close_behavior")
            .and_then(Value::as_str)
            .and_then(CloseBehavior::parse)
            .unwrap_or_default();
        let ui_zoom = saved
            .get("ui_zoom")
            .and_then(Value::as_u64)
            .and_then(|v| u16::try_from(v).ok())
            .and_then(parse_ui_zoom)
            .unwrap_or(DEFAULT_UI_ZOOM);
        let launch_at_login = if autostart::is_supported() {
            autostart::is_enabled()
        } else {
            saved
                .get("launch_at_login")
                .and_then(Value::as_bool)
                .unwrap_or(false)
        };
        let start_minimized_to_tray = saved
            .get("start_minimized_to_tray")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let tray_notice_shown = saved
            .get("tray_notice_shown")
            .and_then(Value::as_bool)
            .unwrap_or(false);

        let main_window = saved
            .get("main_window")
            .and_then(Value::as_object)
            .map(|obj| SavedMainWindow {
                bounds: obj.get("bounds").and_then(WindowRect::from_value),
                maximized: obj
                    .get("maximized")
                    .and_then(Value::as_bool)
                    .unwrap_or(false),
            })
            .unwrap_or_default();

        let product_window = saved
            .get("product_window")
            .and_then(Value::as_object)
            .map(|obj| SavedProductWindow {
                bounds: obj.get("bounds").and_then(WindowRect::from_value),
                always_on_top: obj
                    .get("always_on_top")
                    .and_then(Value::as_bool)
                    .unwrap_or(false),
            })
            .unwrap_or_default();

        let live_search_window = saved
            .get("live_search_window")
            .and_then(Value::as_object)
            .map(|obj| SavedLiveSearchWindow {
                bounds: obj.get("bounds").and_then(WindowRect::from_value),
                maximized: obj
                    .get("maximized")
                    .and_then(Value::as_bool)
                    .unwrap_or(false),
                always_on_top: obj
                    .get("always_on_top")
                    .and_then(Value::as_bool)
                    .unwrap_or(false),
            })
            .unwrap_or_default();

        let creator_window = saved
            .get("creator_window")
            .and_then(Value::as_object)
            .map(|obj| SavedCreatorWindow {
                bounds: obj.get("bounds").and_then(WindowRect::from_value),
                maximized: obj
                    .get("maximized")
                    .and_then(Value::as_bool)
                    .unwrap_or(false),
            })
            .unwrap_or_default();

        let floating_island_position = saved
            .get("floating_island")
            .and_then(WindowPosition::from_value);

        let preferences = Preferences {
            startup_mode,
            close_behavior,
            ui_zoom,
            launch_at_login,
            start_minimized_to_tray,
            tray_notice_shown,
            main_window,
            product_window,
            live_search_window,
            creator_window,
            floating_island_position,
            dirty: false,
            pending_maximize: false,
        };

        Ok(Self {
            path,
            launched_by_autostart,
            preferences: Mutex::new(preferences),
        })
    }

    #[cfg_attr(debug_assertions, allow(dead_code))]
    pub fn close_behavior(&self) -> CloseBehavior {
        self.preferences
            .lock()
            .map(|p| p.close_behavior)
            .unwrap_or_default()
    }

    pub fn ui_zoom_factor(&self) -> f64 {
        let zoom = self
            .preferences
            .lock()
            .map(|p| p.ui_zoom)
            .unwrap_or(DEFAULT_UI_ZOOM);
        f64::from(zoom) / 100.0
    }

    pub fn should_start_minimized_to_tray(&self) -> bool {
        if !close_behavior_supported() || !self.launched_by_autostart {
            return false;
        }
        self.preferences
            .lock()
            .map(|p| p.start_minimized_to_tray)
            .unwrap_or(false)
    }

    #[cfg_attr(debug_assertions, allow(dead_code))]
    pub fn mark_tray_notice_shown(&self) -> bool {
        let Ok(mut preferences) = self.preferences.lock() else {
            return false;
        };
        if preferences.tray_notice_shown {
            return false;
        }
        preferences.tray_notice_shown = true;
        preferences.dirty = false;
        let _ = self.persist(&preferences);
        true
    }

    pub fn take_pending_maximize(&self) -> bool {
        let Ok(mut preferences) = self.preferences.lock() else {
            return false;
        };
        std::mem::take(&mut preferences.pending_maximize)
    }

    pub fn public_value(&self) -> Result<Value, String> {
        let mut preferences = self
            .preferences
            .lock()
            .map_err(|_| "窗口设置不可用，请重启应用。".to_owned())?;
        if autostart::is_supported() {
            preferences.launch_at_login = autostart::is_enabled();
        }
        Ok(Self::serialize_public(&preferences))
    }

    fn serialize_public(preferences: &Preferences) -> Value {
        json!({
            "startupMode": preferences.startup_mode.key(),
            "closeBehavior": preferences.close_behavior.key(),
            "uiZoom": preferences.ui_zoom,
            "launchAtLogin": preferences.launch_at_login,
            "startMinimizedToTray": preferences.start_minimized_to_tray,
            "autostartSupported": autostart::is_supported(),
            "closeBehaviorSupported": close_behavior_supported(),
        })
    }

    pub fn update(
        &self,
        startup_mode: &str,
        close_behavior: &str,
        ui_zoom: u16,
        launch_at_login: bool,
        start_minimized_to_tray: bool,
    ) -> Result<(Value, bool), String> {
        let startup_mode =
            StartupMode::parse(startup_mode).ok_or_else(|| "请选择有效的启动窗口方式。".to_owned())?;
        let close_behavior = CloseBehavior::parse(close_behavior)
            .ok_or_else(|| "请选择有效的关闭窗口行为。".to_owned())?;
        let ui_zoom = parse_ui_zoom(ui_zoom).ok_or_else(|| "请选择有效的界面缩放比例。".to_owned())?;

        let effective_launch = if autostart::is_supported() {
            let exe_path =
                std::env::current_exe().map_err(|error| format!("无法定位应用程序路径：{error}"))?;
            autostart::set_enabled(&exe_path, launch_at_login)?;
            launch_at_login
        } else {
            false
        };

        let mut preferences = self
            .preferences
            .lock()
            .map_err(|_| "窗口设置不可用，请重启应用。".to_owned())?;
        let zoom_changed = preferences.ui_zoom != ui_zoom;
        preferences.startup_mode = startup_mode;
        preferences.close_behavior = close_behavior;
        preferences.ui_zoom = ui_zoom;
        preferences.launch_at_login = effective_launch;
        preferences.start_minimized_to_tray = start_minimized_to_tray;
        preferences.dirty = false;
        self.persist(&preferences)?;
        Ok((Self::serialize_public(&preferences), zoom_changed))
    }

    pub fn clear_saved_bounds(&self) -> Result<(), String> {
        let mut preferences = self
            .preferences
            .lock()
            .map_err(|_| "窗口设置不可用，请重启应用。".to_owned())?;
        preferences.main_window = SavedMainWindow::default();
        preferences.product_window.bounds = None;
        preferences.live_search_window.bounds = None;
        preferences.live_search_window.maximized = false;
        preferences.creator_window = SavedCreatorWindow::default();
        preferences.floating_island_position = None;
        preferences.pending_maximize = false;
        preferences.dirty = false;
        self.persist(&preferences)
    }

    pub fn floating_island_position(&self) -> Option<(i32, i32)> {
        self.preferences
            .lock()
            .ok()
            .and_then(|preferences| preferences.floating_island_position)
            .map(|pos| (pos.x, pos.y))
    }

    pub fn set_floating_island_position(&self, x: i32, y: i32) {
        let Ok(mut preferences) = self.preferences.lock() else {
            return;
        };
        let next = Some(WindowPosition { x, y });
        if preferences.floating_island_position != next {
            preferences.floating_island_position = next;
            preferences.dirty = false;
            let _ = self.persist(&preferences);
        }
    }

    pub fn clear_floating_island_position(&self) -> Result<(), String> {
        let mut preferences = self
            .preferences
            .lock()
            .map_err(|_| "窗口设置不可用，请重启应用。".to_owned())?;
        if preferences.floating_island_position.is_some() {
            preferences.floating_island_position = None;
            preferences.dirty = false;
            self.persist(&preferences)?;
        }
        Ok(())
    }

    pub fn capture_main_window(&self, window: &tauri::Window) {
        if !window.is_visible().unwrap_or(false) || window.is_minimized().unwrap_or(false) {
            return;
        }
        let maximized = window.is_maximized().unwrap_or(false);
        let normal_bounds = if maximized {
            None
        } else {
            match (window.outer_position(), window.inner_size()) {
                (Ok(pos), Ok(size)) if size.width >= 200 && size.height >= 200 => Some(WindowRect {
                    x: pos.x,
                    y: pos.y,
                    width: size.width,
                    height: size.height,
                }),
                _ => return,
            }
        };
        let Ok(mut preferences) = self.preferences.lock() else {
            return;
        };
        if preferences.main_window.maximized != maximized {
            preferences.main_window.maximized = maximized;
            preferences.dirty = true;
        }
        if let Some(bounds) = normal_bounds {
            if preferences.main_window.bounds != Some(bounds) {
                preferences.main_window.bounds = Some(bounds);
                preferences.dirty = true;
            }
        }
    }

    pub fn capture_product_window(&self, window: &tauri::Window) {
        if !window.is_visible().unwrap_or(false) || window.is_minimized().unwrap_or(false) {
            return;
        }
        let Ok(pos) = window.outer_position() else {
            return;
        };
        let Ok(size) = window.inner_size() else {
            return;
        };
        if size.width < 200 || size.height < 200 {
            return;
        }
        let bounds = WindowRect {
            x: pos.x,
            y: pos.y,
            width: size.width,
            height: size.height,
        };
        let Ok(mut preferences) = self.preferences.lock() else {
            return;
        };
        if preferences.product_window.bounds != Some(bounds) {
            preferences.product_window.bounds = Some(bounds);
            preferences.dirty = true;
        }
    }

    pub fn set_product_window_always_on_top(&self, pinned: bool) {
        let Ok(mut preferences) = self.preferences.lock() else {
            return;
        };
        if preferences.product_window.always_on_top != pinned {
            preferences.product_window.always_on_top = pinned;
            preferences.dirty = false;
            let _ = self.persist(&preferences);
        }
    }

    pub fn capture_live_search_window(&self, window: &tauri::Window) {
        if !window.is_visible().unwrap_or(false) || window.is_minimized().unwrap_or(false) {
            return;
        }
        let maximized = window.is_maximized().unwrap_or(false);
        let normal_bounds = if maximized {
            None
        } else {
            match (window.outer_position(), window.inner_size()) {
                (Ok(pos), Ok(size)) if size.width >= 200 && size.height >= 200 => Some(WindowRect {
                    x: pos.x,
                    y: pos.y,
                    width: size.width,
                    height: size.height,
                }),
                _ => return,
            }
        };
        let Ok(mut preferences) = self.preferences.lock() else {
            return;
        };
        if preferences.live_search_window.maximized != maximized {
            preferences.live_search_window.maximized = maximized;
            preferences.dirty = true;
        }
        if let Some(bounds) = normal_bounds {
            if preferences.live_search_window.bounds != Some(bounds) {
                preferences.live_search_window.bounds = Some(bounds);
                preferences.dirty = true;
            }
        }
    }

    pub fn set_live_search_window_always_on_top(&self, pinned: bool) {
        let Ok(mut preferences) = self.preferences.lock() else {
            return;
        };
        if preferences.live_search_window.always_on_top != pinned {
            preferences.live_search_window.always_on_top = pinned;
            preferences.dirty = false;
            let _ = self.persist(&preferences);
        }
    }

    pub fn capture_creator_window(&self, window: &tauri::Window) {
        if !window.is_visible().unwrap_or(false) || window.is_minimized().unwrap_or(false) {
            return;
        }
        let maximized = window.is_maximized().unwrap_or(false);
        let normal_bounds = if maximized {
            None
        } else {
            match (window.outer_position(), window.inner_size()) {
                (Ok(pos), Ok(size)) if size.width >= 200 && size.height >= 200 => Some(WindowRect {
                    x: pos.x,
                    y: pos.y,
                    width: size.width,
                    height: size.height,
                }),
                _ => return,
            }
        };
        let Ok(mut preferences) = self.preferences.lock() else {
            return;
        };
        if preferences.creator_window.maximized != maximized {
            preferences.creator_window.maximized = maximized;
            preferences.dirty = true;
        }
        if let Some(bounds) = normal_bounds {
            if preferences.creator_window.bounds != Some(bounds) {
                preferences.creator_window.bounds = Some(bounds);
                preferences.dirty = true;
            }
        }
    }

    pub fn flush_if_dirty(&self) {
        let Ok(mut preferences) = self.preferences.lock() else {
            return;
        };
        if preferences.dirty {
            preferences.dirty = false;
            let _ = self.persist(&preferences);
        }
    }

    pub fn apply_setup_window_startup(&self, window: &tauri::WebviewWindow) {
        let _ = window.set_zoom(self.ui_zoom_factor());
        apply_default_centered(
            &window.as_ref().window(),
            DEFAULT_MAIN_LOGICAL_WIDTH,
            DEFAULT_MAIN_LOGICAL_HEIGHT,
            MIN_MAIN_LOGICAL_WIDTH,
            MIN_MAIN_LOGICAL_HEIGHT,
        );
    }

    pub fn apply_main_window_startup(&self, window: &tauri::WebviewWindow, start_hidden: bool) {
        let (startup_mode, saved_main, zoom) = {
            let Ok(preferences) = self.preferences.lock() else {
                return;
            };
            (
                preferences.startup_mode,
                preferences.main_window.clone(),
                f64::from(preferences.ui_zoom) / 100.0,
            )
        };
        let _ = window.set_zoom(zoom);
        let raw_window = window.as_ref().window();

        let restored_bounds = if startup_mode == StartupMode::Restore {
            saved_main.bounds.and_then(|bounds| {
                let monitors = available_work_areas(&raw_window);
                let scale = raw_window.scale_factor().unwrap_or(1.0);
                let min_w = (MIN_MAIN_LOGICAL_WIDTH * scale).round() as u32;
                let min_h = (MIN_MAIN_LOGICAL_HEIGHT * scale).round() as u32;
                fit_bounds_to_monitors(bounds, min_w, min_h, &monitors)
            })
        } else {
            None
        };

        if let Some(bounds) = restored_bounds {
            let _ = window.set_size(PhysicalSize::new(bounds.width, bounds.height));
            let _ = window.set_position(PhysicalPosition::new(bounds.x, bounds.y));
        } else {
            apply_default_centered(
                &raw_window,
                DEFAULT_MAIN_LOGICAL_WIDTH,
                DEFAULT_MAIN_LOGICAL_HEIGHT,
                MIN_MAIN_LOGICAL_WIDTH,
                MIN_MAIN_LOGICAL_HEIGHT,
            );
        }

        let should_maximize = startup_mode == StartupMode::Maximized
            || (startup_mode == StartupMode::Restore && saved_main.maximized);

        if start_hidden {
            if let Ok(mut preferences) = self.preferences.lock() {
                preferences.pending_maximize = should_maximize;
            }
            return;
        }

        if let Ok(mut preferences) = self.preferences.lock() {
            preferences.pending_maximize = false;
        }
        let _ = window.show();
        if should_maximize {
            let _ = window.maximize();
        }
    }

    pub fn apply_product_window_startup(&self, window: &tauri::WebviewWindow) {
        let (saved_product, zoom) = {
            let Ok(preferences) = self.preferences.lock() else {
                return;
            };
            (
                preferences.product_window.clone(),
                f64::from(preferences.ui_zoom) / 100.0,
            )
        };
        let _ = window.set_zoom(zoom);
        let raw_window = window.as_ref().window();

        let restored_bounds = saved_product.bounds.and_then(|bounds| {
            let monitors = available_work_areas(&raw_window);
            let scale = raw_window.scale_factor().unwrap_or(1.0);
            let min_w = (MIN_PRODUCT_LOGICAL_WIDTH * scale).round() as u32;
            let min_h = (MIN_PRODUCT_LOGICAL_HEIGHT * scale).round() as u32;
            fit_bounds_to_monitors(bounds, min_w, min_h, &monitors)
        });

        if let Some(bounds) = restored_bounds {
            let _ = window.set_size(PhysicalSize::new(bounds.width, bounds.height));
            let _ = window.set_position(PhysicalPosition::new(bounds.x, bounds.y));
        } else {
            apply_default_centered(
                &raw_window,
                DEFAULT_PRODUCT_LOGICAL_WIDTH,
                DEFAULT_PRODUCT_LOGICAL_HEIGHT,
                MIN_PRODUCT_LOGICAL_WIDTH,
                MIN_PRODUCT_LOGICAL_HEIGHT,
            );
        }

        if saved_product.always_on_top {
            let _ = window.set_always_on_top(true);
        }
        let _ = window.show();
    }

    pub fn prepare_live_search_window_startup(&self, window: &tauri::WebviewWindow) -> bool {
        let (saved_search, zoom) = {
            let Ok(preferences) = self.preferences.lock() else {
                return false;
            };
            (
                preferences.live_search_window.clone(),
                f64::from(preferences.ui_zoom) / 100.0,
            )
        };
        let _ = window.set_zoom(zoom);
        let raw_window = window.as_ref().window();

        let restored_bounds = saved_search.bounds.and_then(|bounds| {
            let monitors = available_work_areas(&raw_window);
            let scale = raw_window.scale_factor().unwrap_or(1.0);
            let min_w = (MIN_LIVE_SEARCH_LOGICAL_WIDTH * scale).round() as u32;
            let min_h = (MIN_LIVE_SEARCH_LOGICAL_HEIGHT * scale).round() as u32;
            fit_bounds_to_monitors(bounds, min_w, min_h, &monitors)
        });

        if let Some(bounds) = restored_bounds {
            let _ = window.set_size(PhysicalSize::new(bounds.width, bounds.height));
            let _ = window.set_position(PhysicalPosition::new(bounds.x, bounds.y));
        } else {
            apply_default_centered(
                &raw_window,
                DEFAULT_LIVE_SEARCH_LOGICAL_WIDTH,
                DEFAULT_LIVE_SEARCH_LOGICAL_HEIGHT,
                MIN_LIVE_SEARCH_LOGICAL_WIDTH,
                MIN_LIVE_SEARCH_LOGICAL_HEIGHT,
            );
        }

        if saved_search.always_on_top {
            let _ = window.set_always_on_top(true);
        }
        saved_search.maximized
    }

    pub fn show_live_search_window(&self, window: &tauri::WebviewWindow) {
        let maximized = self
            .preferences
            .lock()
            .map(|preferences| preferences.live_search_window.maximized)
            .unwrap_or(false);
        let _ = window.show();
        if maximized {
            let _ = window.maximize();
        }
        let _ = window.set_focus();
    }

    pub fn prepare_creator_window_startup(
        &self,
        window: &tauri::Window,
        occupied_positions: &[(i32, i32)],
    ) -> bool {
        let saved_creator = {
            let Ok(preferences) = self.preferences.lock() else {
                apply_default_centered(
                    window,
                    DEFAULT_CREATOR_LOGICAL_WIDTH,
                    DEFAULT_CREATOR_LOGICAL_HEIGHT,
                    MIN_CREATOR_LOGICAL_WIDTH,
                    MIN_CREATOR_LOGICAL_HEIGHT,
                );
                return false;
            };
            preferences.creator_window.clone()
        };

        let monitors = available_work_areas(window);
        let scale = window.scale_factor().unwrap_or(1.0);
        let restored_bounds = saved_creator.bounds.and_then(|bounds| {
            let min_w = (MIN_CREATOR_LOGICAL_WIDTH * scale).round() as u32;
            let min_h = (MIN_CREATOR_LOGICAL_HEIGHT * scale).round() as u32;
            fit_bounds_to_monitors(bounds, min_w, min_h, &monitors)
        });

        if let Some(mut bounds) = restored_bounds {
            if !saved_creator.maximized {
                bounds = cascade_bounds_if_occupied(bounds, &monitors, occupied_positions, scale);
            }
            let _ = window.set_position(PhysicalPosition::new(bounds.x, bounds.y));
            let _ = window.set_size(PhysicalSize::new(bounds.width, bounds.height));
        } else {
            apply_default_centered(
                window,
                DEFAULT_CREATOR_LOGICAL_WIDTH,
                DEFAULT_CREATOR_LOGICAL_HEIGHT,
                MIN_CREATOR_LOGICAL_WIDTH,
                MIN_CREATOR_LOGICAL_HEIGHT,
            );
        }

        saved_creator.maximized
    }

    fn persist(&self, preferences: &Preferences) -> Result<(), String> {
        let value = json!({
            "startup_mode": preferences.startup_mode.key(),
            "close_behavior": preferences.close_behavior.key(),
            "ui_zoom": preferences.ui_zoom,
            "launch_at_login": preferences.launch_at_login,
            "start_minimized_to_tray": preferences.start_minimized_to_tray,
            "tray_notice_shown": preferences.tray_notice_shown,
            "main_window": {
                "bounds": preferences.main_window.bounds.map(WindowRect::to_value),
                "maximized": preferences.main_window.maximized,
            },
            "product_window": {
                "bounds": preferences.product_window.bounds.map(WindowRect::to_value),
                "always_on_top": preferences.product_window.always_on_top,
            },
            "live_search_window": {
                "bounds": preferences.live_search_window.bounds.map(WindowRect::to_value),
                "maximized": preferences.live_search_window.maximized,
                "always_on_top": preferences.live_search_window.always_on_top,
            },
            "creator_window": {
                "bounds": preferences.creator_window.bounds.map(WindowRect::to_value),
                "maximized": preferences.creator_window.maximized,
            },
            "floating_island": preferences.floating_island_position.map(WindowPosition::to_value),
        });
        let contents = serde_json::to_vec_pretty(&value).map_err(|error| error.to_string())?;
        fs::write(&self.path, contents).map_err(|error| format!("无法保存窗口设置：{error}"))
    }
}

fn available_work_areas(window: &tauri::Window) -> Vec<MonitorRect> {
    window
        .available_monitors()
        .unwrap_or_default()
        .into_iter()
        .map(|monitor| {
            let area = monitor.work_area();
            MonitorRect {
                x: area.position.x,
                y: area.position.y,
                width: area.size.width,
                height: area.size.height,
            }
        })
        .collect()
}

fn active_work_area(window: &tauri::Window) -> (f64, Option<MonitorRect>) {
    let monitor = window
        .current_monitor()
        .ok()
        .flatten()
        .or_else(|| window.primary_monitor().ok().flatten());
    match monitor {
        Some(monitor) => {
            let area = monitor.work_area();
            (
                monitor.scale_factor(),
                Some(MonitorRect {
                    x: area.position.x,
                    y: area.position.y,
                    width: area.size.width,
                    height: area.size.height,
                }),
            )
        }
        None => (window.scale_factor().unwrap_or(1.0), None),
    }
}

fn apply_default_centered(
    window: &tauri::Window,
    default_w: f64,
    default_h: f64,
    min_w: f64,
    min_h: f64,
) {
    let (scale, work_area) = active_work_area(window);
    let (width, height) =
        default_size_for_work_area(default_w, default_h, min_w, min_h, scale, work_area);
    let _ = window.set_size(LogicalSize::new(width, height));
    let _ = window.center();
}

pub(crate) fn ensure_settings_window(window: &tauri::WebviewWindow) -> Result<(), String> {
    let url = window.url().map_err(|error| error.to_string())?;
    let local = (url.scheme() == "http"
        && matches!(url.host_str(), Some("127.0.0.1") | Some("localhost")))
        || (url.scheme() == "tauri" && url.host_str() == Some("localhost"));
    let expected_window =
        window.label() == "workbench" || (cfg!(debug_assertions) && window.label() == "main");
    if local && expected_window {
        Ok(())
    } else {
        Err("窗口设置仅允许从本机工作台修改。".into())
    }
}

/// WebView2 may briefly report a different viewport during minimize and restore.
/// Return physical client pixels only while the workbench is actually on screen.
#[tauri::command]
pub fn main_window_content_size(
    window: tauri::WebviewWindow,
) -> Result<Option<(u32, u32)>, String> {
    ensure_settings_window(&window)?;
    if !window.is_visible().unwrap_or(false) || window.is_minimized().unwrap_or(true) {
        return Ok(None);
    }
    let size = window.inner_size().map_err(|error| error.to_string())?;
    Ok((size.width > 0 && size.height > 0).then_some((size.width, size.height)))
}

#[tauri::command]
pub fn get_window_preferences(
    window: tauri::WebviewWindow,
    preferences: tauri::State<'_, WindowPreferencesHost>,
) -> Result<Value, String> {
    ensure_settings_window(&window)?;
    preferences.public_value()
}

#[tauri::command]
pub fn set_window_preferences(
    window: tauri::WebviewWindow,
    preferences: tauri::State<'_, WindowPreferencesHost>,
    startup_mode: String,
    close_behavior: String,
    ui_zoom: u16,
    launch_at_login: bool,
    start_minimized_to_tray: bool,
) -> Result<Value, String> {
    ensure_settings_window(&window)?;
    let (result, zoom_changed) = preferences.update(
        &startup_mode,
        &close_behavior,
        ui_zoom,
        launch_at_login,
        start_minimized_to_tray,
    )?;
    if zoom_changed {
        let factor = preferences.ui_zoom_factor();
        window
            .set_zoom(factor)
            .map_err(|error| format!("界面缩放调整失败：{error}"))?;
        if let Some(product_window) = window
            .app_handle()
            .get_webview_window(crate::product_window::LABEL)
        {
            let _ = product_window.set_zoom(factor);
        }
        if let Some(search_window) = window
            .app_handle()
            .get_webview_window(crate::live_search_window::LABEL)
        {
            let _ = search_window.set_zoom(factor);
        }
        for (label, child_webview) in window.app_handle().webviews() {
            if crate::creator_window::is_assistant_webview_label(&label) {
                let _ = child_webview.set_zoom(factor);
            }
        }
    }
    Ok(result)
}

#[tauri::command]
pub fn reset_main_window(
    window: tauri::WebviewWindow,
    preferences: tauri::State<'_, WindowPreferencesHost>,
) -> Result<(), String> {
    ensure_settings_window(&window)?;
    preferences.clear_saved_bounds()?;
    crate::floating_island::reset_position_if_present(window.app_handle());
    if window.is_maximized().unwrap_or(false) {
        let _ = window.unmaximize();
    }
    apply_default_centered(
        &window.as_ref().window(),
        DEFAULT_MAIN_LOGICAL_WIDTH,
        DEFAULT_MAIN_LOGICAL_HEIGHT,
        MIN_MAIN_LOGICAL_WIDTH,
        MIN_MAIN_LOGICAL_HEIGHT,
    );
    Ok(())
}

pub fn save_all_window_states(app: &tauri::AppHandle) {
    let Some(preferences) = app.try_state::<WindowPreferencesHost>() else {
        return;
    };
    let main_window = app
        .get_webview_window("workbench")
        .or_else(|| cfg!(debug_assertions).then(|| app.get_webview_window("main")).flatten());
    if let Some(window) = main_window {
        preferences.capture_main_window(&window.as_ref().window());
    }
    if let Some(product) = app.get_webview_window(crate::product_window::LABEL) {
        preferences.capture_product_window(&product.as_ref().window());
    }
    if let Some(search) = app.get_webview_window(crate::live_search_window::LABEL) {
        preferences.capture_live_search_window(&search.as_ref().window());
    }
    let mut focused_creator = None;
    for (label, window) in app.windows() {
        if crate::creator_window::is_creator_window_label(&label) {
            if window.is_focused().unwrap_or(false) {
                focused_creator = Some(window);
            } else {
                preferences.capture_creator_window(&window);
            }
        }
    }
    if let Some(window) = focused_creator {
        preferences.capture_creator_window(&window);
    }
    preferences.flush_if_dirty();
}

#[cfg(test)]
mod tests {
    use super::{
        autostart, cascade_bounds_if_occupied, default_size_for_work_area, fit_bounds_to_monitors,
        parse_ui_zoom, CloseBehavior, MonitorRect, StartupMode, WindowPreferencesHost, WindowRect,
    };
    use std::{
        fs,
        path::Path,
        time::{SystemTime, UNIX_EPOCH},
    };

    #[test]
    fn valid_zoom_values_are_strictly_bounded() {
        for zoom in [85, 90, 100, 110, 125] {
            assert_eq!(parse_ui_zoom(zoom), Some(zoom));
        }
        for invalid in [0, 50, 80, 95, 130, 200] {
            assert_eq!(parse_ui_zoom(invalid), None);
        }
    }

    #[test]
    fn default_size_clamps_to_smaller_monitor_work_area() {
        let work_area = MonitorRect {
            x: 0,
            y: 0,
            width: 1920,
            height: 1032,
        };
        // At 150% DPI, logical work area is 1280x688; default 1440x810 must fit inside it.
        let (w, h) =
            default_size_for_work_area(1440.0, 810.0, 900.0, 650.0, 1.5, Some(work_area));
        assert!(w <= 1280.0 && w >= 900.0, "unexpected width {w}");
        assert!(h <= 688.0 && h >= 650.0, "unexpected height {h}");

        // At 100% DPI on 2560x1400, default 1440x810 stays unchanged.
        let large_area = MonitorRect {
            x: 0,
            y: 0,
            width: 2560,
            height: 1400,
        };
        let (w2, h2) =
            default_size_for_work_area(1440.0, 810.0, 900.0, 650.0, 1.0, Some(large_area));
        assert_eq!((w2, h2), (1440.0, 810.0));
    }

    #[test]
    fn fit_bounds_preserves_snapped_windows_and_rejects_disconnected_monitors() {
        let monitors = [MonitorRect {
            x: 0,
            y: 0,
            width: 1920,
            height: 1040,
        }];
        let snapped = WindowRect {
            x: -7,
            y: 0,
            width: 960,
            height: 1040,
        };
        assert_eq!(
            fit_bounds_to_monitors(snapped, 900, 650, &monitors),
            Some(snapped)
        );

        let offscreen = WindowRect {
            x: 2400,
            y: 100,
            width: 1200,
            height: 800,
        };
        assert_eq!(fit_bounds_to_monitors(offscreen, 900, 650, &monitors), None);

        let oversized = WindowRect {
            x: 40,
            y: 40,
            width: 2560,
            height: 1440,
        };
        let fitted = fit_bounds_to_monitors(oversized, 900, 650, &monitors).unwrap();
        assert_eq!(fitted.width, 1920);
        assert_eq!(fitted.height, 1040);
    }

    #[test]
    fn preferences_and_tray_notice_persist_across_reloads() {
        let suffix = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let path =
            std::env::temp_dir().join(format!("douyincut-window-preferences-{suffix}.json"));

        let host = WindowPreferencesHost::load(path.clone(), false).unwrap();
        assert_eq!(host.close_behavior(), CloseBehavior::Tray);
        assert_eq!(host.ui_zoom_factor(), 1.0);
        assert!(host.mark_tray_notice_shown());
        assert!(!host.mark_tray_notice_shown());

        let (_, zoom_changed) = host.update("maximized", "exit", 110, false, true).unwrap();
        assert!(zoom_changed);
        host.set_product_window_always_on_top(true);
        host.set_live_search_window_always_on_top(true);
        {
            let mut prefs = host.preferences.lock().unwrap();
            prefs.live_search_window.bounds = Some(WindowRect {
                x: 120,
                y: 80,
                width: 1280,
                height: 800,
            });
            prefs.live_search_window.maximized = true;
            prefs.creator_window.bounds = Some(WindowRect {
                x: 160,
                y: 60,
                width: 1520,
                height: 920,
            });
            prefs.creator_window.maximized = true;
            prefs.dirty = true;
        }
        host.flush_if_dirty();
        drop(host);

        let reloaded = WindowPreferencesHost::load(path.clone(), true).unwrap();
        assert_eq!(reloaded.close_behavior(), CloseBehavior::Exit);
        assert_eq!(reloaded.ui_zoom_factor(), 1.1);
        assert!(!reloaded.mark_tray_notice_shown());
        let state = reloaded.preferences.lock().unwrap();
        assert_eq!(state.startup_mode, StartupMode::Maximized);
        assert!(state.start_minimized_to_tray);
        assert!(state.product_window.always_on_top);
        assert!(state.live_search_window.always_on_top);
        assert!(state.live_search_window.maximized);
        assert_eq!(
            state.live_search_window.bounds,
            Some(WindowRect {
                x: 120,
                y: 80,
                width: 1280,
                height: 800,
            })
        );
        assert!(state.creator_window.maximized);
        assert_eq!(
            state.creator_window.bounds,
            Some(WindowRect {
                x: 160,
                y: 60,
                width: 1520,
                height: 920,
            })
        );
        drop(state);

        reloaded.clear_saved_bounds().unwrap();
        {
            let state = reloaded.preferences.lock().unwrap();
            assert_eq!(state.live_search_window.bounds, None);
            assert!(!state.live_search_window.maximized);
            assert_eq!(state.creator_window.bounds, None);
            assert!(!state.creator_window.maximized);
        }
        fs::remove_file(path).unwrap();
    }

    #[test]
    fn cascade_offsets_overlapping_creator_windows_while_preserving_size() {
        let monitors = [MonitorRect {
            x: 0,
            y: 0,
            width: 1920,
            height: 1040,
        }];
        let saved = WindowRect {
            x: 100,
            y: 80,
            width: 1400,
            height: 840,
        };
        assert_eq!(
            cascade_bounds_if_occupied(saved, &monitors, &[], 1.0),
            saved
        );
        let cascaded = cascade_bounds_if_occupied(saved, &monitors, &[(100, 80)], 1.0);
        assert_eq!(cascaded.x, 128);
        assert_eq!(cascaded.y, 108);
        assert_eq!(cascaded.width, saved.width);
        assert_eq!(cascaded.height, saved.height);
    }

    #[test]
    fn autostart_command_quotes_executable_and_appends_flag() {
        let cmd = autostart::format_command(Path::new(r"C:\Program Files\DouyinCut\douyincut.exe"));
        assert_eq!(
            cmd,
            r#""C:\Program Files\DouyinCut\douyincut.exe" --autostart"#
        );
    }
}
