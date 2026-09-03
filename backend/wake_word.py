"""
JARVIS LOCAL WAKE WORD  (openWakeWord).

This is an optional upgrade to the browser's wake-word listener, not a
replacement for it. Both paths end in the same place — the mic opens — so the
assistant works identically whether or not this is installed.

Why it is optional: openWakeWord needs numpy, onnxruntime and a microphone
binding, roughly 200 MB of dependencies. The browser listener already handles
"wake up Jarvis" with none of that. What this adds is a wake word that works
when the tab is not focused, does not depend on a cloud speech API, and runs
entirely on this machine.

    pip install openwakeword sounddevice numpy

openWakeWord ships a pretrained "hey_jarvis" model, which is exactly the
phrase this project wants, so no model training is needed.

Design notes:
  * Detection runs on a daemon thread. The audio callback does nothing but
    queue frames — inference in a PortAudio callback would drop audio.
  * Detections fire a callback supplied by main.py, which broadcasts over the
    existing reminder WebSocket. This module knows nothing about FastAPI.
  * A refractory period after each detection stops one spoken wake word from
    triggering several times as the phrase finishes.
  * Do-not-disturb is honoured here as well as in the browser, so a paused
    assistant is paused no matter which listener heard you.
"""

import queue
import threading
import time
from typing import Any, Callable, Dict, List, Optional

import dnd

# openWakeWord expects 16 kHz mono int16 audio in 80 ms frames.
SAMPLE_RATE = 16000
FRAME_SAMPLES = 1280

# Above this score a frame counts as the wake word. openWakeWord's own
# documentation suggests 0.5; 0.6 trades a little sensitivity for noticeably
# fewer false triggers, which matters for something that opens a microphone.
THRESHOLD = 0.6

# Ignore further detections for this long after one fires. A spoken wake word
# spans several frames and would otherwise trigger repeatedly.
REFRACTORY_SECONDS = 2.0

# Pretrained models to load. "hey_jarvis" is the relevant one; the others are
# available if the wake phrase is ever changed.
DEFAULT_MODELS = ["hey_jarvis"]


class WakeWordListener:
    """Runs openWakeWord on the default microphone until stopped."""

    def __init__(
        self,
        on_wake: Optional[Callable[[str, float], None]] = None,
        models: Optional[List[str]] = None,
        threshold: float = THRESHOLD,
    ):
        self.on_wake = on_wake
        self.models = models or DEFAULT_MODELS
        self.threshold = threshold

        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._frames: queue.Queue = queue.Queue(maxsize=50)
        self._last_detection = 0.0

        self.running = False
        self.error: Optional[str] = None
        self.detections = 0

    # ------------------------------------------------------------------
    # AVAILABILITY
    # ------------------------------------------------------------------
    @staticmethod
    def dependencies() -> Dict[str, bool]:
        """Which optional packages are present."""
        available = {}
        for module in ("openwakeword", "sounddevice", "numpy"):
            try:
                __import__(module)
                available[module] = True
            except ImportError:
                available[module] = False
        return available

    @classmethod
    def is_available(cls) -> bool:
        return all(cls.dependencies().values())

    # ------------------------------------------------------------------
    # LIFECYCLE
    # ------------------------------------------------------------------
    def start(self) -> Dict[str, Any]:
        """Begin listening. Safe to call when already running."""
        if self.running:
            return {"status": "success", "message": "The local wake word is already listening."}

        missing = [name for name, present in self.dependencies().items() if not present]
        if missing:
            return {
                "status": "unavailable",
                "missing": missing,
                "message": (
                    "The local wake word needs " + ", ".join(missing) + ". "
                    "Install with: pip install openwakeword sounddevice numpy. "
                    "The browser wake word works in the meantime."
                ),
            }

        self._stop_event.clear()
        self.error = None
        self._thread = threading.Thread(target=self._run, name="jarvis-wakeword", daemon=True)
        self._thread.start()

        # Give the thread a moment to fail loudly (no mic, model download) so
        # the caller gets a real answer instead of an optimistic one.
        time.sleep(1.5)

        if self.error:
            return {"status": "error", "message": self.error}

        return {
            "status": "success",
            "message": 'Local wake word listening for "hey Jarvis".',
        }

    def stop(self) -> Dict[str, Any]:
        if not self.running and not self._thread:
            return {"status": "success", "message": "The local wake word was not running."}

        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=3)
        self._thread = None
        self.running = False

        return {"status": "success", "message": "Local wake word stopped."}

    def status(self) -> Dict[str, Any]:
        deps = self.dependencies()
        return {
            "status": "success",
            "available": all(deps.values()),
            "running": self.running,
            "dependencies": deps,
            "detections": self.detections,
            "threshold": self.threshold,
            "error": self.error,
            "message": (
                'Local wake word is listening for "hey Jarvis".'
                if self.running
                else "Local wake word is off; the browser wake word is handling it."
            ),
        }

    # ------------------------------------------------------------------
    # THE LISTENER THREAD
    # ------------------------------------------------------------------
    def _run(self) -> None:
        try:
            import numpy as np
            import sounddevice as sd
            from openwakeword.model import Model

            try:
                # Pretrained models are downloaded on first use and cached.
                import openwakeword

                openwakeword.utils.download_models(model_names=self.models)
            except Exception as e:
                # A failure here is usually "already downloaded" or a network
                # blip; Model() below will raise properly if they are missing.
                print(f"openWakeWord model download skipped: {e}")

            model = Model(wakeword_models=self.models, inference_framework="onnx")

            def audio_callback(indata, frames, time_info, status):
                # Keep this cheap: PortAudio calls it on a realtime thread, so
                # inference here would stutter the capture. Just hand off.
                if status:
                    print(f"Wake word audio status: {status}")
                try:
                    self._frames.put_nowait(bytes(indata))
                except queue.Full:
                    pass  # dropping a frame is better than blocking capture

            with sd.RawInputStream(
                samplerate=SAMPLE_RATE,
                blocksize=FRAME_SAMPLES,
                dtype="int16",
                channels=1,
                callback=audio_callback,
            ):
                self.running = True
                print('🎤 Local wake word active — listening for "hey Jarvis".')

                while not self._stop_event.is_set():
                    try:
                        raw = self._frames.get(timeout=0.5)
                    except queue.Empty:
                        continue

                    # Being in do-not-disturb means staying deaf, but the
                    # stream keeps running so resuming is instant.
                    if dnd.is_active():
                        continue

                    audio = np.frombuffer(raw, dtype=np.int16)
                    scores = model.predict(audio)
                    self._handle_scores(scores)

        except Exception as e:
            self.error = f"Local wake word stopped: {e}"
            print(f"⚠️  {self.error}")
        finally:
            self.running = False

    def _handle_scores(self, scores: Dict[str, float]) -> None:
        now = time.time()
        if now - self._last_detection < REFRACTORY_SECONDS:
            return

        for name, score in scores.items():
            if score < self.threshold:
                continue

            self._last_detection = now
            self.detections += 1
            print(f"🔔 Wake word '{name}' detected ({score:.2f}).")

            if self.on_wake:
                try:
                    self.on_wake(name, float(score))
                except Exception as e:
                    # A broken callback must not kill the listener thread.
                    print(f"Wake callback error: {e}")
            return


# A single shared listener, so the endpoints and the startup hook address the
# same instance rather than each spawning a microphone stream of its own.
_listener: Optional[WakeWordListener] = None


def get_listener(on_wake: Optional[Callable[[str, float], None]] = None) -> WakeWordListener:
    global _listener
    if _listener is None:
        _listener = WakeWordListener(on_wake=on_wake)
    elif on_wake is not None:
        _listener.on_wake = on_wake
    return _listener


def start(on_wake: Optional[Callable[[str, float], None]] = None) -> Dict[str, Any]:
    return get_listener(on_wake).start()


def stop() -> Dict[str, Any]:
    if _listener is None:
        return {"status": "success", "message": "The local wake word was not running."}
    return _listener.stop()


def status() -> Dict[str, Any]:
    return get_listener().status()
