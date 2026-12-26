#!/bin/bash
# A subtitle people made comes first. PlexMind does not transcribe a video
# that has an English subtitle inside it. A transcript of its own can still
# sit beside such a video, from before that rule or from before the video was
# replaced by one that carries subtitles. A transcription run moves it away
# (human_first.py), and must not then make it again.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TEMP_ROOT="$(mktemp -d)"
trap 'rm -rf "$TEMP_ROOT"' EXIT
RUN=""
fail() {
    echo "FAIL: $*" >&2
    if [ -n "$RUN" ]; then
        echo "--- requests of the last run" >&2; cat "$RUN/requests.log" >&2 2>/dev/null || true
        echo "--- its log" >&2; tail -n 40 "$RUN/run.log" >&2 2>/dev/null || true
    fi
    exit 1
}

mkdir -p "$TEMP_ROOT/bin"
# Every video has English audio. A video with "Subs Inside" in its name carries
# an English text subtitle of 300 lines; one with "Signs Inside" one of 25.
cat > "$TEMP_ROOT/bin/ffprobe" <<'EOF'
#!/bin/sh
for last; do :; done
case "$*" in
  *'-select_streams a'*'-of json'*)
    printf '{"streams":[{"index":1,"tags":{"language":"eng"},"disposition":{"default":1}}]}' ;;
  *'-select_streams s'*)
    case "$last" in
      *'Subs Inside'*) printf '{"streams":[{"codec_name":"subrip","tags":{"language":"eng","NUMBER_OF_FRAMES":"300"},"disposition":{"forced":0,"hearing_impaired":0}}]}' ;;
      *'Signs Inside'*) printf '{"streams":[{"codec_name":"subrip","tags":{"language":"eng","NUMBER_OF_FRAMES":"25"},"disposition":{"forced":0,"hearing_impaired":0}}]}' ;;
      *) printf '{"streams":[]}' ;;
    esac ;;
  *format=duration*) echo 1000 ;;
  *'-of json'*) printf '{"streams":[]}' ;;
  *) echo 'aac,2,48000' ;;
esac
EOF
cat > "$TEMP_ROOT/bin/ffmpeg" <<'EOF'
#!/bin/sh
in=""; out=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    -i) in="$2"; shift ;;
    -y) out="$2"; shift ;;
  esac
  shift
done
[ -n "$out" ] || exit 0
printf 'audio of %s\n' "${in##*/}" > "$out"
EOF
# The speech service writes down each video it is asked to transcribe.
cat > "$TEMP_ROOT/bin/curl" <<'EOF'
#!/bin/sh
out=""; status=""; audio=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift ;;
    -w) status=1; shift ;;
    -F) case "$2" in audio_file=@*) audio="${2#audio_file=@}" ;; esac; shift ;;
  esac
  shift
done
if [ -n "$audio" ]; then
  case "$audio" in */confidence_sample_*) ;; *) sed -n 's/^audio of /transcribe /p' "$audio" >> "$MOCK_REQUESTS" ;; esac
  if [ -n "$out" ] && [ "$out" != /dev/null ]; then
    for i in 1 2 3 4 5 6; do
      printf '%d\n00:00:%02d,000 --> 00:00:%02d,000\nSpoken line number %d of the scene.\n\n' "$i" $((i * 2)) $((i * 2 + 1)) "$i"
    done > "$out"
  fi
fi
[ -z "$status" ] || printf '200'
EOF
printf '#!/bin/sh\nexit 0\n' > "$TEMP_ROOT/bin/sleep"
chmod +x "$TEMP_ROOT/bin/"*

# lines N [TEXT]: N subtitle lines, three seconds apart.
lines() {
    local i
    for ((i = 0; i < $1; i++)); do
        printf '%d\n00:%02d:%02d,000 --> 00:%02d:%02d,900\n%s %d.\n\n' $((i + 2)) $(((10 + i * 3) / 60)) $(((10 + i * 3) % 60)) \
            $(((10 + i * 3) / 60)) $(((10 + i * 3) % 60)) "${2:-A line of the scene}" "$i"
    done
}
ours() { printf '1\n00:00:00,000 --> 00:00:03,000\n{\\an8}<i>Brought to you by PlexMind</i>\n\n'; lines "$@"; }

library() {
    RUN="$TEMP_ROOT/$1"; shift
    mkdir -p "$RUN/movies" "$RUN/tv" "$RUN/data"
    local title
    for title in "$@"; do
        mkdir -p "$RUN/movies/$title"
        printf 'the film %s\n' "$title" > "$RUN/movies/$title/$title.mkv"
    done
}
sub() { printf '%s/movies/%s/%s.%s.srt' "$RUN" "$1" "$1" "$2"; }
away() { printf '%s/data/quarantine/human-first/movies/%s/%s.en.srt' "$RUN" "$1" "$1"; }

settings() {
    env -u ASR_ROUTER -u LISTEN_FIRST_BATCH -u TARGET_LANGUAGES -u CHINESE_SCRIPT -u PLEX_URL -u PLEX_TOKEN \
        -u KNOWN_BILINGUAL_TITLES -u KNOWN_ENGLISH_REALITY_TITLES -u HUMAN_SUBTITLE_FIRST -u HUMAN_FIRST_DIR -u QUARANTINE_DIR \
        PATH="$TEMP_ROOT/bin:$PATH" MOCK_REQUESTS="$RUN/requests.log" \
        MOVIE_DIR="$RUN/movies" TV_DIR="$RUN/tv" DATA_DIR="$RUN/data" LIFETIME_STATS_FILE="$RUN/data/stats.env" \
        WHISPER_API_URL=http://speech.test:9000/asr DOCKER_BROKER_URL= RUN_NOW=1 MAX_RUNTIME_MINUTES=5 \
        SUBTITLE_FILE_MODE=0644 SUBTITLE_SYNC=off "$@"
}
# run_transcribe [NAME=VALUE...]: one run over RUN. Sets rc; RUN/run.log has the run's own lines.
run_transcribe() {
    local before=0
    [ ! -e "$RUN/data/transcription.log" ] || before=$(wc -l < "$RUN/data/transcription.log")
    : > "$RUN/requests.log"
    rc=0
    settings LOG_FILE="$RUN/data/transcription.log" "$@" bash "$ROOT_DIR/scripts/transcribe.sh" >/dev/null 2>&1 || rc=$?
    tail -n "+$((before + 1))" "$RUN/data/transcription.log" > "$RUN/run.log"
}
run_maintenance() {
    rc=0
    settings LOG_FILE="$RUN/data/maintenance.log" bash "$ROOT_DIR/scripts/maintenance.sh" "$1" > "$RUN/run.log" 2>&1 || rc=$?
}
logged() { grep -cF -- "$1" "$RUN/run.log" || true; }
asked() { grep -cxF "transcribe $1.mkv" "$RUN/requests.log" || true; }

# --- A transcription run ---
library night "Subs Inside" "Subs Inside Theirs" "Signs Inside" "No Subs" "Fresh"
ours 300 > "$(sub "Subs Inside" en)"
ours 300 "一句台词" > "$(sub "Subs Inside" zh)"            # a translation made from the transcript
lines 280 > "$(sub "Subs Inside Theirs" en)"              # a subtitle people put beside the video
ours 300 > "$(sub "Signs Inside" en)"                     # the track inside is signs only
ours 300 > "$(sub "No Subs" en)"
run_transcribe
[ "$rc" -eq 0 ] || fail "the run exited $rc"
[ ! -e "$(sub "Subs Inside" en)" ] || fail "the transcript beside a video with its own subtitle stayed"
[ "$(grep -c -- '-->' "$(away "Subs Inside")")" = 301 ] || fail "the transcript is not whole in the quarantine folder"
[ -f "$(sub "Subs Inside" zh)" ] || fail "the translation made from the transcript was taken away with it"
grep -qF '"by": "local"' "$RUN/data/translation_made.jsonl" || fail "the translation was not noted for the redo"
for kept in "Subs Inside Theirs" "Signs Inside" "No Subs"; do
    [ -f "$(sub "$kept" en)" ] || fail "the English subtitle of $kept was moved"
done
[ "$(logged 'HUMAN FIRST: 1 transcript(s) moved away')" = 1 ] || fail "the move was not summed up in the log"
[ "$(logged '1 translation(s) made from it noted for the redo')" = 1 ] || fail "the noted translation was not logged"
# The video is not transcribed again: the subtitle inside it settles it.
[ "$(asked "Subs Inside")" = 0 ] || fail "the video was transcribed again after its transcript was moved"
[ "$(logged 'SKIP: Subs Inside.mkv already has a en subtitle (embedded).')" = 1 ] || fail "the subtitle inside the video did not settle it"
[ "$(asked "Fresh")" = 1 ] && [ -f "$(sub "Fresh" en)" ] || fail "the video with no subtitle at all was not transcribed"
[ "$(wc -l < "$RUN/requests.log")" = 1 ] || fail "more than the one new video was transcribed: $(cat "$RUN/requests.log")"

# The next run moves nothing and transcribes nothing.
run_transcribe
[ "$rc" -eq 0 ] || fail "the second run exited $rc"
[ "$(logged 'HUMAN FIRST: 0 transcript(s) moved away')" = 1 ] || fail "the second run moved something: $(grep -F 'HUMAN FIRST' "$RUN/run.log")"
[ ! -s "$RUN/requests.log" ] || fail "the second run transcribed: $(cat "$RUN/requests.log")"
[ ! -e "$(sub "Subs Inside" en)" ] || fail "the transcript came back"

# --- Switched off ---
library off "Subs Inside"
ours 300 > "$(sub "Subs Inside" en)"
run_transcribe HUMAN_SUBTITLE_FIRST=0
[ "$rc" -eq 0 ] || fail "the run with the rule off exited $rc"
[ -f "$(sub "Subs Inside" en)" ] || fail "the transcript was moved with the rule switched off"
[ "$(logged 'HUMAN FIRST')" = 0 ] || fail "the rule ran although it is switched off"

# --- By hand: name them, move them, put them back ---
library hand "Subs Inside" "No Subs"
ours 300 > "$(sub "Subs Inside" en)"
ours 300 > "$(sub "No Subs" en)"
run_maintenance human-first-list
[ "$rc" -eq 0 ] || fail "maintenance.sh human-first-list exited $rc: $(tail -n 5 "$RUN/run.log")"
[ -f "$(sub "Subs Inside" en)" ] || fail "listing moved the transcript"
[ "$(logged "HUMAN FIRST: would move $(sub "Subs Inside" en)")" = 1 ] || fail "listing did not name the transcript"
[ "$(logged 'Done. Would move: 1.')" = 1 ] || fail "listing did not count the transcript"
run_maintenance human-first
[ "$rc" -eq 0 ] || fail "maintenance.sh human-first exited $rc: $(tail -n 5 "$RUN/run.log")"
[ ! -e "$(sub "Subs Inside" en)" ] && [ -f "$(away "Subs Inside")" ] || fail "maintenance.sh human-first did not move the transcript"
[ -f "$(sub "No Subs" en)" ] || fail "maintenance.sh human-first moved a transcript with no subtitle inside its video"
[ "$(logged 'Done. Moved: 1.')" = 1 ] || fail "the move was not counted"
run_maintenance human-first-restore
[ "$rc" -eq 0 ] || fail "maintenance.sh human-first-restore exited $rc: $(tail -n 5 "$RUN/run.log")"
[ "$(grep -c -- '-->' "$(sub "Subs Inside" en)")" = 301 ] || fail "the transcript was not put back whole"
# What was put back by hand stays: the nightly run leaves it alone.
run_transcribe
[ "$rc" -eq 0 ] || fail "the run after the restore exited $rc"
[ -f "$(sub "Subs Inside" en)" ] || fail "a transcript put back by hand was moved again"
[ "$(logged '1 put back by hand')" = 1 ] || fail "the log does not say why the transcript stayed"

echo "transcribe human-first tests passed"
