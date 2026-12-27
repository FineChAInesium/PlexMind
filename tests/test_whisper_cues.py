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


# --- other scripts -------------------------------------------------------------

# Made-up lines in the shape a speech model gives them: short, one after the
# other, no space between them.
JAPANESE = [(10.0, 11.4, "今日はいい天気ですね"), (11.5, 12.9, "そうですね"), (13.0, 15.2, "散歩に行きましょうか"),
            (15.3, 16.0, "はい")]
CHINESE = [(1.0, 2.6, "你今天去哪儿了"), (2.7, 4.0, "我去了图书馆"), (4.1, 6.3, "那本书借到了吗"), (6.4, 7.0, "借到了")]


def _srt(rows):
    """rows: (start in seconds, end in seconds, text)"""
    return "".join(f"{n}\n{wc._stamp(a)} --> {wc._stamp(b)}\n{text}\n\n" for n, (a, b, text) in enumerate(rows, 1))


def test_lines_written_without_spaces_stay_as_the_model_cut_them():
    # They used to be joined with a space into one line for the whole stretch,
    # because no ". Capital" was found in them.
    for rows in (JAPANESE, CHINESE, [(1.0, 2.0, "สวัสดีครับ"), (2.1, 3.0, "ไปไหนมา")]):
        cues, changed = wc.resegment(wc.parse(_srt(rows)))
        assert changed == 0
        assert [(c["start"], c["end"], c["text"]) for c in cues] == rows


def test_the_command_leaves_a_japanese_transcript_byte_for_byte(tmp_path, capsys):
    path = tmp_path / "a.ja.srt"
    path.write_text(_srt(JAPANESE), encoding="utf-8")
    assert wc.main(["whisper_cues.py", "resegment", str(path)]) == 0
    assert capsys.readouterr().out.strip() == "0"
    assert path.read_text(encoding="utf-8") == _srt(JAPANESE)


def test_english_between_chinese_lines_is_still_rebuilt_and_the_chinese_is_not_touched():
    rows = [(1.0, 2.6, "你今天去哪儿了"), (2.7, 5.0, "I went to the library. Did you get"), (5.1, 6.0, "the book? Yes."),
            (6.1, 7.0, "借到了")]
    cues, changed = wc.resegment(wc.parse(_srt(rows)))
    assert changed == 1
    assert [c["text"] for c in cues] == ["你今天去哪儿了", "I went to the library.", "Did you get the book?", "Yes.", "借到了"]
    assert (cues[0]["start"], cues[0]["end"]) == (1.0, 2.6) and (cues[-1]["start"], cues[-1]["end"]) == (6.1, 7.0)


def test_a_line_is_told_by_most_of_its_letters():
    assert wc.no_space("我们去 Starbucks 吧") is False and wc.no_space("我们今天去 KTV 吧") is True
    assert wc.no_space("東京 (Tokyo)") is False and wc.no_space("カタカナ") is True
    assert wc.no_space("안녕하세요. 반갑습니다.") is False       # Korean puts spaces between its words
    assert wc.no_space("Hello.") is False and wc.no_space("...") is False and wc.no_space("") is False


def test_sentences_are_found_in_scripts_that_have_no_a_to_z():
    cut = lambda text: [text[a:b] for a, b in wc.sentences(text)]
    assert cut("Привет. Как дела? Хорошо.") == ["Привет.", "Как дела?", "Хорошо."]
    assert cut("Das ist gut. Über uns später. Ärger gibt es nicht.") == ["Das ist gut.", "Über uns später.", "Ärger gibt es nicht."]
    assert cut("Τι κάνεις; Καλά. Εσύ;") == ["Τι κάνεις; Καλά.", "Εσύ;"]
    # No capitals at all: every letter can begin a sentence.
    assert cut("안녕하세요. 만나서 반갑습니다. 네!") == ["안녕하세요.", "만나서 반갑습니다.", "네!"]
    assert cut("مرحبا. كيف حالك؟ بخير.") == ["مرحبا.", "كيف حالك؟", "بخير."]
    # As before: a small letter goes on with the sentence, and "Dr." ends none.
    assert cut("I saw it, etc. and so on. Dr. Cox left. 5 of them.") == ["I saw it, etc. and so on.", "Dr. Cox left.", "5 of them."]
    assert cut("No sé. ¿y tú? bien.") == ["No sé.", "¿y tú? bien."]


def test_a_stretch_of_korean_is_cut_at_its_sentence_ends():
    rows = [(1.0, 3.0, "안녕하세요. 만나서"), (3.1, 5.0, "반갑습니다. 저는 학생입니다.")]
    cues, changed = wc.resegment(wc.parse(_srt(rows)))
    assert changed == 1 and [c["text"] for c in cues] == ["안녕하세요.", "만나서 반갑습니다.", "저는 학생입니다."]


# --- one mark hundreds of times -------------------------------------------------

def test_a_run_of_marks_goes_and_the_words_beside_it_stay():
    junk = "》《" * 248 + "》 《"
    assert wc.without_mark_runs("れた" + junk) == "れた"
    assert wc.without_mark_runs("Well" + "!?" * 6 + " okay then") == "Well okay then"
    assert wc.without_mark_runs("前" + "。" * 12 + "后") == "前后"


def test_marks_people_write_are_left_alone():
    for text in ("Wait...... what?!?!", "No!!!!!!!!!", "ない・・・・ 《", "— — — hello", "♪ La la la ♪", "え？！……",
                 "ที่นี่ที่ไหนครับ", "{\\an8}<i>Brought to you by PlexMind</i>"):
        assert wc.without_mark_runs(text) == text


def test_a_line_that_was_only_marks_is_dropped(tmp_path, capsys):
    rows = [(1.0, 2.0, "こんにちは"), (2.1, 2.4, "れた" + "》《" * 250), (2.5, 2.8, "》《" * 30), (3.0, 4.0, "さようなら")]
    cues, changed = wc.drop_mark_runs(wc.parse(_srt(rows)))
    assert changed == 2 and [c["text"] for c in cues] == ["こんにちは", "れた", "さようなら"]
    assert (cues[1]["start"], cues[1]["end"]) == (2.1, 2.4)
    path = tmp_path / "a.srt"
    path.write_text(_srt(rows), encoding="utf-8")
    assert wc.main(["whisper_cues.py", "marks", str(path)]) == 0
    assert capsys.readouterr().out.strip() == "2"
    assert "》" not in path.read_text(encoding="utf-8") and path.read_text(encoding="utf-8").count("-->") == 3
    # A second pass finds nothing and writes nothing.
    before = path.read_bytes()
    assert wc.main(["whisper_cues.py", "marks", str(path)]) == 0
    assert capsys.readouterr().out.strip() == "0" and path.read_bytes() == before


def test_a_file_that_is_nothing_but_marks_is_left_for_the_checks_after_it(tmp_path, capsys):
    path = tmp_path / "a.srt"
    path.write_text(_srt([(1.0, 2.0, "》《" * 40)]), encoding="utf-8")
    before = path.read_bytes()
    assert wc.main(["whisper_cues.py", "marks", str(path)]) == 0
    assert capsys.readouterr().out.strip() == "0" and path.read_bytes() == before


def test_transcription_takes_runs_of_marks_out_before_it_rebuilds_lines():
    script = (ROOT / "scripts" / "transcribe.sh").read_text(encoding="utf-8")
    assert script.index("whisper_cues.py)\" marks") < script.index("whisper_cues.py)\" resegment")
    assert script.index('detect_music_cues "$TEMP_OUTPUT_FILE" "strip"') < script.index("whisper_cues.py)\" marks")


def test_transcription_runs_both_steps_before_the_readability_formatter():
    script = (ROOT / "scripts" / "transcribe.sh").read_text(encoding="utf-8")
    assert script.index("whisper_cues.py)\" resegment") < script.index("format_srt_readability \"$TEMP_OUTPUT_FILE\"")
    assert script.index("whisper_cues.py)\" foreign") < script.index("format_srt_readability \"$TEMP_OUTPUT_FILE\"")

def test_styled_lines_like_the_watermark_stand_alone():
    text = ("1\n00:00:00,000 --> 00:00:00,300\n{\\an8}<i>Brought to you by PlexMind</i>\n\n"
            "2\n00:00:00,300 --> 00:00:03,000\nHey. How's he doing?\n")
    cues, _ = wc.resegment(wc.parse(text))
    assert [c["text"] for c in cues] == ["{\\an8}<i>Brought to you by PlexMind</i>", "Hey.", "How's he doing?"]


# --- the same line over and over ----------------------------------------------

def test_one_line_written_for_a_whole_episode_is_stuck():
    # What Whisper gave for a Japanese episode that begins with two minutes of
    # music: its stock closing line, once for every 30 seconds it listened to.
    rows = [(i * 30.0, i * 30.0 + 30.0, "ご視聴ありがとうございました") for i in range(19)]
    assert wc.stuck_seconds(wc.parse(_srt(rows))) == 570.0


def test_people_who_repeat_themselves_are_not_stuck():
    rows = [(1, 2, "No!"), (2.2, 3, "No!"), (3.2, 4, "No!"), (4.2, 5, "No, no, no."), (60, 62, "Yes."), (300, 301, "Yes.")]
    assert wc.stuck_seconds(wc.parse(_srt(rows))) == 0.0
    # Twice, far apart, is a line said twice.
    assert wc.stuck_seconds(wc.parse(_srt([(0, 2, "Okay."), (400, 402, "Okay.")]))) == 0.0


def test_a_stuck_stretch_inside_a_good_transcript_is_found():
    good = [(i * 4.0, i * 4.0 + 3.0, f"Line number {i} of the talk.") for i in range(20)]
    stuck = [(100.0 + i * 20.0, 118.0 + i * 20.0, "Thank you.") for i in range(12)]   # 100 s to 338 s
    more = [(400.0 + i * 4.0, 403.0 + i * 4.0, f"And line {i} after it.") for i in range(10)]
    assert wc.stuck_seconds(wc.parse(_srt(good + stuck + more))) == 238.0


def test_case_spaces_and_punctuation_do_not_hide_a_repeat():
    said = ["Thank you.", "thank you", "Thank  you!", "THANK YOU…"]
    rows = [(i * 50.0, i * 50.0 + 20.0, text) for i, text in enumerate(said)]
    assert wc.stuck_seconds(wc.parse(_srt(rows))) == 170.0


def test_rows_of_music_notes_are_not_a_stuck_line():
    rows = [(i * 30.0, i * 30.0 + 25.0, "♪♪") for i in range(10)]
    assert wc.stuck_seconds(wc.parse(_srt(rows))) == 0.0


def test_the_command_prints_whole_seconds_and_takes_a_limit_of_its_own(tmp_path, capsys):
    path = tmp_path / "a.srt"
    path.write_text(_srt([(i * 20.0, i * 20.0 + 10.0, "Bye.") for i in range(4)]), encoding="utf-8")   # 0 s to 70 s
    assert wc.main(["whisper_cues.py", "stuck", str(path)]) == 0
    assert capsys.readouterr().out.strip() == "0"
    assert wc.main(["whisper_cues.py", "stuck", str(path), "60"]) == 0
    assert capsys.readouterr().out.strip() == "70"
    assert wc.main(["whisper_cues.py", "stuck", str(path), "soon"]) == 2
    assert path.read_text(encoding="utf-8").count("Bye.") == 4      # the check changes nothing


def test_a_stuck_answer_is_asked_again_while_the_audio_is_still_there():
    script = (ROOT / "scripts" / "transcribe.sh").read_text(encoding="utf-8")
    ask = script.index('ask_again_if_stuck "${TEMP_AUDIO_FILE}"')
    assert script.index('upload_whisper_audio "${TEMP_AUDIO_FILE}" "${TEMP_OUTPUT_FILE}"') < ask
    assert ask < script.index('[ "$PROCESSING_MODE" != "BILINGUAL_VIP" ] && rm -f "$TEMP_AUDIO_FILE"')
    assert ask < script.index('clean_hallucinations "$TEMP_OUTPUT_FILE"')
