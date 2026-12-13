<div align="center">

#  J.A.R.V.I.S.AI Voice Assistant

**Just A Rather Very Intelligent System**

A privacy-first, wake-word voice assistant that *actually controls your system* —
WhatsApp, mail, media, files, apps and more.

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=for-the-badge&logo=fastapi&logoColor=white)
![MongoDB](https://img.shields.io/badge/MongoDB-47A248?style=for-the-badge&logo=mongodb&logoColor=white)
![JavaScript](https://img.shields.io/badge/JavaScript-Vanilla-F7DF1E?style=for-the-badge&logo=javascript&logoColor=black)

</div>

---

## Preview

![J.A.R.V.I.S. voice assistant interface on desktop and mobile](docs/images/project-preview.jpg)

##  Overview

J.A.R.V.I.S. is a full-stack personal AI assistant that runs locally on your machine.
Speak **"Hey Jarvis"** and it listens, thinks, and acts — controlling your system in
real time while streaming natural voice responses back to you.

Unlike cloud-only assistants, J.A.R.V.I.S. keeps your data local: contacts, DND state
and credentials stay on your machine, and every feature **degrades gracefully** when an
optional dependency is missing — the assistant reports what's unavailable instead of crashing.

##  Features

###  Voice
- **Wake-word detection** — "Hey Jarvis" activates it, locally or via the browser
- **Real-time voice conversation** powered by [Retell AI](https://retellai.com)
- **Multilingual support** — speak to it in your language

###  System Control
| Capability | What it can do |
|------------|----------------|
|  WhatsApp | Send messages (fully automated with `pywhatkit`, or pre-filled & safe by default) |
|  Mail | Read & send email (IMAP / SMTP) |
|  Media | Play/pause, volume, brightness, precise levels on Windows (`pycaw`) |
|  Files | Open, search & manage files |
|  Apps | Launch and control applications |
|  Clipboard | Read & write the clipboard |
|  Weather | Live weather updates |
|  Scheduler | Reminders & scheduled tasks (APScheduler) |
|  DND | Do-not-disturb mode with persistent local state |
|  Auth | Owner-only access via password hash **and** voice passphrase |

### Frontend
- Futuristic HUD-style UI (Orbitron + Inter, Lucide icons)
- Volume/brightness overlay HUD, top-bar status, owner mode
- WebSocket-based live streaming to the FastAPI backend

##  Architecture

```
┌─────────────────┐   WebSocket / REST   ┌──────────────────────┐
│  Frontend (JS)  │ ◄──────────────────► │   FastAPI Backend    │
│  index.html     │                      │      main.py         │
│  app.js         │                      │  ┌────────────────┐  │
│  style.css      │                      │  │  Router (LLM)  │  │
└─────────────────┘                      │  └───────┬────────┘  │
                                         │          ▼           │
       "Hey Jarvis" ────►                │  22 capability modules │
                                         │  (whatsapp, mail,     │
                                         │   media, files, …)    │
                                         │          ▼           │
                                         │      MongoDB         │
                                         └──────────────────────┘
```

- **22 backend modules** — each capability is isolated and independently optional
- **Graceful degradation** — missing packages are reported, never fatal
- **Config-driven** — one `.env` file controls providers, keys and owner settings

##  Quick Start

### 1. Clone & set up

```bash
git clone https://github.com/Ayesha-Ramzan/J.A.R.V.I.S.-AI-Voice-Assistant.git
cd J.A.R.V.I.S.-AI-Voice-Assistant/backend

python -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate

pip install -r requirements.txt
```

### 2. Configure environment

Copy the template and fill in your keys:

```bash
cp .env.example .env
```

```env
MONGODB_URI=your_mongodb_connection_string
LLM_PROVIDER=anthropic          # or groq
LLM_API_KEY=your_llm_key
GROQ_API_KEY=your_groq_key
RETELL_API_KEY=your_retell_key
OWNER_PASSWORD_HASH=your_bcrypt_hash
OWNER_VOICE_PASSPHRASE=your_secret_phrase
MAIL_ADDRESS=you@example.com
MAIL_PASSWORD=your_app_password
```

### 3. Run

```bash
uvicorn main:app --reload --port 8000
```

Open **http://localhost:8000**, say **"Hey Jarvis"** — and you're talking to your own AI. 🎙️

##  Project Structure

```
J.A.R.V.I.S.-AI-Voice-Assistant/
├── backend/
│   ├── main.py               # FastAPI app, WebSocket & REST endpoints
│   ├── router.py             # LLM intent routing
│   ├── llm.py                # Pluggable LLM providers
│   ├── auth.py               # Owner authentication (password + voice)
│   ├── capabilities.py       # Capability registry
│   ├── retell_voice.py       # Real-time voice via Retell AI
│   ├── wake_word.py          # Local wake-word detection
│   ├── whatsapp.py / mail / weather / media / files / …
│   ├── db.py                 # MongoDB layer
│   └── requirements.txt
│   └── frontend/
│       ├── index.html            # Futuristic HUD UI
│       ├── app.js            # WebSocket client & interactions
│       └── style.css
└── .gitignore
```

## Security Notes

- `.env` is **git-ignored** — real credentials never leave your machine
- `contacts.json` and runtime state are local-only
- Owner access requires both a password hash and a voice passphrase
- WhatsApp sends are pre-filled by default (you press Enter) unless automation is explicitly enabled

## Contributing

1. Fork the repo
2. Create your branch (`git checkout -b feature/amazing-feature`)
3. Commit changes (`git commit -m "Add amazing feature"`)
4. Push (`git push origin feature/amazing-feature`)
5. Open a Pull Request

## License

Distributed under the MIT License. See `LICENSE` for more information.

---

<div align="center">

** Star this repo if J.A.R.V.I.S. helps you!**

*Built with ❤️ by [Ayesha Ramzan](https://github.com/Ayesha-Ramzan)*

</div>


### 🧠 Intelligence
- **LLM-powered reasoning** — pluggable providers (Anthropic / Groq) via a single `.env` switch
- **Smart routing** — intents are classified and dispatched to the right capability
- **Vision** — ask "what's on my screen?" and it sees (with automatic screenshot downscaling)
