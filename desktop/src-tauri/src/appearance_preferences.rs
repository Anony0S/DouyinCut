use serde_json::{json, Value};
use std::{fs, io, path::PathBuf, sync::Mutex};
use tauri::{Manager, Theme};

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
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

    fn key(self) -> &'static str {
        match self {
            Self::System => "system",
            Self::Light => "light",
            Self::Dark => "dark",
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

pub struct AppearanceHost {
    path: PathBuf,
    appearance: Mutex<Appearance>,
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
        Ok(Self {
            path,
            appearance: Mutex::new(appearance),
        })
    }

    pub fn get(&self) -> Result<String, String> {
        self.appearance
            .lock()
            .map(|appearance| appearance.key().to_owned())
            .map_err(|_| "外观设置不可用，请重启应用。".to_owned())
    }

    pub fn window_theme(&self) -> Option<Theme> {
        self.appearance
            .lock()
            .ok()
            .and_then(|appearance| appearance.tauri_theme())
    }

    pub fn apply_to_window(&self, window: &tauri::WebviewWindow) {
        let _ = window.set_theme(self.window_theme());
    }

    pub fn apply_to_raw_window(&self, window: &tauri::Window) {
        let _ = window.set_theme(self.window_theme());
    }

    pub fn apply_to_app(&self, app: &tauri::AppHandle, source_label: Option<&str>) {
        let current = self
            .appearance
            .lock()
            .map(|appearance| *appearance)
            .unwrap_or_default();
        let theme = current.tauri_theme();
        let script = format!(
            "window.dispatchEvent(new CustomEvent('douyincut-appearance-change', {{ detail: {} }}))",
            serde_json::to_string(current.key()).unwrap_or_else(|_| "\"system\"".to_owned())
        );
        for window in app.windows().values() {
            let _ = window.set_theme(theme);
        }
        for (label, webview) in app.webviews() {
            if source_label != Some(label.as_str())
                && (matches!(
                    label.as_str(),
                    "main" | "workbench" | crate::product_window::LABEL | crate::live_search_window::LABEL
                ) || crate::creator_window::is_assistant_webview_label(label.as_str()))
            {
                let _ = webview.eval(&script);
            }
        }
    }

    pub fn set(&self, value: &str) -> Result<String, String> {
        let appearance =
            Appearance::parse(value).ok_or_else(|| "请选择有效的外观主题。".to_owned())?;
        let mut current = self
            .appearance
            .lock()
            .map_err(|_| "外观设置不可用，请重启应用。".to_owned())?;
        let contents = serde_json::to_vec_pretty(&json!({ "appearance": appearance.key() }))
            .map_err(|error| error.to_string())?;
        fs::write(&self.path, contents).map_err(|error| format!("无法保存外观设置：{error}"))?;
        *current = appearance;
        Ok(appearance.key().to_owned())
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
) -> Result<String, String> {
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
) -> Result<String, String> {
    crate::window_preferences::ensure_settings_window(&window)?;
    let saved = preferences.set(&appearance)?;
    preferences.apply_to_app(window.app_handle(), Some(window.label()));
    Ok(saved)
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
        assert_eq!(preferences.get().unwrap(), "system");
        assert_eq!(preferences.window_theme(), None);
        assert_eq!(preferences.set("dark").unwrap(), "dark");
        assert_eq!(preferences.window_theme(), Some(Theme::Dark));
        drop(preferences);
        let reloaded = AppearanceHost::load(path.clone()).unwrap();
        assert_eq!(reloaded.get().unwrap(), "dark");
        assert_eq!(reloaded.set("light").unwrap(), "light");
        assert_eq!(reloaded.window_theme(), Some(Theme::Light));
        assert_eq!(Appearance::System.tauri_theme(), None);
        assert!(reloaded.set("invalid").is_err());
        fs::remove_file(path).unwrap();
    }
}
