use serde::Serialize;
use serde_json::Value;
use std::{fs, io, path::PathBuf, sync::Mutex};
use tauri::{Manager, Theme};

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

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct AppearancePreference {
    appearance: Appearance,
    accent: String,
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
        Ok(Self {
            path,
            preference: Mutex::new(AppearancePreference { appearance, accent }),
        })
    }

    pub fn get(&self) -> Result<AppearancePreference, String> {
        self.preference
            .lock()
            .map(|current| current.clone())
            .map_err(|_| "外观设置不可用，请重启应用。".to_owned())
    }

    pub fn window_theme(&self) -> Option<Theme> {
        self.get()
            .ok()
            .and_then(|current| current.appearance.tauri_theme())
    }

    pub fn apply_to_window(&self, window: &tauri::WebviewWindow) {
        let _ = window.set_theme(self.window_theme());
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
                ) || crate::creator_window::is_assistant_webview_label(label.as_str()))
            {
                let _ = webview.eval(&script);
            }
        }
    }

    pub fn set(&self, value: &str, accent: &str) -> Result<(), String> {
        let appearance =
            Appearance::parse(value).ok_or_else(|| "请选择有效的外观主题。".to_owned())?;
        if !valid_accent(accent) {
            return Err("请选择有效的主题色。".to_owned());
        }
        let next = AppearancePreference {
            appearance,
            accent: accent.to_ascii_lowercase(),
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
            && !is_setup_window(&window)
        {
            crate::window_preferences::ensure_settings_window(&window)?;
        }
    }
    preferences.get()
}

#[tauri::command]
pub fn set_appearance_preference(
    window: tauri::WebviewWindow,
    preferences: tauri::State<'_, AppearanceHost>,
    appearance: String,
    accent: String,
) -> Result<(), String> {
    crate::window_preferences::ensure_settings_window(&window)?;
    preferences.set(&appearance, &accent)?;
    preferences.apply_to_app(window.app_handle(), Some(window.label()));
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::{Appearance, AppearanceHost};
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
        preferences.set("dark", "#21AB45").unwrap();
        assert_eq!(preferences.window_theme(), Some(Theme::Dark));
        drop(preferences);
        let reloaded = AppearanceHost::load(path.clone()).unwrap();
        assert_eq!(reloaded.get().unwrap().appearance, Appearance::Dark);
        assert_eq!(reloaded.get().unwrap().accent, "#21ab45");
        reloaded.set("light", "#ffffff").unwrap();
        assert_eq!(reloaded.window_theme(), Some(Theme::Light));
        assert_eq!(Appearance::System.tauri_theme(), None);
        assert!(reloaded.set("invalid", "#abcdef").is_err());
        for invalid in ["", "123456", "#123", "#xyz123", "#11223344", "颜色!"] {
            assert!(reloaded.set("dark", invalid).is_err());
        }
        assert_eq!(reloaded.get().unwrap().accent, "#ffffff");
        assert_eq!(
            AppearanceHost::load(path.clone()).unwrap().get().unwrap(),
            reloaded.get().unwrap()
        );
        fs::remove_file(path).unwrap();
    }
}
