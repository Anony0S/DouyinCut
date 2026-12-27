#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod instance;
mod session;
mod appearance_preferences;
mod window_preferences;
mod workspace;
mod updates;
mod douyin_login;
mod product_window;
mod live_search_window;
mod creator_window;
mod floating_island;
mod notifications;
mod taskbar;

fn main() {
    use tauri::Manager;
    if std::env::args_os().nth(1).as_deref() == Some(std::ffi::OsStr::new("--apply-files")) {
        if let Err(error) = updates::files::helper() { session::show_error(&error); }
        return;
    }
    if std::env::args_os().nth(1).as_deref() == Some(std::ffi::OsStr::new("--check-install-target")) {
        if let Err(error) = updates::files::check_install_target() {
            session::show_error(&format!("已停止安装。{error}"));
            std::process::exit(1);
        }
        return;
    }
    if std::env::args_os().nth(1).as_deref() == Some(std::ffi::OsStr::new("--finish-install")) {
        use updates::files::InstallOutcome;
        let code = match updates::files::finish_install() {
            Ok(InstallOutcome::Verified) => 0,
            Ok(InstallOutcome::CleanupWarning(reason)) => {
                eprintln!("旧文件清理未完成：{reason}");
                20
            }
            Err(error) => {
                eprintln!("安装复核失败：{error}");
                1
            }
        };
        std::process::exit(code);
    }
    let context = tauri::generate_context!();
    let mut identifier = context.config().identifier.clone();
    if cfg!(debug_assertions) {
        identifier.push_str(".dev");
    }
    let startup_navigation = notifications::parse_cli_navigation();
    if let Some(ref action) = startup_navigation {
        notifications::stage_pending_navigation(&identifier, action);
    }
    let instance = match instance::CurrentUserInstance::acquire(&identifier) {
        Ok(instance::InstanceAcquisition::Primary(instance)) => {
            notifications::clear_staged_navigation(&identifier);
            instance
        }
        Ok(instance::InstanceAcquisition::AlreadyRunning) => return,
        Err(message) => {
            notifications::clear_staged_navigation(&identifier);
            session::show_error(&message);
            return;
        }
    };
    let application = tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .manage(instance)
        .manage(notifications::PendingNavigationHost::new(
            identifier,
            startup_navigation,
        ))
        .manage(updates::UpdateHost::default())
        .manage(creator_window::CreatorWindowState::default())
        .manage(floating_island::FloatingIslandHost::default())
        .invoke_handler(tauri::generate_handler![
            workspace::workspace_action,
            workspace::pick_source_video,
            workspace::pick_jianying_drafts_dir,
            workspace::pick_publish_folder,
            workspace::pick_finecut_export_dir,
            workspace::delete_workspace_config,
            workspace::relaunch,
            updates::check_for_update,
            updates::get_update_status,
            updates::download_update,
            updates::set_automatic_updates,
            updates::download_full_update,
            updates::cancel_update_download,
            updates::install_update,
            douyin_login::scan_douyin_login,
            creator_window::open_douyin_creator_window,
            creator_window::reset_douyin_creator_profile,
            creator_window::creator_assistant_set_collapsed,
            creator_window::creator_assistant_notify_updated,
            creator_window::creator_assistant_inject_video,
            product_window::open_xingdongli_products,
            product_window::xingdongli_products_always_on_top,
            live_search_window::open_live_product_search,
            live_search_window::live_product_search_ready,
            live_search_window::live_product_search_always_on_top,
            live_search_window::open_project_in_workbench,
            session::complete_exit,
            appearance_preferences::get_appearance_preference,
            appearance_preferences::set_appearance_preference,
            window_preferences::get_window_preferences,
            window_preferences::main_window_content_size,
            window_preferences::set_window_preferences,
            window_preferences::reset_main_window,
            floating_island::floating_island_snooze,
            floating_island::floating_island_ready,
            floating_island::floating_island_set_state,
            floating_island::floating_island_set_hit_regions,
            floating_island::floating_island_drag_start,
            floating_island::floating_island_drag_move,
            floating_island::floating_island_drag_end,
            floating_island::floating_island_open_workbench,
            floating_island::floating_island_reset_position,
            floating_island::floating_island_update_options,
            floating_island::reset_floating_island_position,
            floating_island::notify_floating_island_refresh,
            notifications::take_pending_notification_navigation,
            taskbar::flash_taskbar_for_job_status_change
        ])
        .on_window_event(session::handle_window_event)
        .setup(session::setup)
        .build(context);
    match application {
        Ok(app) => app.run(|handle, event| {
            if let tauri::RunEvent::Exit = event {
                handle.state::<updates::UpdateHost>().shutdown();
                window_preferences::save_all_window_states(handle);
                if let Some(instance) = handle.try_state::<instance::CurrentUserInstance>() {
                    instance.stop_activation_listener();
                }
                if let Some(runtime) = handle.try_state::<session::SessionHost>() {
                    if let Err(message) = runtime.shutdown() {
                        session::show_error(&message);
                    }
                }
            }
        }),
        Err(error) => session::show_error(&error.to_string()),
    }
}
