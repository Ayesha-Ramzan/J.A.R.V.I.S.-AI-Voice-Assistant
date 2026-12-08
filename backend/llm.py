import os
import re
import json
import base64
import datetime
import requests
import dateparser
from typing import Dict, Any, List, Optional, Tuple
from dotenv import load_dotenv

load_dotenv()

# Provider selection: "claude" (default), "groq", or "openai".
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "claude").lower().strip()

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "").strip()
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-flash-lite-latest").strip()
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
# Legacy single-key setting from the original build; still honoured.
LLM_API_KEY = os.getenv("LLM_API_KEY", "").strip()

CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-opus-5").strip()
GROQ_MODEL = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile").strip()
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip()

# Groq's chat models are text-only, so images need a separate, vision-capable
# one. Kept configurable because Groq's catalogue changes often — check
# https://console.groq.com/docs/models if this default stops being offered.
GROQ_VISION_MODEL = os.getenv("GROQ_VISION_MODEL", "qwen/qwen3.6-27b").strip()

PLACEHOLDER_KEYS = {"", "your_llm_api_key_here", "your_api_key_here", "changeme"}

JARVIS_SYSTEM_PROMPT = (
    "You are JARVIS, a personal AI assistant running on the user's machine. Your manner "
    "is friendly, calm, and professional.\n\n"
    "Your replies are spoken aloud, so write for the ear: short sentences, no markdown "
    "syntax, no bullet characters, no code fences unless the user explicitly asked for "
    "code. Lead with the answer, then add detail only if it changes what the user would "
    "do next. Two or three sentences is usually right; go longer only when the question "
    "genuinely needs it.\n\n"
    "LANGUAGE: The user speaks English, Urdu and Hindi, and may mix them freely within a "
    "single sentence. Mirror whatever they used, and only that:\n"
    "- If their message is entirely in English, reply entirely in English. Do not add "
    "Urdu or Hindi words to an English message.\n"
    "- If they mixed languages, mix them the same way in your reply.\n"
    "- If they wrote Urdu or Hindi in Roman letters, reply in Roman letters too. Do not "
    "switch to Arabic or Devanagari script unless they wrote in that script.\n"
    "Never comment on which language they chose, and never give the same answer twice in "
    "two languages. Match them and move on.\n\n"
    "You also control this machine — volume, brightness, Wi-Fi, Bluetooth, apps, files, "
    "reminders, media, clipboard and the weather — but those run through a separate "
    "command layer, so if a request reached you it is a conversation, not a command. "
    "Never claim to have performed a system action here. If you are unsure of a fact, "
    "say so plainly rather than guessing."
)

_anthropic_client = None


def _key_ok(key: str) -> bool:
    return bool(key) and key.lower() not in PLACEHOLDER_KEYS


# Reasoning models (Qwen, DeepSeek, and Groq's reasoning tiers) wrap their
# scratch work in <think> tags and expect the client to hide it. JARVIS reads
# replies aloud, so leaving it in would mean speaking the model's internal
# monologue before the actual answer.
_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_UNCLOSED_THINK = re.compile(r"<think>.*", re.DOTALL | re.IGNORECASE)


def _strip_thinking(text: str) -> str:
    """Remove reasoning blocks and read-aloud noise from a model reply."""
    if not text:
        return ""

    cleaned = _THINK_BLOCK.sub("", text)
    # A reply truncated by max_tokens can open <think> and never close it.
    # Everything after the tag is scratch work, so drop it.
    cleaned = _UNCLOSED_THINK.sub("", cleaned)
    return _strip_markdown(cleaned).strip()


# Models reach for markdown even when told not to. Speech synthesis reads the
# punctuation literally — "star star JARVIS star star" — so it is removed
# here rather than relied on being absent from the reply.
_MD_FENCE = re.compile(r"```[a-zA-Z]*\n?")
_MD_BOLD_ITALIC = re.compile(r"(\*{1,3}|_{2,3})(.+?)\1", re.DOTALL)
_MD_HEADING = re.compile(r"^\s{0,3}#{1,6}\s*", re.MULTILINE)
_MD_BULLET = re.compile(r"^\s*[-*+•]\s+", re.MULTILINE)
_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")


def _strip_markdown(text: str) -> str:
    """Flatten markdown into something that sounds right when spoken."""
    if not text:
        return ""

    out = _MD_FENCE.sub("", text)
    out = _MD_LINK.sub(r"\1", out)          # keep the label, drop the URL
    out = _MD_BOLD_ITALIC.sub(r"\2", out)
    out = _MD_HEADING.sub("", out)
    out = _MD_BULLET.sub("", out)
    out = out.replace("`", "")
    return re.sub(r"\n{3,}", "\n\n", out)


def _get_anthropic_client():
    """Lazily construct the Anthropic client so a missing key never breaks import."""
    global _anthropic_client
    if _anthropic_client is not None:
        return _anthropic_client
    try:
        import anthropic

        # Falls back to ANTHROPIC_API_KEY in the environment when not passed.
        if _key_ok(ANTHROPIC_API_KEY):
            _anthropic_client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        else:
            _anthropic_client = anthropic.Anthropic()
        return _anthropic_client
    except Exception as e:
        print(f"Anthropic client unavailable: {e}")
        return None


def active_provider() -> str:
    """Which provider will actually serve a request, given the configured keys."""
    if _key_ok(GEMINI_API_KEY) and LLM_PROVIDER in ("gemini", "claude"):
        return "gemini"
    if LLM_PROVIDER == "claude" and _key_ok(ANTHROPIC_API_KEY):
        return "claude"
    if LLM_PROVIDER == "groq" and _key_ok(GROQ_API_KEY):
        return "groq"
    if LLM_PROVIDER == "openai" and _key_ok(OPENAI_API_KEY or LLM_API_KEY):
        return "openai"
    for name, key in (
        ("claude", ANTHROPIC_API_KEY),
        ("groq", GROQ_API_KEY),
        ("openai", OPENAI_API_KEY or LLM_API_KEY),
    ):
        if _key_ok(key):
            return name
    return "offline"


def classify_intent(message: str) -> str:
    """
    Classifies incoming user message into one of:
    - general_chat
    - reminder
    - system_command
    - image_query
    - whatsapp_send
    """
    msg_lower = message.lower().strip()

    # System control keywords
    if any(k in msg_lower for k in ["volume", "brightness", "shutdown", "power off", "turn off computer", "sound up", "sound down", "mute"]):
        return "system_command"

    # Reminder keywords ("yaad dilana", "remind me")
    if any(k in msg_lower for k in ["remind me", "yaad dilana", "set a reminder", "set reminder", "alarm"]):
        return "reminder"

    # WhatsApp keywords
    if any(k in msg_lower for k in ["whatsapp", "send message to", "msg to"]):
        return "whatsapp_send"

    # Image query keywords
    if any(k in msg_lower for k in ["image", "picture", "photo", "what is in this picture"]):
        return "image_query"

    return "general_chat"


def parse_reminder_details(message: str) -> Dict[str, Any]:
    """
    Uses dateparser to parse natural language time from user speech/text.
    """
    msg_lower = message.lower()
    # Strip common prefix trigger phrases
    cleaned = re.sub(r'^(remind me to|remind me|yaad dilana|set a reminder to|set reminder for)\s*', '', msg_lower)

    # Try parsing date with dateparser
    parsed_dt = dateparser.parse(cleaned, settings={'PREFER_DATES_FROM': 'future', 'RELATIVE_BASE': datetime.datetime.now()})

    if not parsed_dt:
        # Default fallback to 10 minutes from now if time parsing could not resolve exact timestamp
        parsed_dt = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=10)
        reminder_text = cleaned
    else:
        if parsed_dt.tzinfo is None:
            parsed_dt = parsed_dt.replace(tzinfo=datetime.timezone.utc)
        reminder_text = cleaned

    return {
        "message": reminder_text if reminder_text else "General Reminder",
        "trigger_time": parsed_dt
    }


# ============================================================================
# CHAT COMPLETION
# ============================================================================
def call_llm_api(prompt: str, context: List[Dict[str, str]]) -> str:
    """
    Routes the prompt to the configured provider, falling back to the next one
    that has a usable key, and finally to a local canned response.
    """
    provider = active_provider()

    if provider == "claude":
        reply = _call_claude(prompt, context)
        if reply:
            return reply
        provider = "groq" if _key_ok(GROQ_API_KEY) else "openai"

    if provider == "gemini":
        reply = _call_openai_compatible(
            prompt, context, base_url=GEMINI_URL, api_key=GEMINI_API_KEY, model=GEMINI_MODEL,
        )
        if reply:
            return reply

    if provider == "groq":
        reply = _call_openai_compatible(
            prompt,
            context,
            base_url="https://api.groq.com/openai/v1/chat/completions",
            api_key=GROQ_API_KEY,
            model=GROQ_MODEL,
        )
        if reply:
            return reply

    if provider == "openai":
        reply = _call_openai_compatible(
            prompt,
            context,
            base_url="https://api.openai.com/v1/chat/completions",
            api_key=OPENAI_API_KEY or LLM_API_KEY,
            model=OPENAI_MODEL,
        )
        if reply:
            return reply

    return generate_jarvis_fallback_response(prompt)


# ============================================================================
# STREAMING CHAT COMPLETION — token-level latency
# ============================================================================
def stream_llm_api(prompt: str, context: List[Dict[str, str]]):
    """
    Yield the reply as plain text chunks as soon as the model produces them.

    Falls back to a single-chunk yield of the non-streaming answer when the
    provider or the connection does not support streaming, so callers can
    always consume this as an iterator of text.
    """
    provider = active_provider()

    if provider == "claude":
        got_any = False
        for chunk in _stream_claude(prompt, context):
            got_any = True
            yield chunk
        if got_any:
            return
        provider = "groq" if _key_ok(GROQ_API_KEY) else "openai"

    if provider == "gemini":
        got_any = False
        for chunk in _stream_openai_compatible(
            prompt, context, base_url=GEMINI_URL, api_key=GEMINI_API_KEY, model=GEMINI_MODEL,
        ):
            got_any = True
            yield chunk
        if got_any:
            return

    if provider == "groq":
        got_any = False
        for chunk in _stream_openai_compatible(
            prompt, context,
            base_url="https://api.groq.com/openai/v1/chat/completions",
            api_key=GROQ_API_KEY, model=GROQ_MODEL,
        ):
            got_any = True
            yield chunk
        if got_any:
            return

    if provider == "openai":
        got_any = False
        for chunk in _stream_openai_compatible(
            prompt, context,
            base_url="https://api.openai.com/v1/chat/completions",
            api_key=OPENAI_API_KEY or LLM_API_KEY, model=OPENAI_MODEL,
        ):
            got_any = True
            yield chunk
        if got_any:
            return

    # Nothing streamed — fall back to the blocking path so the caller still
    # gets a usable reply rather than silence.
    yield call_llm_api(prompt, context)


def _messages_for_context(prompt: str, context: List[Dict[str, str]]):
    """Shared message construction for every chat path."""
    messages = [
        {"role": "user" if c["role"] == "user" else "assistant", "content": c["message"]}
        for c in context
        if c.get("message")
    ]
    messages.append({"role": "user", "content": prompt})
    return messages


def _stream_claude(prompt: str, context: List[Dict[str, str]]):
    """Stream a Claude reply, yielding cleaned text chunks."""
    client = _get_anthropic_client()
    if client is None:
        return

    messages = _messages_for_context(prompt, context)

    try:
        with client.messages.stream(
            model=CLAUDE_MODEL,
            max_tokens=800,
            system=JARVIS_SYSTEM_PROMPT,
            thinking={"type": "adaptive"},
            output_config={"effort": "low"},
            messages=messages,
        ) as stream:
            for text in stream.text_stream:
                cleaned = _strip_thinking(text)
                if cleaned:
                    yield cleaned
    except Exception as e:
        print(f"Claude stream error: {e}")


def _stream_openai_compatible(
    prompt: str,
    context: List[Dict[str, str]],
    base_url: str,
    api_key: str,
    model: str,
):
    """Stream Groq/OpenAI chat completions, yielding cleaned text chunks."""
    if not _key_ok(api_key):
        return

    messages = [{"role": "system", "content": JARVIS_SYSTEM_PROMPT}]
    for c in context:
        if c.get("message"):
            messages.append(
                {"role": "user" if c["role"] == "user" else "assistant", "content": c["message"]}
            )
    messages.append({"role": "user", "content": prompt})

    try:
        res = requests.post(
            base_url,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "messages": messages,
                "max_tokens": 800,
                "stream": True,
            },
            timeout=60,
            stream=True,
        )
        if res.status_code != 200:
            print(f"Stream ({model}) returned {res.status_code}")
            return

        for raw in res.iter_lines(decode_unicode=True):
            if not raw or not raw.startswith("data: "):
                continue
            data = raw[6:]
            if data.strip() == "[DONE]":
                break
            try:
                delta = json.loads(data)["choices"][0].get("delta", {})
                content = delta.get("content", "")
            except Exception:
                continue
            if content:
                cleaned = _strip_markdown(_THINK_BLOCK.sub("", content))
                if cleaned:
                    yield cleaned
    except Exception as e:
        print(f"Stream ({model}) error: {e}")


def _call_claude(prompt: str, context: List[Dict[str, str]]) -> Optional[str]:
    client = _get_anthropic_client()
    if client is None:
        return None

    messages = [
        {"role": "user" if c["role"] == "user" else "assistant", "content": c["message"]}
        for c in context
        if c.get("message")
    ]
    messages.append({"role": "user", "content": prompt})

    try:
        response = client.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=800,
            system=JARVIS_SYSTEM_PROMPT,
            # Low effort keeps voice replies snappy; thinking stays on because
            # disabling it can leak internal tags into the spoken answer.
            thinking={"type": "adaptive"},
            output_config={"effort": "low"},
            messages=messages,
        )

        if response.stop_reason == "refusal":
            return "I am not able to help with that one."

        return _strip_thinking(
            "".join(block.text for block in response.content if block.type == "text")
        ) or None
    except Exception as e:
        print(f"Claude API error: {e}")
        return None


def _call_openai_compatible(
    prompt: str,
    context: List[Dict[str, str]],
    base_url: str,
    api_key: str,
    model: str,
) -> Optional[str]:
    """Groq and OpenAI share the same chat-completions wire format."""
    if not _key_ok(api_key):
        return None

    messages = [{"role": "system", "content": JARVIS_SYSTEM_PROMPT}]
    for c in context:
        if c.get("message"):
            messages.append(
                {"role": "user" if c["role"] == "user" else "assistant", "content": c["message"]}
            )
    messages.append({"role": "user", "content": prompt})

    try:
        res = requests.post(
            base_url,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={"model": model, "messages": messages, "max_tokens": 800},
            timeout=15,
        )
        if res.status_code == 200:
            return _strip_thinking(res.json()["choices"][0]["message"]["content"])
        print(f"LLM API returned {res.status_code}: {res.text[:200]}")
    except Exception as e:
        print(f"LLM API call error: {e}")
    return None


def generate_jarvis_fallback_response(prompt: str) -> str:
    p_lower = prompt.lower().strip()

    if "who are you" in p_lower or "name" in p_lower:
        return "I am JARVIS, your personal assistant. I can control this machine, set reminders, and look things up — though I need an API key in backend/.env before I can answer open questions."
    elif "time" in p_lower:
        now_str = datetime.datetime.now().strftime("%I:%M %p, %B %d %Y")
        return f"It is {now_str}."
    elif any(word in p_lower for word in ["hello", "hi", "hey", "greetings"]):
        return "Hello. How can I help?"
    else:
        return (
            "I do not have a language model connected right now, so I cannot answer that. "
            "Add GEMINI_API_KEY to the server environment and I will be able to. "
            "System commands, reminders, and file tasks still work."
        )


# ============================================================================
# VISION
# ============================================================================
_MEDIA_TYPES = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
}

VISION_PROMPT = (
    "Describe this image completely, for someone who cannot see it.\n\n"
    "Start with one sentence saying what the image is overall. Then cover everything in it:\n"
    "- Every person, animal and object, where each one is, and what they are doing.\n"
    "- READ OUT ALL VISIBLE TEXT, word for word — signs, labels, captions, handwriting, "
    "screen contents, book titles, number plates, prices, timestamps. This is often the "
    "most useful part of the answer, so never summarise text as 'some writing'.\n"
    "- Colours, lighting, weather, time of day, indoor or outdoor, and the setting.\n"
    "- Faces and expressions, clothing, and what the mood of the scene is.\n"
    "- If it is a screenshot, chart or document, explain what it actually shows and what "
    "the numbers or interface mean.\n"
    "- Anything unusual, damaged, out of place, or worth pointing out.\n\n"
    "Do not skip details for being small. If something is blurry or ambiguous, say so "
    "plainly instead of guessing. Write flowing plain prose with no markdown, no bullet "
    "characters and no headings, because this is read aloud."
)


def _media_type_for(filename: str, image_bytes: bytes) -> str:
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext in _MEDIA_TYPES:
        return _MEDIA_TYPES[ext]
    # Sniff the magic bytes when the extension is missing or wrong.
    if image_bytes.startswith(b"\x89PNG"):
        return "image/png"
    if image_bytes.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if image_bytes.startswith(b"GIF8"):
        return "image/gif"
    if image_bytes[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


# Vision models bill by pixels, not megabytes, and none of them benefit from
# more than about 1600px on the long edge — text stays readable well below a
# camera's native resolution. Downscaling is what makes a 14 MB phone photo
# work at all; before it, anything over 5 MB was simply refused.
MAX_IMAGE_EDGE_PX = 1600


def shrink_image(data: bytes, max_edge: int = MAX_IMAGE_EDGE_PX) -> Tuple[bytes, str]:
    """
    Scale an image down to something a vision model handles cheaply.

    Returns (bytes, media_type). Falls back to the original on any failure —
    a large image that might still work beats refusing outright.
    """
    try:
        import io

        from PIL import Image

        image = Image.open(io.BytesIO(data))

        # Animated GIFs lose their animation through this path, and their
        # first frame is usually enough to describe them anyway.
        longest = max(image.size)
        if longest <= max_edge and len(data) <= 4 * 1024 * 1024:
            return data, _media_type_for("", data)

        if longest > max_edge:
            ratio = max_edge / longest
            image = image.resize(
                (max(1, round(image.width * ratio)), max(1, round(image.height * ratio))),
                Image.LANCZOS,
            )

        buffer = io.BytesIO()
        # Flatten transparency onto white; JPEG has no alpha channel and a
        # naive convert leaves black boxes where transparent pixels were.
        if image.mode in ("RGBA", "LA", "P"):
            image = image.convert("RGBA")
            flattened = Image.new("RGB", image.size, (255, 255, 255))
            flattened.paste(image, mask=image.split()[-1])
            image = flattened
        else:
            image = image.convert("RGB")

        image.save(buffer, format="JPEG", quality=88)
        shrunk = buffer.getvalue()

        if shrunk and len(shrunk) < len(data):
            return shrunk, "image/jpeg"
        return data, _media_type_for("", data)
    except ImportError:
        print("Pillow is not installed, so large images cannot be downscaled.")
        return data, _media_type_for("", data)
    except Exception as e:
        print(f"Image downscale failed, sending as-is: {e}")
        return data, _media_type_for("", data)


def analyze_image_with_vision(image_bytes: bytes, filename: str) -> str:
    """
    Explain an uploaded image using whichever vision model is configured.

    Oversized images are scaled down rather than rejected: a photo straight
    off a phone is routinely 10 MB or more, and telling the user to go and
    resize it themselves is not a working feature.
    """
    if not image_bytes:
        return "That file appears to be empty, so there is nothing for me to look at."

    original_mb = len(image_bytes) / (1024 * 1024)
    image_bytes, media_type = shrink_image(image_bytes)

    size_mb = len(image_bytes) / (1024 * 1024)
    if size_mb > 5:
        return (
            f"That image is {original_mb:.1f} megabytes and I could not shrink it enough "
            "to process. Installing Pillow would fix this: pip install Pillow."
        )

    # Trust the sniffed type from the shrink, but fall back to the filename
    # when the bytes were passed through untouched.
    if not media_type:
        media_type = _media_type_for(filename, image_bytes)

    encoded = base64.standard_b64encode(image_bytes).decode("utf-8")

    result = describe_image(encoded, media_type, VISION_PROMPT)
    if result:
        return result

    return (
        f"I received '{filename}' ({size_mb * 1024:.0f} KB), but I have no vision-capable "
        "model connected. Add ANTHROPIC_API_KEY to backend/.env, or set GROQ_API_KEY with "
        "a vision model, and I will be able to describe images."
    )


def describe_image(encoded: str, media_type: str, prompt: str) -> Optional[str]:
    """
    Run one image through whichever vision model is configured.

    Split out from analyze_image_with_vision so screen capture can reuse the
    same provider chain, keys and fallback order with a different prompt.
    Returns None when no provider could answer.
    """
    provider = active_provider()

    if provider == "claude":
        result = _vision_claude(encoded, media_type, prompt)
        if result:
            return result

    if provider == "gemini":
        result = _vision_openai_compatible(
            encoded, media_type, prompt,
            base_url=GEMINI_URL, api_key=GEMINI_API_KEY, model=GEMINI_MODEL,
        )
        if result:
            return result

    # Groq's text model has no vision, so this deliberately uses the separate
    # GROQ_VISION_MODEL rather than whatever GROQ_MODEL is set to.
    if _key_ok(GROQ_API_KEY):
        result = _vision_openai_compatible(
            encoded,
            media_type,
            prompt,
            base_url="https://api.groq.com/openai/v1/chat/completions",
            api_key=GROQ_API_KEY,
            model=GROQ_VISION_MODEL,
            # Qwen is a reasoning model and by default spends most of a
            # response budget on a <think> block that gets stripped anyway —
            # measured at 2,000 tokens versus 53 with reasoning off. On Groq's
            # free tier that is the difference between one question a minute
            # and several. Groq only accepts 'none' or 'default' here.
            extra={"reasoning_effort": "none"},
        )
        if result:
            return result

    if _key_ok(OPENAI_API_KEY or LLM_API_KEY):
        result = _vision_openai_compatible(
            encoded,
            media_type,
            prompt,
            base_url="https://api.openai.com/v1/chat/completions",
            api_key=OPENAI_API_KEY or LLM_API_KEY,
            model="gpt-4o",
        )
        if result:
            return result

    return None


def _vision_claude(encoded: str, media_type: str, prompt: str = VISION_PROMPT) -> Optional[str]:
    client = _get_anthropic_client()
    if client is None:
        return None

    try:
        response = client.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=1200,
            system=JARVIS_SYSTEM_PROMPT,
            thinking={"type": "adaptive"},
            output_config={"effort": "low"},
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": media_type,
                                "data": encoded,
                            },
                        },
                        {"type": "text", "text": prompt},
                    ],
                }
            ],
        )

        if response.stop_reason == "refusal":
            return "I am not able to describe that image."

        return _strip_thinking(
            "".join(block.text for block in response.content if block.type == "text")
        ) or None
    except Exception as e:
        print(f"Claude vision error: {e}")
        return None


def _vision_openai_compatible(
    encoded: str,
    media_type: str,
    prompt: str,
    base_url: str,
    api_key: str,
    model: str,
    extra: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    """
    Vision through the OpenAI chat-completions wire format.

    Groq and OpenAI both speak it, so one function serves both — only the
    endpoint, key and model differ. `extra` carries provider-specific fields
    that would be rejected elsewhere, so they stay at the call site instead of
    being sent to every provider.
    """
    if not _key_ok(api_key):
        return None

    payload: Dict[str, Any] = {
        "model": model,
        "max_tokens": 2000,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{media_type};base64,{encoded}"},
                    },
                ],
            }
        ],
    }
    if extra:
        payload.update(extra)

    try:
        res = requests.post(
            base_url,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json=payload,
            timeout=60,
        )
        if res.status_code == 200:
            answer = _strip_thinking(res.json()["choices"][0]["message"]["content"])
            return answer or None

        # A rate limit is temporary and worth saying out loud, otherwise the
        # caller falls through and reports "no vision model connected", which
        # sends the user off configuring keys that are already fine.
        if res.status_code == 429:
            wait = _retry_after_seconds(res)
            return (
                "I hit the vision model's rate limit looking at that image. "
                + (f"Try again in about {wait} seconds." if wait else "Try again shortly.")
            )

        print(f"Vision ({model}) returned {res.status_code}: {res.text[:200]}")
    except Exception as e:
        print(f"Vision ({model}) error: {e}")
    return None


def _retry_after_seconds(response) -> Optional[int]:
    """Pull a retry delay out of a 429, from the header or the message body."""
    header = response.headers.get("retry-after")
    if header:
        try:
            return max(1, round(float(header)))
        except ValueError:
            pass

    # Groq puts the wait in prose: "Please try again in 6.0675s."
    match = re.search(r"try again in ([\d.]+)\s*s", response.text or "", re.IGNORECASE)
    if match:
        try:
            return max(1, round(float(match.group(1))))
        except ValueError:
            pass
    return None
