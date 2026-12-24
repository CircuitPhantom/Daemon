import os, sys
sys.path[:0] = ["stubs", "."]
os.environ.update(DAEMON_CONFIG="cfg35.yaml", DAEMON_ENV=os.path.abspath(".env35"))
for f in ("cfg35.yaml", ".env35"):
    if os.path.exists(f): os.remove(f)
def ok(c, m=""):
    if not c: print("FAIL", m); sys.exit(1)
import model_config as mc, voice, elevenlabs_tts, edge_voice
V = voice
# kept: documented v4 tags, stacks of them, accents; dropped: sound effects and invented ones
keep = V.clean_for_tts("[sympathetic] Oh no. [sighs] That is rough. [warm, amused] Anyway. [British accent] Cheers. "
                       "[whispering, playful] Secret. [strong French accent] Bonjour.", tags=True)
ok(keep == "[sympathetic] Oh no. [sighs] That is rough. [warm, amused] Anyway. [british accent] Cheers. "
           "[whispering, playful] Secret. [strong french accent] Bonjour.", keep)
drop = V.clean_for_tts("Look. [footsteps] Then [door creaking] and [dancing wildly] it [thunder rumbling] ended.", tags=True)
ok(drop == "Look. Then and it ended.", drop)
ok(V.clean_for_tts("[sighs] Fine.", tags=False) == "Fine.", "no tags for other voices")
ok(V.strip_tags("[warm, amused] Hi there. [chuckles]") == "Hi there.", V.strip_tags("[warm, amused] Hi there. [chuckles]"))
ok(V.clean_for_tts("See [the docs](https://x.y) now.", tags=True) == "See the docs now.", "links stay links")
ok(not V.known_tag("[a, b, c, d]") and V.known_tag("[Laughs]") and not V.known_tag("[applause]"), "known_tag")
# on for v3 and v4 models
elevenlabs_tts.state = lambda: (True, "")
edge_voice.state = lambda: (False, "")
mc.edge_tts["primary"] = False
for model, on in (("eleven_v4_turbo", True), ("eleven_v4", True), ("eleven_v3", True), ("eleven_flash_v2_5", False)):
    mc.elevenlabs.update(model=model, audio_tags=False)
    ok(V.voice_tags_on() is on, model)
mc.elevenlabs.update(model="eleven_v4_turbo")
b = V.voice_block()
ok("[sympathetic]" in b and "[chuckles]" in b and "never use sound effects" in b and "[footsteps]" not in b, b[-400:])
print("voice tags ok")
