# Real-Time Multilingual Speech to Text

A self-hosted, real-time speech-to-text web application built with **FastAPI**, **faster-whisper** (or **Groq Whisper API**), **PostgreSQL (Neon)**, and a lightweight vanilla HTML/CSS/JS dashboard. Supports **English**, **Hindi**, **Kannada**, and **Hinglish (Hindi + English)** with live streaming previews, high-accuracy final transcripts, and full CRUD history management.

---

## Architecture

```
+-------------------------------------------------------------------+
|                        Browser (Vanilla JS)                       |
|  getUserMedia -> Low-pass + 16 kHz PCM16 -> AudioWorklet/Fallback |
+-------------------+---------------------------+-------------------+
                    |                           |
         WS /ws/transcribe              HTTP /api/transcriptions
                    |                           |
                    v                           v
+-------------------------------------------------------------------+
|                   FastAPI Backend (Single App)                    |
|                                                                   |
|  - StaticFiles ("/") serves frontend/                             |
|  - WebSocket router: 10s rolling partial + full-audio final pass  |
|  - REST router + SQLAlchemy 2.x CRUD                              |
|  - Switchable STT: faster-whisper (local) OR Groq API (groq)      |
+-------------------+---------------------------+-------------------+
                    |                           |
                    | (if STT_PROVIDER=groq)    |
                    v                           v
      +--------------------------+  +---------------------------+
      | Groq Audio API           |  | PostgreSQL (Neon Cloud)   |
      | whisper-large-v3-turbo   |  | transcriptions table      |
      +--------------------------+  +---------------------------+
```

---

## Features

- **Switchable STT Provider:** Runs self-hosted `faster-whisper` locally (`STT_PROVIDER=local`) or offloads inference to Groq's Whisper API (`STT_PROVIDER=groq`) for 512 MB RAM cloud hosts like Render.
- **Multilingual Live STT:** Supports **English (`en`)**, **Hindi (`hi`)**, **Kannada (`kn`)**, **Hinglish (`hinglish` -> Whisper `hi` with mixed-script prompt)**, and **Auto (`auto`)** detection.
- **One-Time Auto Language Lock:** In `local` `auto` mode, detects the language once after ~5 seconds of speech (`language_probability >= 0.6`), locks it for the rest of the session, and displays it in the UI.
- **Two-Pass Accuracy:** Fast partial live previews (`beam_size=1` locally every ~2 s, or Groq API every ~4 s), followed by a high-accuracy final pass on stop (`beam_size=5`, `best_of=5`, VAD filtering, and hallucination suppression).
- **Audio Quality Controls:** Browser echo cancellation, noise suppression, auto gain control, 3-tap anti-alias low-pass downsampling to 16 kHz PCM16, live RMS level meter, and a "mic too quiet" hint.
- **Full CRUD History Dashboard:** Search (`ILIKE`), filter by language, pagination, copy to clipboard, manual add form, edit modal, and delete confirmation.
- **Single-Container Deployment:** FastAPI serves both the API/WebSocket and static frontend for zero-CORS single-service hosting.

---

## Tech Stack

- **Backend:** Python 3.11, FastAPI, Uvicorn, SQLAlchemy 2.x, Pydantic v2, `psycopg2-binary`, `httpx`
- **STT Engine:** `faster-whisper` (`CTranslate2`, CPU `int8`) or Groq OpenAI-compatible Audio API (`whisper-large-v3-turbo`), `numpy`
- **Database:** PostgreSQL (Neon)
- **Frontend:** Vanilla HTML, CSS, JavaScript (`AudioWorklet` with `ScriptProcessor` fallback, WebSocket, Fetch API)
- **Container / Hosting:** Docker (`python:3.11-slim`) on Hugging Face Spaces, or Python native on Render

---

## Local Setup

### Prerequisites
- Python 3.11 (recommended for prebuilt `faster-whisper` / `ctranslate2` wheels)
- A PostgreSQL database URL (e.g. from [Neon](https://neon.tech))

### Windows (PowerShell)

```powershell
cd speech-to-text\backend
py -3.11 -m venv .venv311
.\.venv311\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
# Edit .env and set DATABASE_URL (and GROQ_API_KEY if using STT_PROVIDER=groq)
uvicorn app.main:app --reload
```

### macOS / Linux

```bash
cd speech-to-text/backend
python3.11 -m venv .venv311
source .venv311/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Edit .env and set DATABASE_URL (and GROQ_API_KEY if using STT_PROVIDER=groq)
uvicorn app.main:app --reload
```

Open **http://127.0.0.1:8000/** in your browser (or **http://127.0.0.1:8000/docs** for interactive OpenAPI docs).

---

## Environment Variables

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `DATABASE_URL` | Yes | — | PostgreSQL connection string (Neon `postgres://` or `postgresql://` URLs are normalized to `postgresql+psycopg2://`). |
| `STT_PROVIDER` | No | `local` | `"local"` (self-hosted `faster-whisper`) or `"groq"` (Groq Whisper API; skips importing/loading local model). |
| `WHISPER_MODEL` | No | `small` | Local Whisper model size (`base`, `small`, `medium`, `large-v3-turbo`, `large-v3`) when `STT_PROVIDER=local`. |
| `GROQ_API_KEY` | If `groq` | — | Groq API key required when `STT_PROVIDER=groq`. |
| `GROQ_MODEL` | No | `whisper-large-v3-turbo` | Groq audio transcription model when `STT_PROVIDER=groq`. |
| `PORT` | No | `7860` | Listening port used by the container / cloud start command. |

---

## API Reference

| Method | Endpoint | Description |
| --- | --- | --- |
| `GET` | `/health` | Health check (`{"status": "ok"}`). |
| `POST` | `/api/transcriptions` | Create a transcription (`{text, language?, duration_seconds?}`) -> `201`. |
| `GET` | `/api/transcriptions` | Paginated list (`?search=`, `?language=`, `?page=1`, `?page_size=10`), newest first. |
| `GET` | `/api/transcriptions/{id}` | Fetch a single transcription (`404` if missing). |
| `PUT` | `/api/transcriptions/{id}` | Partial update of `text` and/or `language`. |
| `DELETE` | `/api/transcriptions/{id}` | Delete a transcription (`204`). |
| `WS` | `/ws/transcribe` | Real-time PCM16 audio streaming and transcription. |

---

## How Real-Time Transcription Works

1. The browser captures mono mic audio via `getUserMedia` (`echoCancellation`, `noiseSuppression`, `autoGainControl`), applies a 3-tap low-pass anti-alias filter + bin averaging to downsample to **16 kHz**, and streams **16-bit PCM** chunks (~250 ms each) over `/ws/transcribe`.
2. After `{"type": "start", "language": "..."}`, the server buffers incoming PCM frames (capped at 5 minutes / ~9.6 MB).
3. Every ~2 seconds (`local`) or ~4 seconds (`groq`), a background thread (`loop.run_in_executor`) transcribes a ~10 s rolling window (with ~1 s overlap), skipping silent windows below the RMS threshold and filtering obvious hallucinations. In `groq` mode, HTTP 429 rate limits or transient partial errors are skipped gracefully so recording continues.
4. In `local` `auto` mode, the server waits for ~5 seconds of speech, locks the detected language once if `language_probability >= 0.6`, notifies the UI with `{"type": "language", "code": "..."}`, and reuses that language for the remainder of the session.
5. On `{"type": "stop"}`, the server runs the final pass over the full recording (wrapping PCM16 into an in-memory WAV for Groq, or running `beam_size=5`, `best_of=5`, Silero VAD locally), saves non-empty results to PostgreSQL, and sends `{"type": "final", "id", "text", "language", "duration"}`.

---

## Accuracy Tips

- **Use a headset or close microphone:** Reducing room echo and background fan noise greatly improves recognition and avoids silence hallucinations.
- **Speak one language at a time:** Keep each recording in one primary language when possible; when mixing Hindi and English, select **Hinglish (Hindi + English)**.
- **Choose the language manually for best results:** Selecting **English**, **Hindi**, **Kannada**, or **Hinglish** skips auto-detection and applies the matching script prompt immediately. **Auto** needs ~5 seconds of speech to lock a language locally.
- **Model size trade-offs (`WHISPER_MODEL`):**
  - `base` (~150 MB): fastest startup and lowest CPU usage, best for quick English tests.
  - `small` (~500 MB, default): balanced speed and accuracy for English, Hindi, and Kannada on CPU.
  - `medium` (~1.5 GB): stronger Hindi and Kannada accuracy, noticeably slower on 2 vCPU hosts.
  - `large-v3-turbo` (~1.6 GB): high multilingual accuracy with much lower latency than `large-v3`.
  - `large-v3` (~3.1 GB): highest accuracy, slowest on CPU.

---

## Deploying to Hugging Face Spaces (Docker + Neon)

1. **Create a Neon database:** Sign up at [neon.tech](https://neon.tech), create a project, and copy your `postgresql://...` connection string (keep `sslmode=require`).
2. **Create a Hugging Face Space:** Choose **Docker** as the Space SDK and free **CPU basic (2 vCPU, 16 GB RAM)** hardware.
3. **Add the Space README header:** Copy the YAML frontmatter from [`docs/HF_README_HEADER.md`](docs/HF_README_HEADER.md) to the top of your Space's `README.md`.
4. **Configure Secrets & Variables in Space Settings:**
   - **Secret:** `DATABASE_URL` = your Neon connection string.
   - **Variable (optional):** `WHISPER_MODEL` = `small` (or `base` / `medium`), `STT_PROVIDER` = `local`.
5. **Push the repository:** Push `speech-to-text/` contents (including `Dockerfile`, `.dockerignore`, `backend/`, and `frontend/`) to the Space repo. Hugging Face builds the Docker image, pre-downloads the Whisper model, and serves the app on port `7860`.

---

## Deploying to Render (Free 512 MB Tier with Groq)

Render's free tier provides **512 MB RAM**, which cannot load local Whisper weights. Use `backend/requirements-cloud.txt` (which excludes `faster-whisper`) and `STT_PROVIDER=groq`:

1. Create a **Neon** PostgreSQL database and copy its `DATABASE_URL`.
2. Create a **Web Service** on [Render](https://render.com) connected to your GitHub repo:
   - **Root Directory:** `speech-to-text/backend`
   - **Runtime:** Python 3.11
   - **Build Command:** `pip install -r requirements-cloud.txt`
   - **Start Command:** `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
3. Add **Environment Variables** in Render:
   - `DATABASE_URL` = your Neon connection string
   - `STT_PROVIDER` = `groq`
   - `GROQ_API_KEY` = your Groq API key
   - `GROQ_MODEL` = `whisper-large-v3-turbo`
4. Deploy and open your `https://<service>.onrender.com` URL.

---

## Limitations

- **Free-tier host limits:** On Render's free 512 MB tier, local Whisper cannot fit in RAM (use `STT_PROVIDER=groq`), and free instances spin down after ~15 minutes of inactivity (causing a cold start on the next request). Groq's free API also enforces request-per-minute limits; partial HTTP 429s are skipped automatically while keeping the final transcription intact.
- **CPU inference latency:** On self-hosted 2 vCPU hosts (`STT_PROVIDER=local`), larger models (`medium`, `large-v3`) will have noticeable latency on final transcription.
- **Session cap:** Sessions are capped at **5 minutes** to bound memory usage and keep request payloads small.
- **No auth:** Designed as a single-user/shared transcription dashboard without login accounts.

---

## Screenshots

- `[Screenshot placeholder: Live recorder transcribing Hindi / Kannada / Hinglish]`
- `[Screenshot placeholder: Transcription history dashboard with search, filter, and edit modal]`
