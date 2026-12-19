# Jarvis: a voice assistant for Windows (and Android)

Say "Hey Jarvis", or hold a hotkey, and speak a command. The assistant opens apps and
websites, finds files, answers questions, reads your Gmail, and writes and sends emails.
Nothing is sent until you confirm.

It is built as a small distributed system rather than one script. A **brain** service holds
all the AI and the Gmail access. Thin **clients** on the PC (and later the phone) handle the
microphone, the screen and the operating system.

## What you can say

| Say | What happens |
|---|---|
| "Open Chrome" / "open VS Code" | Starts the app. A close-but-wrong name gets "Did you mean …?" |
| "Open YouTube" / "open Gmail" | Opens the website |
| "Search for flights to Goa" | Google search in your browser |
| "Play the Interstellar trailer" | Opens the top YouTube result (or the search page without a YouTube key) |
| "Find my resume" / "open the taxes folder" | Searches your files by name and opens folders |
| "Create a folder called invoices in documents" | Creates it (only inside Desktop, Documents or Downloads) |
| "What's the capital of Australia?" | A short spoken answer |
| "Check my email" | Reads unread mail one by one (marking each as read). Then say "reply …", "next" or "stop" |
| "Email Priya that the report is ready" | Writes the email and shows it on screen. Say "send", change it by voice or by typing, or cancel |
| "Tell Rahul I'm running late" | Writes a chat message and copies it to the clipboard (it doesn't send it) |
| "Thanks" / "good morning" | A quick reply, without asking the AI |

Names like "Priya" are looked up in a contact list built from the To/Cc lines of your sent
mail (headers only, never message bodies).

## How it works

```
 Windows client (windows_client/)                    Brain (brain/, FastAPI)
 ┌───────────────────────────────┐   HTTP + token   ┌──────────────────────────────┐
 │ wake word / hotkey / typing   │ ───────────────► │ /intent: text -> one action  │──► Groq ─► Gemini ─► Mistral
 │ speech-to-text: faster-whisper│                  │ /answer, /draft-message      │       └─► local model (offline)
 │   + Silero voice detector     │ ◄─────────────── │ /gmail/* (send, read, mark)  │──► Gmail API
 │ runs the action on Windows    │   JSON action    │ /contacts (from sent mail)   │
 │ speaks replies (Windows SAPI) │                  └──────────────────────────────┘
 │ email draft card on screen    │
 └───────────────────────────────┘
 Android client (android_client/): call handling and wake word; see its README
```

1. The client hears a command (openWakeWord for "Hey Jarvis", or the push-to-talk key).
   A voice detector drops noise, and faster-whisper turns speech into text on the PC.
2. The brain asks a language model to choose **exactly one action from a fixed list** (tool
   calling), for example `send_email(to, subject, body)`. The model never runs anything itself.
3. The client checks the action's details and runs it: it opens the app, searches the
   files, or shows the email draft.

## Design decisions

- **Fixed actions, checked arguments.** The model can only pick from about 15 actions, and the
  client checks every argument before acting. A folder name can't point outside the chosen
  folder, websites come from a fixed list, and unknown or missing details get a spoken
  "please say that again" instead of a crash.
- **Nothing irreversible without a yes.** Every email is shown on screen (or read out) and
  waits for "send" or the Send button. "Yesterday" doesn't count as "yes", and a declined
  draft can't be sent by a later yes. Each email is sent at most once, even if you retry after a
  timeout.
- **Several AI providers, one offline.** Free tiers run out quickly, so the brain tries Groq,
  then Gemini, then Mistral. If all fail, it uses a small model running on the PC (llama.cpp,
  Qwen2.5 1.5B), so commands keep working without internet. A provider that can't be reached is
  skipped for 30 seconds instead of slowing down every command.
- **The keys stay on the PC.** API keys and the Gmail login live only in the brain. Without a
  token, the brain accepts requests from this PC only. Set `ASSISTANT_TOKEN` before letting
  another device use it. Errors sent to clients never include provider replies or file paths.
- **Fast where it matters.** File search uses the Windows Search index (about 0.2 s). Spoken
  replies start in about 30 ms. Small talk is answered without the AI.

## Status

| Part | State |
|---|---|
| Windows client + brain | Working and in daily use; 350+ automated tests |
| Offline fallback | Working: about 1.5–2 s per command on a GTX 1650 |
| "Writes like you" drafting | **Not active yet.** The brain can use your past messages as style examples (`/remember`, `memory.py`), but the client doesn't save what you send yet, so drafts use a neutral tone |
| Android app | Builds and its logic is unit-tested; not yet tried on a real phone. Voice commands there don't work yet: the plan is to send them to the brain instead of calling AI providers from the phone |

## Setup (Windows)

You need Python 3.10 or newer (developed on 3.13), a microphone, and at least one free API
key: [Groq](https://console.groq.com), [Gemini](https://aistudio.google.com/apikey) or
[Mistral](https://console.mistral.ai). Or use only the offline model.

**1. Install** (from the repository folder):

```bat
pip install -r requirements.txt
copy .env.example .env
```

Then open `.env` and fill in your keys.

**2. Connect Gmail** (optional; needed for mail and contacts):

1. In [Google Cloud Console](https://console.cloud.google.com), create a project, enable the
   **Gmail API**, and create an OAuth client of type **Desktop app**.
2. Download its JSON as `brain/credentials.json`. Under the OAuth consent screen, add your own
   Google account as a **test user**.
3. Sign in once: `python brain/gmail_client.py`. This opens the browser and saves
   `brain/token.json`.

While the Google app is in *Testing* mode, the sign-in expires every 7 days. The assistant
then tells you to run step 3 again.

**3. Start the brain:**

```bash
cd brain
uvicorn main:app --port 8008
```

**4. Start the assistant** (in a second terminal):

```bash
cd windows_client
python hotkey_listener.py           # voice: say "Hey Jarvis" or hold Ctrl+Alt+Space
python hotkey_listener.py --type    # type commands instead of speaking
python hotkey_listener.py --mute    # print replies instead of speaking them
```

The first start downloads the speech model (a few hundred MB, one time).

**5. Offline model** (optional): download a llama.cpp
[release](https://github.com/ggml-org/llama.cpp/releases) for Windows (Vulkan build for a GPU,
CPU build otherwise). Unzip it into `local_models/llama-vulkan` or `local_models/llama-cpu`, and
put a `.gguf` model in `local_models/` (tested with `qwen2.5-1.5b-instruct-q4_k_m.gguf`). Then:

```bash
python tools/local_llm.py           # GPU if it has room, otherwise CPU
```

The brain uses it automatically when the cloud providers fail.

### Settings (`.env`)

| Setting | Default | What it does |
|---|---|---|
| `GROQ_API_KEY`, `GEMINI_API_KEY`, `MISTRAL_API_KEY` | empty | Providers without a key are skipped |
| `LLM_PROVIDER_ORDER` | `groq,gemini,mistral` | Order to try them in; `local` is always added last |
| `YOUTUBE_API_KEY` | empty | Lets "play …" open the video itself instead of search results |
| `ASSISTANT_TOKEN` | empty | Shared secret for clients on other devices; empty = this PC only |
| `ASSISTANT_HOTKEY` | `ctrl+alt+space` | Push-to-talk key |
| `ASSISTANT_PANEL` | `1` | `0` = voice-only email confirmation, no on-screen card |
| `ASSISTANT_DEBUG` | `0` | `1` = show internal details in the console |
| `STT_MODEL` | `small.en` | Speech model; `base.en` is about 4× faster but less accurate |

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

The tests replace the microphone, hotkeys, speech, Gmail and the AI providers with fakes, so
they run anywhere and never send a real email. To measure accuracy on your own setup:

- `tools/eval_llm.py` checks which action each provider picks for a set of commands.
- `tools/record_voice_samples.py` records you saying a set of commands, and `tools/eval_stt.py`
  compares speech model settings on those recordings.

## Project layout

```
brain/                 FastAPI service: the only place AI and Gmail are used
  main.py              API routes, access check, send-once email
  llm_providers.py     Groq / Gemini / Mistral / local model, with fallback
  schemas.py           The fixed list of actions the model can choose from
  gmail_client.py      Gmail: unread mail, send, mark read, sent-mail contacts
  contacts.py          Contact list from sent-mail headers; "Priya" -> address
  memory.py            SQLite store of sent messages for style examples
windows_client/
  hotkey_listener.py   Wake word, hotkey, typing mode; the conversation flow
  executor.py          Runs an action on Windows
  file_search.py       Windows Search index, with a time-limited fallback walk
  confirm_panel.py     On-screen email draft card (tkinter)
  confirmation.py      What counts as yes / no
  speech_gate.py       Voice detector that drops noise before speech-to-text
  quick_replies.py     Small talk and "call …" without the AI
  tts.py               Speech output (Windows SAPI)
android_client/        Kotlin app: incoming calls by voice, wake word (see its README)
tools/                 Offline model launcher, accuracy tools
tests/                 pytest suite
```
