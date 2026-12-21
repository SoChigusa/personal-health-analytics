"""Best-effort desktop notifications."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Literal

from .config import in_container

_TOAST = """
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] > $null
[Windows.UI.Notifications.ToastNotification, Windows.UI.Notifications, ContentType=WindowsRuntime] > $null
$ErrorActionPreference = 'Stop'
$xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$nodes = $xml.GetElementsByTagName('text')
$nodes.Item(0).InnerText = $env:PHA_TITLE
$nodes.Item(1).InnerText = $env:PHA_MESSAGE
$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Microsoft.Windows.PowerShell').Show($toast)
"""


def _quote(text):
    return '"' + text.replace('\\', '\\\\').replace('"', '\\"') + '"'


def send(title, message, *, open_path=None) -> Literal["sent", "unavailable", "disabled", "failed"]:
    if in_container() or os.getenv("PHA_NOTIFY") == "0":
        return "disabled"
    try:
        message = message[:200]
        options = {}
        if sys.platform == "darwin":
            if tool := shutil.which("terminal-notifier"):
                cmd = [tool, "-title", title, "-message", message]
                if open_path:
                    cmd.extend(["-open", Path(open_path).resolve().as_uri()])
            elif tool := shutil.which("osascript"):
                script = f"display notification {_quote(message)} with title {_quote(title)}"
                cmd = [tool, "-e", script]
            else:
                return "unavailable"
        elif sys.platform.startswith("linux") and (tool := shutil.which("notify-send")):
            cmd = [tool, "--", title, message]
        elif sys.platform == "win32" and (tool := shutil.which("powershell.exe")):
            cmd = [tool, "-NoProfile", "-NonInteractive", "-Command", _TOAST]
            options["env"] = dict(os.environ, PHA_TITLE=title, PHA_MESSAGE=message)
        else:
            return "unavailable"
        result = subprocess.run(cmd, shell=False, timeout=10, capture_output=True, **options)
        return "sent" if result.returncode == 0 else "failed"
    except FileNotFoundError:
        return "unavailable"
    except Exception:
        return "failed"
