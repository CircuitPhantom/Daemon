# Daemon

[![tests](https://github.com/CircuitPhantom/Daemon/actions/workflows/tests.yml/badge.svg)](https://github.com/CircuitPhantom/Daemon/actions/workflows/tests.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**A self-hosted voice and chat assistant that can actually do things.** Talk or type to it from a browser, your phone or Signal;
it answers with a cloud language model of your choice and uses tools on your behalf: run commands, read and write files, search the web,
manage a calendar and reminders, play Spotify, call you on the phone, use [MCP servers](docs/mcp.md), and (opt-in) use your desktop with mouse and keyboard.

**Website:** https://circuitphantom.github.io/Daemon/

![The start screen: the day on one line, plans above it and Daemon's own work below](docs/images/dashboard.png)

> Status: personal project, shared as is. This branch (`main`) is the **Linux** version, developed on Arch + Hyprland with the server on Debian.

> **Using Windows?** Daemon has a Windows 10/11 port with PowerShell setup scripts and Windows computer control. It lives in the [`windows` branch](https://github.com/CircuitPhantom/Daemon/tree/windows), so clone that one instead:
> `git clone -b windows https://github.com/CircuitPhantom/Daemon.git`

## Features
- **Voice and text chat** from the web dashboard, an installable phone app (PWA with Share-menu support) and Signal
- **Tool calling**: shell, files, web search, calendar, reminders, inbox, background jobs, Spotify, media keys, clipboard, apps, screenshots, [computer control](FEATURES.md#3-computer-control-computer-tool---two-switches-both-off-by-default)
- **Safe by default**: tool profiles (Off / Read only / Assistant / Desktop / Full), approval for risky actions, PIN for the dashboard, secrets kept in `.env`
- **Laptop agent** (`daemon-agent.py`): Daemon runs on an always-on machine at home, the laptop lends it a microphone, speakers and hands
- **Live calls**: realtime speech-to-text, it hears when you are done, can be interrupted, shows cards while you talk, looks through your camera ([more](docs/live-voice.md))
- **Control mode**: it works on your laptop while you are still talking ([more](docs/control-mode.md))
- **Automation**: cron-style scheduled tasks, [event triggers](docs/triggers.md), background jobs, morning plan, evening summary, reminders that wait for your "done", phone calls through Twilio
- **Grows with you**: [MCP servers](docs/mcp.md), [small tools it writes itself](docs/own-tools.md) (you approve each one), its own [workspace container](docs/workspace.md) with a browser you can watch live and take over
- **Apps in the chat**: calculators, boards, quizzes it draws for you, which keep their state ([more](docs/apps.md))
- **Hard to trick**: text from web pages and files cannot make it act without your yes, with a self-test ([more](docs/outside-text.md))
- **Speaks up by itself**, if you want: notices what does not fit in your plans and picks the right moment ([more](docs/ideas.md))
- **Knows itself**: ask what its tasks found, what it did or how to switch something on ([more](docs/tasks.md))
- **Undo** for what it changed in your calendar, reminders, notes, memory and files
- **Start screen**: your day on one line (your plans above, Daemon's own work below), what comes next, recent chats and how the server is doing
- **Voice**: wake word ("hey daemon"), local Whisper or cloud speech-to-text, Kokoro / Edge / ElevenLabs voices
- **Memory** in [pages](docs/memory.md) about you, your projects and people; photo and PDF uploads, any OpenAI-compatible provider (Anthropic, OpenAI, Groq, NVIDIA, OpenRouter, Fireworks...)

## How it fits together
```
 phone / browser / Signal ──► server (FastAPI, port 8000) ──► cloud LLM (OpenAI-compatible)
                                   │  tools, memory, scheduler, STT/TTS
                                   └──WebSocket + token──► laptop agent (mic, speakers, desktop tools)
```
One computer is enough. The laptop agent is only needed when the server runs somewhere else.

## Requirements
Linux (Windows: see the [`windows` branch](https://github.com/CircuitPhantom/Daemon/tree/windows)), Python 3.10+, an API key of an LLM provider that supports tool calling, and about 2 GB of disk and 2-4 GB of RAM for the
speech models (CPU only, no GPU needed). Microphone, phone, Signal, Twilio and Spotify are all optional.

## Quick start
```bash
git clone https://github.com/CircuitPhantom/Daemon.git
cd Daemon
./setup.sh                                  # system packages, venv, Python packages, dashboard libraries
cp config.example.yaml config.yaml
cp .env.example .env && chmod 600 .env
$EDITOR .env config.yaml                    # DAEMON_LLM_API_KEY in .env; llm.base_url and llm.model in config.yaml
venv/bin/python doctor.py                   # what is missing?
./install-service.sh                        # run in the background (or: venv/bin/python -m uvicorn server:app --port 8000)
```
Open <http://127.0.0.1:8000>. The full walk-through is in [docs/getting-started.md](docs/getting-started.md).

## Documentation
| | |
|---|---|
| [Getting started](docs/getting-started.md) | Requirements, install, first chat, where files live, updating |
| [LLM providers](docs/llm-providers.md) | Base URLs, picking a model, privacy |
| [Voice and wake word](docs/voice.md) | Speech-to-text, text-to-speech engines, "hey daemon" |
| [Live calls](docs/live-voice.md) | Live listening, camera, only my voice, cards, jobs during a call |
| [Remote access and phone app](docs/remote-access.md) | Tailscale, HTTPS, installing the PWA |
| [Laptop agent](docs/laptop-agent.md) | Server + laptop layout, desktop tools, computer control |
| [Control mode](docs/control-mode.md) | Daemon works on your laptop while you talk |
| [Signal](docs/signal.md) | Registering the bot number, commands |
| [Phone calls](docs/phone-calls.md) | Twilio: Daemon calls you, you call Daemon |
| [Spotify](docs/spotify.md) | App keys, one-time login, devices |
| [Scheduled tasks](docs/tasks.md) | Cron tasks, background jobs, reminders |
| [Memory](docs/memory.md) | Pages, learning from chats, correcting it |
| [Event triggers](docs/triggers.md) | Do something when a page, a price, a repository... changes, webhooks |
| [MCP servers](docs/mcp.md) | Tools of other services and programs |
| [Apps](docs/apps.md) | Interactive pages in the chat, MCP Apps |
| [Text from outside](docs/outside-text.md) | How it is kept from acting on what a page tells it |
| [Speaks up by itself](docs/ideas.md) | What it notices, when and where it tells you |
| [Own tools, undo, promises](docs/own-tools.md) | Tools Daemon writes itself, taking things back, asking about your plans |
| [Workspace](docs/workspace.md) | Daemon's own container with a browser |
| [Troubleshooting](docs/troubleshooting.md) | Common errors |
| [FEATURES.md](FEATURES.md) | All tools, web search, jobs, computer control, `.env` |
| [MIGRATION.md](MIGRATION.md) | Moving Daemon to a home server |

## Configuration
- `config.yaml` holds settings; the server reloads it on the next message. `config.example.yaml` lists every option with its default.
- `.env` holds secrets. In `config.yaml` write `api_key: ${DAEMON_LLM_API_KEY}` or leave key, token, secret, password, phone number
  and account fields empty; they are filled from `DAEMON_<SECTION>_<FIELD>`. A real environment variable beats `.env`.
- `python secrets_to_env.py` (dry run) / `--apply` moves the secrets of an existing `config.yaml` into `.env`.
- Neither file is ever committed (see `.gitignore`).

## Security
Daemon can run commands and control your desktop on behalf of a language model. Treat it accordingly.
- Listen on `127.0.0.1` (the default) and reach it through Tailscale or a reverse proxy with TLS. Never expose port 8000 to the internet. Set a PIN.
- Risky tools (`execute_command`, `write_file`, `send_file`, `screenshot` by default) ask for your approval (`security.confirm_tools`), and `computer` asks before the first action of each turn; scheduled tasks and
  background jobs never get them.
- Computer control needs two switches: the tool enabled on the server and `--allow screen_input` on the laptop agent.
  `touch ~/.daemon-stop` on the laptop is an emergency brake.
- Your prompts and tool results go to the LLM provider you configure. Check its data-retention terms ([details](docs/llm-providers.md#privacy)).
- Report vulnerabilities privately, see [SECURITY.md](SECURITY.md).

## Tests
```bash
python3 -m pip install -r requirements.txt
tests/run.sh              # all tests, in a scratch copy
tests/run.sh tjobs tllm   # some of them
```
The tests use stubs for the speech and LLM libraries, so no models, network or API keys are needed. They do need `node` and `ffmpeg` on the PATH.

## Third-party software and services
The only third-party files in this repository are the dashboard's fonts, Familjen Grotesk and Atkinson Hyperlegible Next (`static/fonts/`, also on the website; SIL OFL 1.1). Dependencies are installed by `pip` / `setup.sh` under their own licenses:
FastAPI, Uvicorn, Pydantic, PyYAML, Requests, NumPy, Pillow, pypdf (permissive licenses), faster-whisper and the Whisper models (MIT),
pykokoro and the Kokoro voice model (Apache 2.0). The dashboard libraries three.js (MIT), marked (MIT) and highlight.js (BSD-3-Clause)
are downloaded from jsDelivr by `setup.sh`. The dashboard loads nothing from third-party servers at runtime.

Optional online services follow their own terms, which you accept by enabling them: your LLM provider, OpenRouter, ElevenLabs, Groq, Twilio, MCP servers you add, Spotify
(Web API), Brave Search. Two features rely on unofficial access and may break or be restricted by the provider at any time:
the free Edge voice (`edge-tts`, Microsoft's online voices) and the DuckDuckGo fallback of `web_search`. Use a Brave key or your own SearXNG
for search if you want a supported path. The favicon is the "alien monster" emoji from Noto Emoji (Google; Apache 2.0 / SIL OFL 1.1). Spotify and other names are trademarks of their owners; this project is not affiliated with them.

## License
MIT, see [LICENSE](LICENSE). Contributions: [CONTRIBUTING.md](CONTRIBUTING.md).
