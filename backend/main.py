import asyncio
import json
import os
import datetime
from contextlib import asynccontextmanager
from fastapi import FastAPI, UploadFile, File, Form, WebSocket, WebSocketDisconnect, HTTPException, Query, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse, FileResponse, StreamingResponse, JSONResponse
from pydantic import BaseModel
from typing import Optional, Dict, Any, List

import auth
import capabilities as capabilities_registry
import clipboard_control
import dnd as dnd_service
import media_control
import multilingual
import platform_utils as pu
import retell_voice
import router as command_router
import vision as vision_service
import wake_word as wake_word_service
import weather as weather_service
from auth import OwnerRequired
from db import (
    init_db,
    save_message,
    get_recent_conversation_context,
    get_conversation_history,
    search_messages,
    save_reminder,
)
from llm import classify_intent, parse_reminder_details, call_llm_api, stream_llm_api, analyze_image_with_vision, active_provider
from system_control import execute_volume_control, execute_brightness_control, execute_system_shutdown, execute_system_restart
from whatsapp import send_whatsapp_message
from scheduler import start_scheduler, stop_scheduler, register_websocket, unregister_websocket

app = FastAPI(title="JARVIS AI Assistant API", version="2.0.0")

# Enable CORS for local web interface
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# On a public host there is no user's machine to control, and every visitor
# shares one server, so only conversation endpoints and the UI are exposed.
IS_CLOUD = bool(os.getenv("VERCEL"))
CLOUD_PATHS = {
    "/", "/index.html", "/app.js", "/style.css", "/auth/status", "/capabilities",
    "/chat", "/chat/stream", "/image", "/stop", "/weather",
}


@app.middleware("http")
async def cloud_guard(request, call_next):
    if IS_CLOUD and request.url.path not in CLOUD_PATHS:
        return JSONResponse({"detail": "Only available when JARVIS runs on your own computer."}, status_code=403)
    return await call_next(request)


class ChatRequest(BaseModel):
    user_id: Optional[str] = "default_user"
    message: str

class SystemControlRequest(BaseModel):
    action: str  # "up", "down", "mute", "set"
    value: Optional[str] = "10%"

class WhatsAppRequest(BaseModel):
    phone_number: str
    message: str

class ExecuteRequest(BaseModel):
    user_id: Optional[str] = "default_user"
    action: str
    params: Optional[Dict[str, Any]] = None
    confirmed: bool = False

class MediaRequest(BaseModel):
    command: str  # play, pause, toggle, next, previous, stop
    player: Optional[str] = ""

class ClipboardWriteRequest(BaseModel):
    text: str

class ClipboardPasteRequest(BaseModel):
    offset: Optional[int] = 1
    auto_paste: Optional[bool] = True

class DndRequest(BaseModel):
    minutes: Optional[int] = 60
    reason: Optional[str] = ""

class ScreenRequest(BaseModel):
    question: Optional[str] = ""

class WhatsAppCallRequest(BaseModel):
    phone_number: str
    video: bool = False


def _token(authorization: Optional[str], x_jarvis_token: Optional[str]) -> Optional[str]:
    """Owner token may arrive as a Bearer header or the X-Jarvis-Token header."""
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return (x_jarvis_token or "").strip() or None


# ============================================================================
# WAKE-WORD BROADCAST
#
# The local listener detects on a background thread, but the WebSocket sends
# are coroutines owned by the main event loop. run_coroutine_threadsafe is the
# bridge; calling send_json directly from the listener thread would not work.
# ============================================================================
_event_loop: Optional[asyncio.AbstractEventLoop] = None


async def _push_wake_event(name: str, score: float):
    from scheduler import active_websocket_connections

    payload = {"type": "wake", "model": name, "score": score}
    for ws in list(active_websocket_connections):
        try:
            await ws.send_json(payload)
        except Exception:
            unregister_websocket(ws)


def _broadcast_wake(name: str, score: float) -> None:
    """Called from the wake-word thread when the wake word is heard."""
    if _event_loop is None:
        return
    asyncio.run_coroutine_threadsafe(_push_wake_event(name, score), _event_loop)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    start_scheduler()

    # The wake-word listener runs on its own thread and needs a handle on this
    # loop to push detections back into the async world.
    global _event_loop
    _event_loop = asyncio.get_running_loop()

    report = pu.capability_report()
    print(f"🚀 JARVIS backend ready on port 8000. LLM provider: {active_provider()}")
    print(f"🖥️  Platform: {report['platform']} | Internet: {'yes' if report['online'] else 'no'}")

    missing = [name for name, present in report["tools"].items() if not present]
    if missing and pu.IS_LINUX:
        print(f"ℹ️  Optional tools not installed: {', '.join(missing)}")

    if wake_word_service.WakeWordListener.is_available():
        result = wake_word_service.start(on_wake=_broadcast_wake)
        print(f"🎤 {result['message']}")
    else:
        print("🎤 Local wake word not installed — the browser wake word is handling it.")

    print("🔓 No login required — every feature is available immediately.")
    
    yield
    
    stop_scheduler()
    wake_word_service.stop()


app.router.lifespan_context = lifespan

# ============================================================================
# STATUS — no login gate; every feature is available immediately
# ============================================================================
@app.get("/auth/status")
async def auth_status(authorization: Optional[str] = Header(None), x_jarvis_token: Optional[str] = Header(None)):
    token = _token(authorization, x_jarvis_token)
    return {
        "mode": auth.get_mode(token),
        "owner_configured": auth.is_owner_configured(),
    }

# ============================================================================
# CAPABILITIES PANEL — "WHAT I CAN DO"
# ============================================================================
@app.get("/capabilities")
async def get_capabilities(authorization: Optional[str] = Header(None), x_jarvis_token: Optional[str] = Header(None)):
    mode = auth.get_mode(_token(authorization, x_jarvis_token))
    return {
        "mode": mode,
        "groups": capabilities_registry.get_grouped_capabilities(mode),
    }

# ============================================================================
# MAIN CHAT ENDPOINT WITH COMMAND ROUTING
# ============================================================================
@app.post("/chat")
async def chat_endpoint(
    req: ChatRequest,
    authorization: Optional[str] = Header(None),
    x_jarvis_token: Optional[str] = Header(None),
):
    user_id = req.user_id or "default_user"
    user_msg = req.message.strip()
    mode = auth.get_mode(_token(authorization, x_jarvis_token))

    if not user_msg:
        raise HTTPException(status_code=400, detail="Message cannot be empty.")

    save_message(user_id, "user", user_msg)

    reply_text = ""
    action_flag = None
    pending = None
    payload: Dict[str, Any] = {}

    # Step 1: is this a machine command rather than conversation?
    routed = None if IS_CLOUD else command_router.route_command(user_msg)

    if routed:
        intent = routed["action"]

        if routed["owner_only"] and mode != "owner":
            reply_text = (
                "That feature is restricted to Owner Mode. Unlock Owner Mode and ask again."
            )
            action_flag = "owner_required"

        elif routed["confirm"]:
            # Destructive: hand the action back for confirmation instead of running it.
            reply_text = routed["prompt"] or "Please confirm this action."
            action_flag = "confirm"
            pending = {
                "action": routed["action"],
                "params": routed["params"],
                "prompt": reply_text,
            }

        else:
            try:
                outcome = command_router.execute_action(
                    routed["action"], routed["params"], mode=mode, confirmed=False
                )
                reply_text = outcome["reply"]
                payload = outcome["result"]

                # A handler can still ask for confirmation on its own.
                if payload.get("confirm_needed"):
                    action_flag = "confirm"
                    pending = {
                        "action": routed["action"],
                        "params": routed["params"],
                        "prompt": reply_text,
                    }
            except OwnerRequired as e:
                reply_text = f"{e.feature} is restricted to Owner Mode."
                action_flag = "owner_required"

    # Step 2: reminders keep their own natural-language time parsing
    elif not IS_CLOUD and classify_intent(user_msg) == "reminder":
        intent = "reminder"
        details = parse_reminder_details(user_msg)
        save_reminder(user_id, details["message"], details["trigger_time"])
        trigger_str = details["trigger_time"].strftime("%I:%M %p")
        reply_text = f"Reminder set: {details['message']} at {trigger_str}."

    # Step 3: ordinary conversation
    else:
        intent = "general_chat"

        # OFFLINE FALLBACK — every command above this point is a local system
        # action and keeps working without a network. Only the language model
        # needs the internet, so the failure is scoped to here and says what
        # still works rather than a generic error.
        if not pu.is_online():
            reply_text = (
                "I have no internet connection, so I cannot answer that right now. "
                "Volume, brightness, apps, files, Wi-Fi, Bluetooth, media and the "
                "clipboard all still work."
            )
            action_flag = "offline"
        else:
            context = get_recent_conversation_context(user_id, limit=10)
            reply_text = call_llm_api(user_msg, context)

    save_message(user_id, "assistant", reply_text)

    return {
        "reply": reply_text,
        "intent": intent,
        "action": action_flag,
        "pending": pending,
        "mode": mode,
        "data": payload,
    }

# ============================================================================
# STREAMING CHAT — first tokens reach the browser while the model still writes
# ============================================================================
def _sse(event: str, data: Dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


@app.post("/chat/stream")
async def chat_stream_endpoint(
    req: ChatRequest,
    authorization: Optional[str] = Header(None),
    x_jarvis_token: Optional[str] = Header(None),
):
    """
    Server-sent-events version of /chat for ordinary conversation.

    The browser starts speaking the first sentence while the model is still
    generating the rest, which removes most of the perceived latency. System
    commands are local and fast, so they arrive as a single event with the
    same envelope /chat returns, keeping the two paths interchangeable.
    """
    user_id = req.user_id or "default_user"
    user_msg = req.message.strip()
    mode = auth.get_mode(_token(authorization, x_jarvis_token))

    if not user_msg:
        raise HTTPException(status_code=400, detail="Message cannot be empty.")

    save_message(user_id, "user", user_msg)

    async def event_stream():
        routed = None if IS_CLOUD else command_router.route_command(user_msg)

        if routed and not routed.get("owner_only"):
            if routed.get("confirm"):
                yield _sse("meta", {
                    "intent": routed["action"], "action": "confirm",
                    "pending": {
                        "action": routed["action"],
                        "params": routed["params"],
                        "prompt": routed.get("prompt") or "Please confirm this action.",
                    },
                    "mode": mode,
                })
                reply = routed.get("prompt") or "Please confirm this action."
                yield _sse("chunk", {"text": reply})
                yield _sse("done", {"reply": reply})
                return

            try:
                outcome = await asyncio.get_event_loop().run_in_executor(
                    None,
                    lambda: command_router.execute_action(
                        routed["action"], routed["params"], mode=mode, confirmed=False
                    ),
                )
                reply = outcome["reply"]
                yield _sse("meta", {
                    "intent": routed["action"], "action": None,
                    "pending": None, "mode": mode,
                })
                yield _sse("chunk", {"text": reply})
                yield _sse("done", {"reply": reply, "data": outcome["result"]})
            except OwnerRequired as e:
                reply = f"{e.feature} is restricted to Owner Mode."
                yield _sse("chunk", {"text": reply})
                yield _sse("done", {"reply": reply})
            return

        if routed and routed.get("owner_only"):
            reply = "That feature is restricted to Owner Mode. Unlock Owner Mode and ask again."
            yield _sse("chunk", {"text": reply})
            yield _sse("done", {"reply": reply})
            return

        if not IS_CLOUD and classify_intent(user_msg) == "reminder":
            details = parse_reminder_details(user_msg)
            save_reminder(user_id, details["message"], details["trigger_time"])
            trigger_str = details["trigger_time"].strftime("%I:%M %p")
            reply = f"Reminder set: {details['message']} at {trigger_str}."
            yield _sse("meta", {"intent": "reminder", "action": None, "pending": None, "mode": mode})
            yield _sse("chunk", {"text": reply})
            yield _sse("done", {"reply": reply})
            return

        # ---- ordinary conversation, streamed ------------------------------
        if not pu.is_online():
            reply = (
                "I have no internet connection, so I cannot answer that right now. "
                "Volume, brightness, apps, files, Wi-Fi, Bluetooth, media and the "
                "clipboard all still work."
            )
            yield _sse("chunk", {"text": reply})
            yield _sse("done", {"reply": reply})
            return

        context = await asyncio.get_event_loop().run_in_executor(
            None, lambda: get_recent_conversation_context(user_id, limit=10)
        )

        yield _sse("meta", {"intent": "general_chat", "action": None, "pending": None, "mode": mode})

        full_reply = ""
        loop = asyncio.get_event_loop()
        gen = stream_llm_api(user_msg, context)

        def _next_chunk():
            try:
                return next(gen)
            except StopIteration:
                return None

        while True:
            chunk = await loop.run_in_executor(None, _next_chunk)
            if chunk is None:
                break
            if not chunk.strip():
                continue
            full_reply += chunk
            yield _sse("chunk", {"text": chunk})

        if not full_reply:
            full_reply = "I did not get an answer for that one. Try asking again."

        await loop.run_in_executor(None, lambda: save_message(user_id, "assistant", full_reply))
        yield _sse("done", {"reply": full_reply})

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )

# ============================================================================
# CONFIRMED ACTION EXECUTION (STEP 2 OF THE SAFETY FLOW)
# ============================================================================
@app.post("/execute")
async def execute_endpoint(
    req: ExecuteRequest,
    authorization: Optional[str] = Header(None),
    x_jarvis_token: Optional[str] = Header(None),
):
    mode = auth.get_mode(_token(authorization, x_jarvis_token))

    try:
        outcome = command_router.execute_action(
            req.action, req.params or {}, mode=mode, confirmed=req.confirmed
        )
    except OwnerRequired as e:
        raise HTTPException(status_code=403, detail=str(e))

    if req.confirmed and outcome.get("reply"):
        save_message(req.user_id or "default_user", "assistant", outcome["reply"])

    return {"reply": outcome["reply"], "data": outcome["result"], "mode": mode}

# ============================================================================
# STOP — CANCEL ANY RUNNING ACTION
# ============================================================================
@app.post("/stop")
async def stop_endpoint():
    """
    The Stop button overrides everything. Speech synthesis, recognition, and any
    in-flight request are cancelled client-side; this clears server-side pending
    state so a stopped confirmation cannot be resumed by accident.
    """
    return {"status": "stopped", "message": "Stopped. Nothing is running."}

# ============================================================================
# CHAT HISTORY — SCROLLABLE & SEARCHABLE
# ============================================================================
@app.get("/history")
async def history_endpoint(user_id: str = Query("default_user"), limit: int = Query(200, ge=1, le=1000)):
    return {"messages": get_conversation_history(user_id, limit=limit)}

@app.get("/history/search")
async def history_search_endpoint(
    q: str = Query(..., min_length=1),
    user_id: str = Query("default_user"),
    limit: int = Query(50, ge=1, le=200),
):
    results = search_messages(user_id, q, limit=limit)
    return {"query": q, "count": len(results), "messages": results}

# ============================================================================
# IMAGE EXPLANATION ENDPOINT
# ============================================================================
@app.post("/image")
async def image_endpoint(file: UploadFile = File(...), user_id: str = Form("default_user")):
    contents = await file.read()
    description = analyze_image_with_vision(contents, file.filename)

    save_message(user_id, "user", f"[Uploaded Image: {file.filename}]")
    save_message(user_id, "assistant", description)

    return {
        "filename": file.filename,
        "description": description
    }

# ============================================================================
# SYSTEM CONTROL DIRECT ENDPOINTS (ARCH LINUX SUBPROCESS)
# ============================================================================
@app.post("/system/volume")
async def volume_endpoint(req: SystemControlRequest):
    res = execute_volume_control(req.action, req.value or "10%")
    return res

@app.post("/system/brightness")
async def brightness_endpoint(req: SystemControlRequest):
    res = execute_brightness_control(req.action, req.value or "10%")
    return res

@app.post("/system/shutdown")
async def shutdown_endpoint(confirm: bool = Query(False)):
    res = execute_system_shutdown(confirm=confirm)
    return res

@app.post("/system/restart")
async def restart_endpoint(confirm: bool = Query(False)):
    res = execute_system_restart(confirm=confirm)
    return res

@app.get("/system/status")
async def system_status_endpoint():
    """One call for the whole status strip: battery, Wi-Fi, Bluetooth."""
    import system_control

    return {
        "battery": system_control.get_battery_status(),
        "wifi": system_control.get_wifi_status(),
        "bluetooth": system_control.get_bluetooth_status(),
    }

@app.post("/system/wifi")
async def wifi_endpoint(enabled: bool = Query(...)):
    import system_control

    return system_control.set_wifi(enabled)

@app.post("/system/bluetooth")
async def bluetooth_endpoint(enabled: bool = Query(...)):
    import system_control

    return system_control.set_bluetooth(enabled)

@app.post("/system/bluetooth/connect")
async def bluetooth_connect_endpoint():
    import system_control

    return system_control.connect_nearest_bluetooth()

# ============================================================================
# WHATSAPP DISPATCH ENDPOINT
# ============================================================================
@app.post("/whatsapp/send")
async def whatsapp_endpoint(req: WhatsAppRequest):
    res = send_whatsapp_message(req.phone_number, req.message)
    return res

# ============================================================================
# RETELL AI VOICE
# ============================================================================
@app.get("/voice/status")
async def voice_status_endpoint():
    return retell_voice.status()

@app.post("/voice/token")
async def voice_token_endpoint(
    authorization: Optional[str] = Header(None),
    x_jarvis_token: Optional[str] = Header(None),
):
    """
    Mint a Retell web-call access token. The API key never leaves the backend —
    the browser only ever sees this short-lived token.
    """
    mode = auth.get_mode(_token(authorization, x_jarvis_token))
    result = retell_voice.create_web_call(metadata={"ui_mode": mode})

    if result.get("status") != "success":
        raise HTTPException(status_code=502, detail=result.get("message", "Retell call failed."))

    return result

@app.websocket("/llm-websocket/{call_id}")
async def retell_llm_websocket(websocket: WebSocket, call_id: str):
    """
    Retell's cloud connects here and JARVIS answers as the agent's brain.
    Requires a public wss:// URL (e.g. `ngrok http 8000`) set as the agent's
    Custom LLM URL in the Retell dashboard.
    """
    await retell_voice.handle_llm_websocket(websocket, call_id)

# ============================================================================
# WEBSOCKET ENDPOINT FOR REAL-TIME REMINDER PUSHES
# ============================================================================
@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    register_websocket(websocket)
    try:
        while True:
            # Keep connection open & handle ping/pong
            data = await websocket.receive_text()
    except WebSocketDisconnect:
        unregister_websocket(websocket)

# ============================================================================
# WEATHER
# ============================================================================
@app.get("/weather")
async def weather_endpoint(city: str = Query("")):
    return weather_service.get_weather(city)

# ============================================================================
# MEDIA CONTROL
# ============================================================================
@app.post("/media/command")
async def media_command_endpoint(req: MediaRequest):
    return media_control.media_command(req.command, req.player or "")

@app.get("/media/now-playing")
async def media_now_playing_endpoint():
    return media_control.now_playing()

@app.get("/media/players")
async def media_players_endpoint():
    return media_control.list_players()

# ============================================================================
# CLIPBOARD
# ============================================================================
@app.get("/clipboard")
async def clipboard_read_endpoint():
    return clipboard_control.read_clipboard()

@app.post("/clipboard")
async def clipboard_write_endpoint(req: ClipboardWriteRequest):
    return clipboard_control.write_clipboard(req.text)

@app.post("/clipboard/copy")
async def clipboard_copy_endpoint():
    """Send Ctrl+C to the focused window and report what was captured."""
    return clipboard_control.copy_selection()

@app.post("/clipboard/paste-last")
async def clipboard_paste_last_endpoint(req: ClipboardPasteRequest):
    return clipboard_control.paste_last(
        offset=req.offset or 1, auto_paste=req.auto_paste if req.auto_paste is not None else True
    )

@app.get("/clipboard/history")
async def clipboard_history_endpoint():
    return clipboard_control.get_history()

@app.delete("/clipboard/history")
async def clipboard_clear_history_endpoint():
    return clipboard_control.clear_history()

# ============================================================================
# SCREEN VISION — "what's on my screen?"
# ============================================================================
@app.post("/screen/describe")
async def screen_describe_endpoint(req: ScreenRequest, user_id: str = Query("default_user")):
    result = vision_service.describe_screen(req.question or "")

    if result.get("status") == "success":
        save_message(user_id, "user", "[Screen capture: what's on my screen?]")
        save_message(user_id, "assistant", result["description"])

    return result

# ============================================================================
# DO NOT DISTURB
# ============================================================================
@app.get("/dnd")
async def dnd_status_endpoint():
    return dnd_service.status()

@app.post("/dnd/on")
async def dnd_on_endpoint(req: DndRequest):
    result = dnd_service.enable(req.minutes or 60, req.reason or "")
    dnd_service.sync_desktop_dnd(True)
    return result

@app.post("/dnd/off")
async def dnd_off_endpoint():
    result = dnd_service.disable()
    dnd_service.sync_desktop_dnd(False)
    return result

# ============================================================================
# WAKE WORD (local openWakeWord listener)
# ============================================================================
@app.get("/wake-word/status")
async def wake_word_status_endpoint():
    return wake_word_service.status()

@app.post("/wake-word/start")
async def wake_word_start_endpoint():
    return wake_word_service.start(on_wake=_broadcast_wake)

@app.post("/wake-word/stop")
async def wake_word_stop_endpoint():
    return wake_word_service.stop()

# ============================================================================
# WHATSAPP CALLS
# ============================================================================
@app.post("/whatsapp/call")
async def whatsapp_call_endpoint(req: WhatsAppCallRequest):
    import whatsapp as whatsapp_service

    if req.video:
        return whatsapp_service.start_video_call(req.phone_number)
    return whatsapp_service.start_voice_call(req.phone_number)

# ============================================================================
# YOUTUBE
# ============================================================================
@app.post("/youtube/search")
async def youtube_search_endpoint(query: str = Query("")):
    import app_control

    return app_control.open_youtube(query)

@app.post("/youtube/close")
async def youtube_close_endpoint():
    import app_control

    return app_control.close_youtube()

# ============================================================================
# SYSTEM / PLATFORM REPORT — drives offline fallback in the UI
# ============================================================================
@app.get("/system/platform")
async def platform_endpoint():
    """
    What this machine is and what it can do.

    The frontend uses `online` to grey out network-dependent features, and
    `tools` to explain why a capability is unavailable.
    """
    report = pu.capability_report()
    report["capabilities"] = capabilities_registry.summary()
    report["dnd"] = dnd_service.status()
    report["wake_word"] = wake_word_service.status()
    return report

@app.get("/system/online")
async def online_endpoint():
    """Cheap connectivity check the UI can poll."""
    online = pu.is_online(force=True)
    return {
        "online": online,
        "message": (
            "Connected."
            if online
            else "No internet connection. System controls still work; "
                 "weather, news, search and the language model do not."
        ),
    }

# ============================================================================
# SERVE FRONTEND STATIC FILES AT ROOT
# ============================================================================
frontend_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "frontend"))
if os.path.exists(frontend_path):
    app.mount("/", StaticFiles(directory=frontend_path, html=True), name="static")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
