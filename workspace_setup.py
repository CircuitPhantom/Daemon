#!/usr/bin/env python3
"""Run on the SERVER once: builds Daemon's workspace container (workspace.py), makes its token and turns it on.

  python workspace_setup.py            build the image (first time: 5-15 minutes, ~1.5 GB) and start the workspace
  python workspace_setup.py --rebuild  build the image again (newer packages / Chromium) and recreate the container
  python workspace_setup.py --off      turn it off and stop the container (the image and /work stay)

Needs Podman:  sudo apt install podman
Then turn on the tools in the dashboard: Settings > Tools > ws_run and browser. Restart the server afterwards:
systemctl --user restart daemon
"""
import re
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

import model_config

NAME = "DAEMON_WORKSPACE_TOKEN"
HERE = Path(__file__).resolve().parent


def read_env():
    try:
        return model_config.ENV_PATH.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def current_token():
    for line in read_env().splitlines():
        m = re.match(rf"\s*(?:export\s+)?{NAME}\s*=\s*(.*)$", line)
        if m:
            return m.group(1).strip().strip("'\"")
    return ""


def write_token(tok):
    lines = [l for l in read_env().splitlines() if not re.match(rf"\s*(?:export\s+)?{NAME}\s*=", l)]
    lines.append(f"{NAME}={tok}")
    model_config.atomic_write(model_config.ENV_PATH, "\n".join(lines) + "\n")      # mode 600


def main():
    model_config.load()
    w = model_config.workspace_cfg
    engine = shutil.which(w["engine"] or "podman")
    if "--off" in sys.argv:
        w["enabled"] = False
        model_config.save()
        if engine:
            subprocess.run([engine, "stop", w["container"]], capture_output=True)
        print("The workspace is off. Restart the server: systemctl --user restart daemon")
        return 0
    if not engine:
        print(f"{w['engine'] or 'podman'} is not installed. Install it first:  sudo apt install podman")
        return 1
    src = HERE / "workspace"
    if not (src / "Containerfile").exists() or not (src / "browserd.py").exists():
        print(f"{src}/Containerfile and browserd.py are missing: copy the workspace folder next to server.py")
        return 1
    have = subprocess.run([engine, "image", "exists", w["image"]]).returncode == 0
    if "--rebuild" in sys.argv or not have:
        print(f"Building {w['image']} (the first time takes a while: Debian, Python packages, Chromium)...\n")
        r = subprocess.run([engine, "build", "-t", w["image"], "-f", str(src / "Containerfile"), str(src)])
        if r.returncode != 0:
            print("\nThe build failed (see above). Nothing was changed.")
            return 1
        subprocess.run([engine, "rm", "-f", w["container"]], capture_output=True)    # the next start uses the new image
    tok = current_token()
    if len(tok) < 16:
        tok = secrets.token_urlsafe(32)
        write_token(tok)
        subprocess.run([engine, "rm", "-f", w["container"]], capture_output=True)    # it must start with the new token
    w["enabled"] = True
    model_config.save()
    model_config.load()                                                             # picks the token up from .env
    import workspace
    print("\nStarting the workspace...")
    err = workspace.ensure(browser=True)
    if err:
        print("Error:", err)
        return 1
    out = workspace.ws_run("python3 --version && node --version && ffmpeg -version | head -1 && echo ok", 60)
    print(out)
    if workspace.status()["lan_open"]:
        print(f"\nWarning: the workspace can reach your home network: {workspace.status()['lan_open']}")
    print(f"\nThe workspace is ready. Its folder on this server: {workspace.host_dir()}  (/work inside)")
    print("Now: restart Daemon (systemctl --user restart daemon), then turn on ws_run and browser in Settings > Tools.")
    print(f"Stop it any time with: {w['engine']} stop {w['container']}  (Daemon starts it again when a tool needs it)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
