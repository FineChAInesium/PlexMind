#!/bin/bash
# Older transcripts made again. A transcript stays as it was made, so one from
# before a better speech model was switched on keeps that model's mistakes.
# maintenance.sh redo-transcripts DAY queues PlexMind's own transcripts last
# written before DAY (transcript_redo.py), and transcription runs work the
# queue off: after the videos that have no subtitle, the worst first, so many
# a run. The old transcript is copied aside first and stays in the library
# until the new one is whole.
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
# Every video has English audio and no subtitle inside; one with "Foreign" in
# its name has Japanese audio.
cat > "$TEMP_ROOT/bin/ffprobe" <<'EOF'
#!/bin/sh
lang=eng
case "$*" in *Foreign*) lang=jpn ;; esac
case "$*" in
  *'-select_streams a'*'-of json'*)
    printf '{"streams":[{"index":1,"tags":{"language":"%s"},"disposition":{"default":1}}]}' "$lang" ;;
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
# The speech service writes down each video it is asked to transcribe. It
# hears six lines in every video but one with "No Speech" in its name.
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
    if grep -q 'No Speech' "$audio"; then
      : > "$out"
    else
      for i in 1 2 3 4 5 6; do
        printf '%d\n00:00:%02d,000 --> 00:00:%02d,000\nSpoken line number %d of the scene.\n\n' "$i" $((i * 2)) $((i * 2 + 1)) "$i"
      done > "$out"
    fi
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
# again N [TEXT]: the same line N times, a minute in: a speech model stuck on a phrase.
again() {
    local i
    for ((i = 0; i < $1; i++)); do
        printf '%d\n00:01:%02d,000 --> 00:01:%02d,900\n%s\n\n' $((i + 900)) $((i * 3)) $((i * 3)) "${2:-Thank you for watching.}"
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
kept() { printf '%s/data/quarantine/transcript-redo/%smovies/%s/%s.en.srt' "$RUN" "${2:+$2/}" "$1" "$1"; }
# old FILE [DAY]: FILE was last written in June 2025 (on DAY of that month).
old() { touch -t "202506${2:-01}1200" "$1"; }
cues() { grep -c -- '-->' "$1" || true; }

settings() {
    env -u ASR_ROUTER -u LISTEN_FIRST_BATCH -u TARGET_LANGUAGES -u CHINESE_SCRIPT -u PLEX_URL -u PLEX_TOKEN \
        -u KNOWN_BILINGUAL_TITLES -u KNOWN_ENGLISH_REALITY_TITLES -u HUMAN_SUBTITLE_FIRST -u HUMAN_FIRST_DIR -u QUARANTINE_DIR \
        -u TRANSCRIPT_REDO_DIR -u TRANSCRIPT_REDO_PER_RUN -u TRANSCRIPT_REDO_TRANSLATIONS \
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
# run_maintenance MODE [DAY]
run_maintenance() {
    rc=0
    settings LOG_FILE="$RUN/data/maintenance.log" bash "$ROOT_DIR/scripts/maintenance.sh" "$@" > "$RUN/run.log" 2>&1 || rc=$?
}
logged() { grep -cF -- "$1" "$RUN/run.log" || true; }
asked() { grep -cxF "transcribe $1.mkv" "$RUN/requests.log" || true; }
asked_in_order() { [ "$(tr '\n' '|' < "$RUN/requests.log")" = "$1" ]; }

# --- Naming them, then queueing them ---
library night "Old Bad" "Old Fine" "Old Later" "Theirs" "Recent" "Fresh"
{ ours 8; again 6; } > "$(sub "Old Bad" en)";  old "$(sub "Old Bad" en)" 03       # the newest of the old, and the worst
{ ours 8 "一句台词"; again 6 "谢谢观看。"; } > "$(sub "Old Bad" zh)"                # a translation made from it
ours 8 > "$(sub "Old Fine" en)";               old "$(sub "Old Fine" en)" 01
ours 8 > "$(sub "Old Later" en)";              old "$(sub "Old Later" en)" 02
ours 8 "- A line people wrote" > "$(sub "Theirs" en)"; old "$(sub "Theirs" en)"   # stamped, but a subtitler's work
ours 8 > "$(sub "Recent" en)"                                                     # written today
cp "$(sub "Old Bad" en)" "$TEMP_ROOT/old-bad.srt"

run_maintenance redo-transcripts-list 2026-01-01
[ "$rc" -eq 0 ] || fail "maintenance.sh redo-transcripts-list exited $rc: $(tail -n 5 "$RUN/run.log")"
[ "$(logged "TRANSCRIPT REDO: would queue $(sub "Old Bad" en) (written 2025-06-03: 6 lines that repeat)")" = 1 ] || fail "listing did not name the worst transcript with what is wrong with it"
[ "$(logged 'Done. Would queue: 3.')" = 1 ] || fail "listing did not count three transcripts"
[ ! -e "$RUN/data/transcript_redo.json" ] || fail "listing queued something"

run_maintenance redo-transcripts
[ "$rc" -eq 1 ] || fail "maintenance.sh redo-transcripts without a day exited $rc"
[ "$(logged 'Say which transcripts count as old')" = 1 ] || fail "the missing day was not explained"
run_maintenance redo-transcripts sometime
[ "$rc" -eq 2 ] || fail "maintenance.sh redo-transcripts with a day that is none exited $rc"
[ ! -e "$RUN/data/transcript_redo.json" ] || fail "a day that is none queued something"

run_maintenance redo-transcripts 2026-01-01
[ "$rc" -eq 0 ] || fail "maintenance.sh redo-transcripts exited $rc: $(tail -n 5 "$RUN/run.log")"
[ "$(logged 'Done. Queued: 3.')" = 1 ] || fail "three transcripts were not queued: $(tail -n 5 "$RUN/run.log")"
[ "$(logged '1 with the watermark, but written by people')" = 1 ] || fail "the subtitle people wrote was not left out"
[ "$(logged '1 written since')" = 1 ] || fail "the transcript written today was not left out"

# --- A run with room for one: the new video first, then the worst old transcript ---
run_transcribe TRANSCRIPT_REDO_PER_RUN=1
[ "$rc" -eq 0 ] || fail "the run exited $rc"
asked_in_order 'transcribe Fresh.mkv|transcribe Old Bad.mkv|' || fail "the run did not take the new video first and then the worst old transcript"
[ -f "$(sub "Fresh" en)" ] || fail "the video with no subtitle was not transcribed"
grep -qF 'Spoken line number 3 of the scene.' "$(sub "Old Bad" en)" || fail "the old transcript was not replaced by the new one"
! grep -qF 'Thank you for watching.' "$(sub "Old Bad" en)" || fail "the old lines are still in the transcript"
cmp -s "$(kept "Old Bad")" "$TEMP_ROOT/old-bad.srt" || fail "the old transcript was not kept whole"
[ "$(logged 'TRANSCRIPT REDO: 3 older transcript(s) wait to be made again; 1 of them in this run')" = 1 ] || fail "the run did not say what waits"
[ "$(logged "TRANSCRIPT REDO: Old Bad.mkv: made again; the old transcript is kept as $(kept "Old Bad"); 1 translation(s) made from the old one noted for the redo")" = 1 ] \
    || fail "the log does not report the transcript made again: $(grep -F 'TRANSCRIPT REDO' "$RUN/run.log")"
[ "$(logged 'TRANSCRIPT REDO: 1 made again in this run, 0 not')" = 1 ] || fail "the run did not sum up"
[ -f "$(sub "Old Bad" zh)" ] || fail "the translation made from the old transcript was taken away"
grep -qF '"by": "local"' "$RUN/data/translation_made.jsonl" || fail "the translation was not noted for the redo"
grep -qF 'A line of the scene 3.' "$(sub "Old Fine" en)" || fail "a transcript beyond this run's share was touched"
[ -z "$(find "$RUN/movies" -name '*.ai.failed' -o -name '*.ai.srt' -o -name '*.ai-*.srt')" ] || fail "the run left markers or unfinished files"

# --- The next run takes the rest, the oldest first, and leaves what was never queued ---
run_transcribe
[ "$rc" -eq 0 ] || fail "the second run exited $rc"
asked_in_order 'transcribe Old Fine.mkv|transcribe Old Later.mkv|' || fail "the second run did not take the two that waited, the oldest first"
grep -qF -- '- A line people wrote 3.' "$(sub "Theirs" en)" || fail "a subtitle people wrote was transcribed over"
grep -qF 'A line of the scene 3.' "$(sub "Recent" en)" || fail "a transcript written since the day was made again"
[ "$(asked "Old Bad")" = 0 ] || fail "a transcript made again was made again once more"

# --- Then nothing waits, and a run does not speak of it ---
run_transcribe
[ "$rc" -eq 0 ] || fail "the third run exited $rc"
[ ! -s "$RUN/requests.log" ] || fail "the third run transcribed: $(cat "$RUN/requests.log")"
[ "$(logged 'TRANSCRIPT REDO')" = 0 ] || fail "a run with nothing waiting spoke of the queue: $(grep -F 'TRANSCRIPT REDO' "$RUN/run.log")"
run_maintenance redo-transcripts-status
[ "$rc" -eq 0 ] || fail "maintenance.sh redo-transcripts-status exited $rc"
[ "$(logged '0 wait to be made again, 3 were made again, 0 were left as they are')" = 1 ] || fail "the status is wrong: $(tail -n 3 "$RUN/run.log")"

# --- Putting the old ones back ---
run_maintenance redo-transcripts-restore
[ "$rc" -eq 0 ] || fail "maintenance.sh redo-transcripts-restore exited $rc: $(tail -n 5 "$RUN/run.log")"
cmp -s "$(sub "Old Bad" en)" "$TEMP_ROOT/old-bad.srt" || fail "the old transcript was not put back whole"
grep -qF 'Spoken line number 3 of the scene.' "$(kept "Old Bad" made-again)" || fail "the new transcript was not kept when the old one went back"
[ "$(logged '3 old transcript(s) put back')" = 1 ] || fail "the restore was not counted"
# What was put back by hand stays: it is not queued again, and a run leaves it alone.
run_maintenance redo-transcripts 2026-01-01
[ "$(logged 'Done. Queued: 0.')" = 1 ] && [ "$(logged '3 put back by hand')" = 1 ] || fail "transcripts put back by hand were queued again: $(tail -n 4 "$RUN/run.log")"
run_transcribe
[ ! -s "$RUN/requests.log" ] || fail "a transcript put back by hand was made again: $(cat "$RUN/requests.log")"

# --- A video the speech model hears nothing in keeps its old transcript ---
library silent "No Speech"
ours 8 > "$(sub "No Speech" en)"; old "$(sub "No Speech" en)"
cp "$(sub "No Speech" en)" "$TEMP_ROOT/no-speech.srt"
run_maintenance redo-transcripts 2026-01-01
run_transcribe
[ "$(asked "No Speech")" = 1 ] || fail "the queued video was not tried"
cmp -s "$(sub "No Speech" en)" "$TEMP_ROOT/no-speech.srt" || fail "a failed try touched the old transcript"
[ "$(logged 'TRANSCRIPT REDO: No Speech.mkv: no new transcript came out; the old one stays; it is tried once more on a later run')" = 1 ] \
    || fail "the failed try was not reported: $(grep -F 'TRANSCRIPT REDO' "$RUN/run.log")"
[ "$(logged 'TRANSCRIPT REDO: 0 made again in this run, 1 not')" = 1 ] || fail "the failed try was not counted"
[ "$rc" -eq 0 ] && [ "$(logged 'COMPLETED_WITH_ERRORS')" = 0 ] || fail "a video that keeps its transcript made the run end with errors (exit $rc)"
[ ! -e "$RUN/movies/No Speech/No Speech.ai.failed" ] || fail "a failure marker was left beside a video that has its transcript"
run_transcribe
[ "$(asked "No Speech")" = 1 ] || fail "the queued video was not tried a second time"
[ "$(logged 'left as it is after 2 tries')" = 1 ] || fail "the second failed try did not end it: $(grep -F 'TRANSCRIPT REDO' "$RUN/run.log")"
run_transcribe
[ ! -s "$RUN/requests.log" ] || fail "a video left after two tries was tried again: $(cat "$RUN/requests.log")"
cmp -s "$(sub "No Speech" en)" "$TEMP_ROOT/no-speech.srt" || fail "the old transcript did not survive the tries"
run_maintenance redo-transcripts-status
[ "$(logged "TRANSCRIPT REDO: left as it is: $(sub "No Speech" en) (no new transcript came out; the old one stays)")" = 1 ] \
    || fail "the status does not say why it was left: $(tail -n 3 "$RUN/run.log")"

# --- A new transcript with far less text is not taken ---
library shorter "Long Old"
ours 300 > "$(sub "Long Old" en)"; old "$(sub "Long Old" en)"
cp "$(sub "Long Old" en)" "$TEMP_ROOT/long-old.srt"
run_maintenance redo-transcripts 2026-01-01
run_transcribe
[ "$(asked "Long Old")" = 1 ] || fail "the queued long transcript was not tried"
cmp -s "$(sub "Long Old" en)" "$TEMP_ROOT/long-old.srt" || fail "the old transcript did not go back in place of a far shorter one"
grep -qF 'Spoken line number 3 of the scene.' "$(kept "Long Old" not-taken)" || fail "the far shorter new transcript was not kept aside"
[ "$(logged "less than half the old one's text")" = 1 ] || fail "the log does not say why the new transcript was not taken"
run_transcribe
[ ! -s "$RUN/requests.log" ] || fail "a transcript that came out far shorter was tried again: $(cat "$RUN/requests.log")"

# --- Stopping, and a run cap of none ---
library stopped "One" "Two"
ours 8 > "$(sub "One" en)"; old "$(sub "One" en)"
ours 8 > "$(sub "Two" en)"; old "$(sub "Two" en)"
run_maintenance redo-transcripts 2026-01-01
run_transcribe TRANSCRIPT_REDO_PER_RUN=0
[ ! -s "$RUN/requests.log" ] || fail "a run with a share of none made transcripts again: $(cat "$RUN/requests.log")"
[ "$(logged '2 older transcript(s) wait to be made again; 0 of them in this run')" = 1 ] || fail "the run with a share of none did not say what waits"
run_maintenance redo-transcripts-stop
[ "$rc" -eq 0 ] || fail "maintenance.sh redo-transcripts-stop exited $rc"
[ "$(logged '2 transcript(s) taken off the queue')" = 1 ] || fail "stopping did not count the two"
run_transcribe
[ ! -s "$RUN/requests.log" ] || fail "a run after the stop made transcripts again: $(cat "$RUN/requests.log")"
grep -qF 'A line of the scene 3.' "$(sub "One" en)" || fail "stopping touched a transcript"

# --- Listen first: the queue is worked off in batches too ---
library batches "Alpha" "Beta" "Gamma"
for title in Alpha Beta Gamma; do ours 8 > "$(sub "$title" en)"; old "$(sub "$title" en)"; done
run_maintenance redo-transcripts 2026-01-01
run_transcribe LISTEN_FIRST_BATCH=2
[ "$rc" -eq 0 ] || fail "the run in batches exited $rc"
[ "$(wc -l < "$RUN/requests.log")" = 3 ] || fail "the run in batches did not make all three again: $(cat "$RUN/requests.log")"
[ "$(logged 'TRANSCRIPT REDO: 3 made again in this run, 0 not')" = 1 ] || fail "the run in batches did not sum up"
grep -q '^LIFETIME_SCANNED=3$' "$RUN/data/stats.env" || fail "videos made again were counted twice as scanned: $(grep SCANNED "$RUN/data/stats.env")"

# --- Audio in another language: the subtitle that already has that name ---
# The new transcript comes out as NAME.ja.srt. One of PlexMind's own that sat
# there is replaced, and its copy kept. One that people made goes back.
library foreign "Foreign Ours" "Foreign Theirs"
for title in "Foreign Ours" "Foreign Theirs"; do ours 8 > "$(sub "$title" en)"; old "$(sub "$title" en)"; done
ours 8 "台詞" > "$(sub "Foreign Ours" ja)"; old "$(sub "Foreign Ours" ja)"
lines 8 "- <i>台詞</i>" > "$(sub "Foreign Theirs" ja)"; old "$(sub "Foreign Theirs" ja)"
cp "$(sub "Foreign Ours" ja)" "$TEMP_ROOT/foreign-ours.srt"
cp "$(sub "Foreign Theirs" ja)" "$TEMP_ROOT/foreign-theirs.srt"
run_maintenance redo-transcripts 2026-01-01
[ "$(logged 'Done. Queued: 2.')" = 1 ] || fail "the two videos with other audio were not queued: $(tail -n 4 "$RUN/run.log")"
run_transcribe
[ "$rc" -eq 0 ] || fail "the run over audio in another language exited $rc"
[ "$(wc -l < "$RUN/requests.log")" = 2 ] || fail "the two videos with other audio were not both tried: $(cat "$RUN/requests.log")"
grep -qF 'Spoken line number 3 of the scene.' "$(sub "Foreign Ours" ja)" || fail "the new transcript did not take the place of PlexMind's own subtitle in that language"
cmp -s "$RUN/data/quarantine/transcript-redo/movies/Foreign Ours/Foreign Ours.ja.srt" "$TEMP_ROOT/foreign-ours.srt" \
    || fail "PlexMind's own subtitle was replaced without a copy"
[ "$(logged "the Foreign Ours.ja.srt that was there before, PlexMind's own, is kept in")" = 1 ] \
    || fail "the log does not say where the replaced subtitle is kept: $(grep -F 'TRANSCRIPT REDO' "$RUN/run.log")"
cmp -s "$(sub "Foreign Theirs" ja)" "$TEMP_ROOT/foreign-theirs.srt" || fail "a subtitle people made was written over"
grep -qF 'Spoken line number 3 of the scene.' "$RUN/data/quarantine/transcript-redo/not-taken/movies/Foreign Theirs/Foreign Theirs.ja.srt" \
    || fail "the transcript that was not taken was not kept"
[ "$(logged "Foreign Theirs.ja.srt beside it is not PlexMind's own")" = 1 ] \
    || fail "the log does not say why the transcript was not taken: $(grep -F 'TRANSCRIPT REDO' "$RUN/run.log")"
for title in "Foreign Ours" "Foreign Theirs"; do
    grep -qF 'A line of the scene 3.' "$(sub "$title" en)" || fail "the English transcript of $title was touched"
done
[ ! -e "$RUN/data/quarantine/transcript-redo/in-progress" ] || fail "copies held for the try were left behind"
run_transcribe
[ ! -s "$RUN/requests.log" ] || fail "a video with other audio was tried again: $(cat "$RUN/requests.log")"

echo "transcribe redo tests passed"
