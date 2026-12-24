# Apps in the chat

Ask for something you can use instead of read ("make me a loan calculator", "a quiz with these words", "a board for my packing
list") and Daemon draws a small interactive page right in the chat, with the `show_app` tool (on in the Assistant profile).

- It keeps what you did in it: close the page, open it on your phone, it is still there. **Your apps** on the start screen has them all.
- "Add a column for the price" changes the app; new data goes in without starting it again.
- An app can have buttons that send Daemon a message. That works only right after you tapped in the app.
- **Larger** fills the screen, **Start again** forgets what you did in it. When an app has an error, **Let Daemon fix it** sends the error back.

## Safety
An app runs in a sandboxed frame without internet: it cannot reach the dashboard, your PIN session, other apps or any website, so it
cannot send anything away. It gets only the data Daemon put in it.

## Apps of MCP servers
[MCP servers](mcp.md) can bring their own interface (MCP Apps, specification 2026-01-26): it is shown the same way, below the answer.
Such an app may load only from the addresses its server names, and may call only tools of its own server, with the same approvals as always.

Apps are in `apps/` next to `config.yaml` (override: `DAEMON_APPS`) and part of `backup.sh`.
