#!/usr/bin/env bash
# What the translation job calls pending, and the time it gives for it.
# A translation with no file beside the video used to count even when the
# video carried that language inside, or Plex listed it, or its transcript
# waited to be made again: the work loop then left it alone, and a library
# that was nearly done read as days of work. The count is now what is really
# left; the others are named beside it. All lines here are made up.
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
FIXTURE=$(mktemp -d)
trap 'rm -rf "$FIXTURE"' EXIT
LOG="$FIXTURE/data/translation.log"
fail() { echo "FAIL: $*" >&2; [ ! -s "$LOG" ] || grep -E 'LIBRARY|ETA|WAIT|Session|fully' "$LOG" >&2 || true; exit 1; }
mkdir -p "$FIXTURE/movies" "$FIXTURE/tv" "$FIXTURE/data" "$FIXTURE/bin"

# The local model: every line comes back as "Hola."
cat > "$FIXTURE/bin/curl" <<'EOF'
#!/usr/bin/env bash
out=""; wants_status=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    -w) wants_status=1; shift 2 ;;
    *) shift ;;
  esac
done
if [ -z "$out" ]; then printf '{"data":[]}'; exit 0; fi
printf '%s' '{"choices":[{"finish_reason":"stop","message":{"content":"Hola."}}]}' > "$out"
[ "$wants_status" -eq 1 ] && printf '200'
exit 0
EOF
# python3, except that NO_KNOWN makes the one question for the whole library fail.
REAL_PYTHON="$(command -v python3)"
cat > "$FIXTURE/bin/python3" <<'EOF'
#!/bin/sh
if [ "${2:-}" = known ] && [ -n "${NO_KNOWN:-}" ]; then exit 3; fi
exec "$REAL_PYTHON" "$@"
EOF
chmod +x "$FIXTURE/bin/curl" "$FIXTURE/bin/python3"

# film NAME [video]: an English subtitle of 25 lines, and with "video" a file to stand for the video.
film() {
  local i
  mkdir -p "$FIXTURE/movies/$1"
  for ((i = 1; i <= 25; i++)); do
    printf '%d\n00:00:%02d,000 --> 00:00:%02d,500\nLine number %d.\n\n' "$i" "$i" "$i" "$i"
  done > "$FIXTURE/movies/$1/$1.en.srt"
  [ "${2:-}" != video ] || printf 'not really a video: %s' "$1" > "$FIXTURE/movies/$1/$1.mkv"
}
signature() { printf '%s:%s' "$(stat -c '%s' "$1")" "$(stat -c '%Y' "$1")"; }
# noted NAME SIGNATURE EMBEDDED PLEX: what an earlier run noted about NAME's video.
noted() {
  jq -n --arg v "$FIXTURE/movies/$1/$1.mkv" --arg sig "$2" --argjson embedded "$3" --argjson plex "$4" \
    '{($v): {sig: $sig, checked: (now | floor), embedded: $embedded, plex: $plex}}'
}
translated() { [ -s "$FIXTURE/movies/$1/$1.es-MX.srt" ]; }

run_translate() {  # run_translate [VAR=value...]
  # The log is a link to the day's file, which every run adds to: empty that.
  if [ -e "$LOG" ]; then : > "$LOG"; fi
  set +e
  env -u PLEX_URL -u PLEX_TOKEN PATH="$FIXTURE/bin:$PATH" REAL_PYTHON="$REAL_PYTHON" TRANSLATION_BATCH_CUES=1 \
    MOVIE_DIR="$FIXTURE/movies" TV_DIR="$FIXTURE/tv" DATA_DIR="$FIXTURE/data" \
    LOG_FILE="$LOG" LIFETIME_STATS_FILE="$FIXTURE/data/stats.env" \
    TARGET_LANGUAGES=es-MX RUN_NOW=1 MAX_RUNTIME_MINUTES=0 MANAGE_LLAMA_CPP_CONTAINER=0 \
    CHUNK_RETRY_ATTEMPTS=1 CHUNK_RETRY_DELAY_SECONDS=0 FAILED_RETRY_HOURS=24 "$@" \
    bash "$ROOT/scripts/translate.sh" >/dev/null 2>&1
  RC=$?
  set -e
}

film Listed video    # Plex lists a Spanish subtitle for it
film Inside video    # a Spanish track is inside the video
film Changed video   # was noted to have one, but the file has changed since
film Due video       # nothing is known about it
film Waiting video   # its transcript waits to be made again (and Plex lists Spanish for it)
film Loose           # a subtitle with no video beside it
# Waiting is noted as well: it still counts as waiting, as the work loop's WAIT line has it.
{
  noted Listed "$(signature "$FIXTURE/movies/Listed/Listed.mkv")" '[]' '["es"]'
  noted Inside "$(signature "$FIXTURE/movies/Inside/Inside.mkv")" '["es"]' '[]'
  noted Changed "1:1" '[]' '["es"]'
  noted Waiting "$(signature "$FIXTURE/movies/Waiting/Waiting.mkv")" '[]' '["es"]'
} | jq -s 'add' > "$FIXTURE/data/subtitle_inventory.json"
jq -n --arg v "$FIXTURE/movies/Waiting/Waiting.mkv" --arg t "$FIXTURE/movies/Waiting/Waiting.en.srt" \
  '{items: {($v): {transcript: $t, state: "waiting"}}, keep: []}' > "$FIXTURE/data/transcript_redo.json"
# Ten files in ten minutes so far: a minute each.
printf 'LIFETIME_PROCESSED=10\nLIFETIME_PROCESSING_SECONDS=600\n' > "$FIXTURE/data/stats.env"

# --- Three are left to make; the other three are named, not counted. ---
touch "$FIXTURE/started"
run_translate
[ "$RC" -eq 0 ] || fail "the run exited $RC: $(tail -n 5 "$LOG")"
grep -qF ' 6 source subs, 0 videos with a source inside the file or in Plex, 3 pending translations (not counted: 2 that the video has inside or Plex lists, as last noted; 1 that wait for their transcript to be made again)' "$LOG" \
  || fail "the count is not what is left to make: $(grep LIBRARY "$LOG")"
grep -qF 'ETA: 0h 3m (Avg 60s/file)' "$LOG" || fail "the time is not that of the three left to make: $(grep ETA "$LOG")"
for name in Changed Due Loose; do translated "$name" || fail "$name was counted as pending but not translated"; done
for name in Listed Inside Waiting; do ! translated "$name" || fail "$name was translated although it was not counted"; done
grep -qF 'WAIT: Waiting.en.srt [es-MX] is translated once its transcript has been made again.' "$LOG" \
  || fail "the work loop no longer says why the waiting transcript was left"
[ -z "$(find /tmp -maxdepth 1 -name 'translate_pending.*' -newer "$FIXTURE/started" -print -quit 2>/dev/null)" ] \
  || fail "the list made for the count was left behind"

# --- Nothing left to make: no time is given, and the run does not call the
# library done while a transcript still waits. ---
run_translate
[ "$RC" -eq 0 ] || fail "the second run exited $RC"
grep -qF ' 0 pending translations (not counted: 2 that the video has inside or Plex lists, as last noted; 1 that wait for their transcript to be made again)' "$LOG" \
  || fail "the second run's count is wrong: $(grep LIBRARY "$LOG")"
! grep -qF 'ETA:' "$LOG" || fail "a time was given for nothing: $(grep ETA "$LOG")"
! grep -qF 'Library fully translated' "$LOG" || fail "the library was called done while a transcript waits"
for name in Listed Inside Waiting; do ! translated "$name" || fail "$name was translated on the second run"; done

# --- The question for the whole library fails: everything stays pending, as it
# was before, and the work loop still decides for itself. ---
run_translate NO_KNOWN=1
[ "$RC" -eq 0 ] || fail "the run without an answer exited $RC"
grep -qF ' 2 pending translations (not counted: 1 that wait for their transcript to be made again)' "$LOG" \
  || fail "without an answer the two were not counted as pending: $(grep LIBRARY "$LOG")"
grep -qE 'ETA: 0h [0-9]+m \(Avg ' "$LOG" || fail "without an answer no time was given: $(grep ETA "$LOG")"
for name in Listed Inside Waiting; do ! translated "$name" || fail "$name was translated when the count had no answer"; done

# --- The transcript has been made again and nothing is noted any more: all
# three are work, and with nothing left out the line ends as it always did. ---
rm -f "$FIXTURE/data/transcript_redo.json" "$FIXTURE/data/subtitle_inventory.json"
run_translate
[ "$RC" -eq 0 ] || fail "the last run exited $RC"
grep -qE ' 3 pending translations$' "$LOG" || fail "with nothing left out the line changed: $(grep LIBRARY "$LOG")"
for name in Listed Inside Waiting; do translated "$name" || fail "$name was not translated once nothing spoke against it"; done
run_translate
grep -qF 'Library fully translated!' "$LOG" || fail "a library with every translation made was not called done"

echo "translate pending-count tests passed"
