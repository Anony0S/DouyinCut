use std::time::Duration;
use tauri::{
    webview::NewWindowResponse, window::Color, Manager, Theme, Url, WebviewUrl, WebviewWindow,
    WebviewWindowBuilder,
};

pub const LABEL: &str = "live-product-search";
const PATH: &str = "/live-product-search.html";

fn loopback(url: &Url) -> bool {
    url.scheme() == "http"
        && url.host_str() == Some("127.0.0.1")
        && url.port().is_some()
        && url.username().is_empty()
        && url.password().is_none()
}

pub fn is_search_window(window: &WebviewWindow) -> bool {
    window.label() == LABEL && window.url().is_ok_and(|url| loopback(&url) && url.path() == PATH)
}

#[tauri::command]
pub async fn live_product_search_always_on_top(
    window: WebviewWindow,
    pinned: Option<bool>,
) -> Result<bool, String> {
    if !is_search_window(&window) {
        return Err("置顶操作仅适用于跨场次商品搜索合并窗口。".into());
    }
    if let Some(pinned) = pinned {
        window
            .set_always_on_top(pinned)
            .map_err(|error| error.to_string())?;
        if let Some(preferences) = window
            .app_handle()
            .try_state::<crate::window_preferences::WindowPreferencesHost>()
        {
            preferences.set_live_search_window_always_on_top(pinned);
        }
    }
    window.is_always_on_top().map_err(|error| error.to_string())
}

fn search_url(label: &str, source: &Url, monitor_id: &str) -> Result<Url, String> {
    if !(label == "workbench" || (cfg!(debug_assertions) && label == "main")) || !loopback(source) {
        return Err("跨场次商品搜索仅允许从本机工作台打开。".into());
    }
    if !monitor_id.strip_prefix("live_").is_some_and(|id| {
        id.len() == 32 && id.bytes().all(|byte| byte.is_ascii_hexdigit())
    }) {
        return Err("直播间标识无效，请重新选择。".into());
    }
    let mut url = source.join(PATH).map_err(|error| error.to_string())?;
    url.query_pairs_mut().append_pair("monitor_id", monitor_id);
    Ok(url)
}

fn valid_asset_id(asset_id: &str) -> bool {
    asset_id.strip_prefix("asset_").is_some_and(|id| {
        id.len() == 32 && id.bytes().all(|byte| byte.is_ascii_hexdigit())
    })
}

fn reveal_search_window(window: &WebviewWindow) {
    if let Some(preferences) = window
        .app_handle()
        .try_state::<crate::window_preferences::WindowPreferencesHost>()
    {
        preferences.show_live_search_window(window);
    } else {
        let _ = window.show();
        let _ = window.set_focus();
    }
}

#[tauri::command]
pub async fn live_product_search_ready(window: WebviewWindow) -> Result<(), String> {
    if !is_search_window(&window) {
        return Err("就绪通知仅适用于跨场次商品搜索合并窗口。".into());
    }
    if !window.is_visible().unwrap_or(true) {
        reveal_search_window(&window);
    }
    Ok(())
}

#[tauri::command]
pub async fn open_live_product_search(
    window: WebviewWindow,
    monitor_id: String,
) -> Result<(), String> {
    let source = window.url().map_err(|error| error.to_string())?;
    let url = search_url(window.label(), &source, &monitor_id)?;
    let app = window.app_handle();
    if let Some(existing) = app.get_webview_window(LABEL) {
        if existing.url().map_err(|error| error.to_string())? != url {
            existing.navigate(url).map_err(|error| error.to_string())?;
        }
        let _ = existing.show();
        existing.unminimize().map_err(|error| error.to_string())?;
        return existing.set_focus().map_err(|error| error.to_string());
    }

    let fallback_theme = window.theme().ok();
    let background_color = app
        .try_state::<crate::appearance_preferences::AppearanceHost>()
        .map(|appearance| appearance.window_background_color(fallback_theme))
        .unwrap_or_else(|| match fallback_theme {
            Some(Theme::Dark) => Color(15, 20, 32, 255),
            _ => Color(244, 247, 252, 255),
        });

    let origin = url.origin();
    let search_window = WebviewWindowBuilder::new(app, LABEL, WebviewUrl::External(url))
        .title("跨场次商品搜索与合并 · DouyinCut")
        .decorations(false)
        .background_color(background_color)
        .inner_size(1160.0, 740.0)
        .min_inner_size(840.0, 520.0)
        .visible(false)
        .on_navigation(move |target| target.origin() == origin && target.path() == PATH)
        .on_new_window(|_, _| NewWindowResponse::Deny)
        .build()
        .map_err(|error| format!("无法打开跨场次商品搜索窗口：{error}"))?;
    if let Some(appearance) = app.try_state::<crate::appearance_preferences::AppearanceHost>() {
        appearance.apply_to_window(&search_window);
    }
    if let Some(preferences) = app.try_state::<crate::window_preferences::WindowPreferencesHost>() {
        let _ = preferences.prepare_live_search_window_startup(&search_window);
    } else {
        let _ = search_window.center();
    }
    // Wait for live_product_search_ready after first painted frame, with a bounded fallback so
    // the window can never remain stuck hidden if initial script loading is slow.
    let fallback_app = app.clone();
    tauri::async_runtime::spawn(async move {
        tokio::time::sleep(Duration::from_millis(900)).await;
        if let Some(pending) = fallback_app.get_webview_window(LABEL) {
            if !pending.is_visible().unwrap_or(true) {
                reveal_search_window(&pending);
            }
        }
    });
    Ok(())
}

#[tauri::command]
pub async fn open_project_in_workbench(
    window: WebviewWindow,
    asset_id: String,
) -> Result<(), String> {
    if !is_search_window(&window) {
        return Err("跳转项目仅适用于跨场次商品搜索合并窗口。".into());
    }
    if !valid_asset_id(&asset_id) {
        return Err("视频项目标识无效。".into());
    }
    let app = window.app_handle();
    let main_window = app
        .get_webview_window("workbench")
        .or_else(|| cfg!(debug_assertions).then(|| app.get_webview_window("main")).flatten())
        .ok_or_else(|| "主工作台窗口当前不可用。".to_owned())?;
    let script = format!("window.location.hash = '#/projects/{asset_id}/edit';");
    main_window.eval(&script).map_err(|error| error.to_string())?;
    let _ = main_window.show();
    let _ = main_window.unminimize();
    main_window.set_focus().map_err(|error| error.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn search_window_uses_fixed_same_origin_page() {
        let source = Url::parse("http://127.0.0.1:8765/#/live-monitoring").unwrap();
        let id = "live_00000000000000000000000000000001";
        let target = search_url("workbench", &source, id).unwrap();
        assert_eq!(target.origin(), source.origin());
        assert_eq!(target.path(), PATH);
        assert_eq!(target.query(), Some(format!("monitor_id={id}").as_str()));
        assert!(search_url(LABEL, &source, id).is_err());
        assert!(search_url("workbench", &source, "../settings").is_err());
        assert!(valid_asset_id("asset_00000000000000000000000000000001"));
        assert!(!valid_asset_id("asset_bad"));
    }
}
