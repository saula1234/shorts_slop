"""Всплывающие уведомления Windows (toast) — для проблем, которые требуют действия человека.

Без внешних модулей: WinRT ToastNotificationManager через встроенный PowerShell 5.1.
Текст передаётся через переменные окружения — так не нужно экранировать кавычки в командной строке.
На не-Windows или при запрете уведомлений политикой — просто пишем в лог.
"""
from __future__ import annotations

import logging
import os
import subprocess

log = logging.getLogger(__name__)

_PS = r"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$t = [System.Security.SecurityElement]::Escape($env:SS_TOAST_TITLE)
$b = [System.Security.SecurityElement]::Escape($env:SS_TOAST_BODY)
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml("<toast duration='long'><visual><binding template='ToastGeneric'><text>$t</text><text>$b</text></binding></visual></toast>")
$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show($toast)
"""


def toast(title: str, body: str) -> bool:
    log.warning("УВЕДОМЛЕНИЕ: %s — %s", title, body)
    if os.name != "nt":
        return False
    env = {**os.environ, "SS_TOAST_TITLE": title, "SS_TOAST_BODY": body}
    try:
        proc = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS],
                              env=env, capture_output=True, text=True, timeout=30)
        if proc.returncode != 0:
            log.debug("toast failed: %s", proc.stderr[-500:])
        return proc.returncode == 0
    except Exception as e:
        log.debug("toast failed: %s", e)
        return False
