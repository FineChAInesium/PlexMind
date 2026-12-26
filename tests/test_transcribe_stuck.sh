#!/bin/bash
# Whisper can get stuck on one line: music where the file begins, a stock line
# made up for it, and that line again for every stretch after it. Such an
# answer is asked for once more with Whisper's voice filter, and the second
# answer is used when it is less stuck. Nothing else is asked twice.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TEMP_ROOT="$(mktemp -d)"
trap 'rm -rf "$TEMP_ROOT"' EXIT
fail() { echo "FAIL: $*" >&2; tail -n 30 "$TEMP_ROOT"/*/data/transcription.log >&2 2>/dev/null || true; exit 1; }

mkdir -p "$TEMP_ROOT/bin"
# One audio track, tagged Japanese; ten minutes long.
cat > "$TEMP_ROOT/bin/ffprobe" <<'EOF'
#!/bin/sh
case "$*" in
  *'-of json'*) printf '{"streams":[{"index":1,"tags":{"language":"jpn"}}]}' ;;
  *stream_tags=language*) echo jpn ;;
  *format=duration*) echo 600 ;;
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
# The speech service. MOCK_FIRST and MOCK_SECOND say what it answers to the
# first ask and to the one with the voice filter: stuck (one line 19 times, 30
# seconds each), good (40 different lines) or empty. MOCK_ROUTES is the
# router's account of its routes; a plain Whisper service has none.
cat > "$TEMP_ROOT/bin/curl" <<'EOF'
#!/bin/sh
out=""; status=""; url=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift ;;
    -w) status=1; shift ;;
    http*) url="$1" ;;
  esac
  shift
done
case "$url" in
  */health) [ -z "${MOCK_ROUTES:-}" ] || printf '%s' "$MOCK_ROUTES"; exit 0 ;;
esac
stuck() {
  i=0
  while [ "$i" -lt 19 ]; do
    printf '%d\n00:%02d:%02d,000 --> 00:%02d:%02d,000\nご視聴ありがとうございました\n\n' \
      $((i + 1)) $((i * 30 / 60)) $((i * 30 % 60)) $(((i * 30 + 30) / 60)) $(((i * 30 + 30) % 60))
    i=$((i + 1))
  done
}
good() {
  i=0
  while [ "$i" -lt 40 ]; do
    s=$((124 + i * 10))
    printf '%d\n00:%02d:%02d,000 --> 00:%02d:%02d,000\nこれは%d番目の台詞です。\n\n' \
      $((i + 1)) $((s / 60)) $((s % 60)) $(((s + 2) / 60)) $(((s + 2) % 60)) $((i + 1))
    i=$((i + 1))
  done
}
case "$url" in
  *vad_filter=true*) kind="${MOCK_SECOND:-good}" ;;
  *) kind="${MOCK_FIRST:-stuck}" ;;
esac
echo "$kind $url" >> "$MOCK_CALLS"
if [ -n "$out" ] && [ "$out" != /dev/null ]; then
  case "$kind" in
    stuck) stuck > "$out" ;;
    good) good > "$out" ;;
    *) : > "$out" ;;
  esac
fi
[ -z "$status" ] || printf '200'
EOF
for tool in chmod chown; do
    printf '#!/bin/sh\ncase "$1" in --reference*) echo "%s: unrecognized option: $1" >&2; exit 1 ;; esac\nexec "%s" "$@"\n' \
        "$tool" "$(command -v "$tool")" > "$TEMP_ROOT/bin/$tool"
done
chmod +x "$TEMP_ROOT/bin/"*

# run_case NAME [VAR=value...]: transcribes one Japanese video in a library of
# its own. OUT is the transcript it would publish, LOG the run's log, ASKED
# how many times the voice filter was asked for.
run_case() {
    local name="$1"; shift
    local home="$TEMP_ROOT/$name"
    mkdir -p "$home/movies/Talk" "$home/tv" "$home/data"
    touch "$home/movies/Talk/Talk.mkv"
    : > "$home/calls"
    env -u TARGET_LANGUAGES -u CHINESE_SCRIPT -u ASR_ROUTER -u LISTEN_FIRST_BATCH -u WHISPER_STUCK_RETRY \
        -u MOCK_FIRST -u MOCK_SECOND -u MOCK_ROUTES -u PLEX_URL -u PLEX_TOKEN PATH="$TEMP_ROOT/bin:$PATH" \
        MOVIE_DIR="$home/movies" TV_DIR="$home/tv" DATA_DIR="$home/data" MOCK_CALLS="$home/calls" \
        LOG_FILE="$home/data/transcription.log" LIFETIME_STATS_FILE="$home/data/stats.env" \
        WHISPER_API_URL=http://whisper.test/asr DOCKER_BROKER_URL= RUN_NOW=1 MAX_RUNTIME_MINUTES=5 \
        ENABLE_WATERMARK=true WATERMARK_TEXT='{\an8}<i>PlexMind test</i>' WATERMARK_SEARCH=PlexMind \
        SUBTITLE_FILE_MODE=0644 "$@" \
        bash "$ROOT_DIR/scripts/transcribe.sh" >/dev/null 2>&1 || true
    OUT="$home/movies/Talk/Talk.ja.srt"
    LOG="$home/data/transcription.log"
    ASKED=$(grep -c 'vad_filter=true' "$home/calls" || true)
    [ -f "$LOG" ] || fail "$name: the run wrote no log"
    if [ -n "$(find "$home/movies" \( -name '*.tmp' -o -name '*.ai*.srt' -o -name '*again*' \) -print -quit)" ]; then
        fail "$name: a temp file was left in the library: $(find "$home/movies" -type f | sort)"
    fi
    if [ -n "$(find /tmp -maxdepth 1 -name 'transcribe_again_*.srt' -newer "$home/calls" -print -quit 2>/dev/null)" ]; then
        fail "$name: the second answer was left in /tmp"
    fi
}
published() { [ -f "$OUT" ] && [ "$(grep -c -- '-->' "$OUT")" -eq "$1" ]; }

# Stuck, then good with the voice filter: the second answer is the transcript.
run_case stuck
grep -q 'Stuck: Whisper wrote the same line for 570s; asking once more with its voice filter' "$LOG" || fail "stuck: the stuck answer was not noticed"
grep -q 'Stuck: the second answer has 40 line(s) and is used' "$LOG" || fail "stuck: the second answer was not used"
[ "$ASKED" -eq 1 ] || fail "stuck: the voice filter was asked for $ASKED times, not once"
published 41 || fail "stuck: expected the watermark and the 40 lines of the second answer: $(find "$TEMP_ROOT/stuck/movies" -type f | sort)"
grep -qF 'これは40番目の台詞です。' "$OUT" || fail "stuck: the transcript is not the second answer"
if grep -qF 'ご視聴ありがとうございました' "$OUT"; then fail "stuck: the stock line is in the transcript"; fi
grep -q 'language=ja&vad_filter=true' "$TEMP_ROOT/stuck/calls" || fail "stuck: the second ask was not the first one plus the voice filter"

# A good first answer is never asked for twice, and is published as it came.
run_case fine MOCK_FIRST=good
[ "$ASKED" -eq 0 ] || fail "fine: a good answer was asked for again"
if grep -q 'Stuck:' "$LOG"; then fail "fine: the log speaks of a stuck answer"; fi
published 41 || fail "fine: the good first answer was not published"

# Stuck both times: the first answer stands, and fails as it did before.
run_case twice MOCK_SECOND=stuck
[ "$ASKED" -eq 1 ] || fail "twice: the voice filter was asked for $ASKED times, not once"
grep -q 'Stuck: the second answer was no better; the first is kept' "$LOG" || fail "twice: a second answer that is as stuck was not turned down"
[ ! -f "$OUT" ] || fail "twice: one line over and over was published"

# Nothing heard with the voice filter: the first answer stands.
run_case nothing MOCK_SECOND=empty
grep -q 'Stuck: the second answer was no better; the first is kept' "$LOG" || fail "nothing: an empty second answer was not turned down"
[ ! -f "$OUT" ] || fail "nothing: a transcript was published from an empty answer"

# Switched off: asked once, as before the fix.
run_case off WHISPER_STUCK_RETRY=0
[ "$ASKED" -eq 0 ] || fail "off: asked again though the second ask is switched off"
if grep -q 'Stuck:' "$LOG"; then fail "off: the log speaks of a stuck answer"; fi
[ ! -f "$OUT" ] || fail "off: one line over and over was published"

# The router sends Japanese to another model: that one has no voice filter and
# would answer the same again, so it is not asked.
run_case routed MOCK_ROUTES='{"status":"ok","routes":{"en":"cohere","ja":"qwen"}}'
[ "$ASKED" -eq 0 ] || fail "routed: a model without a voice filter was asked again"
grep -q 'Stuck: the same line for 570s, from a model that has no voice filter; it is not asked again' "$LOG" || fail "routed: the stuck answer of another model was not noted"

# The router leaves Japanese to Whisper: asked again.
run_case router MOCK_ROUTES='{"status":"ok","routes":{"en":"cohere","zh":"qwen"}}'
[ "$ASKED" -eq 1 ] || fail "router: Whisper behind the router was not asked again"
published 41 || fail "router: the second answer was not published"

echo "transcribe stuck-line tests passed"
