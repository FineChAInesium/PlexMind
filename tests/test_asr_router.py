"""The speech router's choice of engine and its GPU housekeeping (asr/router.py)."""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("asr_router", ROOT / "asr" / "router.py")
router = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(router)


# --- which engine --------------------------------------------------------------

def test_the_default_routes_are_cohere_for_its_languages_and_qwen_for_chinese():
    routes, notes = router.parse_routes(None)
    assert notes == []
    # Chinese stays with Qwen, which was measured on it; Cantonese joins it.
    assert {language for language, engine in routes.items() if engine == "qwen"} == {"zh", "yue"}
    # Every other language Cohere takes goes to Cohere.
    assert {language for language, engine in routes.items() if engine == "cohere"} == router.SUPPORTED["cohere"] - {"zh"}
    assert len(routes) == 15


@pytest.mark.parametrize("task,language,engine", [
    ("transcribe", "en", "cohere"),
    ("transcribe", "EN", "cohere"),
    ("transcribe", "en-US", "cohere"),
    ("transcribe", "eng", "cohere"),
    ("transcribe", "zh", "qwen"),
    ("transcribe", "zh-TW", "qwen"),
    ("transcribe", "chi", "qwen"),
    ("transcribe", "yue", "qwen"),
    ("transcribe", "fr", "cohere"),
    ("transcribe", "ja", "cohere"),
    ("transcribe", "ko", "cohere"),
    ("transcribe", "ru", "whisper"),          # not routed: as before
    ("transcribe", "th", "whisper"),
    ("transcribe", "", "whisper"),            # Whisper names the language
    ("transcribe", None, "whisper"),
    ("translate", "zh", "whisper"),           # only Whisper turns speech into English
    ("translate", "en", "whisper"),
    (None, "en", "cohere"),
])
def test_the_language_of_the_request_picks_the_engine(task, language, engine):
    routes, _ = router.parse_routes(None)
    assert router.pick_engine(task, language, routes) == engine


def test_routes_can_be_set_and_bad_entries_are_left_out_with_a_note():
    routes, notes = router.parse_routes("en=cohere, ja=qwen; fr = Cohere, th=cohere, de=parakeet, zh=whisper,,")
    assert routes == {"en": "cohere", "ja": "qwen", "fr": "cohere"}
    assert len(notes) == 2 and "th=cohere" in notes[0] and "de=parakeet" in notes[1]


def test_an_empty_setting_sends_everything_to_whisper():
    routes, notes = router.parse_routes("")
    assert routes == {} and notes == []
    assert router.pick_engine("transcribe", "en", routes) == "whisper"


def test_a_route_back_to_whisper_removes_the_default():
    routes, _ = router.parse_routes(router.DEFAULT_ROUTES + ",en=whisper,ja=whisper")
    assert "en" not in routes and "ja" not in routes
    assert routes["zh"] == "qwen" and routes["fr"] == "cohere" and len(routes) == 13
    # The two routes there were before Cohere got its other languages.
    assert router.parse_routes("en=cohere,zh=qwen")[0] == {"en": "cohere", "zh": "qwen"}


def test_default_in_a_setting_stands_for_the_default_table():
    default, _ = router.parse_routes(None)
    assert router.parse_routes("default") == (default, [])
    routes, notes = router.parse_routes("default, zh=whisper, yue=whisper, ru=qwen")
    assert notes == [] and "zh" not in routes and "yue" not in routes and routes["ru"] == "qwen"
    assert {k: v for k, v in routes.items() if k != "ru"} == {k: v for k, v in default.items() if k not in ("zh", "yue")}
    # What comes later wins, so a route set before "default" is the table's again.
    assert router.parse_routes("ja=qwen,default")[0]["ja"] == "cohere"
    assert router.parse_routes("default,ja=qwen")[0]["ja"] == "qwen"


def test_every_routable_qwen_language_has_the_name_qwen_wants():
    assert set(router.QWEN_NAMES) == router.SUPPORTED["qwen"]


# --- which language is spoken ----------------------------------------------------

@pytest.mark.parametrize("named,code", [
    ("Cantonese", "yue"),
    ("Chinese", "zh"),
    ("cantonese ", "yue"),
    ("Chinese,Cantonese,Cantonese", "yue"),   # audio taken in parts: the one named most
    ("Chinese,English", "zh"),                # no most: the first
    ("", ""),                                 # silence or music: Qwen names none
    (None, ""),
    ("Klingon", ""),
])
def test_what_qwen_says_it_heard_becomes_a_code(named, code):
    assert router.heard_by_qwen(named) == code


def test_qwen_can_be_told_every_language_it_names_for_a_routable_one():
    # What it names for a language it is routed (QWEN_NAMES) comes back as that language.
    for code, name in router.QWEN_NAMES.items():
        assert router.heard_by_qwen(name) == code


@pytest.mark.parametrize("hint,spec,engine", [
    ("zh", None, "qwen"),            # which Chinese: the engine that writes Chinese down
    ("chi", None, "qwen"),
    ("yue", None, "qwen"),
    ("zh-yue", None, "qwen"),
    ("", None, "whisper"),           # no idea at all: Whisper, as before
    (None, None, "whisper"),
    ("en", None, "whisper"),         # Cohere cannot name a language
    ("ru", None, "whisper"),         # not routed
    ("zh", "en=cohere", "whisper"),  # Chinese left with Whisper
    ("zh", "zh=cohere", "whisper"),
    ("zh", "", "whisper"),
])
def test_the_engine_for_the_hinted_language_names_it_when_it_can(hint, spec, engine):
    routes, _ = router.parse_routes(spec)
    assert router.pick_listener(hint, routes) == engine


def test_cantonese_keeps_its_own_code_however_it_is_written():
    for written in ("yue", "YUE", "zh-yue", "yue-HK", "Cantonese"):
        assert router.base_language(written) == "yue"
    for written in ("zh", "chi", "zho", "cmn", "zh-HK", "zh-TW", "Mandarin"):
        assert router.base_language(written) == "zh"


# --- the engines on the GPU ----------------------------------------------------

class Stand:
    """A stand-in for an engine's process."""

    def __init__(self, name, log, fail_calls=0, crowded=None):
        self.name, self.log, self.up, self.fail_calls, self.crowded = name, log, True, fail_calls, crowded
        log.append(f"start {name}")

    def call(self, request):
        if self.fail_calls:
            self.fail_calls -= 1
            self.up = False
            raise router.EngineFailed(f"{self.name} ended")
        if self.crowded and self.crowded():
            self.log.append(f"no memory {self.name}")
            return {"ok": False, "error": "OutOfMemoryError: CUDA out of memory. Tried to allocate 1.20 GiB."}
        return {"ok": True, "engine": self.name, "request": request}

    def alive(self):
        return self.up

    def stop(self):
        self.up = False
        self.log.append(f"stop {self.name}")


def engines(budget, idle=600.0, fail=None, clock=None, holds=None, card=12.0, said=None):
    """FAIL maps an engine to "start" (it cannot start), to "beside" (it cannot
    start while another engine is up), to "crowded" (its requests run out of
    memory while another engine is up) or to the number of times it is started
    only to die on its first request.
    HOLDS is what each running engine really has of a CARD of that many GB;
    given, the engines can ask the card what is free. SAID collects what the
    engines log."""
    log, fail, up = [], dict(fail or {}), []

    def others(name):
        return [stand for stand in up if stand.up and stand.name != name]

    def start(name):
        if fail.get(name) == "start" or (fail.get(name) == "beside" and others(name)):
            log.append(f"no start {name}")
            raise router.EngineFailed(f"{name} could not start: CUDA failed with error out of memory")
        dies = fail.get(name, 0) if isinstance(fail.get(name, 0), int) else 0
        if dies:
            fail[name] = dies - 1
        stand = Stand(name, log, fail_calls=1 if dies else 0,
                      crowded=(lambda: bool(others(name))) if fail.get(name) == "crowded" else None)
        up.append(stand)
        return stand

    kwargs = {"clock": clock} if clock else {}
    if holds is not None:
        kwargs["free"] = lambda: card - sum(holds.get(stand.name, 0.0) for stand in up if stand.up)
    pool = router.Engines(start, budget=budget, idle_seconds=idle,
                          log=(said.append if said is not None else lambda _m: None), **kwargs)
    return pool, log


def test_cohere_and_whisper_share_a_12_gb_card():
    pool, log = engines(budget=11.0)
    pool.run("whisper", {})
    pool.run("cohere", {})
    pool.run("whisper", {})
    assert log == ["start whisper", "start cohere"]
    assert pool.running() == ["cohere", "whisper"]


def test_qwen_needs_the_card_to_itself_and_gives_it_back():
    pool, log = engines(budget=11.0)
    pool.run("whisper", {})
    pool.run("cohere", {})
    pool.run("qwen", {})
    assert log == ["start whisper", "start cohere", "stop whisper", "stop cohere", "start qwen"]
    assert pool.running() == ["qwen"]
    pool.run("whisper", {})
    assert log[-2:] == ["stop qwen", "start whisper"]


def test_only_as_many_engines_stop_as_are_in_the_way():
    ticks = iter(range(100))
    pool, log = engines(budget=13.0, clock=lambda: next(ticks))
    pool.run("cohere", {})                      # used longest ago
    pool.run("whisper", {})
    pool.run("qwen", {})                        # 8.4 + 3.5 fits in 13; 8.4 + 5.5 + 3.5 does not
    assert log == ["start cohere", "start whisper", "stop cohere", "start qwen"]
    assert pool.running() == ["qwen", "whisper"]


def test_without_a_known_card_size_one_engine_runs_at_a_time():
    pool, log = engines(budget=0.0)
    pool.run("whisper", {})
    pool.run("cohere", {})
    assert log == ["start whisper", "stop whisper", "start cohere"]


def test_an_engine_that_dies_during_a_request_is_started_once_more():
    pool, log = engines(budget=11.0, fail={"cohere": 1})
    answer = pool.run("cohere", {"n": 1})
    assert answer["ok"] and answer["request"] == {"n": 1}
    assert log == ["start cohere", "stop cohere", "start cohere"]


def test_an_engine_that_keeps_dying_is_an_error_not_a_loop():
    pool, log = engines(budget=11.0, fail={"cohere": 5})
    with pytest.raises(router.EngineFailed):
        pool.run("cohere", {})
    assert log == ["start cohere", "stop cohere", "start cohere", "stop cohere"]
    assert pool.running() == []


def test_an_engine_that_cannot_start_is_not_tried_twice():
    pool, log = engines(budget=11.0, fail={"qwen": "start"})
    pool.run("whisper", {})
    with pytest.raises(router.EngineFailed):
        pool.run("qwen", {})
    assert log == ["start whisper", "stop whisper", "no start qwen"]
    assert pool.run("whisper", {})["ok"]         # and Whisper can answer instead
    assert log[-1] == "start whisper"


# --- an engine that holds more than its measured peak ---------------------------
# Seen on the 12 GB card: Cohere, booked at 5.5 GB, sat on 7.5 GB after a
# request, and Whisper (3.9 GB) then had room to start only while nothing else
# used the card. With a Plex transcode on it too, every language check of
# untagged audio got an error for answer, for as long as Cohere stayed loaded.
# (The test gives Cohere 9.5 GB: more than its booking, by any amount.)

def test_the_card_is_asked_before_an_engine_is_started_beside_another():
    said = []
    pool, log = engines(budget=11.0, holds={"cohere": 9.5, "whisper": 3.9}, said=said)
    pool.run("cohere", {})
    pool.run("whisper", {})                      # 5.5 + 3.5 fits in 11; 2.5 GB free does not hold Whisper
    assert log == ["start cohere", "stop cohere", "start whisper"]
    assert pool.running() == ["whisper"]
    assert "stopping cohere: the GPU has 2.5 GB free and whisper needs 4.0" in said
    pool.run("cohere", {})                       # 8.1 GB free: Cohere starts beside Whisper
    assert log[-1] == "start cohere" and pool.running() == ["cohere", "whisper"]


def test_engines_that_keep_to_their_peak_still_share_the_card():
    pool, log = engines(budget=11.0, holds={"cohere": 7.5, "whisper": 3.9})
    pool.run("cohere", {})                       # as measured: 7.5 + 3.9 of 12
    pool.run("whisper", {})
    pool.run("cohere", {})
    assert log == ["start cohere", "start whisper"]


def test_only_as_many_engines_stop_as_the_card_needs():
    ticks = iter(range(100))
    pool, log = engines(budget=24.0, card=16.0, holds={"cohere": 5.0, "whisper": 3.9, "qwen": 8.9},
                        clock=lambda: next(ticks))
    pool.run("cohere", {})                       # used longest ago
    pool.run("whisper", {})
    pool.run("qwen", {})                         # 7.1 GB free, 8.9 wanted: Cohere goes, Whisper stays
    assert log == ["start cohere", "start whisper", "stop cohere", "start qwen"]
    assert pool.running() == ["qwen", "whisper"]


def test_a_card_that_cannot_be_asked_changes_nothing():
    log = []
    pool = router.Engines(lambda name: Stand(name, log), budget=11.0, log=lambda _m: None, free=lambda: None)
    pool.run("cohere", {})
    pool.run("whisper", {})
    assert log == ["start cohere", "start whisper"]


def test_an_engine_that_cannot_start_beside_the_others_gets_the_card_to_itself():
    said = []
    pool, log = engines(budget=11.0, fail={"whisper": "beside"}, said=said)
    pool.run("cohere", {})
    assert pool.run("whisper", {})["ok"]
    assert log == ["start cohere", "no start whisper", "stop cohere", "start whisper"]
    assert pool.running() == ["whisper"]
    assert any(line.startswith("whisper did not start: whisper could not start: CUDA failed") for line in said)
    assert "starting whisper once more, with the GPU to itself" in said
    assert pool.run("cohere", {})["ok"]          # and Cohere comes back when it is asked for
    assert pool.running() == ["cohere", "whisper"]


def test_an_engine_that_cannot_start_even_alone_is_tried_twice_and_no_more():
    said = []
    pool, log = engines(budget=11.0, fail={"whisper": "start"}, said=said)
    pool.run("cohere", {})
    with pytest.raises(router.EngineFailed):
        pool.run("whisper", {})
    assert log == ["start cohere", "no start whisper", "stop cohere", "no start whisper"]
    assert pool.running() == []
    assert sum(line.startswith("whisper did not start") for line in said) == 2


def test_a_request_that_runs_out_of_memory_beside_another_engine_is_asked_again_alone():
    pool, log = engines(budget=11.0, fail={"cohere": "crowded"})
    pool.run("whisper", {})
    answer = pool.run("cohere", {"n": 1})
    assert answer["ok"] and answer["request"] == {"n": 1}
    assert log == ["start whisper", "start cohere", "no memory cohere", "stop whisper"]
    assert pool.running() == ["cohere"]


def test_out_of_memory_with_the_card_to_itself_is_the_answer():
    log = []
    pool = router.Engines(lambda name: Stand(name, log, crowded=lambda: True), budget=11.0, log=lambda _m: None)
    answer = pool.run("cohere", {})
    assert answer["ok"] is False and "out of memory" in answer["error"]
    assert log == ["start cohere", "no memory cohere"]      # asked once: nothing to stop, nothing to gain


@pytest.mark.parametrize("answer,expected", [
    ({"ok": False, "error": "OutOfMemoryError: CUDA out of memory. Tried to allocate 20.00 MiB."}, True),
    ({"ok": False, "error": "RuntimeError: CUDA failed with error out of memory"}, True),
    ({"ok": False, "error": "ValueError: the audio is empty"}, False),
    ({"ok": True, "result": {"text": "we are out of memory, said the robot"}}, False),
    ({"ok": False}, False),
    (None, False),
])
def test_what_counts_as_running_out_of_memory(answer, expected):
    assert router.out_of_memory(answer) is expected


def test_an_engine_found_dead_is_replaced():
    pool, log = engines(budget=11.0)
    pool.run("whisper", {})
    pool._workers["whisper"].up = False
    pool.run("whisper", {})
    assert log == ["start whisper", "stop whisper", "start whisper"]


def test_idle_engines_are_stopped_and_busy_ones_are_not():
    now = [0.0]
    pool, log = engines(budget=11.0, idle=600.0, clock=lambda: now[0])
    pool.run("whisper", {})
    now[0] = 500.0
    pool.run("cohere", {})
    now[0] = 700.0
    assert pool.stop_idle() == ["whisper"]
    assert pool.running() == ["cohere"]
    now[0] = 1200.0
    assert pool.stop_idle() == ["cohere"]
    assert pool.stop_idle() == []


def test_idle_stopping_can_be_switched_off_and_stop_all_stops_everything():
    now = [0.0]
    pool, log = engines(budget=11.0, idle=0.0, clock=lambda: now[0])
    pool.run("whisper", {})
    pool.run("cohere", {})
    now[0] = 99999.0
    assert pool.stop_idle() == []
    pool.stop_all()
    assert pool.running() == [] and log[-2:] == ["stop whisper", "stop cohere"]


def test_an_unknown_engine_is_refused():
    pool, _ = engines(budget=11.0)
    with pytest.raises(router.EngineFailed):
        pool.run("parakeet", {})
