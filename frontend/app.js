/**
 * JARVIS — VOICE + TEXT AI ASSISTANT (FRONTEND CORE)
 *
 * Layout: capabilities panel (left) | avatar (centre) | chat (right).
 * The Stop button overrides any running action at any time.
 *
 * There are three ways to talk, and they coexist:
 *   1. Click the mic button        — one command, mic closes when you stop talking.
 *   2. Say "Jarvis …"              — same one-shot capture, hands-free.
 *   3. Say "wake up Jarvis"        — always-on session: the mic stays open and
 *                                    every utterance is answered, indefinitely.
 *                                    Nothing closes it except "stop" (or the
 *                                    Stop button, Escape, or the mic button).
 */

const HISTORY_KEY = 'jarvis.history.v2';

// How many messages the browser keeps. This has never limited how many
// questions a session can answer — it only caps what survives a page reload.
// Raised anyway so a long conversation stays scrollable in full.
const MAX_HISTORY = 2000;

// How long a pause has to be before a spoken command counts as finished.
//
// This is a straight trade-off and both ends are bad: too short cuts people
// off mid-sentence and sends half a command; too long means every command sits
// waiting before anything happens, which reads as the assistant being slow.
// 2.0s tolerates a normal mid-sentence pause without a perceptible lag.
const SILENCE_MS = 2000;

// Browser speech recognition mangles "Jarvis" constantly — it is a proper
// noun the language model behind the API does not expect, and it degrades
// further with any accent. These are transcriptions observed in practice.
// Getting this list wrong is not a cosmetic problem: an unrecognised wake
// word means the assistant appears completely dead.
const WAKE_WORDS = [
  'jarvis', 'jarvus', 'jervis', 'jarvys', 'jarviss', 'jarwis', 'jarvis\'',
  'travis', 'charvis', 'javis', 'javier', 'jarv', 'darvis', 'garvis',
  'harvis', 'marvis', 'narvis', 'sarvis', 'starvis', 'jarbis', 'jaravis',
];

// Two-word manglings. Recognition frequently splits the name in half, and no
// single-token match can catch these.
//
// Ordinary English words are deliberately excluded even when they are genuine
// mishearings — "service", "drivers" and "jobs" all came up in testing, but
// each would wake the assistant during normal conversation. A missed wake
// word costs one repeat; a listener that activates on "service worker" is
// worse than useless.
const WAKE_PHRASES = [
  'job is', 'jar wis', 'jar vis', 'char vis', 'jaw is',
  'jarv is', 'jar this', 'jaar vis',
];

const WAKE_ALTS = WAKE_WORDS.join('|');

// "wake up" is itself a distinctive phrase — it is rare in ordinary speech
// and unambiguous in intent. So the name after it is treated as optional:
// requiring a correct transcription of "Jarvis" is precisely what made this
// unreliable. A false activation costs one "stop"; a missed one makes the
// assistant look broken.
const SESSION_START_RE = new RegExp(
  `\\bwake\\s*up\\b|\\b(?:${WAKE_ALTS})[\\s,]+wake\\s*up\\b`, 'i'
);
const SESSION_STOP_RE = new RegExp(
  `\\b(?:(?:stop|sleep|go\\s+to\\s+sleep)[\\s,]+(?:${WAKE_ALTS})` +
  `|(?:${WAKE_ALTS})[\\s,]+(?:stop|sleep|go\\s+to\\s+sleep))\\b`, 'i'
);

// A bare "stop" also closes the mic, in English or Urdu/Hindi. Deliberately
// anchored to the whole utterance: "stop" on its own is a command, but the
// word inside a sentence ("stop the music", "don't stop") is not, and must
// still reach the backend as a normal request.
const BARE_STOP_RE = /^\s*(?:stop|ruko|ruk\s*jao|bas|band\s*karo|khamosh)\s*[.!]?\s*$/i;

// Always-on session tuning.
//
// There is deliberately no idle timeout and no "are you still there?" prompt.
// A session ends when you say stop, and at no other time — an assistant that
// asks whether you are still there, or quietly closes the mic after a quiet
// stretch, is one you cannot rely on being awake when you turn to speak to it.
const SESSION_STATUS = 'Always listening — I answer everything. Say "go to sleep" to pause.';

// How often to confirm the recogniser is actually running. The browser stops
// speech recognition on its own — after silence, on tab focus changes, on
// network blips — and fires onend. The restart there covers the normal case;
// this watchdog covers the ones where the restart itself was dropped, which
// is what made a session appear to fall asleep on its own.
const KEEPALIVE_MS = 2000;

// How long a one-shot capture waits for you to start speaking after the mic
// opens. Only the opening window — once you begin, SILENCE_MS governs.
const OPEN_MIC_GRACE_MS = 10000;

// The mic stays open while JARVIS talks, so it hears itself through the
// speakers. This is how long after an utterance its own voice is distrusted.
const SPEECH_TAIL_MS = 450;

class JarvisAssistant {
  constructor() {
    // The backend serves this page, so default to the origin it came from.
    // Hardcoding localhost:8000 broke the app on any other port, and when
    // reaching it from another machine on the network. Opening app.js
    // directly from disk has no usable origin, so that case falls back.
    const origin = window.location.origin;
    const servedByBackend = origin.startsWith('http') && window.location.port !== '';

    this.backendUrl = servedByBackend ? origin : 'http://localhost:8000';
    this.wsUrl = this.backendUrl.replace(/^http/, 'ws') + '/ws';

    this.mode = 'owner';                 // no login gate — everything is unlocked

    this.isVoiceMuted = false;
    this.wakeWordEnabled = true;
    this.recognitionRunning = false;
    this.captureMode = false;            // true while collecting a spoken command
    this.commandBuffer = '';
    this.silenceTimer = null;
    this.restartTimer = null;
    this.abortController = null;
    this.pendingConfirm = null;

    // Always-on session ("wake up Jarvis" … "stop Jarvis").
    this.sessionMode = false;
    this.keepAliveTimer = null;

    // One-click permanent mode: once on, JARVIS answers every utterance
    // without needing the wake word, and never sleeps on its own.
    this.alwaysOn = false;

    // Streaming reply state (sentence-queue TTS + live chat bubble).
    this.streamQueue = [];
    this.streamBuffer = '';
    this.streamSpeaking = false;
    this.streamEnded = true;
    this.streamSpokenChars = 0;
    this.streamingBubble = null;

    // Do not disturb, and connectivity. Both come from the backend, so the
    // browser and the backend cannot disagree about whether we are listening.
    this.dndActive = false;
    this.dndUntil = null;
    this.isOnline = true;

    // Self-hearing guard, only meaningful while the mic is open during TTS.
    this.isSpeaking = false;
    this.speechGuardUntil = 0;
    this.lastSpokenText = '';
    this.speechWatchdog = null;
    this.speechResumeTimer = null;

    this.history = this.loadHistory();

    this.synthesis = window.speechSynthesis;
    if (this.synthesis) {
      this.synthesis.onvoiceschanged = () => this.synthesis.getVoices();
    }

    this.initDOM();
    this.initLucideIcons();
    this.initParticleCanvas();
    this.initSpeechRecognition();
    this.initWebSocket();
    this.bindEvents();
    this.initFloatingWidget();

    this.renderHistory();
    this.refreshMode();
    this.refreshSystemStatus();
    this.refreshPlatformState();
    setInterval(() => this.refreshSystemStatus(), 60000);
    // DND expires on a timer the backend owns, so poll often enough that the
    // UI notices it lapsing without waiting a whole status cycle.
    setInterval(() => this.refreshPlatformState(), 20000);

    if (this.history.length === 0) {
      this.addAssistantMessage(
        'Hello. I am JARVIS. I am always listening — just speak. You can also click the mic, ' +
        'or type below. The panel on the left lists everything I can do.'
      );
    }

    // Hands-free by default: the always-on session opens itself so the user
    // never has to click a button to be heard. Silent — no spoken greeting
    // on every page load.
    this.autoStartSession();
  }

  /**
   * Open the always-on session without announcing it.
   *
   * Browsers require a user gesture before granting microphone access, so on
   * the very first load this waits for the first click/keypress anywhere and
   * opens the session from inside that gesture. On later loads (permission
   * already granted) the session opens immediately.
   */
  autoStartSession() {
    if (this.sessionMode) return;

    const open = () => {
      document.removeEventListener('click', open);
      document.removeEventListener('keydown', open);
      if (this.sessionMode || !this.wakeWordEnabled) return;
      this.startSession(true);
    };

    // Try immediately; if the browser denies the mic without a gesture the
    // recognition onerror path re-arms, and the gesture listeners below catch
    // the next interaction.
    try { this.startSession(true); } catch (e) { /* falls through to gesture */ }
    document.addEventListener('click', open);
    document.addEventListener('keydown', open);
  }

  initDOM() {
    const $ = (id) => document.getElementById(id);

    this.body = document.body;
    this.workspace = $('workspace');

    // Top bar
    this.voiceToggleBtn = $('voice-toggle-btn');
    this.capabilitiesToggle = $('capabilities-toggle');
    this.chatPanelToggle = $('chat-panel-toggle');
    this.dndBtn = $('dnd-btn');
    this.chipBattery = $('chip-battery');
    this.chipWifi = $('chip-wifi');
    this.chipBluetooth = $('chip-bluetooth');
    this.offlineBadge = $('offline-badge');

    // Capabilities
    this.capabilitiesPanel = $('capabilities-panel');
    this.capGroups = $('cap-groups');
    this.capCount = $('cap-count');

    // Stage
    this.statusLine = $('status-line');
    this.liveSpeechText = $('live-speech-text');
    this.micBanner = $('mic-banner');
    this.wakeToggle = $('wake-toggle');
    this.micBtn = $('mic-btn');
    this.stopBtn = $('stop-btn');

    // Chat
    this.messagesList = $('messages-list');
    this.chatInput = $('chat-input');
    this.sendBtn = $('send-btn');
    this.micInputBtn = $('mic-input-btn');
    this.attachFileBtn = $('attach-file-btn');
    this.screenBtn = $('screen-btn');
    this.imageUploadInput = $('image-upload-input');
    this.historySearch = $('history-search');
    this.clearSearchBtn = $('clear-search-btn');
    this.clearHistoryBtn = $('clear-history-btn');

    // Modals
    this.confirmModal = $('confirm-modal');
    this.confirmTitle = $('confirm-title');
    this.confirmMessage = $('confirm-message');
    this.confirmAcceptBtn = $('confirm-accept-btn');
    this.confirmCancelBtn = $('confirm-cancel-btn');

    this.waModal = $('whatsapp-warning-modal');
    this.closeWaModalBtn = $('close-wa-modal');

    // Volume/brightness HUD
    this.levelHud = $('level-hud');
    this.levelHudIcon = $('level-hud-icon');
    this.levelHudFill = $('level-hud-fill');
    this.levelHudValue = $('level-hud-value');
    this.levelHudTimer = null;
  }

  initLucideIcons() {
    if (window.lucide) window.lucide.createIcons();
  }

  // =========================================================================
  // REQUEST HEADERS — no auth token needed, kept as a single place to extend
  // =========================================================================
  authHeaders(extra = {}) {
    return { ...extra };
  }

  // =========================================================================
  // 3D PARTICLE SPHERE (JARVIS AVATAR)
  // =========================================================================
  initParticleCanvas() {
    const canvas = document.getElementById('particle-canvas');
    if (!canvas) return;
    const ctx = canvas.getContext('2d');

    const particles = [];
    const numParticles = 220;
    const radius = 110;

    for (let i = 0; i < numParticles; i++) {
      const theta = Math.random() * Math.PI * 2;
      const phi = Math.acos((Math.random() * 2) - 1);
      particles.push({
        x: radius * Math.sin(phi) * Math.cos(theta),
        y: radius * Math.sin(phi) * Math.sin(theta),
        z: radius * Math.cos(phi),
        size: Math.random() * 2 + 1,
        color: Math.random() > 0.3 ? '#00d2ff' : '#ffffff'
      });
    }

    const render = () => {
      // Spin faster while listening so the avatar reflects the mic state.
      const speed = this.captureMode ? 2.2 : 1;
      const angleX = 0.005 * speed;
      const angleY = 0.008 * speed;

      ctx.clearRect(0, 0, canvas.width, canvas.height);
      const cx = canvas.width / 2;
      const cy = canvas.height / 2;

      particles.sort((a, b) => b.z - a.z);

      particles.forEach(p => {
        const x1 = p.x * Math.cos(angleY) + p.z * Math.sin(angleY);
        const z1 = -p.x * Math.sin(angleY) + p.z * Math.cos(angleY);
        const y2 = p.y * Math.cos(angleX) - z1 * Math.sin(angleX);
        const z2 = p.y * Math.sin(angleX) + z1 * Math.cos(angleX);

        p.x = x1;
        p.y = y2;
        p.z = z2;

        const fov = 220;
        const scale = fov / (fov + p.z);
        const alpha = Math.max(0.2, (p.z + radius) / (2 * radius));

        ctx.beginPath();
        ctx.arc(cx + p.x * scale, cy + p.y * scale, p.size * scale, 0, Math.PI * 2);
        ctx.fillStyle = p.color;
        ctx.globalAlpha = alpha;
        ctx.shadowBlur = 8;
        ctx.shadowColor = this.captureMode ? '#00d2ff' : '#0066ff';
        ctx.fill();
      });

      requestAnimationFrame(render);
    };

    render();
  }

  // =========================================================================
  // WAKE WORD + SPEECH RECOGNITION
  // =========================================================================
  initSpeechRecognition() {
    const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SpeechRecognition) {
      this.recognition = null;
      this.setStatus('Voice input is not supported in this browser — type instead.');
      this.wakeToggle.disabled = true;
      this.micBtn.disabled = true;
      return;
    }

    this.recognition = new SpeechRecognition();
    this.recognition.continuous = true;
    this.recognition.interimResults = true;
    this.recognition.lang = 'en-US';

    this.recognition.onstart = () => {
      this.recognitionRunning = true;
    };

    this.recognition.onresult = (event) => this.handleRecognitionResult(event);

    this.recognition.onerror = (event) => {
      // 'no-speech' and 'aborted' are routine in an always-on wake listener.
      if (event.error === 'not-allowed' || event.error === 'service-not-allowed') {
        this.wakeWordEnabled = false;
        this.updateWakeButton();
        this.showMicError(
          'Microphone blocked. Click the padlock in the address bar, allow the ' +
          'microphone, then reload this page.'
        );
      } else if (event.error === 'network') {
        // Chrome's speech recognition runs in the cloud; no network means no
        // wake word, and saying so beats silence.
        this.showMicError('Voice recognition needs an internet connection.');
      } else if (event.error === 'audio-capture') {
        this.showMicError('No microphone was found on this machine.');
      }
    };

    this.recognition.onend = () => {
      this.recognitionRunning = false;
      // Keep the wake listener alive; the browser stops it periodically.
      // The delay is short because speech during this gap is simply lost —
      // a long pause here is heard by the user as "it ignored me".
      if (this.wakeWordEnabled || this.captureMode || this.sessionMode) {
        clearTimeout(this.restartTimer);
        this.restartTimer = setTimeout(() => this.startRecognition(), 120);
      }
    };

    this.primeMicrophone();
    if (this.wakeWordEnabled) this.startRecognition();
    this.startKeepAlive();
  }

  /**
   * Keep the recogniser alive for as long as it should be listening.
   *
   * onend normally restarts it, but that event is not guaranteed to arrive —
   * a dropped restart leaves the mic silently closed while the UI still says
   * it is listening, which is exactly how a session "falls asleep". Checking
   * the flag on a timer makes recovery automatic instead of requiring the
   * user to notice and click.
   */
  startKeepAlive() {
    clearInterval(this.keepAliveTimer);
    this.keepAliveTimer = setInterval(() => {
      const shouldListen = this.wakeWordEnabled || this.captureMode || this.sessionMode;
      if (shouldListen && !this.recognitionRunning) {
        this.startRecognition();
      }

      // Last-resort repair of a stuck self-hearing guard. The watchdog in
      // speakText should always have fired by now; if something still left
      // isSpeaking set while the synthesiser is demonstrably idle, clear it.
      // Being wrong here costs one echoed word — being stuck costs every
      // word the user says from then on.
      if (this.isSpeaking && this.synthesis && !this.synthesis.speaking) {
        this.releaseSpeechGuard();
      }
    }, KEEPALIVE_MS);
  }

  /**
   * Ask for microphone access up front.
   *
   * The Web Speech API prompts on its own, but the prompt is easy to miss or
   * dismiss, and a dismissed prompt leaves the wake word silently dead. Doing
   * it explicitly means a refusal is caught here and explained.
   *
   * The track is stopped immediately — this is only to settle permission, not
   * to hold the microphone open.
   */
  async primeMicrophone() {
    if (!navigator.mediaDevices?.getUserMedia) return;

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      stream.getTracks().forEach(t => t.stop());
      this.micReady = true;
      this.hideMicError();
    } catch (e) {
      this.micReady = false;
      if (e && (e.name === 'NotAllowedError' || e.name === 'SecurityError')) {
        this.showMicError(
          'JARVIS needs microphone access for the wake word. Click the padlock ' +
          'in the address bar, allow the microphone, then reload.'
        );
      } else if (e && e.name === 'NotFoundError') {
        this.showMicError('No microphone was found on this machine.');
      }
    }
  }

  showMicError(message) {
    this.setStatus(message);
    if (!this.micBanner) return;
    this.micBanner.textContent = message;
    this.micBanner.classList.remove('hidden');
  }

  hideMicError() {
    if (this.micBanner) this.micBanner.classList.add('hidden');
  }

  startRecognition() {
    if (!this.recognition || this.recognitionRunning) return;

    // A queued restart would fire after this one and throw; cancel it so the
    // mic opens now rather than on the old schedule.
    clearTimeout(this.restartTimer);

    try {
      this.recognition.start();
      // start() is async — onstart sets the real flag. Setting it here as
      // well stops the keep-alive from calling start() again in the gap and
      // hitting InvalidStateError.
      this.recognitionRunning = true;
    } catch (e) {
      // Already running, or starting too fast after a stop. Recover on the
      // next keep-alive tick rather than leaving the mic shut.
      this.recognitionRunning = false;
    }
  }

  stopRecognition() {
    if (!this.recognition) return;
    try {
      this.recognition.stop();
    } catch (e) { /* already stopped */ }
  }

  handleRecognitionResult(event) {
    let interim = '';
    let final = '';

    for (let i = event.resultIndex; i < event.results.length; i++) {
      const chunk = event.results[i][0].transcript;
      if (event.results[i].isFinal) final += chunk;
      else interim += chunk;
    }

    const combined = (final + ' ' + interim).trim();
    if (!combined) return;

    // A session phrase can straddle two result events ("stop" … "jarvis"), so
    // match against the buffered turn as well as this event.
    const controlText = (this.captureMode ? `${this.commandBuffer} ${combined}` : combined).trim();
    const selfVoice = this.isSpeaking || Date.now() < this.speechGuardUntil;

    // ---------------------------------------------------------------- STOP
    // Checked before everything else, including the echo filter.
    //
    // "Stop" has to work at the exact moment it is least convenient — while
    // JARVIS is talking over you. Any check placed ahead of it is a way for
    // it to be swallowed, so there is nothing ahead of it. It is also the one
    // command allowed to act on an interim (non-final) transcript, because
    // waiting for the recogniser to finalise adds a delay you can hear.
    if ((this.captureMode || this.sessionMode) &&
        (BARE_STOP_RE.test(combined) || SESSION_STOP_RE.test(controlText))) {
      this.commandBuffer = '';
      this.cancelSpeech();
      this.isSpeaking = false;
      this.speechGuardUntil = 0;
      this.lastSpokenText = '';

      if (this.sessionMode) {
        if (this.alwaysOn) {
          // Permanent mode: a bare "stop" only interrupts whatever is being
          // said. The session stays awake — the way down is the explicit
          // sleep phrase ("go to sleep", "stop Jarvis").
          if (BARE_STOP_RE.test(combined) && !SESSION_STOP_RE.test(controlText)) {
            this.setStatus(this.restingStatus());
            return;
          }
        }
        this.endSession('Stopped.', 'Stopped.');
      } else {
        this.endCapture();
      }
      return;
    }

    // JARVIS talking into its own mic: drop anything that is just an echo of
    // the reply, so it never answers itself in an always-on session.
    if (selfVoice && this.looksLikeEcho(combined)) return;

    // Barge-in.
    //
    // This used to be `if (selfVoice) return;` — while JARVIS was speaking,
    // everything the user said was thrown away. Combined with replies that
    // take several seconds to read out, that is why the assistant seemed to
    // stop responding partway through a conversation: you were talking during
    // its answer and none of it was heard.
    //
    // The echo check above has already discarded anything that was genuinely
    // the speakers bleeding into the mic. So whatever reaches here while
    // speaking is the user interrupting — which should stop the reply and be
    // answered, exactly as interrupting a person does.
    if (selfVoice) {
      this.cancelSpeech();
      this.isSpeaking = false;
      // Cleared outright rather than extended by the usual tail: this is a
      // deliberate interruption, and the words following it must not be
      // swallowed by a guard that is still winding down.
      this.speechGuardUntil = 0;
      this.lastSpokenText = '';
    }

    if (SESSION_START_RE.test(controlText)) {
      this.commandBuffer = '';
      if (!this.sessionMode) this.startSession();
      return;
    }

    if (!this.captureMode) {
      // Do not disturb: stay deaf to the wake word. The mic button still
      // works, because DND silences passive listening, not the assistant.
      if (this.dndActive) return;

      // Mic is "off": we only look for the wake word, nothing is submitted.
      const hit = this.findWakeWord(combined);
      if (hit) {
        const after = combined.slice(hit.index + hit.length).replace(/^[\s,.]+/, '');
        this.beginCapture(after);
      } else {
        // Show what was heard but not acted on. Without this, a mis-heard
        // wake word is indistinguishable from a dead microphone — which is
        // the single most confusing way for this feature to fail.
        this.showIdleHeard(combined);
      }
      return;
    }

    // Capturing a command.
    if (final) this.commandBuffer += (this.commandBuffer ? ' ' : '') + final.trim();
    const preview = (this.commandBuffer + ' ' + interim).trim();
    this.liveSpeechText.textContent = preview ? `"${preview}"` : '';

    // Hearing anything at all means you are still there.

    clearTimeout(this.silenceTimer);
    this.silenceTimer = setTimeout(() => this.finishCapture(), SILENCE_MS);
  }

  /**
   * Find the wake word in a transcript, tolerating mis-transcription.
   *
   * Returns the matched substring, or null. Three passes, cheapest first:
   * an exact variant, a known two-word mangling, then an edit-distance check
   * against any word that is roughly the right shape. The last one is what
   * catches manglings nobody has thought to list yet.
   */
  findWakeWord(text) {
    const lower = ` ${text.toLowerCase().replace(/[^a-z0-9\s']/g, ' ')} `;

    for (const word of WAKE_WORDS) {
      const at = lower.indexOf(` ${word} `);
      if (at !== -1) return { index: at + 1, length: word.length };
    }

    for (const phrase of WAKE_PHRASES) {
      const at = lower.indexOf(` ${phrase} `);
      if (at !== -1) return { index: at + 1, length: phrase.length };
    }

    // Edit distance, on words long enough that a close match is meaningful.
    // Distance 2 on a 6-letter word is loose enough for real mishearings and
    // still tight enough that ordinary words do not trigger it.
    let offset = 0;
    for (const word of lower.trim().split(/\s+/)) {
      const at = lower.indexOf(word, offset);
      offset = at + word.length;
      if (word.length < 5 || word.length > 8) continue;
      if (this.editDistance(word, 'jarvis') <= 2) return { index: at, length: word.length };
    }

    return null;
  }

  /**
   * Is this utterance actually addressed to JARVIS?
   *
   * An always-on session hears the whole room, including you talking to
   * someone else. Answering all of it makes the assistant an interruption
   * rather than a tool, so in session mode only speech aimed at it is acted
   * on. Everything else is shown in the transcript line and otherwise ignored.
   *
   * Three things count as addressing it: naming it, asking a question, or
   * giving an order. That is deliberately generous — the cost of a false
   * negative is having to repeat yourself, so anything command-shaped or
   * question-shaped gets through.
   */
  looksAddressedToMe(text) {
    const t = ` ${String(text).toLowerCase().replace(/[^a-z0-9\s']/g, ' ').replace(/\s+/g, ' ').trim()} `;
    if (t.trim().length < 2) return false;

    // Named directly — always meant for it.
    if (this.findWakeWord(text)) return true;

    // Question-shaped, English.
    //
    // These have to be at the START of the utterance. English marks a
    // question by putting the question word or auxiliary first; the same
    // words mid-sentence are ordinary statements, and matching them anywhere
    // made JARVIS answer "my brother is coming over later" and "i am not
    // sure about that". A couple of leading fillers are skipped first.
    const opener = t.trim().replace(
      /^(?:ok|okay|so|well|um|uh|hey|and|but|please|jarvis)\s+/g, ''
    );
    if (/^(what|what's|whats|where|when|why|how|how's|hows|who|which|whose|is|are|am|do|does|did|can|could|will|would|should|shall|tell|show|give|explain|describe|find|read)\b/.test(opener)) {
      return true;
    }

    // Question-shaped, Urdu/Hindi.
    //
    // Allowed anywhere, unlike the English ones. Urdu and Hindi are
    // subject-object-verb, so the question word usually sits in the middle
    // ("mausam kaisa hai", "battery kitni hai") — requiring it first would
    // miss almost every real question. These words are distinctive enough
    // that they do not collide with English small talk.
    if (/\b(kya|kaisa|kaisi|kaise|kitna|kitni|kitne|kahan|kidhar|kab|kaun|kyun|kyu|batao|bata|dikhao|sunao)\b/.test(t)) {
      return true;
    }

    // Order-shaped: the verbs this assistant actually acts on, plus the Urdu
    // and Hindi imperative endings, which carry the command rather than a verb.
    if (/\b(open|close|launch|start|run|quit|exit|kill|play|pause|resume|skip|next|previous|mute|unmute|set|make|turn|increase|decrease|raise|lower|louder|quieter|brighter|dimmer|darker|volume|brightness|search|google|look up|find|locate|create|delete|remove|copy|paste|remind|read|check|screenshot|shut ?down|restart|reboot|connect|disconnect|enable|disable|weather|forecast|battery|wifi|bluetooth|news|youtube|whatsapp|clipboard|screen)\b/.test(t)) {
      return true;
    }

    // Urdu/Hindi imperatives: karo, kar do, kholo, chalao, dikhao, sunao,
    // banao, lagao, bhejo, dedo — the verb ending is what marks the command.
    if (/\b(\w+(?:o|do|do|ao)|karo|kardo|kar\s*do|kholo|band|chalao|lagao|bajao|dikhao|sunao|banao|bhejo|dedo|dena|jagana)\b\s*$/.test(t.trim())) {
      if (/\b(karo|kardo|kar do|kholo|chalao|lagao|bajao|dikhao|sunao|banao|bhejo|dedo|dena|jagana|band|tez|kam)\b/.test(t)) {
        return true;
      }
    }

    return false;
  }

  /** Levenshtein distance, iterative single-row. */
  editDistance(a, b) {
    if (a === b) return 0;
    let prev = Array.from({ length: b.length + 1 }, (_, i) => i);

    for (let i = 1; i <= a.length; i++) {
      const row = [i];
      for (let j = 1; j <= b.length; j++) {
        row[j] = Math.min(
          prev[j] + 1,                                   // deletion
          row[j - 1] + 1,                                // insertion
          prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1)  // substitution
        );
      }
      prev = row;
    }
    return prev[b.length];
  }

  /**
   * True when the transcript is a fragment of the line JARVIS is currently
   * speaking — i.e. the mic picked up the speakers, not the user.
   */
  looksLikeEcho(text) {
    if (!this.lastSpokenText) return false;

    const norm = (s) => s.toLowerCase().replace(/[^a-z0-9 ]+/g, ' ').replace(/\s+/g, ' ').trim();
    const heard = norm(text);

    // Deliberately strict. A four-character match used to be enough, which
    // meant that after any long reply the user could not say a word that
    // appeared in it — "rain" right after a forecast, "volume" right after a
    // volume change — without being discarded as an echo. Real speaker
    // bleed-through is a long contiguous run of the reply, so require one:
    // at least three words and twelve characters.
    if (heard.length < 12) return false;
    if (heard.split(' ').length < 3) return false;

    return norm(this.lastSpokenText).includes(heard);
  }

  /**
   * Echo what the mic heard while idle, greyed out.
   *
   * This is the feature's main diagnostic. If the wake word is mis-heard the
   * user can see the mic is live and read the mangled transcript, instead of
   * facing a silent app with no way to tell whether anything is listening.
   */
  showIdleHeard(text, notAddressed = false) {
    if (!this.liveSpeechText || !text) return;

    this.liveSpeechText.classList.add('idle-heard');
    this.liveSpeechText.textContent = notAddressed
      // Says why nothing happened. Without this, deliberately staying silent
      // is indistinguishable from being broken.
      ? `heard “${text.trim()}” — not addressed to me, so I stayed quiet`
      : `heard: “${text.trim()}”`;

    clearTimeout(this.idleHeardTimer);
    this.idleHeardTimer = setTimeout(() => {
      if (!this.captureMode) {
        this.liveSpeechText.textContent = '';
        this.liveSpeechText.classList.remove('idle-heard');
      }
    }, 3500);
  }

  beginCapture(seed = '') {
    clearTimeout(this.idleHeardTimer);
    this.liveSpeechText.classList.remove('idle-heard');
    this.captureMode = true;
    this.commandBuffer = seed.trim();
    this.micBtn.classList.add('listening');
    this.micInputBtn.classList.add('listening');
    this.body.classList.add('is-listening');
    this.setStatus(this.restingStatus());
    this.liveSpeechText.textContent = this.commandBuffer ? `"${this.commandBuffer}"` : '';
    this.playChime();
    this.startRecognition();

    clearTimeout(this.silenceTimer);
    if (this.sessionMode) {
      // The session never times out on its own — only a spoken turn does.
      if (this.commandBuffer) {
        this.silenceTimer = setTimeout(() => this.finishCapture(), SILENCE_MS);
      }
    } else {
      // One-shot capture: this is only the window to *start* speaking. Once
      // you do, each result resets a much shorter silence timer. It is
      // generous on purpose — closing the mic while someone is still
      // gathering their thoughts is what makes an assistant feel asleep.
      this.silenceTimer = setTimeout(() => this.finishCapture(), OPEN_MIC_GRACE_MS);
    }
  }

  finishCapture() {
    clearTimeout(this.silenceTimer);
    const text = this.commandBuffer.trim();

    if (this.sessionMode) {
      // End of a turn, not of the session: clear the buffer, keep the mic open.
      this.commandBuffer = '';
      this.liveSpeechText.textContent = '';

      if (!text) return;

      // In permanent (one-click) mode every utterance is answered — no wake
      // word needed, ever. Only the default wake-word session filters out
      // speech that was not aimed at JARVIS, so it stays out of room talk.
      if (!this.alwaysOn && !this.looksAddressedToMe(text)) {
        this.showIdleHeard(text, true);
        return;
      }

      this.handleUserSubmit(text);
      return;
    }

    // A one-shot capture is unambiguous: you pressed the button or said the
    // wake word, so whatever follows is meant for JARVIS. No filter here.
    this.endCapture();
    if (text) this.handleUserSubmit(text);
  }

  endCapture() {
    this.captureMode = false;
    this.commandBuffer = '';
    clearTimeout(this.silenceTimer);
    this.micBtn.classList.remove('listening');
    this.micInputBtn.classList.remove('listening');
    this.body.classList.remove('is-listening');
    this.liveSpeechText.textContent = '';
    this.setStatus(this.restingStatus());
  }

  // =========================================================================
  // ALWAYS-ON SESSION — "wake up Jarvis" … "stop Jarvis"
  //
  // The one-shot flows above are untouched. A session simply holds capture
  // mode open across turns and adds a periodic "are you still there?".
  // =========================================================================
  startSession(silent = false) {
    this.sessionMode = true;
    // Permanent mode: every utterance is answered from here on, with no
    // wake-word prefix required, until explicitly told to sleep.
    this.alwaysOn = true;
    this.body.classList.add('is-session');
    this.beginCapture('');

    if (silent) {
      // Quiet start (auto-start on page load, floating widget click):
      // no chat message, no spoken greeting — the mic just opens.
      this.setStatus(this.restingStatus());
      return;
    }

    // The mic is open while this plays, so the spoken half deliberately omits
    // the word "stop" — hearing its own hint would end the session it just
    // started.
    this.addAssistantMessage('I\'m awake and listening. Say "stop" when you\'re done.');
    this.speakText("I'm awake and listening.");
  }

  endSession(message = 'Voice session off.', spoken = null) {
    this.sessionMode = false;
    this.alwaysOn = false;
    this.keepAliveTimer = null;
    this.body.classList.remove('is-session');

    this.endCapture();

    if (message) {
      this.addAssistantMessage(message);
      // Same reason as the greeting: never say a session phrase out loud.
      this.speakText(spoken !== null ? spoken : message);
    }
  }

  // =========================================================================
  // FLOATING ALWAYS-ON WIDGET
  //
  // A small persistent control on the right edge of the browser. It reflects
  // what JARVIS is doing at all times and gives the user a one-click way to
  // re-open the mic from anywhere — no scrolling back to the main UI needed.
  // =========================================================================
  initFloatingWidget() {
    this.floatWidget = document.getElementById('jarvis-float');
    if (!this.floatWidget) return;

    this.floatWidget.addEventListener('click', () => {
      // Bring this window/tab to the front so the user can see the reply.
      window.focus();

      if (this.sessionMode) {
        // Already hands-free — clicking while it listens acts as an interrupt:
        // stop whatever is being said and open the mic for a new command.
        this.cancelSpeech();
        this.isSpeaking = false;
        this.speechGuardUntil = 0;
        this.lastSpokenText = '';
        if (!this.captureMode) this.beginCapture('');
        this.setStatus('Listening…');
        return;
      }

      this.startSession();
    });

    this.syncFloatingWidget();
  }

  /** Mirror the current assistant state onto the floating widget. */
  syncFloatingWidget() {
    const el = this.floatWidget;
    if (!el) return;

    let state = 'state-idle';
    let text = 'JARVIS is ready — click to talk';

    if (this.isVoiceMuted) {
      state = 'state-muted';
      text = 'Voice output muted';
    } else if (this.isThinking) {
      state = 'state-thinking';
      text = 'Thinking…';
    } else if (this.isSpeaking) {
      state = 'state-speaking';
      text = 'Speaking — click to interrupt';
    } else if (this.dndActive) {
      state = 'state-muted';
      text = 'Do not disturb';
    } else if (this.captureMode) {
      state = 'state-listening';
      text = 'Listening — just speak';
    }

    el.classList.remove('state-idle', 'state-listening', 'state-thinking', 'state-speaking', 'state-muted');
    el.classList.add(state);
    el.dataset.stateText = text;
  }

  toggleMic() {
    if (this.sessionMode) {
      this.endSession('Voice session off.');
      return;
    }
    if (this.captureMode) {
      this.finishCapture();
      return;
    }

    // Clicking the mic must open it now, not after whatever is currently
    // being said finishes. Cancelling speech also clears the self-hearing
    // guard, which would otherwise discard the first thing you say.
    this.cancelSpeech();
    this.isSpeaking = false;
    this.speechGuardUntil = 0;
    this.lastSpokenText = '';

    this.beginCapture('');
  }

  /** The status line to fall back to whenever nothing is in flight. */
  restingStatus() {
    if (this.sessionMode) return SESSION_STATUS;
    if (this.captureMode) return 'Listening…';
    if (this.dndActive) {
      const mins = this.dndUntil;
      return mins
        ? `Do not disturb — ${mins} min left. Click the mic if you need me.`
        : 'Do not disturb — click the mic if you need me.';
    }
    if (!this.isOnline) {
      return 'Offline — system commands still work';
    }
    return this.wakeWordEnabled ? 'Say "Jarvis" to wake me' : 'Wake word off — use the mic button';
  }

  toggleWakeWord() {
    this.wakeWordEnabled = !this.wakeWordEnabled;
    this.updateWakeButton();

    if (this.wakeWordEnabled) {
      this.startRecognition();
      this.setStatus(this.restingStatus());
    } else if (!this.captureMode) {
      this.stopRecognition();
      this.setStatus(this.restingStatus());
    }
  }

  updateWakeButton() {
    this.wakeToggle.classList.toggle('active', this.wakeWordEnabled);
    const label = this.wakeToggle.querySelector('span');
    if (label) label.textContent = `Wake word: ${this.wakeWordEnabled ? 'on' : 'off'}`;
  }

  setStatus(text) {
    if (this.statusLine) this.statusLine.textContent = text;
    // "Thinking…" is the only status the widget cannot infer on its own.
    this.isThinking = text === 'Thinking…';
    this.syncFloatingWidget();
  }

  playChime() {
    // Short tone so you know the mic actually opened.
    try {
      const ctx = new (window.AudioContext || window.webkitAudioContext)();
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.frequency.value = 880;
      gain.gain.setValueAtTime(0.08, ctx.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.18);
      osc.start();
      osc.stop(ctx.currentTime + 0.2);
    } catch (e) { /* audio not available */ }
  }

  // =========================================================================
  // STOP — OVERRIDES EVERYTHING
  // =========================================================================
  stopEverything() {
    clearTimeout(this.silenceTimer);
    clearTimeout(this.restartTimer);

    this.cancelSpeech();
    this.releaseSpeechGuard();
    if (this.abortController) {
      this.abortController.abort();
      this.abortController = null;
    }

    this.pendingConfirm = null;
    this.confirmModal.classList.add('hidden');

    // Stop overrides a normal session, but permanent (one-click) mode stays
    // awake: Escape/Stop means "stop what you are doing", not "go to sleep".
    if (this.alwaysOn && this.sessionMode) {
      this.endCapture();
      this.stopRecognition();
      setTimeout(() => {
        if (this.alwaysOn && this.sessionMode && !this.captureMode) {
          this.beginCapture('');
        }
      }, 600);
      this.setStatus('Stopped — still listening.');
      fetch(`${this.backendUrl}/stop`, { method: 'POST' }).catch(() => {});
      return;
    }

    this.sessionMode = false;
    this.body.classList.remove('is-session');

    this.endCapture();
    this.stopRecognition();

    this.setStatus('Stopped.');
    fetch(`${this.backendUrl}/stop`, { method: 'POST' }).catch(() => {});

    // Resume passive wake listening shortly after.
    if (this.wakeWordEnabled) {
      setTimeout(() => {
        this.startRecognition();
        this.setStatus(this.restingStatus());
      }, 600);
    }
  }

  // =========================================================================
  // TEXT-TO-SPEECH — male voice, tuned for a flat/robotic delivery
  //
  // The Web Speech API gives no vocoder access, so "robotic" here means the
  // two knobs it does expose pushed toward a flat, mechanical cadence: a
  // lowered, near-monotone pitch and a slightly measured rate.
  // =========================================================================
  pickMaleVoice(voices) {
    const femaleFilter = ['female', 'zira', 'eva', 'hazel', 'susan', 'samantha', 'victoria', 'karen', 'fiona', 'moira', 'veena', 'tessa', 'jenny', 'aria'];
    const maleNames = ['male', 'david', 'george', 'james', 'daniel', 'alex', 'fred', 'mark',
      'google us english', 'google uk english male'];
    // espeak-ng (the usual Linux/speech-dispatcher engine) encodes gender as
    // m1-m7 (male) / f1-f4 (female) in the voice variant, e.g. "en+m3".
    const espeakMale = /\+m\d\b/i;
    const espeakFemale = /\+f\d\b/i;

    const isFemale = (v) => {
      const name = v.name.toLowerCase();
      return femaleFilter.some(f => name.includes(f)) || espeakFemale.test(v.voiceURI || v.name);
    };
    const isExplicitlyMale = (v) => {
      const name = v.name.toLowerCase();
      return maleNames.some(m => name.includes(m)) || espeakMale.test(v.voiceURI || v.name);
    };

    return voices.find(v => !isFemale(v) && isExplicitlyMale(v))
      || voices.find(v => !isFemale(v) && v.lang && v.lang.toLowerCase().startsWith('en'))
      || voices.find(v => !isFemale(v))
      || null;
  }

  /**
   * Speak a reply.
   *
   * Two Chrome bugs have to be worked around here, and both of them used to
   * end with the assistant going permanently deaf:
   *
   *  1. Utterances longer than roughly fifteen seconds get cut off, and after
   *     that Chrome stops firing `end` events at all. Long replies — a
   *     forecast, a search summary — hit this routinely. The fix is to split
   *     the text into sentence-sized utterances so none of them is long
   *     enough to trigger it.
   *
   *  2. Even for short utterances, `end` is not guaranteed. Since it was the
   *     only thing clearing `isSpeaking`, a single dropped event left the
   *     self-hearing guard stuck on, and from then on every single thing the
   *     user said was discarded as an echo. The mic stayed open, the UI still
   *     said "listening", and nothing worked.
   *
   * So the guard is now released by whichever comes first: the end event, or
   * a timer sized to the text. The timer is the one that actually guarantees
   * recovery.
   */
  speakText(text) {
    if (this.isVoiceMuted || !this.synthesis || !text) return;

    this.cancelSpeech();

    const chunks = this.splitForSpeech(text);
    if (!chunks.length) return;

    this.lastSpokenText = text;
    this.isSpeaking = true;
    this.isThinking = false;
    this.speechGuardUntil = Date.now() + SPEECH_TAIL_MS;
    this.syncFloatingWidget();

    const voice = this.pickMaleVoice(this.synthesis.getVoices());
    let remaining = chunks.length;

    chunks.forEach((chunk) => {
      const utterance = new SpeechSynthesisUtterance(chunk);
      utterance.rate = 0.94;
      utterance.pitch = 0.55;
      if (voice) utterance.voice = voice;

      const done = () => {
        remaining -= 1;
        if (remaining <= 0) this.releaseSpeechGuard();
      };
      utterance.onend = done;
      utterance.onerror = done;

      this.synthesis.speak(utterance);
    });

    // The guarantee. Whatever the events do or fail to do, the guard lifts.
    const estimated = this.estimateSpeechMs(text);
    clearTimeout(this.speechWatchdog);
    this.speechWatchdog = setTimeout(() => this.releaseSpeechGuard(), estimated);

    this.startSpeechResumeLoop();
  }

  /** Split text into sentence-sized pieces short enough for Chrome. */
  splitForSpeech(text, maxChars = 180) {
    const sentences = String(text).match(/[^.!?]+[.!?]*/g) || [String(text)];
    const chunks = [];
    let current = '';

    for (const sentence of sentences) {
      const piece = sentence.trim();
      if (!piece) continue;

      if ((current + ' ' + piece).trim().length <= maxChars) {
        current = (current + ' ' + piece).trim();
      } else {
        if (current) chunks.push(current);
        // A single sentence longer than the limit is split on commas, then
        // hard-split if it is still too long.
        if (piece.length <= maxChars) {
          current = piece;
        } else {
          let rest = piece;
          while (rest.length > maxChars) {
            let cut = rest.lastIndexOf(',', maxChars);
            if (cut < maxChars * 0.5) cut = rest.lastIndexOf(' ', maxChars);
            if (cut <= 0) cut = maxChars;
            chunks.push(rest.slice(0, cut).trim());
            rest = rest.slice(cut).trim();
          }
          current = rest;
        }
      }
    }
    if (current) chunks.push(current);
    return chunks;
  }

  /** Roughly how long this text takes to say, with generous headroom. */
  estimateSpeechMs(text) {
    // ~13 characters a second at rate 0.94, plus a floor and a hard ceiling
    // so a pathological reply cannot hold the guard open indefinitely.
    const ms = (String(text).length / 13) * 1000 + 1500;
    return Math.min(Math.max(ms, 2000), 45000);
  }

  // =========================================================================
  // STREAMING TTS — start speaking the first sentence before the reply ends
  // =========================================================================

  /**
   * Begin a streamed reply. Called before the first chunk arrives so the
   * speech guard is held open for the whole stream, not per utterance.
   */
  beginStreamSpeech() {
    this.cancelSpeech();
    this.streamQueue = [];
    this.streamBuffer = '';
    this.streamSpeaking = false;
    this.streamEnded = false;
    this.streamSpokenChars = 0;
    this.isSpeaking = true;
    this.isThinking = false;
    this.speechGuardUntil = Date.now() + SPEECH_TAIL_MS;
    this.startSpeechResumeLoop();
    this.syncFloatingWidget();
  }

  /**
   * Feed one chunk of a streamed reply. Complete sentences are queued and
   * spoken in order; a trailing fragment waits for more text.
   */
  streamSpeechChunk(chunk) {
    if (this.isVoiceMuted || !this.synthesis || !chunk) return;
    this.streamBuffer = (this.streamBuffer || '') + chunk;

    // Speak everything up to and including the last sentence terminator.
    const match = this.streamBuffer.match(/^[\s\S]*?[.!?](\s|$)/);
    if (match) {
      const sentence = match[0].trim();
      this.streamBuffer = this.streamBuffer.slice(match[0].length);
      if (sentence) this.streamQueue.push(sentence);
    }

    this.pumpStreamSpeech();
  }

  /** End of the stream: flush whatever is left in the buffer. */
  endStreamSpeech() {
    this.streamEnded = true;
    if (this.streamBuffer && this.streamBuffer.trim()) {
      this.streamQueue.push(this.streamBuffer.trim());
      this.streamBuffer = '';
    }
    this.pumpStreamSpeech();

    // Watchdog: if everything has finished speaking by now, release the guard.
    const total = this.streamSpokenChars || 0;
    clearTimeout(this.speechWatchdog);
    this.speechWatchdog = setTimeout(() => {
      if (!this.synthesis || !this.synthesis.speaking) this.releaseSpeechGuard();
    }, this.estimateSpeechMs('x'.repeat(Math.max(total, 40))));
  }

  /** Speak queued sentences one after another. */
  pumpStreamSpeech() {
    if (!this.synthesis || this.streamSpeaking) return;

    const next = this.streamQueue.shift();
    if (!next) {
      if (this.streamEnded && !this.synthesis.speaking) this.releaseSpeechGuard();
      return;
    }

    this.streamSpeaking = true;
    this.streamSpokenChars = (this.streamSpokenChars || 0) + next.length;

    const voice = this.pickMaleVoice(this.synthesis.getVoices());
    const utterance = new SpeechSynthesisUtterance(next);
    utterance.rate = 0.94;
    utterance.pitch = 0.55;
    if (voice) utterance.voice = voice;

    const done = () => {
      this.streamSpeaking = false;
      // Nothing left and the stream is over — release the guard.
      if (this.streamEnded && !this.streamQueue.length) {
        // Small tail so the mic does not pick up the last syllable.
        setTimeout(() => {
          if (!this.streamSpeaking && this.streamEnded) this.releaseSpeechGuard();
        }, SPEECH_TAIL_MS);
      } else {
        this.pumpStreamSpeech();
      }
    };
    utterance.onend = done;
    utterance.onerror = done;

    this.synthesis.speak(utterance);
  }

  /**
   * Chrome silently pauses long-running synthesis. Nudging resume() keeps it
   * playing; without it the tail of a long reply is simply never spoken.
   */
  startSpeechResumeLoop() {
    clearInterval(this.speechResumeTimer);
    this.speechResumeTimer = setInterval(() => {
      if (!this.synthesis || !this.synthesis.speaking) {
        clearInterval(this.speechResumeTimer);
        this.speechResumeTimer = null;
        return;
      }
      if (this.synthesis.paused) this.synthesis.resume();
    }, 5000);
  }

  /** Stop any speech and clear every timer that belongs to it. */
  cancelSpeech() {
    clearTimeout(this.speechWatchdog);
    clearInterval(this.speechResumeTimer);
    this.speechResumeTimer = null;
    if (this.synthesis) this.synthesis.cancel();
  }

  releaseSpeechGuard() {
    clearTimeout(this.speechWatchdog);
    this.isSpeaking = false;
    this.isThinking = false;
    this.speechGuardUntil = Date.now() + SPEECH_TAIL_MS;
    this.syncFloatingWidget();
  }

  toggleVoiceMute() {
    this.isVoiceMuted = !this.isVoiceMuted;
    this.voiceToggleBtn.classList.toggle('active', !this.isVoiceMuted);
    this.voiceToggleBtn.title = this.isVoiceMuted ? 'Voice output muted' : 'Voice output enabled';
    if (this.isVoiceMuted) this.cancelSpeech();
    this.syncFloatingWidget();
  }

  // =========================================================================
  // ACCESS MODE — no login gate, everything is unlocked by default
  // =========================================================================
  async refreshMode() {
    this.mode = 'owner';
    try {
      const res = await fetch(`${this.backendUrl}/auth/status`, { headers: this.authHeaders() });
      await res.json();
    } catch (e) { /* backend offline — still treat as unlocked */ }

    this.body.classList.add('mode-owner');
    this.body.classList.remove('mode-guest');

    this.loadCapabilities();
  }

  // =========================================================================
  // CAPABILITIES PANEL — auto-populated from the backend registry
  // =========================================================================
  async loadCapabilities() {
    try {
      const res = await fetch(`${this.backendUrl}/capabilities`, { headers: this.authHeaders() });
      const data = await res.json();
      this.renderCapabilities(data.groups || []);
    } catch (e) {
      this.capGroups.innerHTML = '<p class="cap-loading">Capabilities unavailable — backend offline.</p>';
      this.capCount.textContent = '';
    }
  }

  renderCapabilities(groups) {
    this.capGroups.innerHTML = '';
    let total = 0;

    groups.forEach(group => {
      const section = document.createElement('div');
      section.className = 'cap-group';

      const heading = document.createElement('h4');
      heading.textContent = group.category;
      section.appendChild(heading);

      group.items.forEach(item => {
        total++;
        const available = item.available !== false;

        const card = document.createElement('button');
        card.className = `cap-item${available ? '' : ' unavailable'}`;
        card.type = 'button';
        // An unavailable card explains why on hover rather than repeating the
        // description it cannot deliver.
        card.title = available
          ? item.description
          : (item.unavailable_reason || 'Not available on this system.');

        const icon = document.createElement('i');
        icon.setAttribute('data-lucide', item.icon || 'circle');

        const text = document.createElement('div');
        text.className = 'cap-text';
        const title = document.createElement('span');
        title.className = 'cap-title';
        title.textContent = item.title;
        const desc = document.createElement('span');
        desc.className = 'cap-desc';
        desc.textContent = available
          ? item.description
          : (item.unavailable_reason || item.description);
        text.append(title, desc);

        card.append(icon, text);

        if (!available) {
          const badge = document.createElement('span');
          badge.className = 'cap-badge';
          badge.textContent = 'unavailable';
          card.appendChild(badge);
        }

        // Clicking a capability drops its example into the input, ready to send.
        const example = (item.examples && item.examples[0]) || '';
        if (example && available) {
          card.addEventListener('click', () => {
            this.chatInput.value = example;
            this.chatInput.focus();
          });
        }

        section.appendChild(card);
      });

      this.capGroups.appendChild(section);
    });

    this.capCount.textContent = `${total}`;
    this.initLucideIcons();
  }

  // =========================================================================
  // SYSTEM STATUS STRIP
  // =========================================================================
  async refreshSystemStatus() {
    try {
      const res = await fetch(`${this.backendUrl}/system/status`);
      const data = await res.json();

      const battery = data.battery || {};
      this.setChip(this.chipBattery,
        battery.percentage != null ? `${battery.percentage}%` : '--',
        battery.charging ? 'ok' : (battery.percentage <= 15 ? 'warn' : ''));

      const wifi = data.wifi || {};
      this.setChip(this.chipWifi,
        wifi.connected ? (wifi.ssid || 'on') : (wifi.enabled ? 'on' : 'off'),
        wifi.connected ? 'ok' : '');

      const bt = data.bluetooth || {};
      const btDevices = bt.connected_devices || [];
      this.setChip(this.chipBluetooth,
        btDevices.length ? btDevices[0] : (bt.powered ? 'on' : 'off'),
        btDevices.length ? 'ok' : '');
    } catch (e) {
      [this.chipBattery, this.chipWifi, this.chipBluetooth].forEach(c => this.setChip(c, '--', ''));
    }
  }

  setChip(chip, text, state) {
    if (!chip) return;
    const span = chip.querySelector('span');
    if (span) span.textContent = text;
    chip.classList.remove('ok', 'warn');
    if (state) chip.classList.add(state);
  }

  // =========================================================================
  // PLATFORM STATE — do-not-disturb and connectivity
  //
  // Both live on the backend so the two halves cannot disagree: a DND set by
  // voice must silence a browser that never saw the command, and it has to
  // survive a page reload.
  // =========================================================================
  async refreshPlatformState() {
    try {
      const res = await fetch(`${this.backendUrl}/system/platform`);
      const data = await res.json();

      const dnd = data.dnd || {};
      const wasActive = this.dndActive;
      this.dndActive = !!dnd.active;
      this.dndUntil = dnd.remaining_minutes || 0;

      this.isOnline = data.online !== false;

      this.body.classList.toggle('is-dnd', this.dndActive);
      this.body.classList.toggle('is-offline', !this.isOnline);

      // Announce the transition back, so a lapsed DND is not silent.
      if (wasActive && !this.dndActive) {
        this.setStatus('Listening again.');
      }
      if (!this.captureMode && !this.sessionMode) {
        this.setStatus(this.restingStatus());
      }

      this.updateOfflineBadge();
    } catch (e) {
      // Backend unreachable — that is itself an offline signal.
      this.isOnline = false;
      this.body.classList.add('is-offline');
      this.updateOfflineBadge();
    }
  }

  updateOfflineBadge() {
    if (!this.offlineBadge) return;
    this.offlineBadge.classList.toggle('hidden', this.isOnline);
  }

  async toggleDnd(minutes = 60) {
    const endpoint = this.dndActive ? '/dnd/off' : '/dnd/on';
    try {
      const res = await fetch(`${this.backendUrl}${endpoint}`, {
        method: 'POST',
        headers: this.authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ minutes })
      });
      const data = await res.json();
      this.addAssistantMessage(data.message);
      this.speakText(data.message);
      await this.refreshPlatformState();
    } catch (e) {
      this.addAssistantMessage('I could not reach the backend to change do-not-disturb.');
    }
  }

  // =========================================================================
  // VOLUME / BRIGHTNESS HUD
  //
  // Fires whenever a chat/voice command adjusts volume or brightness, so the
  // level is visible on screen the same way an OS-level HUD would show it.
  // =========================================================================
  static LEVEL_HUD_INTENTS = {
    volume_up: { kind: 'volume', icon: 'volume-2' },
    volume_down: { kind: 'volume', icon: 'volume-1' },
    volume_mute: { kind: 'volume', icon: 'volume-x' },
    brightness_up: { kind: 'brightness', icon: 'sun' },
    brightness_down: { kind: 'brightness', icon: 'sun' },
  };

  maybeShowLevelHud(intent, data) {
    const spec = JarvisAssistant.LEVEL_HUD_INTENTS[intent];
    if (!spec || !data) return;

    const muted = spec.kind === 'volume' && !!data.muted;
    const level = typeof data.level === 'number' ? Math.max(0, Math.min(100, data.level)) : null;

    this.levelHudIcon.setAttribute('data-lucide', muted ? 'volume-x' : spec.icon);
    this.levelHud.classList.toggle('is-muted', muted);
    this.levelHudFill.style.width = `${level != null ? level : 0}%`;
    this.levelHudValue.textContent = muted ? 'Muted' : (level != null ? `${level}%` : '--');

    this.initLucideIcons();
    this.levelHud.classList.remove('hidden');
    // Two rAFs so the browser registers the "hidden" removal before animating in.
    requestAnimationFrame(() => requestAnimationFrame(() => this.levelHud.classList.add('visible')));

    clearTimeout(this.levelHudTimer);
    this.levelHudTimer = setTimeout(() => {
      this.levelHud.classList.remove('visible');
      setTimeout(() => this.levelHud.classList.add('hidden'), 200);
    }, 1500);
  }

  // =========================================================================
  // PERSISTENT, SEARCHABLE HISTORY
  // =========================================================================
  loadHistory() {
    try {
      const raw = localStorage.getItem(HISTORY_KEY);
      return raw ? JSON.parse(raw) : [];
    } catch (e) {
      return [];
    }
  }

  saveHistory() {
    try {
      const trimmed = this.history.slice(-MAX_HISTORY);
      this.history = trimmed;
      localStorage.setItem(HISTORY_KEY, JSON.stringify(trimmed));
    } catch (e) { /* quota exceeded — keep running in memory */ }
  }

  recordMessage(role, text, html = null) {
    this.history.push({ role, text, html, ts: Date.now() });
    this.saveHistory();
  }

  renderHistory(filter = '') {
    this.messagesList.innerHTML = '';
    const needle = filter.trim().toLowerCase();

    const items = needle
      ? this.history.filter(m => (m.text || '').toLowerCase().includes(needle))
      : this.history;

    if (needle && items.length === 0) {
      const empty = document.createElement('p');
      empty.className = 'chat-empty';
      empty.textContent = `No messages matching "${filter}".`;
      this.messagesList.appendChild(empty);
      return;
    }

    items.forEach(m => this.paintMessage(m.role, m.html || this.escapeHTML(m.text), m.text, needle));
    this.scrollChatToBottom();
  }

  paintMessage(role, htmlContent, plainText, highlight = '') {
    const wrapper = document.createElement('div');
    wrapper.className = `message ${role === 'user' ? 'user-msg' : 'assistant-msg'}`;

    const avatar = document.createElement('div');
    avatar.className = 'msg-avatar';
    avatar.textContent = role === 'user' ? 'U' : 'J';

    const body = document.createElement('div');
    body.className = 'msg-body';

    const p = document.createElement('div');
    p.className = 'msg-text';
    p.innerHTML = highlight ? this.highlightHTML(htmlContent, highlight) : htmlContent;
    body.appendChild(p);

    if (role !== 'user' && plainText) {
      const actions = document.createElement('div');
      actions.className = 'msg-actions';
      const replay = document.createElement('button');
      replay.className = 'tts-replay-btn';
      replay.innerHTML = '<i data-lucide="volume-2"></i> Read aloud';
      replay.addEventListener('click', () => this.speakText(plainText));
      actions.appendChild(replay);
      body.appendChild(actions);
    }

    wrapper.append(avatar, body);
    this.messagesList.appendChild(wrapper);
    this.initLucideIcons();
    return wrapper;
  }

  highlightHTML(html, needle) {
    // Only highlight outside of tags so we never break markup.
    const escaped = needle.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    return html.replace(new RegExp(`(?![^<]*>)(${escaped})`, 'gi'), '<mark>$1</mark>');
  }

  addUserMessage(text) {
    this.recordMessage('user', text);
    this.paintMessage('user', this.escapeHTML(text), text);
    this.scrollChatToBottom();
  }

  addUserMessageHTML(html, plainText) {
    this.recordMessage('user', plainText, html);
    this.paintMessage('user', html, plainText);
    this.scrollChatToBottom();
  }

  addAssistantMessage(text, html = null) {
    const content = html || this.escapeHTML(text).replace(/\n/g, '<br>');
    this.recordMessage('assistant', text, content);
    this.paintMessage('assistant', content, text);
    this.scrollChatToBottom();
  }

  scrollChatToBottom() {
    this.messagesList.scrollTop = this.messagesList.scrollHeight;
  }

  clearHistory() {
    this.showConfirm({
      title: 'Clear saved history?',
      message: 'This removes every message stored in this browser. It cannot be undone.',
      confirmLabel: 'Clear history',
      danger: true,
      onAccept: () => {
        this.history = [];
        localStorage.removeItem(HISTORY_KEY);
        this.renderHistory();
        this.addAssistantMessage('History cleared.');
      }
    });
  }

  // =========================================================================
  // CONFIRMATION DIALOG (SAFETY RULE: CONFIRM BEFORE DESTRUCTIVE ACTIONS)
  // =========================================================================
  showConfirm({ title, message, confirmLabel = 'Confirm', danger = true, onAccept }) {
    this.confirmTitle.textContent = title;
    this.confirmMessage.textContent = message;
    this.confirmAcceptBtn.textContent = confirmLabel;
    this.confirmAcceptBtn.className = `btn ${danger ? 'danger' : 'primary'}`;
    this.pendingConfirm = onAccept;
    this.confirmModal.classList.remove('hidden');
  }

  acceptConfirm() {
    const action = this.pendingConfirm;
    this.pendingConfirm = null;
    this.confirmModal.classList.add('hidden');
    if (typeof action === 'function') action();
  }

  // =========================================================================
  // CHAT / BACKEND
  // =========================================================================
  async handleUserSubmit(message) {
    const text = (message || '').trim();
    if (!text) return;

    this.chatInput.value = '';
    if (this.historySearch.value) this.clearSearch();
    this.addUserMessage(text);
    this.setStatus('Thinking…');

    this.abortController = new AbortController();

    // Live-updating reply bubble: text streams into it as the model writes.
    const wrapper = this.paintMessage('assistant', '', '');
    const bubbleText = wrapper.querySelector('.msg-text');
    let streamed = '';
    let streamMeta = null;
    let streamDone = null;
    let usedStream = false;

    try {
      const response = await fetch(`${this.backendUrl}/chat/stream`, {
        method: 'POST',
        headers: this.authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ user_id: 'default_user', message: text }),
        signal: this.abortController.signal
      });

      if (!response.ok || !response.body) throw new Error(`Server returned ${response.status}`);

      usedStream = true;
      this.beginStreamSpeech();

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let sseBuffer = '';

      const handleEvent = (eventName, payload) => {
        if (eventName === 'meta') {
          streamMeta = payload;
        } else if (eventName === 'chunk') {
          streamed += payload.text || '';
          if (bubbleText) bubbleText.innerHTML = this.escapeHTML(streamed).replace(/\n/g, '<br>');
          this.scrollChatToBottom();
          this.streamSpeechChunk(payload.text || '');
        } else if (eventName === 'done') {
          streamDone = payload;
        }
      };

      // Parse the SSE wire format incrementally.
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        sseBuffer += decoder.decode(value, { stream: true });

        let boundary;
        while ((boundary = sseBuffer.indexOf('\n\n')) !== -1) {
          const block = sseBuffer.slice(0, boundary);
          sseBuffer = sseBuffer.slice(boundary + 2);
          let eventName = 'message';
          let data = '';
          for (const line of block.split('\n')) {
            if (line.startsWith('event: ')) eventName = line.slice(7).trim();
            else if (line.startsWith('data: ')) data += line.slice(6);
          }
          if (data) {
            try { handleEvent(eventName, JSON.parse(data)); } catch (e) { /* malformed frame */ }
          }
        }
      }

      this.endStreamSpeech();

      if (!streamed && streamDone && streamDone.reply) {
        streamed = streamDone.reply;
        if (bubbleText) bubbleText.innerHTML = this.escapeHTML(streamed).replace(/\n/g, '<br>');
      }

      this.recordMessage('assistant', streamed, this.escapeHTML(streamed).replace(/\n/g, '<br>'));

      // Read-aloud button for the finished message.
      const body = wrapper.querySelector('.msg-body');
      if (body && streamed) {
        const actions = document.createElement('div');
        actions.className = 'msg-actions';
        const replay = document.createElement('button');
        replay.className = 'tts-replay-btn';
        replay.innerHTML = '<i data-lucide="volume-2"></i> Read aloud';
        replay.addEventListener('click', () => this.speakText(streamed));
        actions.appendChild(replay);
        body.appendChild(actions);
        this.initLucideIcons();
      }

      const finalData = streamDone || {};
      const intent = streamMeta ? streamMeta.intent : 'general_chat';
      this.maybeShowLevelHud(intent, finalData.data);

      const pending = streamMeta ? streamMeta.pending : null;
      if (pending) {
        this.showConfirm({
          title: 'Confirm action',
          message: pending.prompt || streamed,
          confirmLabel: 'Yes, do it',
          danger: true,
          onAccept: () => this.executeAction(pending.action, pending.params)
        });
      }
    } catch (err) {
      if (err.name === 'AbortError') {
        this.setStatus('Cancelled.');
        return;
      }
      // Streaming failed — fall back to the blocking endpoint for an answer.
      if (!streamed) wrapper.remove();
      await this.handleUserSubmitFallback(text);
    } finally {
      this.abortController = null;
      this.setStatus(this.restingStatus());
    }
  }

  /** The original blocking path, kept as the fallback when streaming fails. */
  async handleUserSubmitFallback(text) {
    try {
      const response = await fetch(`${this.backendUrl}/chat`, {
        method: 'POST',
        headers: this.authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ user_id: 'default_user', message: text }),
        signal: this.abortController.signal
      });

      if (!response.ok) throw new Error(`Server returned ${response.status}`);

      const data = await response.json();
      this.addAssistantMessage(data.reply);
      this.speakText(data.reply);
      this.maybeShowLevelHud(data.intent, data.data);

      if (data.action === 'confirm' && data.pending) {
        this.showConfirm({
          title: 'Confirm action',
          message: data.pending.prompt || data.reply,
          confirmLabel: 'Yes, do it',
          danger: true,
          onAccept: () => this.executeAction(data.pending.action, data.pending.params)
        });
      }
    } catch (err) {
      if (err.name === 'AbortError') {
        this.setStatus('Cancelled.');
        return;
      }
      this.handleClientFallback(text);
    } finally {
      this.abortController = null;
      this.setStatus(this.restingStatus());
    }
  }

  async executeAction(action, params) {
    this.setStatus('Working…');
    try {
      const res = await fetch(`${this.backendUrl}/execute`, {
        method: 'POST',
        headers: this.authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ user_id: 'default_user', action, params: params || {}, confirmed: true })
      });

      const data = await res.json();
      this.addAssistantMessage(data.reply);
      this.speakText(data.reply);
      this.maybeShowLevelHud(action, data.data);
    } catch (e) {
      this.addAssistantMessage('I could not reach the backend to complete that action.');
    } finally {
      this.setStatus(this.restingStatus());
    }
  }

  handleClientFallback(message) {
    const reply = `I could not reach the backend, so "${message}" was not processed. ` +
      'Start it with: uvicorn main:app --port 8000';
    this.addAssistantMessage(reply);
    this.speakText('I could not reach the backend.');
  }

  // =========================================================================
  // IMAGE EXPLANATION
  // =========================================================================
  async handleImageUpload(event) {
    const file = event.target.files[0];
    if (!file) return;
    event.target.value = '';
    await this.explainImage(file);
  }

  /**
   * Send one image to the vision backend and speak the description.
   *
   * Shared by the file picker, paste, and drag-and-drop, so all three behave
   * identically — a pasted screenshot arrives with no filename, hence the
   * fallback label.
   */
  async explainImage(file, label = null) {
    if (!file) return;

    if (!file.type || !file.type.startsWith('image/')) {
      this.addAssistantMessage('That is not an image, so I cannot describe it.');
      return;
    }

    const name = label || file.name || 'pasted image';
    const imageUrl = URL.createObjectURL(file);
    const previewHTML =
      `<p>Image: <strong>${this.escapeHTML(name)}</strong></p>` +
      `<img class="msg-image" src="${imageUrl}" alt="Image preview">`;
    this.addUserMessageHTML(previewHTML, `[Image: ${name}]`);

    this.setStatus('Looking at the image…');

    const formData = new FormData();
    formData.append('file', file, name);
    formData.append('user_id', 'default_user');

    try {
      const response = await fetch(`${this.backendUrl}/image`, { method: 'POST', body: formData });
      const data = await response.json();
      this.addAssistantMessage(data.description);
      this.speakText(data.description);
    } catch (err) {
      this.addAssistantMessage(`I received "${name}" but could not reach the vision backend.`);
    } finally {
      this.setStatus(this.restingStatus());
    }
  }

  /** Paste an image straight into the chatbox (Ctrl+V with an image copied). */
  handlePaste(event) {
    const items = (event.clipboardData || window.clipboardData)?.items;
    if (!items) return;

    for (const item of items) {
      if (item.kind === 'file' && item.type.startsWith('image/')) {
        const file = item.getAsFile();
        if (file) {
          // Stop the browser also pasting a filename into the text input.
          event.preventDefault();
          this.explainImage(file, 'pasted image');
        }
        return;
      }
    }
  }

  handleDrop(event) {
    event.preventDefault();
    this.body.classList.remove('is-dragging');

    const file = event.dataTransfer?.files?.[0];
    if (file) this.explainImage(file);
  }

  // =========================================================================
  // SCREEN CAPTURE — "what's on my screen?"
  // =========================================================================
  async describeScreen(question = '') {
    this.addUserMessage(question || "What's on my screen?");
    this.setStatus('Looking at your screen…');

    try {
      const res = await fetch(`${this.backendUrl}/screen/describe`, {
        method: 'POST',
        headers: this.authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ question })
      });
      const data = await res.json();
      const text = data.description || data.message || 'I could not read the screen.';
      this.addAssistantMessage(text);
      this.speakText(text);
    } catch (e) {
      this.addAssistantMessage('I could not reach the backend to capture your screen.');
    } finally {
      this.setStatus(this.restingStatus());
    }
  }

  // =========================================================================
  // SEARCH
  // =========================================================================
  clearSearch() {
    this.historySearch.value = '';
    this.clearSearchBtn.classList.add('hidden');
    this.renderHistory();
  }

  // =========================================================================
  // WEBSOCKET — REMINDERS
  // =========================================================================
  initWebSocket() {
    try {
      this.websocket = new WebSocket(this.wsUrl);

      this.websocket.onmessage = (event) => {
        const data = JSON.parse(event.data);
        if (data.type === 'reminder') this.handleReminderTrigger(data);
        // The optional local openWakeWord listener heard the wake word and is
        // telling the browser to open the mic. Same end state as hearing it
        // here, so it goes through the same entry point.
        if (data.type === 'wake') this.handleBackendWake(data);
      };

      this.websocket.onclose = () => {
        setTimeout(() => this.initWebSocket(), 5000);
      };
    } catch (e) { /* retried on close */ }
  }

  /** The backend's local wake-word listener fired. */
  handleBackendWake(event) {
    // The backend checks DND too, but this guards the race where DND was set
    // in the browser a moment before the detection arrived.
    if (this.dndActive) return;
    if (this.captureMode || this.sessionMode) return;

    this.beginCapture('');
  }

  handleReminderTrigger(reminder) {
    const alertMessage = `Reminder: ${reminder.message}`;
    this.addAssistantMessage(alertMessage, `<strong>Reminder:</strong> ${this.escapeHTML(reminder.message)}`);
    this.speakText(alertMessage);

    if ('Notification' in window && Notification.permission === 'granted') {
      new Notification('JARVIS Reminder', { body: reminder.message });
    }
  }

  // =========================================================================
  // EVENTS
  // =========================================================================
  bindEvents() {
    // Voice controls
    this.micBtn.addEventListener('click', () => this.toggleMic());
    this.micInputBtn.addEventListener('click', () => this.toggleMic());
    this.stopBtn.addEventListener('click', () => this.stopEverything());
    this.wakeToggle.addEventListener('click', () => this.toggleWakeWord());
    this.voiceToggleBtn.addEventListener('click', () => this.toggleVoiceMute());

    // Escape is a keyboard Stop.
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') this.stopEverything();
    });

    // Browsers quietly stop speech recognition when a tab loses focus or the
    // workspace changes. The onend restart usually covers it, but some
    // engines drop the event entirely while hidden — so on becoming visible
    // again, an always-on session is re-armed immediately.
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState !== 'visible') return;
      if (this.sessionMode && !this.captureMode && !this.isSpeaking) {
        clearTimeout(this.restartTimer);
        this.restartTimer = setTimeout(() => {
          if (this.sessionMode && !this.captureMode) this.beginCapture('');
        }, 300);
      }
      this.syncFloatingWidget();
    });

    // Panels
    this.capabilitiesToggle.addEventListener('click', () => {
      const collapsed = this.workspace.classList.toggle('cap-collapsed');
      this.capabilitiesToggle.classList.toggle('active', !collapsed);
    });
    this.chatPanelToggle.addEventListener('click', () => {
      const collapsed = this.workspace.classList.toggle('chat-collapsed');
      this.chatPanelToggle.classList.toggle('active', !collapsed);
    });

    // Chat input
    this.sendBtn.addEventListener('click', () => this.handleUserSubmit(this.chatInput.value));
    this.chatInput.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') this.handleUserSubmit(this.chatInput.value);
    });

    // Image: picker, paste, and drag-and-drop all reach the same handler.
    this.attachFileBtn.addEventListener('click', () => this.imageUploadInput.click());
    this.imageUploadInput.addEventListener('change', (e) => this.handleImageUpload(e));

    // Paste is bound on the document, not just the input, so an image can be
    // pasted without first clicking into the text box.
    document.addEventListener('paste', (e) => this.handlePaste(e));

    document.addEventListener('dragover', (e) => {
      e.preventDefault();
      this.body.classList.add('is-dragging');
    });
    document.addEventListener('dragleave', (e) => {
      // Only clear when the pointer actually leaves the window, otherwise
      // moving across child elements flickers the overlay.
      if (e.relatedTarget === null) this.body.classList.remove('is-dragging');
    });
    document.addEventListener('drop', (e) => this.handleDrop(e));

    // Screen capture and do-not-disturb
    if (this.screenBtn) {
      this.screenBtn.addEventListener('click', () => this.describeScreen());
    }
    if (this.dndBtn) {
      this.dndBtn.addEventListener('click', () => this.toggleDnd(60));
    }

    // History search
    this.historySearch.addEventListener('input', () => {
      const value = this.historySearch.value;
      this.clearSearchBtn.classList.toggle('hidden', !value);
      this.renderHistory(value);
    });
    this.clearSearchBtn.addEventListener('click', () => this.clearSearch());
    this.clearHistoryBtn.addEventListener('click', () => this.clearHistory());

    // Confirmation modal
    this.confirmAcceptBtn.addEventListener('click', () => this.acceptConfirm());
    this.confirmCancelBtn.addEventListener('click', () => {
      this.pendingConfirm = null;
      this.confirmModal.classList.add('hidden');
    });

    // WhatsApp notice
    this.closeWaModalBtn.addEventListener('click', () => this.waModal.classList.add('hidden'));

    if ('Notification' in window && Notification.permission === 'default') {
      Notification.requestPermission();
    }
  }

  escapeHTML(str) {
    return String(str ?? '').replace(/[&<>'"]/g,
      tag => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[tag] || tag)
    );
  }
}

window.addEventListener('DOMContentLoaded', () => {
  window.JarvisApp = new JarvisAssistant();
});
