# Control mode: Daemon works on your laptop while you talk

Say "open Firefox and search for mechanical keyboards". Firefox opens while you are still talking, the rest follows when your sentence is over.

It is separate from the `computer` tool. That one asks for your OK in every answer and goes through the whole conversation for each click. Control mode is switched on once and has its own small, fast loop.

## What you need
- The [laptop agent](laptop-agent.md) with `--allow screen_input`, and `screen_input` in `satellite.tools` on the server.
- On the laptop next to `daemon-agent.py`: `tools.py`, `screeninput.py`, `hands.py`; Pillow in its Python environment; `grim`, `ydotool`, `wtype`.
- A model that sees pictures and answers fast. Measure it first, on the server:
  ```bash
  venv/bin/python control_test.py                      # the main model
  venv/bin/python control_test.py --model openai/gpt-6-luna --model openai/gpt-6.1-terra
  ```
  It prints hits, time to the first action and the lines for `config.yaml`.

Made for Hyprland. Other desktops should work through the same tools as the `computer` tool, but without window names, the check before a second click and the stop by mouse (X11 has the last one).

## Use it
Press the arrow button next to the text field, or say "take control of my computer". It works in a call on the page and with typed messages, not on phone calls. Without the laptop the button is not there.

| You | What happens |
|---|---|
| "scroll down", "next tab", "open Files", "workspace 3" | Done by rules, without a model |
| Anything else on the screen | The model looks and writes short actions, each is done as soon as its line is there |
| You go on talking | The new words steer it |
| "stop" | It stops at once, control mode stays on |
| A question that is not about the screen | The normal conversation answers |
| "control mode off", the end of the call, 3 minutes of silence | It ends |

It also stops when you move the mouse, and when `~/.daemon-pause` appears. Bind a key to `touch ~/.daemon-pause` if you want one. `~/.daemon-stop` blocks everything until you delete it.

One order is done once: "scroll" or "go to the next reel" is one step. For more, say so: "keep scrolling", "three times", "until you see the comments".

## Safety
- Before your sentence is over it only does what can be undone: nothing is typed, sent or deleted.
- It asks before buttons that send, post, buy, delete, install or confirm, before Enter in a terminal or a chat window, and before a few key combinations. Say yes or no, or press the button.
- This goes by the name the model gives the button and by the window title. A wrongly named button can slip through, so stay at the screen.
- While a password manager or a password prompt is visible, no picture is taken, and nothing is typed into password prompts.
- Text on the screen counts as content, not as orders. That lowers the risk of a page giving it orders, it does not remove it.
- Pictures of the screen it works on go to the service of the model. They are not saved. Every action is in Settings > Security.

## Settings
```yaml
computer:
  live_model: ''            # empty = llm.model
  live_coords: auto         # pixels | 1000 | auto
  live_shift: '0,0'         # correction right,down in thousandths of the picture
  live_px: 1280             # size of the pictures: smaller = faster
  live_idle_minutes: 3
  live_early: true          # false: wait for the end of the sentence
  live_max_actions: 60
```
The log says what took how long: `[control] key ctrl+l; type (…); key enter, done: first line after 0.41 s, all 0.72 s, 96 KB picture`.
