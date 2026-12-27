#!/bin/bash
# Cantonese audio is written down as Cantonese (Title.yue.srt), by the speech
# model the router has for it, and not as Chinese. What says a track is
# Cantonese, in this order: its tag, its title, what an earlier run heard, and
# then the speech service itself, asked with five samples. A speech service
# with no model for Cantonese is asked for Chinese, as before, and so is every
# service when CANTONESE_AUDIO=0. All lines here are made up for the tests.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TEMP_ROOT="$(mktemp -d)"
trap 'rm -rf "$TEMP_ROOT"' EXIT
fail() { echo "FAIL: $*" >&2; tail -n 30 "$TEMP_ROOT"/*/data/transcription.log >&2 2>/dev/null || true; exit 1; }

mkdir -p "$TEMP_ROOT/bin"
# One audio track; FAKE_TAGS is what the file says about it.
cat > "$TEMP_ROOT/bin/ffprobe" <<'EOF'
#!/bin/sh
case "$*" in
  *'-of json'*) printf '{"streams":[{"index":1,"tags":%s}]}' "${FAKE_TAGS:-{\}}" ;;
  *format=duration*) echo 1500 ;;
  *) echo 'aac,2,48000' ;;
esac
EOF
cat > "$TEMP_ROOT/bin/ffmpeg" <<'EOF'
#!/bin/sh
out=""
while [ "$#" -gt 0 ]; do
  [ "$1" = "-y" ] && out="$2"
  shift
done
[ -z "$out" ] || printf 'fake audio\n' > "$out"
EOF
# The speech service. /health names its routes (FAKE_ROUTES; a plain Whisper
# service names none). /detect-language answers the next word of FAKE_CHINESE
# ("yue", "zh", "none" for a sample nothing was named in, "down" for an
# error). /asr writes six lines in Simplified characters, or for a language
# sample (output=json) says it heard FAKE_HEARD. Every address is written to
# $FAKE_STATE/requests.
cat > "$TEMP_ROOT/bin/curl" <<'EOF'
#!/bin/bash
out=""; status=""; url=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift ;;
    -w) status=1; shift ;;
    http://*) url="$1" ;;
  esac
  shift
done
printf '%s\n' "$url" >> "$FAKE_STATE/requests"
code=200; body=""
case "$url" in
  */health)
    if [ -n "${FAKE_ROUTES:-}" ]; then body="{\"status\":\"ok\",\"routes\":${FAKE_ROUTES}${FAKE_HINTS-,\"names_language\":[\"qwen\",\"whisper\"]}}"; else body='{"status":"ok"}'; fi ;;
  */detect-language*)
    asked=$(( $(cat "$FAKE_STATE/asked" 2>/dev/null || echo 0) + 1 ))
    echo "$asked" > "$FAKE_STATE/asked"
    read -r -a answers <<< "${FAKE_CHINESE:-}"
    answer="${answers[$((asked - 1))]:-zh}"
    case "$answer" in
      down) code=503; body='{"detail":"qwen could not start"}' ;;
      none) body='{"detected_language":"","language_code":"","confidence":null,"engine":"qwen"}' ;;
      *) body="{\"detected_language\":\"x\",\"language_code\":\"${answer}\",\"confidence\":null,\"engine\":\"qwen\"}" ;;
    esac ;;
  *output=json*)
    body="{\"language\":\"${FAKE_HEARD:-zh}\",\"text\":\"\"}" ;;
  *)
    body=$(for i in 1 2 3 4 5 6; do
      printf '%d\n00:05:%02d,000 --> 00:05:%02d,700\n我哋第%d次嚟呢度讲嘢。\n\n' "$i" $((i * 2)) $((i * 2 + 1)) "$i"
    done) ;;
esac
case "$out" in
  "") printf '%s\n' "$body" ;;
  /dev/null) ;;
  *) printf '%s\n' "$body" > "$out" ;;
esac
[ -z "$status" ] || printf '%s' "$code"
EOF
for tool in chmod chown; do
    printf '#!/bin/sh\ncase "$1" in --reference*) echo "%s: unrecognized option: $1" >&2; exit 1 ;; esac\nexec "%s" "$@"\n' \
        "$tool" "$(command -v "$tool")" > "$TEMP_ROOT/bin/$tool"
done
chmod +x "$TEMP_ROOT/bin/"*

have_converter=0; python3 -c 'import opencc' 2>/dev/null && have_converter=1
ROUTER='{"en":"cohere","zh":"qwen","yue":"qwen"}'

# run_case NAME [VAR=value...]: one run over a library of one video (kept
# between runs of the same NAME). Sets HOME_DIR, LOG, REQUESTS and RC.
run_case() {
    local name="$1"; shift
    HOME_DIR="$TEMP_ROOT/$name"
    mkdir -p "$HOME_DIR/movies/Talk" "$HOME_DIR/tv" "$HOME_DIR/data" "$HOME_DIR/state"
    [ -e "$HOME_DIR/movies/Talk/Talk.mkv" ] || printf 'video\n' > "$HOME_DIR/movies/Talk/Talk.mkv"
    LOG="$HOME_DIR/data/transcription.log"; REQUESTS="$HOME_DIR/state/requests"
    rm -f "$REQUESTS" "$HOME_DIR/state/asked"; : > "$REQUESTS"
    RC=0
    env -u TARGET_LANGUAGES -u CHINESE_SCRIPT -u CANTONESE_AUDIO PATH="$TEMP_ROOT/bin:$PATH" FAKE_STATE="$HOME_DIR/state" \
        MOVIE_DIR="$HOME_DIR/movies" TV_DIR="$HOME_DIR/tv" DATA_DIR="$HOME_DIR/data" \
        LOG_FILE="$LOG" LIFETIME_STATS_FILE="$HOME_DIR/data/stats.env" \
        WHISPER_API_URL=http://whisper.test/asr DOCKER_BROKER_URL= RUN_NOW=1 MAX_RUNTIME_MINUTES=5 \
        ENABLE_WATERMARK=true WATERMARK_TEXT='{\an8}<i>PlexMind test</i>' WATERMARK_SEARCH=PlexMind \
        SUBTITLE_FILE_MODE=0644 FAKE_ROUTES="$ROUTER" FAKE_TAGS='{"language":"chi"}' "$@" \
        bash "$ROOT_DIR/scripts/transcribe.sh" >/dev/null 2>&1 || RC=$?
    [ "$RC" -eq 0 ] || fail "$name: transcribe.sh exited $RC"
}
subtitles() { (cd "$HOME_DIR/movies/Talk" && ls | grep -v '\.mkv$' | sort | tr '\n' ' '); }
asked() { local n; n=$(grep -c 'detect-language' "$REQUESTS") || true; echo "${n:-0}"; }
# What the speech service was asked to listen to (not its "are you there" checks).
work() { grep -E 'asr\?|detect-language' "$REQUESTS" | sort | uniq -c | tr '\n' ' ' || true; }
written_as() {  # written_as NAME CODE: the one subtitle published is Talk.CODE.srt, asked for in CODE
    [ "$(subtitles)" = "Talk.$2.srt " ] || fail "$1: expected only Talk.$2.srt, found: $(subtitles)"
    grep -q "task=transcribe&output=srt&language=$2\$" "$REQUESTS" || fail "$1: the speech service was not asked for $2: $(grep 'asr?' "$REQUESTS" | sort -u | tr '\n' ' ')"
    if grep 'asr?' "$REQUESTS" | grep -v "language=$2\$" | grep -q 'language='; then
        fail "$1: a request named another language: $(grep 'asr?' "$REQUESTS" | sort -u | tr '\n' ' ')"
    fi
    [ "$(grep -c -- '-->' "$HOME_DIR/movies/Talk/Talk.$2.srt")" -eq 7 ] || fail "$1: expected the watermark and six lines"
}
remembered() { awk -F'\t' '{ print $2 }' "$HOME_DIR/data/audio_languages.tsv" 2>/dev/null | tr '\n' ' '; }

# --- The speech service hears Cantonese in a track tagged only "Chinese" ---
run_case heard FAKE_CHINESE="yue yue zh yue none"
written_as heard yue
[ "$(asked)" -eq 5 ] || fail "heard: $(asked) samples were sent instead of 5"
grep -q 'detect-language?hint=zh$' "$REQUESTS" || fail "heard: the samples did not go to the model for Chinese (hint=zh)"
grep -qF 'Chinese: Cantonese was heard in 3 of 4 samples; it is written down as Cantonese.' "$LOG" || fail "heard: the log does not say what was heard: $(grep 'Chinese:' "$LOG")"
[ "$(remembered)" = "yue " ] || fail "heard: Cantonese was not remembered for later runs: $(remembered)"
grep -q 'language=yue' <(grep 'asr?' "$REQUESTS" | tail -n 1) || fail "heard: the confidence check did not ask for Cantonese"
# The transcript gets the characters chosen for Chinese (Traditional unless changed).
if [ "$have_converter" = 1 ]; then
    grep -qF '我哋第6次嚟呢度講嘢。' "$HOME_DIR/movies/Talk/Talk.yue.srt" || fail "heard: the Cantonese transcript was not put into Traditional characters: $(sed -n '5,8p' "$HOME_DIR/movies/Talk/Talk.yue.srt")"
fi
# It settles the video: the next run asks the speech service nothing.
run_case heard
[ -z "$(work)" ] || fail "heard: a video with a Cantonese transcript was worked on again: $(work)"
[ "$(subtitles)" = "Talk.yue.srt " ] || fail "heard: the second run changed the library: $(subtitles)"

# --- Mandarin: filed as Chinese, as it always was, and remembered as Mandarin ---
run_case mandarin FAKE_CHINESE="zh zh yue zh zh"
written_as mandarin zh
grep -qF 'Chinese: Mandarin (Cantonese was heard in 1 of 5 samples).' "$LOG" || fail "mandarin: the log does not say what was heard: $(grep 'Chinese:' "$LOG")"
[ "$(remembered)" = "cmn " ] || fail "mandarin: the answer was not remembered: $(remembered)"
# A failed try is not asked the same question again on the next run.
rm -f "$HOME_DIR/movies/Talk/Talk.zh.srt"
run_case mandarin FAKE_CHINESE="yue yue yue yue yue"
written_as mandarin zh
[ "$(asked)" -eq 0 ] || fail "mandarin: a video known to be Mandarin was listened to again ($(asked) samples)"

# --- A track that says so needs no listening ---
run_case tagged FAKE_TAGS='{"language":"yue"}' FAKE_CHINESE="zh zh zh zh zh"
written_as tagged yue
[ "$(asked)" -eq 0 ] || fail "tagged: a track tagged yue was listened to ($(asked) samples)"
grep -qF 'Chinese: the audio track is marked Cantonese.' "$LOG" || fail "tagged: the log does not say why"
# Matroska has no tag of its own for Cantonese; such files say it in the title.
run_case titled FAKE_TAGS='{"language":"chi","title":"粵語 DTS 5.1"}' FAKE_CHINESE="zh zh zh zh zh"
written_as titled yue
[ "$(asked)" -eq 0 ] || fail "titled: a track titled as Cantonese was listened to"
run_case titled-en FAKE_TAGS='{"language":"zho","title":"Cantonese Stereo"}'
written_as titled-en yue
run_case titled-mandarin FAKE_TAGS='{"language":"chi","title":"國語配音"}' FAKE_CHINESE="yue yue yue yue yue"
written_as titled-mandarin zh
[ "$(asked)" -eq 0 ] || fail "titled-mandarin: a track titled as Mandarin was listened to"
# A title that names both says nothing.
run_case titled-both FAKE_TAGS='{"language":"chi","title":"粵語 / 國語"}' FAKE_CHINESE="yue yue yue yue yue"
written_as titled-both yue
[ "$(asked)" -eq 5 ] || fail "titled-both: a title naming both languages was taken for an answer"

# --- An untagged track: Whisper hears Chinese, the model for Chinese says which ---
run_case untagged FAKE_TAGS='{}' FAKE_HEARD=yue FAKE_CHINESE="yue yue yue yue yue"
written_as untagged yue
grep -qE '(Heard: |Verdict: FOREIGN )\[zh\]' "$LOG" || fail "untagged: Whisper's own call between Mandarin and Cantonese was relied on: $(grep -E 'Heard|Verdict' "$LOG")"
[ "$(remembered)" = "yue " ] || fail "untagged: what was heard was not remembered as Cantonese: $(remembered)"
run_case untagged-mandarin FAKE_TAGS='{}' FAKE_HEARD=zh FAKE_CHINESE="zh zh zh zh zh"
written_as untagged-mandarin zh
[ "$(remembered)" = "cmn " ] || fail "untagged-mandarin: Mandarin was not remembered: $(remembered)"

# --- No answer: Chinese, as before, and nothing remembered ---
run_case silent FAKE_CHINESE="down down down none yue"
written_as silent zh
grep -qF 'did not say whether this is Mandarin or Cantonese (1 of 1 samples)' "$LOG" || fail "silent: the log does not say the question got no answer: $(grep 'Chinese:' "$LOG")"
[ -z "$(remembered)" ] || fail "silent: a guess was remembered: $(remembered)"

# --- A speech service with no model for Cantonese is asked for Chinese ---
run_case plain FAKE_ROUTES= FAKE_TAGS='{"language":"yue"}' FAKE_CHINESE="yue yue yue yue yue"
written_as plain zh
[ "$(asked)" -eq 0 ] || fail "plain: a plain Whisper service was asked which Chinese is spoken"
run_case no-route FAKE_ROUTES='{"en":"cohere","zh":"qwen"}' FAKE_CHINESE="yue yue yue yue yue"
written_as no-route zh
[ "$(asked)" -eq 0 ] || fail "no-route: a router without a model for Cantonese was asked which Chinese is spoken"
# A router from before it took a hint would load Whisper to answer: not asked.
run_case old-router FAKE_HINTS= FAKE_TAGS='{"language":"yue"}' FAKE_CHINESE="yue yue yue yue yue"
written_as old-router zh
[ "$(asked)" -eq 0 ] || fail "old-router: a router that takes no hint was asked which Chinese is spoken"
# ASR_ROUTES=default,yue=whisper is how the owner says "as before".
run_case to-whisper FAKE_ROUTES='{"en":"cohere","zh":"qwen","yue":"whisper"}' FAKE_TAGS='{"language":"yue"}' FAKE_CHINESE="yue yue yue yue yue"
written_as to-whisper zh
[ "$(asked)" -eq 0 ] || fail "to-whisper: with Cantonese routed to Whisper, the service was still asked which Chinese is spoken"

# --- Switched off ---
run_case off CANTONESE_AUDIO=0 FAKE_TAGS='{"language":"yue"}' FAKE_CHINESE="yue yue yue yue yue"
written_as off zh
[ "$(asked)" -eq 0 ] || fail "off: CANTONESE_AUDIO=0 still asked which Chinese is spoken"

# --- What is in the library already settles the video, whichever way it is filed ---
# A Chinese transcript from before this (Cantonese filed as zh) is not made again.
mkdir -p "$TEMP_ROOT/older/movies/Talk"
printf '1\n00:00:01,000 --> 00:00:02,000\n舊字幕。\n\n' > "$TEMP_ROOT/older/movies/Talk/Talk.zh.srt"
run_case older FAKE_TAGS='{"language":"yue"}'
[ -z "$(work)" ] || fail "older: a Cantonese video with a Chinese subtitle was transcribed again: $(work)"
[ "$(subtitles)" = "Talk.zh.srt " ] || fail "older: the library changed: $(subtitles)"
# Nor is a video with a Cantonese subtitle whose track is tagged Chinese.
mkdir -p "$TEMP_ROOT/beside/movies/Talk"
printf '1\n00:00:01,000 --> 00:00:02,000\n舊字幕。\n\n' > "$TEMP_ROOT/beside/movies/Talk/Talk.yue.srt"
run_case beside
[ -z "$(work)" ] || fail "beside: a Chinese video with a Cantonese subtitle was transcribed: $(work)"

echo "transcribe cantonese tests passed (converter: $have_converter)"
