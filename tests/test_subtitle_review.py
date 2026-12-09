"""subtitle_review.py: cast names from Plex for Whisper's prompt, and the
checks on what the LLM proposes. Examples are real lines from The Real
Housewives of Atlanta transcripts."""
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import subtitle_review as review  # noqa: E402

CAST = ["Porsha Williams", "Shamea Morton", "Shamari DeVoe", "Carlton Morton", "Kelli Potter", "Phaedra Parks"]
TOKENS = review.name_tokens(CAST)
WATERMARK = {"start": 0.0, "end": 5.0, "lines": ["{\\an8}<i>Brought to you by PlexMind</i>"]}


def cue(start, *lines):
    return {"start": start, "end": start + 2, "lines": list(lines)}


def edit(action, wrong="", right=""):
    return {"action": action, "wrong": wrong, "right": right, "reason": "test"}


# --- cast from Plex -----------------------------------------------------------------

def roles(*pairs):
    return [ET.fromstring(f'<Role tag="{tag}" role="{role}"/>') for tag, role in pairs]


def test_names_skip_generic_roles():
    names = review.names_from(roles(("Porsha Williams", "Self"), ("Lucy Hale", "Christina Walker"),
                                    ("Tom Kenny", "SpongeBob (voice)"), ("Jane Doe", "Narrator"),
                                    ("Claudia Winkleman", "Self - Host")))
    assert names == ["Porsha Williams", "Lucy Hale", "Christina Walker", "Tom Kenny", "SpongeBob", "Jane Doe",
                     "Claudia Winkleman"]


def plex(path):
    pages = {
        "/library/metadata/10": '<MediaContainer><Video type="episode" title="Waking the Dead" '
                                'grandparentTitle="The Real Housewives of Atlanta" grandparentRatingKey="1">'
                                '<Role tag="Pinky Cole" role="Self"/><Role tag="Porsha Williams" role="Self"/>'
                                '</Video></MediaContainer>',
        "/library/metadata/1": '<MediaContainer><Directory><Role tag="Porsha Williams" role="Self"/>'
                               '<Role tag="Kenya Moore" role="Self"/></Directory></MediaContainer>',
    }
    return ET.fromstring(pages[path])


def test_glossary_puts_the_episode_cast_first_then_the_show(tmp_path):
    with patch.object(review, "GLOSSARY_FILE", tmp_path / "g.json"):
        info = review.glossary("/media/tv/x.mkv", get=plex, index={"/media/tv/x.mkv": "10"})
        assert info == {"title": "The Real Housewives of Atlanta",
                        "names": ["Pinky Cole", "Porsha Williams", "Kenya Moore"]}
        # cached: Plex is not asked again

        def offline(path):
            raise AssertionError("asked Plex")
        assert review.glossary("/media/tv/x.mkv", get=offline, index={"/media/tv/x.mkv": "10"}) == info


def test_glossary_is_empty_for_a_file_plex_does_not_know(tmp_path):
    with patch.object(review, "GLOSSARY_FILE", tmp_path / "g.json"):
        assert review.glossary("/media/tv/y.mkv", get=plex, index={}) == {}


def test_whisper_prompt_starts_with_title_and_names_and_keeps_the_base():
    prompt = review.whisper_prompt({"title": "RHOA", "names": ["Porsha Williams", "Kenya Moore"]}, "Hello! Okay.")
    assert prompt == "RHOA: Porsha Williams, Kenya Moore. Hello! Okay."
    assert review.whisper_prompt({"title": "RHOA", "names": []}, "Hello!") == ""


def test_whisper_prompt_stays_within_budget():
    names = [f"Person Number{i}" for i in range(100)]
    prompt = review.whisper_prompt({"title": "Show", "names": names}, "Hello!")
    assert len(prompt) <= review.PROMPT_MAX_CHARS and prompt.endswith("Hello!")


# --- checks ----------------------------------------------------------------------------

def test_misheard_cast_name_is_fixed_everywhere_in_the_line():
    status, why, new = review.check("Portia, I don't even speak\nabout you, Portia.", edit("name", "Portia", "Porsha"), TOKENS)
    assert (status, new) == ("accepted", "Porsha, I don't even speak\nabout you, Porsha.")


def test_the_closest_cast_name_wins():
    status, why, _ = review.check("closer to Shamia,", edit("name", "Shamia", "Shamari"), TOKENS)
    assert status == "rejected" and "shamea" in why
    assert review.check("closer to Shamia,", edit("name", "Shamia", "Shamea"), TOKENS)[0] == "accepted"


def test_full_name_for_one_word_puts_in_only_the_name_said():
    assert review.check("Caston has a practice.", edit("name", "Caston", "Carlton Morton"), TOKENS)[2] == \
        "Carlton has a practice."


def test_a_name_that_does_not_sound_alike_is_rejected():
    assert review.check("Hello, Chess Kelly.", edit("name", "Chess", "Kelli"), TOKENS)[0] == "rejected"


def test_a_name_not_in_the_cast_is_rejected():
    assert review.check("Hi Bob.", edit("name", "Bob", "Robert"), TOKENS)[:2] == ("rejected", "not a name from the cast")


def test_a_name_with_the_wrong_number_of_words_is_rejected():
    # "Sutton Brown" -> "Stracke": someone else, not a spelling
    assert review.check("Kelly Potts said so.", edit("name", "Kelly Potts", "Phaedra"), TOKENS)[1] == \
        "changes how many words the name has"
    status, _, new = review.check("Portia Wiliams said so.", edit("name", "Portia Wiliams", "Porsha Williams"), TOKENS)
    assert (status, new) == ("accepted", "Porsha Williams said so.")


def test_a_nickname_is_not_turned_into_a_full_name():
    # "Rob" -> Robyn, "Ant" -> Anthony: often a different person or how they are called
    assert review.check("Shay is here.", edit("name", "Shay", "Shamea"), TOKENS)[1] == \
        "nickname or a different form of the name"


def test_similar_sounding_word_is_only_suggested():
    status, _, new = review.check("I just need a man case.", edit("fix", "case", "cave"), TOKENS)
    assert (status, new) == ("suggested", "I just need a man cave.")


def test_grammar_is_never_corrected():
    assert review.check("What's the youngest one name?", edit("fix", "one", "one's"), TOKENS)[0] == "rejected"
    assert review.check("There is two Kim Sims.", edit("fix", "is", "are"), TOKENS)[0] == "rejected"
    assert review.check("people teeth", edit("fix", "people", "people's"), TOKENS)[0] == "rejected"


def test_a_different_word_is_not_a_mishearing():
    # an innuendo, not "stethoscopes"
    assert review.check("your sausage stays in your scrubs", edit("fix", "sausage", "stethoscopes"), TOKENS)[0] == \
        "rejected"


def test_swearing_is_never_changed_or_dropped():
    assert review.check("he's a bitch quality.", edit("fix", "bitch", "bitter"), TOKENS)[1].startswith("changes swearing")
    assert review.check("Oh shit.", edit("drop"), TOKENS)[:2] == ("rejected", "would drop swearing")


def test_word_not_in_the_line_or_rewrite_is_rejected():
    assert review.check("Hello there.", edit("fix", "hullo", "hello"), TOKENS)[1] == "the wrong word is not in the line"
    assert review.check("We got lined under luck.", edit("fix", "lined under luck", "lined up, luck"), TOKENS)[0] == \
        "rejected"


def test_drops_only_short_lines_and_never_the_watermark():
    assert review.check("Thanks for watching!", edit("drop"), TOKENS)[0] == "suggested"
    assert review.check("You never have four anniversary История.", edit("drop"), TOKENS)[0] == "accepted"
    assert review.check("broken " + chr(0xFFFD) + " line", edit("drop"), TOKENS)[0] == "accepted"
    assert review.check("<i>Brought to you by Someone</i>", edit("drop"), TOKENS)[1] == "watermark"
    long_line = "I do want to get to know her on another level and this is a really good moment for us"
    assert review.check(long_line, edit("drop"), TOKENS)[1] == "too long to be made up"


# --- review ----------------------------------------------------------------------------

def fake_llm(edits_by_id):
    def post(messages):
        payload = json.loads(messages[1]["content"])
        ids = {line["id"] for line in payload["lines"]}
        assert all("PlexMind" not in line["text"] for line in payload["lines"])
        return json.dumps({"edits": [dict(e, id=i, reason="r") for i, e in edits_by_id.items() if i in ids]})
    return post


def test_review_fixes_names_spreads_them_and_leaves_timing_alone():
    cues = [WATERMARK, cue(10, "Portia and Dennis?"), cue(12, "Portia."), cue(14, "Where is Portia?"),
            cue(16, "Thanks for watching!"), cue(18, "История.")]
    results = review.review(cues, {"title": "RHOA", "names": CAST},
                            post=fake_llm({2: edit("name", "Portia", "Porsha"), 3: edit("name", "Portia.", "Porsha."),
                                           5: edit("drop"), 6: edit("drop")}))
    new = review.apply(cues, results)
    # the made-up line in another script goes; "Thanks for watching!" is only suggested
    assert [c["lines"] for c in new] == [WATERMARK["lines"], ["Porsha and Dennis?"], ["Porsha."], ["Where is Porsha?"],
                                         ["Thanks for watching!"]]
    assert [c["start"] for c in new] == [0.0, 10, 12, 14, 16]
    assert any(r["reason"] == "same name fixed elsewhere in this file" for r in results)


def test_a_name_fixed_once_is_not_spread():
    cues = [cue(10, "Portia and Dennis?"), cue(12, "Portia.")]
    results = review.review(cues, {"names": CAST}, post=fake_llm({1: edit("name", "Portia", "Porsha")}))
    assert [c["lines"] for c in review.apply(cues, results)] == [["Porsha and Dennis?"], ["Portia."]]


def test_edits_for_context_lines_are_ignored():
    cues = [cue(i, f"Line {i}.") for i in range(60)]
    with patch.object(review, "CHUNK", 40):
        results = review.review(cues, {"names": CAST}, post=lambda m: json.dumps({"edits": [
            {"id": 45, "action": "drop", "wrong": "", "right": "", "reason": "x"}]}))
    # id 45 is in the second chunk: proposed twice (once as context), counted once
    assert sum(r["id"] == 45 for r in results) == 1


def test_many_drops_in_one_file_are_all_rejected():
    cues = [cue(i, "История.") for i in range(10)]
    results = review.review(cues, {"names": []}, post=fake_llm({i: edit("drop") for i in range(1, 11)}))
    assert all(r["status"] == "rejected" and r["why"] == "too many drops in one file" for r in results)


def test_llm_errors_leave_the_file_alone_and_stop_early():
    calls = []

    def down(messages):
        calls.append(1)
        raise OSError("Name does not resolve")
    cues = [cue(i, f"Line {i}.") for i in range(400)]
    results = review.review(cues, {"names": CAST}, post=down)
    assert len(calls) == 3 and review.apply(cues, results) == cues


def test_parse_edits_reads_fenced_or_wrapped_json():
    assert review.parse_edits('```json\n{"edits": [{"id": 1}]}\n```') == [{"id": 1}]
    assert review.parse_edits('Sure! {"edits": []} done') == []
    assert review.parse_edits("not json") == []


# --- word list, "sure" and the second check -----------------------------------------------

WORDS = {"i", "just", "need", "a", "man", "cave", "case", "the", "bombshells", "are", "here", "hotel", "house"}


def test_a_non_word_spelled_like_a_real_word_is_kept():
    status, why, new = review.check("The bobshells are here.", edit("fix", "bobshells", "bombshells"), TOKENS, WORDS)
    assert (status, why, new) == ("accepted", "not a word", "The bombshells are here.")


def test_a_real_word_swapped_for_another_is_only_suggested():
    assert review.check("I need a man case.", edit("fix", "case", "cave"), TOKENS, WORDS)[0] == "suggested"
    # nothing known about the words: a person decides
    assert review.check("The bobshells are here.", edit("fix", "bobshells", "bombshells"), TOKENS)[0] == "suggested"


def test_swearing_is_never_put_in():
    assert review.check("Oh Shatin.", edit("fix", "Shatin", "Shitting"), TOKENS)[1] == "puts in swearing"


def test_an_edit_the_model_is_unsure_of_is_only_suggested():
    cues = [cue(10, "Portia is here."), cue(12, "Hi.")]
    results = review.review(cues, {"names": CAST}, post=fake_llm({1: dict(edit("name", "Portia", "Porsha"), sure=False)}))
    assert results[0]["status"] == "suggested" and "unsure" in results[0]["why"]


def test_the_second_check_turns_doubted_edits_into_suggestions():
    cues = [cue(10, "Portia is here."), cue(12, "Shamia too.")]
    first = fake_llm({1: edit("name", "Portia", "Porsha"), 2: edit("name", "Shamia", "Shamea")})

    def post(messages, schema=None):
        if schema is not review.VERIFY_SCHEMA:
            return first(messages)
        changes = json.loads(messages[1]["content"])["changes"]
        assert [c["change"] for c in changes] == ["Portia -> Porsha", "Shamia -> Shamea"]
        return json.dumps({"verdicts": [{"n": 1, "ok": True, "reason": "r"}, {"n": 2, "ok": False, "reason": "unclear"}]})

    results = review.review(cues, {"names": CAST}, post=post, verify=True)
    assert [(r["status"], r["new"]) for r in results] == [("accepted", "Porsha is here."), ("suggested", "Shamea too.")]
    assert [c["lines"] for c in review.apply(cues, results)] == [["Porsha is here."], ["Shamia too."]]


def test_english_words_come_from_subtitles_people_wrote(tmp_path):
    show = tmp_path / "Show"
    show.mkdir()
    for n in (1, 2):
        (show / f"S01E0{n}.en.srt").write_text(f"1\n00:00:01,000 --> 00:00:02,000\n<i>The bombshells</i> arrive {n}x.\n",
                                              encoding="utf-8")
    (show / "S01E03.en.srt").write_text("1\n00:00:00,000 --> 00:00:05,000\n{\\an8}<i>Brought to you by PlexMind</i>\n\n"
                                        "2\n00:00:06,000 --> 00:00:07,000\nThe bobshells arrive.\n", encoding="utf-8")
    with patch.object(review, "WORDS_FILE", tmp_path / "words.txt"):
        words = review.english_words([tmp_path])
        assert {"the", "bombshells", "arrive"} <= words and "bobshells" not in words
        assert (tmp_path / "words.txt").exists() and review.english_words([tmp_path / "none"]) == words  # cached

def test_a_fix_that_only_deletes_part_of_a_word_is_suggested():
    words = WORDS | {"peacock", "nosy"}
    assert review.check("You nosypeacock!", edit("fix", "nosypeacock", "peacock"), TOKENS, words)[:2] == \
        ("suggested", "drops part of the word")