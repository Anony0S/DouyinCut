use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::{fs, io, path::PathBuf, sync::Mutex};
use tauri::{window::Color, Manager, Theme};

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
enum Appearance {
    #[default]
    System,
    Light,
    Dark,
}

impl Appearance {
    fn parse(value: &str) -> Option<Self> {
        match value {
            "system" => Some(Self::System),
            "light" => Some(Self::Light),
            "dark" => Some(Self::Dark),
            _ => None,
        }
    }

    fn tauri_theme(self) -> Option<Theme> {
        match self {
            Self::System => None,
            Self::Light => Some(Theme::Light),
            Self::Dark => Some(Theme::Dark),
        }
    }
}

const DEFAULT_ACCENT: &str = "#2563eb";

fn valid_accent(value: &str) -> bool {
    value.len() == 7 && value.starts_with('#') && value[1..].bytes().all(|b| b.is_ascii_hexdigit())
}

fn default_opacity() -> u8 {
    100
}

fn read_opacity<'de, D: serde::Deserializer<'de>>(d: D) -> Result<u8, D::Error> {
    i64::deserialize(d).map(|n| n.clamp(40, 100) as u8)
}

fn default_true() -> bool {
    true
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct ActivityPreferences {
    pub enabled: bool,
    pub jobs: bool,
    pub recordings: bool,
    pub results: bool,
    pub resources: bool,
    pub updates: bool,
    #[serde(default)]
    pub floating: bool,
    #[serde(default = "default_true", rename = "floatingOnlyActive")]
    pub floating_only_active: bool,
    #[serde(default = "default_true", rename = "floatingSnap")]
    pub floating_snap: bool,
    #[serde(default = "default_true", rename = "floatingHideFullscreen")]
    pub floating_hide_fullscreen: bool,
    #[serde(default = "default_true", rename = "floatingFollow")]
    pub floating_follow: bool,
    #[serde(default = "default_opacity", rename = "floatingOpacity", deserialize_with = "read_opacity")]
    pub floating_opacity: u8,
}

impl Default for ActivityPreferences {
    fn default() -> Self {
        Self {
            enabled: true,
            jobs: true,
            recordings: true,
            results: true,
            resources: true,
            updates: true,
            floating: false,
            floating_only_active: true,
            floating_snap: true,
            floating_hide_fullscreen: true,
            floating_follow: true,
            floating_opacity: default_opacity(),
        }
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
enum Gradient {
    #[default]
    Classic,
    Lagoon,
    Lilac,
    Peach,
    Meadow,
    Plain,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct SurfacePreferences {
    gradient: Gradient,
    transparency: u8,
}

impl Default for SurfacePreferences {
    fn default() -> Self {
        Self { gradient: Gradient::Classic, transparency: 28 }
    }
}

impl SurfacePreferences {
    fn normalized(mut self) -> Self {
        self.transparency = self.transparency.min(60);
        self
    }
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct AppearancePreference {
    appearance: Appearance,
    accent: String,
    activity: ActivityPreferences,
    surface: SurfacePreferences,
}

pub struct AppearanceHost {
    path: PathBuf,
    preference: Mutex<AppearancePreference>,
}

impl AppearanceHost {
    pub fn load(path: PathBuf) -> io::Result<Self> {
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent)?;
        }
        let saved = fs::read(&path)
            .ok()
            .and_then(|bytes| serde_json::from_slice::<Value>(&bytes).ok())
            .unwrap_or(Value::Null);
        let appearance = saved
            .get("appearance")
            .and_then(Value::as_str)
            .and_then(Appearance::parse)
            .unwrap_or_default();
        let accent = saved
            .get("accent")
            .and_then(Value::as_str)
            .filter(|value| valid_accent(value))
            .unwrap_or(DEFAULT_ACCENT)
            .to_ascii_lowercase();
        let activity = saved
            .get("activity")
            .and_then(|value| serde_json::from_value(value.clone()).ok())
            .unwrap_or_default();
        let surface = saved
            .get("surface")
            .and_then(|value| serde_json::from_value::<SurfacePreferences>(value.clone()).ok())
            .unwrap_or_default()
            .normalized();
        Ok(Self {
            path,
            preference: Mutex::new(AppearancePreference {
                appearance,
                accent,
                activity,
                surface,
            }),
        })
    }

    pub fn get(&self) -> Result<AppearancePreference, String> {
        self.preference
            .lock()
            .map(|current| current.clone())
            .map_err(|_| "外观设置不可用，请重启应用。".to_owned())
    }

    pub fn activity_preferences(&self) -> ActivityPreferences {
        self.preference
            .lock()
            .map(|current| current.activity)
            .unwrap_or_default()
    }

    pub fn update_floating_options(
        &self,
        floating: Option<bool>,
        floating_only_active: Option<bool>,
    ) -> Result<(), String> {
        let mut current = self
            .preference
            .lock()
            .map_err(|_| "外观设置不可用，请重启应用。".to_owned())?;
        let mut next = current.clone();
        if let Some(value) = floating {
            next.activity.floating = value;
        }
        if let Some(value) = floating_only_active {
            next.activity.floating_only_active = value;
        }
        let contents = serde_json::to_vec_pretty(&next).map_err(|error| error.to_string())?;
        fs::write(&self.path, contents).map_err(|error| format!("无法保存外观设置：{error}"))?;
        *current = next;
        Ok(())
    }

    pub fn window_theme(&self) -> Option<Theme> {
        self.get()
            .ok()
            .and_then(|current| current.appearance.tauri_theme())
    }

    pub fn window_background_color(&self, fallback_theme: Option<Theme>) -> Color {
        match self.window_theme().or(fallback_theme) {
            Some(Theme::Dark) => Color(15, 20, 32, 255),
            _ => Color(244, 247, 252, 255),
        }
    }

    pub fn apply_to_window(&self, window: &tauri::WebviewWindow) {
        let theme = self.window_theme();
        let _ = window.set_theme(theme);
        let _ = window.set_background_color(Some(self.window_background_color(window.theme().ok())));
    }

    pub fn apply_to_raw_window(&self, window: &tauri::Window) {
        let _ = window.set_theme(self.window_theme());
    }

    pub fn apply_to_app(&self, app: &tauri::AppHandle, source_label: Option<&str>) {
        let Ok(current) = self.get() else { return };
        let theme = current.appearance.tauri_theme();
        let Ok(detail) = serde_json::to_string(&current) else {
            return;
        };
        let script = format!(
            "window.dispatchEvent(new CustomEvent('douyincut-appearance-change', {{ detail: {detail} }}))"
        );
        for window in app.windows().values() {
            let _ = window.set_theme(theme);
        }
        for (label, webview) in app.webviews() {
            if source_label != Some(label.as_str())
                && (matches!(
                    label.as_str(),
                    "main"
                        | "workbench"
                        | crate::product_window::LABEL
                        | crate::live_search_window::LABEL
                        | crate::floating_island::LABEL
                ) || crate::creator_window::is_assistant_webview_label(label.as_str()))
            {
                let _ = webview.eval(&script);
            }
        }
    }

    pub fn set(
        &self,
        value: &str,
        accent: &str,
        activity: ActivityPreferences,
        surface: SurfacePreferences,
    ) -> Result<(), String> {
        let appearance =
            Appearance::parse(value).ok_or_else(|| "请选择有效的外观主题。".to_owned())?;
        if !valid_accent(accent) {
            return Err("请选择有效的主题色。".to_owned());
        }
        let next = AppearancePreference {
            appearance,
            accent: accent.to_ascii_lowercase(),
            activity,
            surface: surface.normalized(),
        };
        let mut current = self
            .preference
            .lock()
            .map_err(|_| "外观设置不可用，请重启应用。".to_owned())?;
        let contents = serde_json::to_vec_pretty(&next).map_err(|error| error.to_string())?;
        fs::write(&self.path, contents).map_err(|error| format!("无法保存外观设置：{error}"))?;
        *current = next;
        Ok(())
    }
}

fn is_setup_window(window: &tauri::WebviewWindow) -> bool {
    window.label() == "main"
        && window.url().is_ok_and(|url| {
            (url.scheme() == "tauri" && url.host_str() == Some("localhost"))
                || (url.scheme() == "http" && url.host_str() == Some("tauri.localhost"))
        })
}

#[tauri::command]
pub fn get_appearance_preference(
    webview: tauri::Webview,
    preferences: tauri::State<'_, AppearanceHost>,
) -> Result<AppearancePreference, String> {
    if !crate::creator_window::is_assistant_webview(&webview) {
        let window = webview
            .app_handle()
            .get_webview_window(webview.label())
            .ok_or_else(|| "无法识别当前窗口。".to_owned())?;
        if !crate::product_window::is_product_window(&window)
            && !crate::live_search_window::is_search_window(&window)
            && !crate::floating_island::is_floating_window(&window)
            && !is_setup_window(&window)
        {
            crate::window_preferences::ensure_settings_window(&window)?;
        }
    }
    preferences.get()
}

#[tauri::command]
pub async fn set_appearance_preference(
    window: tauri::WebviewWindow,
    preferences: tauri::State<'_, AppearanceHost>,
    appearance: String,
    accent: String,
    activity: ActivityPreferences,
    surface: SurfacePreferences,
) -> Result<(), String> {
    crate::window_preferences::ensure_settings_window(&window)?;
    preferences.set(&appearance, &accent, activity, surface)?;
    preferences.apply_to_app(window.app_handle(), Some(window.label()));
    crate::floating_island::on_preferences_changed(window.app_handle());
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::{ActivityPreferences, Appearance, AppearanceHost, Gradient, SurfacePreferences};
    use std::{
        fs,
        time::{SystemTime, UNIX_EPOCH},
    };
    use tauri::Theme;

    #[test]
    fn appearance_changes_survive_reload() {
        let suffix = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let path = std::env::temp_dir().join(format!("douyincut-appearance-{suffix}.json"));
        let preferences = AppearanceHost::load(path.clone()).unwrap();
        assert_eq!(preferences.get().unwrap().appearance, Appearance::System);
        assert_eq!(preferences.get().unwrap().accent, "#2563eb");
        assert_eq!(preferences.window_theme(), None);
        let mut activity = preferences.get().unwrap().activity;
        assert_eq!(activity, ActivityPreferences::default());
        assert!(activity.enabled && activity.resources && !activity.floating && activity.floating_only_active);
        activity.enabled = false;
        activity.updates = false;
        activity.floating = true;
        activity.floating_only_active = false;
        assert!(activity.floating_snap && activity.floating_hide_fullscreen && activity.floating_follow);
        assert_eq!(activity.floating_opacity, 100);
        activity.floating_snap = false;
        activity.floating_follow = false;
        activity.floating_hide_fullscreen = false;
        activity.floating_opacity = 65;
        let mut input = serde_json::to_value(activity).unwrap();
        input["floatingOpacity"] = serde_json::json!(0);
        assert_eq!(serde_json::from_value::<ActivityPreferences>(input).unwrap().floating_opacity, 40);
        assert_eq!(preferences.get().unwrap().surface, SurfacePreferences::default());
        let surface = SurfacePreferences { gradient: Gradient::Lagoon, transparency: 46 };
        preferences.set("dark", "#21AB45", activity, surface).unwrap();
        assert_eq!(preferences.window_theme(), Some(Theme::Dark));
        drop(preferences);
        let reloaded = AppearanceHost::load(path.clone()).unwrap();
        assert_eq!(reloaded.get().unwrap().appearance, Appearance::Dark);
        assert_eq!(reloaded.get().unwrap().accent, "#21ab45");
        assert_eq!(reloaded.get().unwrap().activity, activity);
        assert_eq!(reloaded.get().unwrap().surface, surface);
        reloaded.set("light", "#ffffff", activity, surface).unwrap();
        assert_eq!(reloaded.window_theme(), Some(Theme::Light));
        assert_eq!(Appearance::System.tauri_theme(), None);
        assert!(reloaded.set("invalid", "#abcdef", activity, surface).is_err());
        for invalid in ["", "123456", "#123", "#xyz123", "#11223344", "颜色!"] {
            assert!(reloaded.set("dark", invalid, activity, surface).is_err());
        }
        assert_eq!(reloaded.get().unwrap().accent, "#ffffff");
        assert_eq!(
            AppearanceHost::load(path.clone()).unwrap().get().unwrap(),
            reloaded.get().unwrap()
        );
        fs::remove_file(path).unwrap();
    }
}
