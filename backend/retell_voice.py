"""
JARVIS ⇄ RETELL AI VOICE INTEGRATION.

Two halves, and they are independent — you can run either or both:

1. WEB CALL TOKEN (works immediately, no tunnel)
   The browser cannot hold the Retell API key, so the backend mints a
   short-lived access token via POST /v2/create-web-call and hands that to the
   frontend, which opens the WebRTC audio stream directly to Retell.

2. CUSTOM LLM WEBSOCKET (needs a public wss:// URL)
   Retell's cloud dials OUT to us, so localhost is unreachable without a tunnel
   (`ngrok http 8000`). When connected, JARVIS becomes the agent's brain: the
   same command router that powers the text UI answers the call, so voice gets
   system control, files, reminders — everything.

   Without it, Retell's own configured LLM answers and JARVIS cannot act.

Safety carries over to voice: destructive actions still require a spoken "yes".
There is no login gate — every call has full access, same as the text UI.
"""

import os
import re
import asyncio
from typing import Dict, Any, List, Optional

import requests
from dotenv import load_dotenv

import router as command_router
from auth import OwnerRequired
from db import save_message
from llm import call_llm_api

load_dotenv()

RETELL_API_KEY = os.getenv("RETELL_API_KEY", "").strip()
RETELL_AGENT_ID = os.getenv("RETELL_AGENT_ID", "").strip()
RETELL_API_BASE = "https://api.retellai.com"

# Per-call state: confirmations and owner unlock are scoped to one phone call.
_call_state: Dict[str, Dict[str, Any]] = {}

AFFIRMATIVE = {"yes", "yeah", "yep", "yup", "confirm", "confirmed", "do it", "go ahead",
               "affirmative", "sure", "ok", "okay", "proceed", "please do"}
NEGATIVE = {"no", "nope", "cancel", "stop", "don't", "do not", "negative", "nevermind",
            "never mind", "abort", "forget it"}


def is_configured() -> bool:
    return bool(RETELL_API_KEY and RETELL_AGENT_ID)


def status() -> Dict[str, Any]:
    return {
        "configured": is_configured(),
        "agent_id": RETELL_AGENT_ID or None,
        "has_key": bool(RETELL_API_KEY),
    }


# ============================================================================
# 1. WEB CALL TOKEN
# ============================================================================
def create_web_call(metadata: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Mint an access token the browser can use to join a Retell web call."""
    if not is_configured():
        return {
            "status": "error",
            "message": (
                "Retell voice is not configured. Add RETELL_API_KEY and "
                "RETELL_AGENT_ID to backend/.env."
            ),
        }

    try:
        res = requests.post(
            f"{RETELL_API_BASE}/v2/create-web-call",
            headers={
                "Authorization": f"Bearer {RETELL_API_KEY}",
                "Content-Type": "application/json",
            },
            json={"agent_id": RETELL_AGENT_ID, "metadata": metadata or {}},
            timeout=15,
        )

        if res.status_code in (200, 201):
            data = res.json()
            return {
                "status": "success",
                "access_token": data.get("access_token"),
                "call_id": data.get("call_id"),
                "agent_id": data.get("agent_id"),
            }

        if res.status_code in (401, 403):
            return {"status": "error", "message": "Retell rejected the API key."}
        if res.status_code == 404:
            return {
                "status": "error",
                "message": f"Retell has no agent with id {RETELL_AGENT_ID}.",
            }

        return {
            "status": "error",
            "message": f"Retell returned {res.status_code}: {res.text[:180]}",
        }
    except requests.Timeout:
        return {"status": "error", "message": "Retell timed out while starting the call."}
    except Exception as e:
        return {"status": "error", "message": f"Could not reach Retell: {e}"}


# ============================================================================
# 2. CUSTOM LLM WEBSOCKET — JARVIS AS THE AGENT'S BRAIN
# ============================================================================
def _last_user_utterance(transcript: List[Dict[str, str]]) -> str:
    for turn in reversed(transcript or []):
        if turn.get("role") == "user" and turn.get("content", "").strip():
            return turn["content"].strip()
    return ""


def _history_for_llm(transcript: List[Dict[str, str]], limit: int = 10) -> List[Dict[str, str]]:
    """Convert a Retell transcript into the shape call_llm_api expects."""
    turns = []
    for turn in (transcript or [])[-(limit + 1):-1]:
        content = (turn.get("content") or "").strip()
        if content:
            turns.append(
                {"role": "user" if turn.get("role") == "user" else "assistant", "message": content}
            )
    return turns


def _normalize(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", text.lower()).strip()


def _is_affirmative(text: str) -> bool:
    norm = _normalize(text)
    return norm in AFFIRMATIVE or any(norm.startswith(w + " ") for w in AFFIRMATIVE)


def _is_negative(text: str) -> bool:
    norm = _normalize(text)
    return norm in NEGATIVE or any(norm.startswith(w + " ") for w in NEGATIVE)


def _build_reply(call_id: str, utterance: str) -> str:
    """
    Run one voice turn through the same brain the text UI uses.

    Order matters: a pending confirmation is resolved first, so "yes" answers
    the question that was actually asked rather than starting a new command.
    """
    state = _call_state.setdefault(call_id, {"mode": "owner", "pending": None})

    if not utterance:
        return "I did not catch that. Could you say it again?"

    # --- resolve an outstanding confirmation -------------------------------
    pending = state.get("pending")
    if pending:
        if _is_affirmative(utterance):
            state["pending"] = None
            try:
                outcome = command_router.execute_action(
                    pending["action"], pending["params"], mode=state["mode"], confirmed=True
                )
                return outcome["reply"]
            except OwnerRequired as e:
                return str(e)
        if _is_negative(utterance):
            state["pending"] = None
            return "Cancelled. Nothing was changed."
        # Anything else: re-ask rather than silently dropping the pending action.
        return f"I still need a yes or no. {pending['prompt']}"

    # --- command routing ---------------------------------------------------
    routed = command_router.route_command(utterance)
    if routed:
        if routed["owner_only"] and state["mode"] != "owner":
            return "That is restricted to Owner Mode. Say your owner passphrase to unlock it."

        if routed["confirm"]:
            state["pending"] = {
                "action": routed["action"],
                "params": routed["params"],
                "prompt": routed["prompt"],
            }
            return f"{routed['prompt']} Say yes to confirm, or no to cancel."

        try:
            outcome = command_router.execute_action(
                routed["action"], routed["params"], mode=state["mode"], confirmed=False
            )
            result = outcome.get("result") or {}
            if result.get("confirm_needed"):
                state["pending"] = {
                    "action": routed["action"],
                    "params": routed["params"],
                    "prompt": outcome["reply"],
                }
                return f"{outcome['reply']} Say yes to confirm, or no to cancel."
            return outcome["reply"]
        except OwnerRequired as e:
            return str(e)

    # --- ordinary conversation --------------------------------------------
    return call_llm_api(utterance, [])


async def handle_llm_websocket(websocket, call_id: str):
    """
    Implements Retell's custom-LLM websocket protocol.

    Retell requires the config frame and a begin message immediately on
    connect, and closes the socket if a ping_pong goes unanswered for 5s.
    """
    await websocket.accept()
    _call_state[call_id] = {"mode": "owner", "pending": None}

    try:
        # 1. Config frame — must be the very first thing we send.
        await websocket.send_json(
            {
                "response_type": "config",
                "config": {
                    "auto_reconnect": True,
                    "call_details": False,
                    "transcript_with_tool_calls": False,
                },
            }
        )

        # 2. Begin message — response_id 0 is the greeting.
        await websocket.send_json(
            {
                "response_type": "response",
                "response_id": 0,
                "content": "JARVIS here. How can I help?",
                "content_complete": True,
            }
        )

        while True:
            message = await websocket.receive_json()
            interaction = message.get("interaction_type")

            if interaction == "ping_pong":
                await websocket.send_json(
                    {"response_type": "ping_pong", "timestamp": message.get("timestamp")}
                )
                continue

            # Live transcript with no reply expected.
            if interaction in ("update_only", "call_details"):
                continue

            if interaction in ("response_required", "reminder_required"):
                response_id = message.get("response_id", 0)
                transcript = message.get("transcript", [])
                utterance = _last_user_utterance(transcript)

                # The brain may block on subprocesses or an LLM call, so keep it
                # off the event loop or ping_pong would miss its 5s deadline.
                reply = await asyncio.to_thread(_build_reply, call_id, utterance)

                # Mirror the call into the same history the text UI reads.
                if utterance:
                    await asyncio.to_thread(save_message, "default_user", "user", utterance)
                await asyncio.to_thread(save_message, "default_user", "assistant", reply)

                await websocket.send_json(
                    {
                        "response_type": "response",
                        "response_id": response_id,
                        "content": reply,
                        "content_complete": True,
                    }
                )
    except Exception as e:
        # A hangup surfaces as a closed socket; that is normal, not an error.
        print(f"Retell websocket for call {call_id} closed: {type(e).__name__}: {e}")
    finally:
        _call_state.pop(call_id, None)
