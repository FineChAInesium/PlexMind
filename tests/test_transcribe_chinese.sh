#!/bin/bash
# Chinese speech is written in Simplified characters by every speech model.
# A finished Chinese transcript is put into the characters chosen for Chinese:
# while zh is a translation language (Traditional unless changed), or when
# CHINESE_SCRIPT is set; otherwise it is left as the model wrote it.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TEMP_ROOT="$(mktemp -d)"
trap 'rm -rf "$TEMP_ROOT"' EXIT
fail() { echo "FAIL: $*" >&2; tail -n 30 "$TEMP_ROOT"/*/data/transcription.log >&2 2>/dev/null || true; exit 1; }

mkdir -p "$TEMP_ROOT/bin"
# One audio track, tagged Chinese.
cat > "$TEMP_ROOT/bin/ffprobe" <<'EOF'
#!/bin/sh
case "$*" in
  *'-of json'*) printf '{"streams":[{"index":1,"tags":{"language":"chi"}}]}' ;;
  *stream_tags=language*) echo chi ;;
  *format=duration*) echo 100 ;;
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
# The speech model: six lines in Simplified characters, 0.3 s apart as speech
# is, the third with a mark written over and over after it.
cat > "$TEMP_ROOT/bin/curl" <<'EOF'
#!/bin/sh
out=""; status=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift ;;
    -w) status=1; shift ;;
  esac
  shift
done
if [ -n "$out" ] && [ "$out" != /dev/null ]; then
  for i in 1 2 3 4 5 6; do
    junk=""; [ "$i" != 3 ] || junk='》《》《》《》《》《》《'
    printf '%d\n00:00:%02d,000 --> 00:00:%02d,700\n我们第%d次来这里说话。%s\n\n' "$i" $((i * 2)) $((i * 2 + 1)) "$i" "$junk"
  done > "$out"
fi
[ -z "$status" ] || printf '200'
EOF
for tool in chmod chown; do
    printf '#!/bin/sh\ncase "$1" in --reference*) echo "%s: unrecognized option: $1" >&2; exit 1 ;; esac\nexec "%s" "$@"\n' \
        "$tool" "$(command -v "$tool")" > "$TEMP_ROOT/bin/$tool"
done
chmod +x "$TEMP_ROOT/bin/"*

have_converter=0; python3 -c 'import opencc' 2>/dev/null && have_converter=1
SIMPLIFIED='我们第6次来这里说话。'
TRADITIONAL='我們第6次來這裡說話。'

# run_case NAME [VAR=value...]: transcribes one Chinese video in a library of
# its own; OUT is the subtitle it should have published, LOG the run's log.
run_case() {
    local name="$1" rc=0; shift
    local home="$TEMP_ROOT/$name"
    mkdir -p "$home/movies/Talk" "$home/tv" "$home/data"
    touch "$home/movies/Talk/Talk.mkv"
    env -u TARGET_LANGUAGES -u CHINESE_SCRIPT PATH="$TEMP_ROOT/bin:$PATH" \
        MOVIE_DIR="$home/movies" TV_DIR="$home/tv" DATA_DIR="$home/data" \
        LOG_FILE="$home/data/transcription.log" LIFETIME_STATS_FILE="$home/data/stats.env" \
        WHISPER_API_URL=http://whisper.test/asr DOCKER_BROKER_URL= RUN_NOW=1 MAX_RUNTIME_MINUTES=5 \
        ENABLE_WATERMARK=true WATERMARK_TEXT='{\an8}<i>PlexMind test</i>' WATERMARK_SEARCH=PlexMind \
        SUBTITLE_FILE_MODE=0644 "$@" \
        bash "$ROOT_DIR/scripts/transcribe.sh" >/dev/null 2>&1 || rc=$?
    [ "$rc" -eq 0 ] || fail "$name: transcribe.sh exited $rc"
    OUT="$home/movies/Talk/Talk.zh.srt"
    LOG="$home/data/transcription.log"
    [ -f "$OUT" ] || fail "$name: no Chinese transcript was published: $(find "$home/movies" -type f | sort)"
    # Six lines stay six: lines written without spaces are not joined into one
    # stretch with a space between them, the way English lines are rebuilt.
    [ "$(grep -c -- '-->' "$OUT")" -eq 7 ] || fail "$name: expected the watermark and six lines, got $(grep -c -- '-->' "$OUT") cues"
    if grep -qF '。 我' "$OUT"; then fail "$name: Chinese lines were joined with a space: $(grep -m1 -F '。 我' "$OUT")"; fi
    if grep -q '》' "$OUT"; then fail "$name: a run of repeated marks was left in a line"; fi
    grep -q 'Marks: took a run of repeated marks out of 1 line(s)' "$LOG" || fail "$name: the run of marks was not logged"
    [ "$(stat -c %a "$OUT")" = 644 ] || fail "$name: transcript was published without the final subtitle mode"
    [ "$(sed -n 3p "$OUT")" = '{\an8}<i>PlexMind test</i>' ] || fail "$name: the watermark line was changed"
    if [ -n "$(find "$home/movies" \( -name '.zh-*' -o -name '*.tmp' -o -name '*.ai*.srt' \) -print -quit)" ]; then
        fail "$name: a temp file was left in the library: $(find "$home/movies" -type f | sort)"
    fi
}

# zh is a translation language by default: the transcript is Traditional.
run_case default
if [ "$have_converter" = 1 ]; then
    grep -qF "$TRADITIONAL" "$OUT" || fail "default: the transcript was not put into Traditional characters: $(sed -n '5,8p' "$OUT")"
    if grep -q '[们来这说]' "$OUT"; then fail "default: Simplified characters are left in the transcript"; fi
    grep -q 'Chinese characters: 6 line(s) put into Traditional characters' "$LOG" || fail "default: the conversion was not logged"
else
    grep -qF "$SIMPLIFIED" "$OUT" || fail "default: without the converter the transcript must stay as written"
    grep -q 'Chinese characters: the converter is not installed' "$LOG" || fail "default: the missing converter was not logged"
fi

# Nobody translates into Chinese and the server sets nothing: left as written.
run_case untouched TARGET_LANGUAGES=es-MX
grep -qF "$SIMPLIFIED" "$OUT" || fail "untouched: a transcript was converted though nobody chose"
if grep -q 'Chinese characters' "$LOG"; then fail "untouched: the log speaks of a conversion"; fi

# The server setting covers a server that does not translate into Chinese.
run_case server TARGET_LANGUAGES=es-MX CHINESE_SCRIPT=traditional
if [ "$have_converter" = 1 ]; then
    grep -qF "$TRADITIONAL" "$OUT" || fail "server: CHINESE_SCRIPT=traditional did not convert the transcript"
fi

# Simplified chosen on the Translate page: a Simplified transcript needs nothing.
mkdir -p "$TEMP_ROOT/saved/data"
printf '{"target_languages": ["zh"], "chinese_script": "simplified"}' > "$TEMP_ROOT/saved/data/translation_settings.json"
run_case saved CHINESE_SCRIPT=traditional
grep -qF "$SIMPLIFIED" "$OUT" || fail "saved: the choice saved on the Translate page did not win"
if grep -q 'put into' "$LOG"; then fail "saved: a file already in the chosen characters was rewritten"; fi

# The confidence check listens to 30 seconds again and compares the words with
# the subtitle. The subtitle may be in Traditional characters while the model
# writes Simplified ones: the same words must still count as the same words.
CONF="$TEMP_ROOT/confidence"; mkdir -p "$CONF/data"
touch "$CONF/Talk.mkv"
for i in 1 2 3 4 5 6; do
    printf '%d\n00:05:%02d,000 --> 00:05:%02d,000\n我們第%d次來這裡說話。\n\n' "$i" $((i * 2)) $((i * 2 + 1)) "$i"
done > "$CONF/Talk.zh.srt"
score=$(
    export PATH="$TEMP_ROOT/bin:$PATH" DATA_DIR="$CONF/data" LOG_FILE="$CONF/lib.log" WHISPER_API_URL=http://whisper.test/asr
    source "$ROOT_DIR/scripts/lib.sh"
    score_confidence "$CONF/Talk.mkv" "$CONF/Talk.zh.srt" zh | awk '/^[0-9]+$/ { v=$0 } END { print v }'
)
if [ "$have_converter" = 1 ]; then
    [ "${score:-0}" -ge 90 ] || fail "confidence: a Traditional subtitle scored ${score:-nothing}/100 against the same words in Simplified characters"
else
    [ -n "$score" ] || fail "confidence: no score without the converter"
fi

echo "transcribe chinese characters tests passed (converter: $have_converter)"
