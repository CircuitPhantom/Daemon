# Memory

Daemon keeps what it learns about you on pages, not in one long list:

- **You**: how Daemon should work for you (it keeps to these), who you are, preferences, devices, routines. Every chat knows this page.
- **Projects**: one page each, with the state, decisions, facts and what is left to do.
- **People** and **Topics**.

Of the other pages every chat only knows one line. A page is opened when you mention its name (or one of its other names, for example in another
language), or when the model looks it up. So the memory can grow without making each request longer.

Daemon saves lasting things by itself while you talk, starts a page when a project comes up, and moves a fact to **Earlier** when a new one
takes its place. It does not ask each time: **Memory > Learned lately** shows what it saved and from which chat, and you can correct or delete it
there. "Undo that" works too. Passwords, keys and card numbers are refused, and text from web pages, files or tools is not to be saved.

**After a chat.** When a chat has been quiet for 20 minutes, a small request to the summary model looks for what was missed while you talked. It keeps a fact
only with your own words as proof, never a rule for how Daemon should behave, and never replaces a fact you wrote yourself. Say "off the record" or
"don't save this" in a message to keep that message out. **At night** facts Daemon saved twice, or that a newer one made untrue, move to Earlier.
Switch them off under Settings > Memory > Learning (`memory.learn`, `memory.tidy`).

| Where | What |
|---|---|
| Memory (left bar) | pages, search, editing, new pages |
| Settings > Memory | switch it off, or only the saving; clear all (a copy goes to `memory/.trash`) |
| Signal | `/memory`, `/memory <page>`, `/forget <id>` |

The pages are Markdown files in `memory/` next to `config.yaml`; you can edit them by hand. `backup.sh` includes them.

**Coming from the old list:** the notes of `memory.json` are taken over at the first start as *Unsorted*, and the file is left as it is. On the memory
screen press **Suggest pages**: the model proposes where each note belongs, and nothing changes until you accept it.

Scheduled tasks never see the memory. The page about you, the page titles and opened pages are sent to your model provider with your chats.
