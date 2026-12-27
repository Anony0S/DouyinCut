from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Mapping
from urllib.parse import urlencode

_RELEASE_APP_ID = "com.douyincut.desktop"
_DEV_APP_ID = "com.douyincut.desktop.dev"
_RELEASE_PROTOCOL = "douyincut"
_DEV_PROTOCOL = "douyincut-dev"

_ALLOWED_ACTION_FIELDS: dict[str, tuple[str, ...]] = {
    "restore": (),
    "live-monitoring": ("roomId", "sessionId"),
    "finecut": ("sessionId",),
    "projects": ("assetId", "title", "scope"),
    "publish": (),
    "settings": ("section",),
}

_REGISTERED_APP_IDS: set[str] = set()

# Title, body, and launch URI are passed through environment variables and inserted
# via XML DOM APIs, so room / product names cannot inject markup or PowerShell code.
_SCRIPT = r"""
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
"""


def resolve_toast_identity(
    env: Mapping[str, str] | None = None,
    *,
    frozen: bool | None = None,
) -> tuple[str, str, str, Path | None]:
    """Return (app_id, display_name, protocol_scheme, icon_path) for Windows toasts."""
    source = os.environ if env is None else env
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen

    app_id = (source.get("DOUYINCUT_TOAST_APP_ID") or "").strip()
    if not app_id:
        app_id = _RELEASE_APP_ID if is_frozen else _DEV_APP_ID

    display_name = (source.get("DOUYINCUT_TOAST_DISPLAY_NAME") or "").strip()
    if not display_name:
        display_name = "DouyinCut" if app_id == _RELEASE_APP_ID else "DouyinCut Dev"

    protocol = (source.get("DOUYINCUT_TOAST_PROTOCOL") or "").strip().lower()
    if not protocol:
        protocol = _RELEASE_PROTOCOL if app_id == _RELEASE_APP_ID else _DEV_PROTOCOL

    icon_path: Path | None = None
    configured_icon = (source.get("DOUYINCUT_TOAST_ICON") or "").strip()
    candidates: list[Path] = []
    if configured_icon:
        candidates.append(Path(configured_icon))
    local_app_data = (source.get("LOCALAPPDATA") or "").strip()
    if local_app_data:
        candidates.append(Path(local_app_data) / app_id / "notification-icon.png")
    if not is_frozen:
        candidates.append(Path(__file__).resolve().parents[3] / "desktop" / "src-tauri" / "icons" / "icon.png")
    for candidate in candidates:
        if candidate.is_file():
            icon_path = candidate
            break
    return app_id, display_name, protocol, icon_path


def build_launch_url(action: Mapping[str, str | None] | None, *, protocol: str) -> str:
    """Build a strictly allowlisted custom-protocol URL for toast click activation."""
    scheme = (protocol or "").strip().lower()
    if not scheme or not all(ch.isalnum() or ch in "+-." for ch in scheme):
        return ""

    if action is None:
        return f"{scheme}://navigate?kind=restore"

    kind = str(action.get("kind") or "").strip()
    allowed_fields = _ALLOWED_ACTION_FIELDS.get(kind)
    if allowed_fields is None:
        return f"{scheme}://navigate?kind=restore"

    params: list[tuple[str, str]] = [("kind", kind)]
    for field in allowed_fields:
        raw = action.get(field)
        if raw is None:
            continue
        value = str(raw).strip()
        if not value:
            continue
        params.append((field, value[:256]))
    return f"{scheme}://navigate?{urlencode(params)}"


def _ensure_aumid_registered(app_id: str, display_name: str, icon_path: Path | None) -> None:
    if os.name != "nt" or app_id in _REGISTERED_APP_IDS:
        return
    try:
        import winreg

        subkey = rf"Software\Classes\AppUserModelId\{app_id}"
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_READ | winreg.KEY_WRITE) as key:
            winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, display_name)
            winreg.SetValueEx(key, "IconBackgroundColor", 0, winreg.REG_SZ, "0")
            winreg.SetValueEx(key, "ShowInSettings", 0, winreg.REG_DWORD, 1)
            existing_icon = ""
            try:
                value, _ = winreg.QueryValueEx(key, "IconUri")
                existing_icon = str(value or "").strip()
            except OSError:
                existing_icon = ""
            if icon_path is not None and (not existing_icon or not Path(existing_icon).is_file()):
                winreg.SetValueEx(key, "IconUri", 0, winreg.REG_SZ, str(icon_path))
        _REGISTERED_APP_IDS.add(app_id)
    except OSError:
        logging.getLogger(__name__).debug("注册 Windows 通知应用信息失败", exc_info=True)


def _extract_command_executable(command: str) -> str:
    text = (command or "").strip()
    if not text:
        return ""
    if text.startswith('"'):
        end = text.find('"', 1)
        return text[1:end] if end > 1 else ""
    return text.split()[0]


def _protocol_handler_available(protocol: str) -> bool:
    if os.name != "nt" or not protocol:
        return False
    try:
        import winreg

        subkey = rf"Software\Classes\{protocol}\shell\open\command"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_READ) as key:
            command, _ = winreg.QueryValueEx(key, None)
        executable = _extract_command_executable(str(command or ""))
        return bool(executable and Path(executable).is_file())
    except OSError:
        return False


def show_toast(title: str, body: str, *, action: Mapping[str, str | None] | None = None) -> bool:
    """Show a Windows notification-center toast without blocking the caller."""
    if os.name != "nt" or os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    app_id, display_name, protocol, icon_path = resolve_toast_identity()
    _ensure_aumid_registered(app_id, display_name, icon_path)
    launch_url = build_launch_url(action, protocol=protocol) if _protocol_handler_available(protocol) else ""
    env = {
        **os.environ,
        "DOUYINCUT_TOAST_TITLE": title[:120],
        "DOUYINCUT_TOAST_BODY": body[:240],
        "DOUYINCUT_TOAST_APP": app_id,
        "DOUYINCUT_TOAST_LAUNCH": launch_url,
    }
    try:
        subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", _SCRIPT],
            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError:
        logging.getLogger(__name__).warning("无法发送 Windows 系统通知", exc_info=True)
        return False
    return True
