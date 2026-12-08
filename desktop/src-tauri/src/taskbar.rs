#[tauri::command]
pub fn flash_taskbar_for_job_status_change(window: tauri::WebviewWindow) -> Result<(), String> {
    if !matches!(window.label(), "main" | "workbench") {
        return Err("任务状态提醒仅允许从工作台执行。".into());
    }

    #[cfg(windows)]
    {
        if window.is_focused().unwrap_or(false) {
            return Ok(());
        }

        let hwnd = window.hwnd().map_err(|error| error.to_string())?;
        let flash_info = windows_sys::Win32::UI::WindowsAndMessaging::FLASHWINFO {
            cbSize: std::mem::size_of::<windows_sys::Win32::UI::WindowsAndMessaging::FLASHWINFO>()
                as u32,
            hwnd: hwnd.0,
            dwFlags: windows_sys::Win32::UI::WindowsAndMessaging::FLASHW_TRAY
                | windows_sys::Win32::UI::WindowsAndMessaging::FLASHW_TIMERNOFG,
            uCount: 0,
            dwTimeout: 0,
        };

        unsafe {
            windows_sys::Win32::UI::WindowsAndMessaging::FlashWindowEx(&flash_info);
        }
    }

    Ok(())
}
