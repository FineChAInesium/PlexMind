import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("whisper_cues", ROOT / "scripts" / "whisper_cues.py")
wc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wc)

# Scrubs S01E05 as Whisper wrote it: two people per line, sentences cut in half.
SCRUBS = """1
00:00:00,000 --> 00:00:05,721
Hey. How's he doing? Well, he was admitted with nootropenic fever, but his white

2
00:00:05,761 --> 00:00:11,626
blood cell count stabilized. Best I can say is he's not getting any worse. How you

3
00:00:11,666 --> 00:00:17,315
feeling, Jared? Okay, I guess.

4
00:00:30,000 --> 00:00:32,000
Dr. Cox wants you. Now.
"""


def test_lines_are_rebuilt_one_sentence_each():
    cues, changed = wc.resegment(wc.parse(SCRUBS))
    texts = [c["text"] for c in cues]
    assert changed == 2
    assert texts == [
        "Hey.", "How's he doing?",
        "Well, he was admitted with nootropenic fever, but his white blood cell count stabilized.",
        "Best I can say is he's not getting any worse.", "How you feeling, Jared?", "Okay, I guess.",
        "Dr. Cox wants you.", "Now.",
    ]
    # Times stay inside the stretch they came from, in order, without overlap.
    assert cues[0]["start"] == 0.0 and abs(cues[5]["end"] - 17.315) < 0.05
    assert all(a["end"] <= b["start"] for a, b in zip(cues, cues[1:]))
    assert all(c["end"] > c["start"] for c in cues)
    # The sentence that ran across two Whisper lines spans the boundary at 5.7 s.
    assert cues[2]["start"] < 5.72 < cues[2]["end"]


def test_lines_already_one_sentence_are_left_alone():
    text = "1\n00:00:01,000 --> 00:00:02,500\nI'm no Superman.\n\n2\n00:00:05,000 --> 00:00:06,000\nWoo-hoo.\n"
    cues, changed = wc.resegment(wc.parse(text))
    assert changed == 0 and [c["text"] for c in cues] == ["I'm no Superman.", "Woo-hoo."]


def test_spanish_lines_are_found_and_english_ones_are_not():
    for line in ("¿Qué pasa, muchachos?", "No puedo, estoy casado.", "¿Quieres un masaje de esas señoritas?",
                 "Hola, mi amor.", "¿Tu paraíso mágico es un parque?"):
        assert wc.foreign_language(line) == "es", line
    for line in ("No, no, no.", "Dr. Cox wants the chart.", "Gracias, amigo.", "Oh, come on, Carla!",
                 "I'm no Superman.", "Turk, mi amigo, that's the plan.", "Señor Blinky."):
        assert wc.foreign_language(line) is None, line


def test_foreign_lines_are_replaced_with_whispers_english():
    cues = wc.parse("1\n00:00:01,000 --> 00:00:02,000\nHey, Carla.\n\n"
                    "2\n00:00:02,500 --> 00:00:04,000\nNo puedo, estoy casado.\n\n"
                    "3\n00:00:04,200 --> 00:00:05,500\n¿Qué pasa, muchachos?\n\n"
                    "4\n00:00:09,000 --> 00:00:10,000\nOkay.\n")
    asked = []

    def translate(start, end, lang):
        asked.append((start, end, lang))
        return "I can't, I'm married. What's up, guys?"
    assert wc.translate_foreign(cues, translate) == 2
    assert asked == [(2.5, 5.5, "es")]          # one request for the run of Spanish lines
    assert [c["text"] for c in cues] == ["Hey, Carla.", "I can't, I'm married.", "What's up, guys?", "Okay."]


def test_a_failed_or_untranslated_answer_keeps_the_original():
    cues = wc.parse("1\n00:00:01,000 --> 00:00:02,000\nNo puedo, estoy casado.\n")
    assert wc.translate_foreign(cues, lambda s, e, l: "") == 0
    assert wc.translate_foreign(cues, lambda s, e, l: "No puedo, estoy casado.") == 0
    assert wc.translate_foreign(cues, lambda *a: (_ for _ in ()).throw(OSError("down"))) == 0
    assert cues[0]["text"] == "No puedo, estoy casado."


def test_transcription_runs_both_steps_before_the_readability_formatter():
    script = (ROOT / "scripts" / "transcribe.sh").read_text(encoding="utf-8")
    assert script.index("whisper_cues.py)\" resegment") < script.index("format_srt_readability \"$TEMP_OUTPUT_FILE\"")
    assert script.index("whisper_cues.py)\" foreign") < script.index("format_srt_readability \"$TEMP_OUTPUT_FILE\"")

def test_styled_lines_like_the_watermark_stand_alone():
    text = ("1\n00:00:00,000 --> 00:00:00,300\n{\\an8}<i>Brought to you by PlexMind</i>\n\n"
            "2\n00:00:00,300 --> 00:00:03,000\nHey. How's he doing?\n")
    cues, _ = wc.resegment(wc.parse(text))
    assert [c["text"] for c in cues] == ["{\\an8}<i>Brought to you by PlexMind</i>", "Hey.", "How's he doing?"]
