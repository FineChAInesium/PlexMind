"""The speech router's choice of engine and its GPU housekeeping (asr/router.py)."""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("asr_router", ROOT / "asr" / "router.py")
router = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(router)


# --- which engine --------------------------------------------------------------

def test_the_default_routes_are_english_to_cohere_and_chinese_to_qwen():
    routes, notes = router.parse_routes(None)
    assert routes == {"en": "cohere", "zh": "qwen"} and notes == []


@pytest.mark.parametrize("task,language,engine", [
    ("transcribe", "en", "cohere"),
    ("transcribe", "EN", "cohere"),
    ("transcribe", "en-US", "cohere"),
    ("transcribe", "eng", "cohere"),
    ("transcribe", "zh", "qwen"),
    ("transcribe", "zh-TW", "qwen"),
    ("transcribe", "chi", "qwen"),
    ("transcribe", "fr", "whisper"),          # not routed: as before
    ("transcribe", "ja", "whisper"),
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
    routes, _ = router.parse_routes(router.DEFAULT_ROUTES + ",en=whisper")
    assert routes == {"zh": "qwen"}


def test_every_routable_qwen_language_has_the_name_qwen_wants():
    assert set(router.QWEN_NAMES) == router.SUPPORTED["qwen"]


# --- the engines on the GPU ----------------------------------------------------

class Stand:
    """A stand-in for an engine's process."""

    def __init__(self, name, log, fail_calls=0):
        self.name, self.log, self.up, self.fail_calls = name, log, True, fail_calls
        log.append(f"start {name}")

    def call(self, request):
        if self.fail_calls:
            self.fail_calls -= 1
            self.up = False
            raise router.EngineFailed(f"{self.name} ended")
        return {"ok": True, "engine": self.name, "request": request}

    def alive(self):
        return self.up

    def stop(self):
        self.up = False
        self.log.append(f"stop {self.name}")


def engines(budget, idle=600.0, fail=None, clock=None):
    """FAIL maps an engine to "start" (it cannot start) or to the number of
    times it is started only to die on its first request."""
    log, fail = [], dict(fail or {})

    def start(name):
        if fail.get(name) == "start":
            raise router.EngineFailed(f"{name} could not start")
        dies = fail.get(name, 0)
        if dies:
            fail[name] = dies - 1
        return Stand(name, log, fail_calls=1 if dies else 0)

    kwargs = {"clock": clock} if clock else {}
    return router.Engines(start, budget=budget, idle_seconds=idle, log=lambda _m: None, **kwargs), log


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
    assert log == ["start whisper", "stop whisper"]
    assert pool.run("whisper", {})["ok"]         # and Whisper can answer instead
    assert log[-1] == "start whisper"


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
