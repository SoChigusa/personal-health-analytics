"""Best-effort desktop notifications."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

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


def send(title, message, *, open_path=None) -> bool:
    if os.getenv("PHA_NOTIFY") == "0":
        return False
    try:
        message = message[:200]
        options = {}
        if sys.platform == "darwin":
            if tool := shutil.which("terminal-notifier"):
                cmd = [tool, "-title", title, "-message", message]
                if open_path:
                    cmd.extend(["-open", Path(open_path).resolve().as_uri()])
            else:
                script = f"display notification {_quote(message)} with title {_quote(title)}"
                cmd = ["osascript", "-e", script]
        elif sys.platform.startswith("linux") and (tool := shutil.which("notify-send")):
            cmd = [tool, "--", title, message]
        elif sys.platform == "win32":
            cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _TOAST]
            options["env"] = dict(os.environ, PHA_TITLE=title, PHA_MESSAGE=message)
        else:
            return False
        return subprocess.run(cmd, shell=False, timeout=10, capture_output=True,
                              **options).returncode == 0
    except Exception:
        return False
