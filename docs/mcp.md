# MCP servers

An [MCP](https://modelcontextprotocol.io) server gives the model the tools of another service or program. Daemon speaks the 2026-07-28 protocol and the older ones with a handshake (2024-11-05 to 2025-11-25).

## Add one
Settings > MCP > Add a server:
- **On the web**: a name, the address and a token if it needs one. GitHub: `https://api.githubcopilot.com/mcp/` with a fine-grained personal access token.
- **A program on the server**: the command, for example `npx -y some-mcp-server`, and its keys. This decides what runs on your server, so the dashboard allows it only with the PIN lock on. With "Run it in the workspace" it runs in Daemon's [container](workspace.md), away from your files and your home network.

Keys are saved in `.env`. The same in `config.yaml`:
```yaml
mcp:
  servers:
    github:
      url: https://api.githubcopilot.com/mcp/
      headers: {Authorization: 'Bearer ${DAEMON_MCP_GITHUB_TOKEN}'}
      confirm: auto        # auto: ask before every tool that does not call itself read-only | always | never
      background: false    # true: background jobs and scheduled tasks get the tools that need no OK
      off: []              # tools the model does not get
```

## Servers you sign in to (OAuth)
Leave the token empty. The server then shows "you have to sign in": press **Sign in**, approve on its page, and you come back to Daemon. Tokens are renewed by themselves and kept in `.env` (`DAEMON_MCP_<NAME>_OAUTH`); **Sign out** cancels them.
- Open Daemon over https for this (Tailscale); sign-in services do not send you back to a plain `http://192.168...` address.
- Some services do not let programs register themselves. Daemon then asks for a client id: make an "OAuth app" there with the callback address it shows, and paste the id (and secret).
- With phone calls set up, Daemon also describes itself at `<phone.public_url>/mcp-client.json`, for services that only read that and offer no registration. It holds only Daemon's name and callback address.
- When a server wants more rights later, or the sign-in ends, the button comes back.

## Good to know
- Every tool costs tokens in every message. Switch off the ones you do not need (at most 80 are used).
- "Read-only" is what the server says about itself. Use `always` for a server you do not fully trust, or better, do not add it.
- A tool that comes with its own interface (MCP Apps) shows it in the chat, see [apps.md](apps.md).
- Results are text from outside: they cannot make Daemon do things by themselves, see [outside-text.md](outside-text.md).
- Not supported: the HTTP+SSE transport of 2024.
