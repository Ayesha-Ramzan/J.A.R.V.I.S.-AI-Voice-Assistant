"""
JARVIS REMINDER SCHEDULER.

Polls the database for due reminders and pushes them to every connected UI.

Reminders are stored in the database rather than in memory, so they survive a
backend restart — a reminder that vanished because the process was restarted
would make the feature untrustworthy. A desktop notification is raised
alongside the WebSocket push, so a reminder still reaches the user when the
browser tab is closed or in the background.
"""

import asyncio

from apscheduler.schedulers.asyncio import AsyncIOScheduler

import platform_utils as pu
from db import get_due_reminders, mark_reminder_fired

scheduler = AsyncIOScheduler()
active_websocket_connections = set()


def _desktop_notify(title: str, body: str) -> None:
    """
    Raise a native notification. Best-effort: a reminder must still fire in
    the UI even if no notification daemon is available.
    """
    try:
        if pu.IS_WINDOWS:
            # PowerShell balloon tip — no dependency, works on every Windows.
            pu.powershell(
                "Add-Type -AssemblyName System.Windows.Forms; "
                "$n = New-Object System.Windows.Forms.NotifyIcon; "
                "$n.Icon = [System.Drawing.SystemIcons]::Information; "
                "$n.Visible = $true; "
                f"$n.ShowBalloonTip(10000, '{title}', '{body}', 'Info'); "
                "Start-Sleep -Seconds 1",
                timeout=12,
            )
            return

        if pu.have("notify-send"):
            pu.run(["notify-send", "-u", "normal", "-i", "alarm-symbolic", title, body], timeout=8)
    except Exception as e:
        print(f"Desktop notification failed: {e}")

def register_websocket(ws):
    active_websocket_connections.add(ws)

def unregister_websocket(ws):
    active_websocket_connections.discard(ws)

async def check_and_push_reminders():
    due = get_due_reminders()
    if not due:
        return

    for rem in due:
        print(f"⏰ Reminder Due: {rem['message']} for user {rem.get('user_id')}")
        payload = {
            "type": "reminder",
            "id": rem["_id"],
            "message": rem["message"],
            "user_id": rem.get("user_id")
        }

        # Broadcast to all active WebSocket connections
        disconnected = set()
        for ws in list(active_websocket_connections):
            try:
                await ws.send_json(payload)
            except Exception as e:
                print(f"Error sending to websocket: {e}")
                disconnected.add(ws)

        for ws in disconnected:
            unregister_websocket(ws)

        # Also raise a native notification, so the reminder lands even when no
        # browser tab is open. Run off the event loop: the Windows path sleeps
        # for a second and would otherwise stall every other reminder.
        await asyncio.to_thread(_desktop_notify, "JARVIS Reminder", rem["message"])

        # Mark as fired in DB so it never fires twice
        mark_reminder_fired(rem["_id"])

def start_scheduler():
    scheduler.add_job(check_and_push_reminders, 'interval', seconds=10)
    scheduler.start()
    print("⏰ APScheduler background reminder worker started (checking every 10s).")

def stop_scheduler():
    if scheduler.running:
        scheduler.shutdown()
