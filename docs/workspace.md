# Workspace: Daemon's own computer on the server

When your laptop is off, Daemon can still do computer work in its own Linux **workspace**: a Podman container on the
server with the usual tools and a headless web browser. Two tools use it:

| Tool | What it does |
|---|---|
| `ws_run` | Runs a command: Python 3 (pandas, numpy, matplotlib, requests, bs4, openpyxl, python-docx, pypdf, pillow), Node.js, ffmpeg, ImageMagick, pandoc, git, curl, sqlite3, jq, and the internet. Scripts, file conversion, data work, downloads |
| `browser` | Uses websites with a real Chromium: `open`, `state`, `text`, `click`, `type`, `select`, `press`, `scroll`, `back`, `screenshot`, `tabs`, `tab`, `close`. Each result lists the page's elements as `[1] button Sign in`; the model uses that number as `ref` |

The container's `/work` folder is `<Daemon folder>/workspace` on the server (`~/Documents/Daemon/workspace` by default),
so `read_file`, `write_file`, `list_directory` and `send_file` reach what it makes as `workspace/...`. Browser downloads
land in `workspace/downloads/`. Files you sent to Daemon are in `/uploads` (read only).

## Setup (on the server)

```bash
sudo apt install podman nftables
cd ~/daemon
python workspace_setup.py          # builds the image (first time 5-15 min, ~1.5 GB), makes the token, starts it
systemctl --user restart daemon
```

Then turn on **ws_run** and **browser** in Settings > Tools. Daemon starts the container at start-up and whenever a
tool needs it; `podman stop daemon-ws` stops it. When the container runs but cannot be reached (its network helper is
gone), Daemon starts it again by itself; what was running inside is ended by that. `python workspace_setup.py --rebuild` builds the image again with newer
packages; `--off` turns it off.

## Watch it, take over, give it back

When Daemon uses the browser, **Watch Daemon in the browser** appears in the chat. It opens a small live picture of the page. **Take over** gives
you the mouse and keyboard, for a login, a code or a CAPTCHA; Daemon waits meanwhile. **Give it back** and it goes on from the page as you
left it. When you are gone for 90 seconds it goes on by itself. On a phone, use the text field below the picture.

What you type is not logged and not shown to the model, and it only sees *that* a password field is filled in. After an update Daemon
puts the new browser service into the container by itself; the image does not have to be built again.

## Safety

- The container sees only `/work` and (read only) `/uploads`: not Daemon's code, not `.env`, not your home folder.
- Limits: 2 GB memory, 2 CPUs, 512 processes (`workspace.memory`, `workspace.cpus`). A `ws_run` command is stopped
  after a minute unless the model asks for more (up to 10 minutes).
- The browser service listens on `127.0.0.1` only and needs the token from `.env` (`DAEMON_WORKSPACE_TOKEN`). It closes
  Chromium after 10 minutes without use. Its cookies (logins) are kept in `workspace/.browser/state.json`.
- The container can use the internet but not your home network (router, other computers, the server itself), so a website
  cannot talk the model into opening those. This needs nftables on the server (`sudo apt install nftables`); without it
  Daemon warns you in the log and in `/status`. `workspace.block_lan: false` allows the home network.
- The tools do not ask for your OK by default; tick `ws_run` or `browser` under Settings > "Ask before risky tools" if you
  want to approve them. One OK covers the whole answer.
- The model is told never to pay, post or delete anything you did not ask for, and never to type a password you did not
  give it for that task.

## config.yaml

```yaml
workspace:
  enabled: true
  engine: podman
  image: localhost/daemon-workspace
  container: daemon-ws
  dir: ''            # empty = <Daemon folder>/workspace
  port: 8765         # the browser service, 127.0.0.1 only
  memory: 2g
  cpus: '2'
  block_lan: true
  cmd_timeout: 60
```

Background jobs (`start_job`) can use the workspace too: add `ws_run` and `browser` to `jobs.tools`.
