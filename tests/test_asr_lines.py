"""The speech router's line building and answer formats (asr/lines.py)."""
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("asr_lines", ROOT / "asr" / "lines.py")
lines = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lines)


def timed(text, start=0.0, each=0.3, gap=0.05, pauses=None):
    """One timed word per word of TEXT, the way an engine returns them:
    without the punctuation. PAUSES maps a word's position to extra silence
    before it."""
    words, at = [], start
    for n, raw in enumerate(text.split()):
        at += (pauses or {}).get(n, 0.0)
        words.append({"w": raw.strip(".,!?;:\"'"), "s": round(at, 3), "e": round(at + each, 3)})
        at += each + gap
    return words


def chars(text, start=0.0, each=0.2, pauses=None):
    """One timed character per character of TEXT that is not punctuation."""
    out, at, n = [], start, 0
    for ch in text:
        if ch in "，。！？、…":
            continue
        at += (pauses or {}).get(n, 0.0)
        out.append({"w": ch, "s": round(at, 3), "e": round(at + each, 3)})
        at += each
        n += 1
    return out


# --- words and their text ------------------------------------------------------

def test_attach_keeps_the_models_punctuation_and_capitals():
    text = "Well, come on. Let me in!"
    pieces = lines.attach(text, timed(text), "en")
    assert "".join(p["text"] for p in pieces) == text
    assert [p["text"].strip() for p in pieces] == ["Well,", "come", "on.", "Let", "me", "in!"]


def test_attach_finds_a_word_whatever_its_case():
    pieces = lines.attach("The Janitor waits.", [{"w": "the", "s": 0, "e": 0.2}, {"w": "janitor", "s": 0.3, "e": 0.8},
                                                 {"w": "waits", "s": 0.9, "e": 1.2}], "en")
    assert [p["text"].strip() for p in pieces] == ["The", "Janitor", "waits."]


def test_a_word_that_is_not_in_the_text_gives_its_time_to_the_word_before():
    pieces = lines.attach("Good morning.", [{"w": "Good", "s": 1.0, "e": 1.2}, {"w": "uh", "s": 1.3, "e": 1.9},
                                           {"w": "morning", "s": 2.0, "e": 2.4}], "en")
    assert [p["text"].strip() for p in pieces] == ["Good", "morning."]
    assert pieces[0]["e"] == 1.9
    assert "".join(p["text"] for p in pieces) == "Good morning."


def test_words_without_a_text_still_make_lines():
    out = lines.build_lines("", [{"w": "Hello", "s": 1.0, "e": 1.3}, {"w": "there", "s": 1.4, "e": 1.8}], "en")
    assert [s["text"] for s in out] == ["Hello there"]


def test_bad_times_are_left_out_and_times_never_run_backwards():
    pieces = lines.attach("one two three", [{"w": "one", "s": 2.0, "e": 2.2}, {"w": "two", "s": "x"},
                                           {"w": "three", "s": 1.0, "e": 1.1}], "en")
    assert [p["s"] for p in pieces] == [2.0, 2.0]


def aligned(text, start=0.0, each=0.25, gap=0.05):
    """The timed words Qwen's aligner returns for TEXT: each stretch between
    spaces without its marks (an apostrophe stays), every Chinese character on
    its own, Latin letters and digits in runs."""
    words, at = [], start
    for stretch in text.split():
        run = ""
        for ch in [c for c in stretch if c.isalnum() or c == "'"] + [None]:
            chinese = ch is not None and "一" <= ch <= "鿿"
            if (ch is None or chinese) and run:
                words.append(run)
                run = ""
            if chinese:
                words.append(ch)
            elif ch is not None:
                run += ch
    out = []
    for word in words:
        out.append({"w": word, "s": round(at, 3), "e": round(at + each, 3)})
        at += each + gap
    return out


def test_a_word_is_found_without_the_marks_inside_it():
    text = "他在U.S.住了3.5年，peut-être更久。"
    words = aligned(text)
    assert [w["w"] for w in words] == ["他", "在", "US", "住", "了", "35", "年", "peutêtre", "更", "久"]
    pieces = lines.attach(text, words, "zh")
    assert [p["text"] for p in pieces] == ["他", "在", "U.S.", "住", "了", "3.5", "年，", "peut-être", "更", "久。"]
    assert [p["s"] for p in pieces] == [w["s"] for w in words]


SAID = "今天天气很好，我们一起去公园走走吧。回来以后再吃晚饭，好不好？"


def test_marks_inside_words_do_not_cost_the_rest_of_the_text():
    """Names with hyphens, longer than the window for Chinese (in the film
    this was found on, one English word of 21 characters was enough). The
    aligner times them without their hyphens, so they were not found as they
    are written, and every later word was looked for in the wrong place: the
    lines stopped, and the rest of the film's text ended up on the last word
    that had been found."""
    text = "我们到了。Saint-Germain-des-Prés，rendez-vous！" + SAID * 6
    words = aligned(text)
    pieces = lines.attach(text, words, "zh")
    assert len(pieces) == len(words)                        # every word has its place
    assert "".join(p["text"] for p in pieces) == text       # and no text is lost or moved
    # The two names have only a comma between them, so the aligner times them as one word.
    assert max(len(p["text"]) for p in pieces) == len("Saint-Germain-des-Prés，rendez-vous！")
    out = lines.build_lines(text, words, "zh", words[-1]["e"] + 1)
    assert all(len(s["text"]) <= 22 for s in out if "Saint" not in s["text"])
    assert out[-1]["start"] > words[-12]["s"]               # lines to the end
    assert "".join(s["text"] for s in out).count("公园") == 6


def test_the_place_is_found_again_after_text_that_has_no_times():
    before, untimed, after = "第一句说完了。", "这一段很长的话没有任何时间，因为对齐的时候把它整个漏掉了，一个字都没有。", "后面的话还在继续，直到结束为止。"
    words = chars(before) + chars(after, start=60.0)
    pieces = lines.attach(before + untimed + after, words, "zh")
    assert len(pieces) == len(words)
    count = len(chars(after))
    assert "".join(p["text"] for p in pieces[-count:]) == after
    assert [p["s"] for p in pieces[-count:]] == [w["s"] for w in words[-count:]]
    assert pieces[-count - 1]["text"] == "了。" + untimed      # the text nobody timed stays, on the word before it


def test_a_short_word_alone_is_not_believed_far_away():
    """One character is somewhere in any long text. A place far from where a
    word is expected is believed only for a row of words."""
    text = "好。" + "这一段很长的话没有任何时间，因为对齐的时候把它整个漏掉了，" + "吗"
    pieces = lines.attach(text, [{"w": "好", "s": 1.0, "e": 1.2}, {"w": "呢", "s": 2.0, "e": 2.2}, {"w": "吗", "s": 3.0, "e": 3.4}], "zh")
    assert len(pieces) == 1 and pieces[0]["e"] == 3.4 and pieces[0]["text"] == text


def test_words_with_no_place_in_the_text_are_counted():
    words = [{"w": "Good", "s": 1.0, "e": 1.2}, {"w": "uh", "s": 1.3, "e": 1.9}, {"w": "morning", "s": 2.0, "e": 2.4}]
    assert lines.unplaced("Good morning.", words, "en") == (1, 3)
    assert lines.unplaced("", words, "en") == (0, 3)            # words without a text are lines of their own
    text = "我们到了。Saint-Germain-des-Prés，rendez-vous！" + SAID * 6
    assert lines.unplaced(text, aligned(text), "zh") == (0, len(aligned(text)))


def test_marks_timed_as_words_and_marks_a_word_begins_with():
    pieces = lines.attach("Wait — no. Not now, 'cause I said so.",
                          [{"w": w, "s": float(n), "e": n + 0.5} for n, w in enumerate(
                              ["Wait", "—", "no", "Not", "now", "'cause", "I", "said", "so"])], "en")
    assert [p["text"] for p in pieces] == ["Wait ", "— ", "no. ", "Not ", "now, ", "'cause ", "I ", "said ", "so."]


# --- where a line ends ---------------------------------------------------------

def test_one_sentence_a_line():
    text = "It is late. We should go home now. Where is the car?"
    out = lines.build_lines(text, timed(text), "en")
    assert [s["text"] for s in out] == ["It is late.", "We should go home now.", "Where is the car?"]


def test_a_title_or_an_initial_does_not_end_a_line():
    text = "Ask Dr. Reid or Mr. Ortega about J. D. today."
    out = lines.build_lines(text, timed(text), "en")
    assert [s["text"] for s in out] == [text]


def test_a_pause_ends_a_line_in_the_middle_of_a_sentence():
    text = "Did somebody call for a doctor"
    out = lines.build_lines(text, timed(text, pauses={4: 1.5}), "en")
    assert [s["text"] for s in out] == ["Did somebody call for", "a doctor"]


def test_a_long_sentence_is_cut_at_a_comma_and_no_line_is_too_long():
    text = ("When the night shift ends and the corridors are quiet again, the three of them walk down to the "
            "cafeteria, order whatever is still warm, and argue about who has to tell the chief what happened.")
    out = lines.build_lines(text, timed(text, each=0.12, gap=0.02), "en")
    assert len(out) >= 3
    assert all(len(s["text"]) <= lines.RULES[True]["max_chars"] for s in out)
    assert out[0]["text"].endswith(",")
    assert " ".join(s["text"] for s in out) == text


def test_a_line_never_lasts_longer_than_the_limit():
    text = " ".join(["word"] * 40)
    out = lines.build_lines(text, timed(text, each=0.5, gap=0.2), "en")
    limit = lines.RULES[True]["max_seconds"] + lines.LINGER + 0.001
    assert all(s["end"] - s["start"] <= limit for s in out)


def test_chinese_lines_are_short_and_end_without_their_comma():
    text = "今天天气很好，我们一起去公园散步吧。你觉得怎么样？我觉得可以。"
    out = lines.build_lines(text, chars(text), "zh")
    assert [s["text"] for s in out] == ["今天天气很好，我们一起去公园散步吧", "你觉得怎么样？", "我觉得可以"]
    assert all(len(s["text"]) <= lines.RULES[False]["max_chars"] for s in out)


def test_a_chinese_line_is_cut_at_a_comma_once_it_is_long_enough():
    text = "我昨天晚上回家的时候，在路上看见了一个老朋友，他说他已经搬到别的城市去了"
    out = lines.build_lines(text, chars(text), "zh")
    assert [s["text"] for s in out] == ["我昨天晚上回家的时候", "在路上看见了一个老朋友", "他说他已经搬到别的城市去了"]


def test_punctuation_alone_makes_no_line():
    out = lines.build_lines("... Hello.", [{"w": "Hello", "s": 3.0, "e": 3.4}], "en")
    assert [s["text"] for s in out] == ["... Hello."]
    assert lines.build_lines("...", [], "en") == []


def test_a_mark_written_hundreds_of_times_does_not_reach_a_line():
    # A model in a loop: the end of a made-up Japanese sentence, a bracket
    # pair 250 times, and the next sentence.
    junk = "》《" * 248 + "》 《"
    text = "今日は雨が降った" + junk + "明日は晴れるでしょう。"
    out = lines.build_lines(text, chars("今日は雨が降った") + chars("明日は晴れるでしょう", start=3.0), "ja")
    assert [s["text"] for s in out] == ["今日は雨が降った", "明日は晴れるでしょう"]
    assert all(len(s["text"]) <= lines.RULES[False]["max_chars"] for s in out)
    assert "》" not in json.dumps(out, ensure_ascii=False)          # nor the words of the JSON answer
    # With spaces between words, a space takes the run's place.
    text = "Well" + "!?" * 6 + " okay then."
    assert [s["text"] for s in lines.build_lines(text, timed("Well okay then."), "en")] == ["Well okay then."]


def test_marks_people_write_are_left_in_the_text():
    for text in ("Wait...... what?!?!", "No!!!!!!!!!", "ない・・・・ 《", "— — — hello", "ที่นี่ที่ไหนครับ"):
        assert lines.without_mark_runs(text, "en") == text
    assert lines.without_mark_runs("a" + "." * 10 + "b", "en") == "a b"
    assert lines.without_mark_runs("前" + "。" * 10 + "后", "zh") == "前后"


# --- how long a line stays up --------------------------------------------------

def test_a_line_lingers_but_never_into_the_next():
    text = "First one. Second one."
    words = timed(text, pauses={2: 0.1})
    out = lines.build_lines(text, words, "en")
    assert out[0]["end"] <= out[1]["start"] - lines.MIN_GAP + 1e-9
    assert out[0]["end"] > words[1]["e"]

    far = lines.build_lines(text, timed(text, pauses={2: 5.0}), "en")
    assert abs(far[0]["end"] - (words[1]["e"] + lines.LINGER)) < 1e-6


def test_the_last_line_ends_inside_the_audio():
    text = "The end."
    out = lines.build_lines(text, timed(text, start=9.0), "en", duration=9.7)
    assert out[-1]["end"] == 9.7


def test_lines_carry_their_words_with_times():
    text = "Good morning."
    out = lines.build_lines(text, timed(text, start=2.0), "en")
    assert out[0]["words"] == [{"word": "Good", "start": 2.0, "end": 2.3}, {"word": "morning.", "start": 2.35, "end": 2.65}]


# --- stretches without a line --------------------------------------------------

def test_gaps_and_merge():
    segments = [{"start": 5.0, "end": 8.0, "text": "a"}, {"start": 50.0, "end": 52.0, "text": "b"}]
    assert lines.gaps(segments, 100.0, 30.0) == [(8.0, 50.0), (52.0, 100.0)]
    assert lines.gaps(segments, 60.0, 30.0) == [(8.0, 50.0)]
    assert lines.gaps([], 40.0, 30.0) == [(0.0, 40.0)]
    extra = [{"start": 20.0, "end": 22.0, "text": "new"}, {"start": 49.5, "end": 50.5, "text": "runs into b"}]
    assert [s["text"] for s in lines.merge(segments, extra)] == ["a", "new", "b"]


# --- the answer formats --------------------------------------------------------

SEGMENTS = [{"start": 0.0, "end": 2.44, "text": " Hello there."},
            {"start": 3661.5, "end": 3663.0, "text": "An arrow --> here"}]


def test_srt_is_written_the_way_whisper_writes_it():
    assert lines.to_srt(SEGMENTS) == ("1\n00:00:00,000 --> 00:00:02,440\nHello there.\n\n"
                                      "2\n01:01:01,500 --> 01:01:03,000\nAn arrow -> here\n\n")


def test_vtt_txt_and_tsv():
    assert lines.to_vtt(SEGMENTS) == ("WEBVTT\n\n00:00.000 --> 00:02.440\nHello there.\n\n"
                                      "01:01:01.500 --> 01:01:03.000\nAn arrow -> here\n\n")
    assert lines.to_txt(SEGMENTS) == "Hello there.\nAn arrow -> here\n"
    assert lines.to_tsv(SEGMENTS) == "start\tend\ttext\n0\t2440\tHello there.\n3661500\t3663000\tAn arrow -> here\n"


def test_json_is_the_whisper_services_shape():
    text = "Good morning. Sit down."
    result = {"task": "transcribe", "language": "en", "duration": 12.5,
              "segments": lines.build_lines(text, timed(text), "en")}
    answer = json.loads(lines.format_result(result, "json"))
    assert list(answer) == ["task", "language", "duration", "text", "segments", "words"]
    assert answer["language"] == "english" and answer["duration"] == 12.5
    assert answer["text"] == "Good morning. Sit down."
    assert [w["word"] for w in answer["words"]] == ["Good", "morning.", "Sit", "down."]
    assert all(set(w) == {"word", "start", "end", "probability"} for w in answer["words"])
    assert set(answer["segments"][0]) == {"id", "seek", "start", "end", "text", "tokens", "temperature",
                                          "avg_logprob", "compression_ratio", "no_speech_prob"}
    assert [s["id"] for s in answer["segments"]] == [0, 1]


def test_json_joins_chinese_without_spaces_and_has_no_words_key_without_words():
    result = {"task": "transcribe", "language": "zh", "duration": 3.0,
              "segments": [{"start": 0.0, "end": 1.0, "text": "你好"}, {"start": 1.0, "end": 2.0, "text": "再见"}]}
    answer = json.loads(lines.format_result(result, "json"))
    assert answer["text"] == "你好再见" and answer["language"] == "chinese" and "words" not in answer


def test_a_language_whisper_has_no_name_for_keeps_its_code():
    answer = json.loads(lines.to_json({"language": "xx", "segments": []}))
    assert answer["language"] == "xx" and answer["task"] == "transcribe"


def test_whispers_own_lines_follow_their_word_times_like_the_service():
    segments = [{"start": 0.0, "end": 3.0, "text": " Come on in.",
                 "words": [{"word": " Come", "start": 0.4, "end": 0.7}, {"word": " on", "start": 0.7, "end": 0.9},
                           {"word": "in.", "start": 0.9, "end": 1.6}]},
                {"start": 3.0, "end": 5.0, "text": " Thanks."}]
    result = {"task": "transcribe", "language": "en", "duration": 5.0, "segments": segments, "whisper": True}
    assert lines.format_result(result, "srt") == ("1\n00:00:00,400 --> 00:00:01,600\nCome on in.\n\n"
                                                  "2\n00:00:03,000 --> 00:00:05,000\nThanks.\n\n")
    # Lines the router built keep their own times.
    result.pop("whisper")
    assert lines.format_result(result, "srt").startswith("1\n00:00:00,000 --> 00:00:03,000\nCome on in.")


def test_whispers_lines_without_word_times_are_written_as_they_are():
    result = {"language": "en", "segments": SEGMENTS, "whisper": True}
    assert lines.format_result(result, "srt") == lines.to_srt(SEGMENTS)

# --- an aligner's slips --------------------------------------------------------

def test_a_word_stretched_over_a_silence_stays_with_the_sentence_it_begins():
    # The aligner gave the sentence's first two characters the eight silent
    # seconds before it; the sentence is spoken at 20.8 s.
    words = [{"w": "好", "s": 5.0, "e": 5.25},
             {"w": "你", "s": 9.0, "e": 12.28}, {"w": "拉", "s": 12.32, "e": 20.76},
             {"w": "我", "s": 20.8, "e": 21.0}, {"w": "做", "s": 21.0, "e": 21.2}, {"w": "什么", "s": 21.2, "e": 21.5},
             {"w": "呀", "s": 21.5, "e": 21.7}]
    made = lines.build_lines("好。你拉我做什么呀？", words, "zh", 60.0)
    assert [m["text"] for m in made] == ["好", "你拉我做什么呀？"]
    assert 20.0 <= made[1]["start"] <= 20.5 and made[1]["end"] - made[1]["start"] < 2.5


def test_a_stretched_word_that_ends_its_sentence_keeps_its_start():
    words = [{"w": "走", "s": 3.0, "e": 3.2}, {"w": "吧", "s": 3.2, "e": 14.0}, {"w": "好", "s": 14.02, "e": 14.3}]
    made = lines.build_lines("走吧。好", words, "zh", 60.0)
    assert [m["text"] for m in made] == ["走吧", "好"]
    assert made[0]["end"] < 4.0 and made[1]["start"] == 14.02


def test_words_timed_after_the_end_of_the_audio_follow_the_word_before_them():
    words = [{"w": "我", "s": 175.4, "e": 175.7}, {"w": "你", "s": 175.76, "e": 228.12},
             {"w": "说", "s": 228.16, "e": 228.21}, {"w": "李小明", "s": 228.16, "e": 228.41}]
    made = lines.build_lines("我你说李小明", words, "zh", 200.0)
    assert [m["text"] for m in made] == ["我你说李小明"]
    assert made[0]["start"] == 175.4 and made[0]["end"] < 178.0


def test_no_line_ends_after_the_audio_does():
    made = lines.build_lines("Come on in.", [{"w": "Come", "s": 9.2, "e": 9.5}, {"w": "on", "s": 9.6, "e": 12.0},
                                             {"w": "in", "s": 12.5, "e": 13.0}], "en", 10.0)
    assert made and all(m["end"] <= 10.0 for m in made)


def test_an_ordinary_long_word_is_left_alone():
    words = [{"w": "Supercalifragilistic", "s": 1.0, "e": 2.6}, {"w": "indeed", "s": 2.7, "e": 3.1}]
    made = lines.build_lines("Supercalifragilistic indeed.", words, "en", 30.0)
    assert made[0]["words"][0]["start"] == 1.0 and made[0]["words"][0]["end"] == 2.6


def test_the_lines_of_a_piece_are_moved_to_their_place_in_the_whole():
    piece = lines.build_lines("Hello there.", timed("Hello there.", start=2.0), "en", 30.0)
    moved = lines.shift(piece, 100.0)
    assert moved[0]["start"] == piece[0]["start"] + 100.0 and moved[0]["end"] == piece[0]["end"] + 100.0
    assert moved[0]["words"][1]["start"] == piece[0]["words"][1]["start"] + 100.0
    assert piece[0]["start"] == 2.0            # the piece itself is not changed

# --- lone words, with a voice detector's word on where somebody speaks ---------

def w(text, start, length=0.2):
    return {"w": text, "s": start, "e": round(start + length, 3)}


def test_a_lone_first_character_left_behind_a_pause_opens_its_sentence():
    # The aligner left the sentence's first character at the start of a silence.
    words = [w("好", 1.0), w("你", 5.0), w("在", 20.8), w("这", 21.0), w("儿", 21.2), w("做", 21.4), w("什么", 21.6)]
    speech = [(0.9, 1.3), (20.7, 21.9)]
    without = lines.build_lines("好。你在这儿做什么？", words, "zh", 60.0)
    assert [m["text"] for m in without] == ["好", "你", "在这儿做什么？"]
    made = lines.build_lines("好。你在这儿做什么？", words, "zh", 60.0, speech=speech)
    assert [m["text"] for m in made] == ["好", "你在这儿做什么？"]
    assert 20.5 <= made[1]["start"] <= 20.8
    assert made[1]["words"][0]["word"] == "你" and made[1]["words"][0]["end"] <= 20.8


def test_a_lone_last_character_after_a_pause_closes_its_sentence():
    words = [w("我们", 3.0), w("走", 3.2), w("吧", 6.0), w("好", 10.0)]
    made = lines.build_lines("我们走吧。好。", words, "zh", 60.0, speech=[(2.9, 3.5), (9.9, 10.3)])
    assert [m["text"] for m in made] == ["我们走吧", "好"]
    assert made[0]["end"] < 5.0


def test_a_lone_sound_with_no_voice_is_left_out_and_one_with_a_voice_stays():
    words = [w("好", 1.0), w("嗯", 5.0), w("走", 9.0), w("吧", 9.2)]
    quiet = lines.build_lines("好。嗯。走吧。", words, "zh", 60.0, speech=[(0.9, 1.3), (8.9, 9.5)])
    assert [m["text"] for m in quiet] == ["好", "走吧"]
    spoken = lines.build_lines("好。嗯。走吧。", words, "zh", 60.0, speech=[(0.9, 1.3), (4.9, 5.3), (8.9, 9.5)])
    assert [m["text"] for m in spoken] == ["好", "嗯", "走吧"]


def test_a_lone_word_that_is_a_sentence_of_its_own_is_never_dropped():
    words = [w("走", 1.0), w("吧", 1.2), w("行", 5.0), w("来", 9.0), w("了", 9.2)]
    made = lines.build_lines("走吧。行。来了。", words, "zh", 60.0, speech=[(0.9, 1.5), (8.9, 9.5)])
    assert [m["text"] for m in made] == ["走吧", "行", "来了"]
    assert made[1]["start"] == 5.0


def test_a_lone_word_before_a_comma_is_a_clause_of_its_own_and_stays():
    words = [w("好", 1.0), w("那", 5.0), w("我们", 12.0), w("走", 12.2)]
    made = lines.build_lines("好。那，我们走。", words, "zh", 60.0, speech=[(0.9, 1.3), (11.9, 12.5)])
    assert [m["text"] for m in made] == ["好", "那", "我们走"]
    assert made[1]["start"] == 5.0


def test_a_lone_word_close_to_other_speech_stays_even_with_no_voice_heard():
    # A voice detector misses some short, quiet words. One that was really
    # said sits close to the speech around it, not alone in a long pause.
    words = [w("好", 1.0), w("你", 2.2), w("在", 3.2), w("这", 3.4), w("儿", 3.6)]
    made = lines.build_lines("好。你在这儿。", words, "zh", 60.0, speech=[(0.9, 1.3), (3.1, 3.9)])
    assert [m["text"] for m in made] == ["好", "你", "在这儿"]
    assert made[1]["start"] == 2.2
    words = [w("我们", 3.0), w("走", 3.2), w("吧", 4.2), w("好", 10.0)]
    made = lines.build_lines("我们走吧。好。", words, "zh", 60.0, speech=[(2.9, 3.5), (9.9, 10.3)])
    assert [m["text"] for m in made] == ["我们走", "吧", "好"]


def test_sounds_with_no_voice_are_left_out_one_after_another():
    words = [w("好", 1.0), w("嗯", 5.0), w("嗯", 5.9), w("啊", 6.8), w("走", 9.0), w("吧", 9.2)]
    made = lines.build_lines("好。嗯。嗯。啊。走吧。", words, "zh", 60.0, speech=[(0.9, 1.3), (8.9, 9.5)])
    assert [m["text"] for m in made] == ["好", "走吧"]


def test_a_sound_after_a_sentence_left_open_is_its_last_word_and_stays():
    # "ya" here ends the sentence before it. Close to it, it is not moved,
    # and it is not thrown away as a sound either.
    words = [w("是", 3.0), w("的", 3.2), w("呀", 4.2), w("好", 10.0)]
    made = lines.build_lines("是的呀。好。", words, "zh", 60.0, speech=[(2.9, 3.5), (9.9, 10.3)])
    assert [m["text"] for m in made] == ["是的", "呀", "好"]


def test_two_lone_characters_in_a_row_both_reach_their_sentence():
    words = [w("好", 1.0), w("屏", 4.0), w("住", 7.0), w("呼", 12.0), w("吸", 12.2)]
    made = lines.build_lines("好。屏住呼吸。", words, "zh", 60.0, speech=[(0.9, 1.3), (11.9, 12.5)])
    assert [m["text"] for m in made] == ["好", "屏住呼吸"]


def test_a_lone_last_word_with_nothing_after_it_stays():
    words = [w("好", 1.0), w("我", 5.0)]
    made = lines.build_lines("好。我", words, "zh", 60.0, speech=[(0.9, 1.3)])
    assert [m["text"] for m in made] == ["好", "我"]


def test_no_text_is_lost_or_reordered_when_lone_words_are_put_back():
    text = "好。你在这儿做什么？我们走吧。行。"
    words = [w("好", 1.0), w("你", 5.0), w("在", 20.8), w("这", 21.0), w("儿", 21.2), w("做", 21.4), w("什么", 21.6),
             w("我们", 30.0), w("走", 30.2), w("吧", 33.0), w("行", 40.0)]
    made = lines.build_lines(text, words, "zh", 60.0, speech=[(0.9, 1.3), (20.7, 21.9), (29.9, 30.5)])
    joined = "".join(word["word"] for m in made for word in m["words"])
    assert joined == text
    starts = [m["start"] for m in made]
    assert starts == sorted(starts)


def test_an_english_one_word_line_with_a_voice_is_untouched_and_one_without_joins_its_sentence():
    words = [{"w": "Yeah", "s": 1.0, "e": 1.3}, {"w": "So", "s": 5.0, "e": 5.3},
             {"w": "what", "s": 12.0, "e": 12.2}, {"w": "now", "s": 12.3, "e": 12.6}]
    voiced = lines.build_lines("Yeah. So what now?", words, "en", 60.0, speech=[(0.9, 1.4), (4.9, 5.4), (11.9, 12.7)])
    assert [m["text"] for m in voiced] == ["Yeah.", "So", "what now?"]
    silent = lines.build_lines("Yeah. So what now?", words, "en", 60.0, speech=[(0.9, 1.4), (11.9, 12.7)])
    assert [m["text"] for m in silent] == ["Yeah.", "So what now?"]
    # "Okay." is a sentence of its own: it stays, voice or no voice.
    words = [{"w": "Yeah", "s": 1.0, "e": 1.3}, {"w": "Okay", "s": 5.0, "e": 5.3}, {"w": "Come", "s": 12.0, "e": 12.2}, {"w": "in", "s": 12.3, "e": 12.6}]
    kept = lines.build_lines("Yeah. Okay. Come in.", words, "en", 60.0, speech=[(0.9, 1.4), (11.9, 12.7)])
    assert [m["text"] for m in kept] == ["Yeah.", "Okay.", "Come in."]


def test_seconds_of_voice_in_a_stretch():
    speech = [(1.0, 2.0), (5.0, 6.5), (30.0, 31.0)]
    assert lines.heard(speech, 0.0, 10.0) == 2.5
    assert lines.heard(speech, 1.5, 5.5) == 1.0
    assert lines.heard(speech, 10.0, 20.0) == 0.0


def test_the_voice_detector_is_asked_only_when_a_line_could_be_a_stray():
    far = [w("好", 1.0), w("你", 5.0), w("在", 20.8), w("这", 21.0), w("儿", 21.2)]
    assert lines.has_lone("好。你在这儿。", far, "zh", 60.0)
    near = [w("好", 1.0), w("你", 2.2), w("在", 3.2), w("这", 3.4), w("儿", 3.6)]
    assert not lines.has_lone("好。你在这儿。", near, "zh", 60.0)
    assert lines.has_lone("好。嗯。走吧。", [w("好", 1.0), w("嗯", 2.0), w("走", 3.0), w("吧", 3.2)], "zh", 60.0)
    assert not lines.has_lone("好。行。走吧。", [w("好", 1.0), w("行", 5.0), w("走", 9.0), w("吧", 9.2)], "zh", 60.0)

def test_putting_lone_words_back_leaves_its_input_as_it_was():
    words = [w("我们", 3.0), w("走", 3.2), w("吧", 6.0), w("好", 10.0)]
    cut = lines._cut(lines.repair(lines.attach("我们走吧。好。", words, "zh"), "zh", 60.0), "zh")
    before = [[dict(t) for t in line] for line in cut]
    once = lines.settle(cut, "zh", [(2.9, 3.5), (9.9, 10.3)])
    assert cut == before
    assert lines.settle(cut, "zh", [(2.9, 3.5), (9.9, 10.3)]) == once
