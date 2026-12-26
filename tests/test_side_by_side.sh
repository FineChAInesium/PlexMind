#!/bin/bash
# Transcription beside a translation that needs no GPU (SIDE_BY_SIDE_JOBS).
# The two take the library lock together; every other job still takes it
# alone, and the GPU lock still keeps two GPU jobs apart. A video is worked on
# by the job that claims it first: the other leaves it for a later run and
# marks nothing failed. The last part runs both jobs at once over one made-up
# library, where a transcript that is being made again must not be translated
# from, nor its video translated into, until the new transcript is whole, and
# where a translation that is under way takes up what transcription makes
# meanwhile.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TEMP_ROOT="$(mktemp -d)"
HOLDER=""
JOB=""
RUN=""
stop() {  # stop PID: end a background process of this test
    [ -z "${1:-}" ] || { kill "$1" 2>/dev/null || true; wait "$1" 2>/dev/null || true; }
}
trap 'stop "$HOLDER"; stop "$JOB"; rm -rf "$TEMP_ROOT"' EXIT
fail() {
    echo "FAIL: $*" >&2
    if [ -n "$RUN" ]; then
        local name
        for name in transcription translation maintenance; do
            [ ! -e "$RUN/data/$name.log" ] || { echo "--- the end of $name.log" >&2; tail -n 25 "$RUN/data/$name.log" >&2; }
        done
    fi
    exit 1
}
if ! command -v flock >/dev/null 2>&1; then
    echo "side by side tests skipped: no flock here"
    exit 0
fi

export SCRIPTS="$ROOT_DIR/scripts"
REAL_SLEEP="$(command -v sleep)"
export REAL_SLEEP
# Made up for this test; no provider issued it.
KEY="sk-made-up-0123456789abcdef"

# ------------------------------------------------------------------------------
# Stand-ins
# ------------------------------------------------------------------------------
# holder.sh READY MODE GPU [CLAIM]: stands in for a job. It takes the library
# lock (MODE "shared", or "" for alone), the GPU lock when GPU is 1 and a claim
# on the video CLAIM, makes READY, and holds all of it until it is killed.
cat > "$TEMP_ROOT/holder.sh" <<'EOF'
#!/bin/bash
LOG_FILE=""
source "$SCRIPTS/lib.sh"
acquire_lock "${DATA_DIR}/plexmind_media_mutation.lock" "$2"
[ "$3" != 1 ] || acquire_lock "${DATA_DIR}/plexmind_gpu.lock"
if [ -n "${4:-}" ]; then claim_video "$4" || exit 9; fi
: > "$1"
exec sleep 600
EOF
# asks.py SCRIPTS BASE: what video_claims.py answers for the video BASE.
cat > "$TEMP_ROOT/asks.py" <<'EOF'
import sys
sys.path.insert(0, sys.argv[1])
import video_claims
with video_claims.claim(sys.argv[2]) as mine:
    print(mine)
EOF
# holds.py SCRIPTS BASE READY: holds the video BASE through video_claims.py.
cat > "$TEMP_ROOT/holds.py" <<'EOF'
import sys, time
sys.path.insert(0, sys.argv[1])
import video_claims
with video_claims.claim(sys.argv[2]) as mine:
    if mine:
        open(sys.argv[3], "w").close()
        time.sleep(600)
EOF
export ASKS="$TEMP_ROOT/asks.py"

mkdir -p "$TEMP_ROOT/bin-media" "$TEMP_ROOT/bin-speech" "$TEMP_ROOT/bin-chat"
# Every video has English audio and no subtitle inside.
cat > "$TEMP_ROOT/bin-media/ffprobe" <<'EOF'
#!/bin/sh
case "$*" in
  *'-select_streams a'*'-of json'*)
    printf '{"streams":[{"index":1,"tags":{"language":"eng"},"disposition":{"default":1}}]}' ;;
  *format=duration*) echo 1000 ;;
  *'-of json'*) printf '{"streams":[]}' ;;
  *) echo 'aac,2,48000' ;;
esac
EOF
cat > "$TEMP_ROOT/bin-media/ffmpeg" <<'EOF'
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
# The speech service writes down each video it is asked to transcribe and
# hears six lines in it. While the file GATE names a video, it does not answer
# for that video: the transcription is then in the middle of it.
cat > "$TEMP_ROOT/bin-speech/curl" <<'EOF'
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
  case "$audio" in
    */confidence_sample_*) ;;
    *)
      sed -n 's/^audio of /transcribe /p' "$audio" >> "$MOCK_REQUESTS"
      if [ -n "${GATE:-}" ] && [ -s "$GATE" ] && grep -qF "$(cat "$GATE")" "$audio"; then
        : > "$GATE.reached"
        while [ -e "$GATE" ]; do "$REAL_SLEEP" 0.1; done
      fi ;;
  esac
  if [ -n "$out" ] && [ "$out" != /dev/null ]; then
    for i in 1 2 3 4 5 6; do
      printf '%d\n00:00:%02d,000 --> 00:00:%02d,000\nSpoken line number %d of the scene.\n\n' "$i" $((i * 2)) $((i * 2 + 1)) "$i"
    done > "$out"
  fi
fi
[ -z "$status" ] || printf '200'
EOF
printf '#!/bin/sh\nexit 0\n' > "$TEMP_ROOT/bin-speech/sleep"
# The cloud API: its key check passes, and a batch of lines comes back as
# "Hola, N." for its Nth line. While the file CHAT_GATE is there it does not
# answer: the translation is then in the middle of a file.
cat > "$TEMP_ROOT/bin-chat/curl" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
out=""; wants_status=0; payload=""; url=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    -w) wants_status=1; shift 2 ;;
    -d) payload="${2#@}"; shift 2 ;;
    -H|-X|--connect-timeout|--max-time) shift 2 ;;
    http://*|https://*) url="$1"; shift ;;
    *) shift ;;
  esac
done
finish() {
  [ -z "$out" ] || [ "$out" = /dev/null ] || printf '%s' "$2" > "$out"
  [ "$wants_status" -eq 0 ] || printf '%s' "$1"
  exit 0
}
case "$url" in */models|*/key) finish 200 '{"data":[]}' ;; esac
if [ -n "${CHAT_GATE:-}" ] && [ -e "$CHAT_GATE" ]; then
  : > "$CHAT_GATE.reached"
  while [ -e "$CHAT_GATE" ]; do "$REAL_SLEEP" 0.1; done
fi
printf 'chat\t%s\n' "$url" >> "$MOCK_CHATS"
last=$(jq -r '.messages[-1].content' "$payload" | tail -n 1)
if ! content=$(printf '%s' "$last" | jq -ce 'if type == "array" then [range(0; length) | "Hola, \(. + 1)."] else error("one cue") end' 2>/dev/null); then
  content='Hola.'
fi
finish 200 "$(jq -nc --arg c "$content" '{choices: [{finish_reason: "stop", message: {content: $c}}]}')"
EOF
chmod +x "$TEMP_ROOT/bin-media/"* "$TEMP_ROOT/bin-speech/"* "$TEMP_ROOT/bin-chat/"*

# ------------------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------------------
# hold MODE GPU [CLAIM]: start the stand-in job (HOLDER) and wait until it has its locks.
hold() {
    rm -f "$RUN/held"
    DATA_DIR="$RUN/data" VIDEO_CLAIM_DIR="$RUN/claims" bash "$TEMP_ROOT/holder.sh" "$RUN/held" "$@" > "$RUN/holder.log" 2>&1 &
    HOLDER=$!
    await "$RUN/held" "$HOLDER" "the stand-in job"
}
# await FILE PID WHAT: wait until FILE is there, as long as PID lives.
await() {
    local tries=0
    until [ -e "$1" ]; do
        tries=$((tries + 1))
        kill -0 "$2" 2>/dev/null || fail "$3 ended before it got there"
        [ "$tries" -lt 600 ] || fail "$3 never got there"
        sleep 0.1
    done
}
release() { stop "$HOLDER"; HOLDER=""; }
# take MODE: 0 when a job gets the library lock in MODE, 75 when it is kept out.
take() {
    local got=0
    DATA_DIR="$RUN/data" LOG_FILE="" bash -c 'source "$SCRIPTS/lib.sh"; acquire_lock "${DATA_DIR}/plexmind_media_mutation.lock" "$1"' _ "$1" >/dev/null 2>&1 || got=$?
    echo "$got"
}
# claim BASE [SECONDS] [NAME=VALUE...]: 0 when a job gets the video BASE, 1 when another job has it.
claim() {
    local got=0 base="$1" wait="${2:-0}"
    shift; [ "$#" -eq 0 ] || shift
    env "$@" DATA_DIR="$RUN/data" VIDEO_CLAIM_DIR="$RUN/claims" LOG_FILE="" \
        bash -c 'source "$SCRIPTS/lib.sh"; claim_video "$1" "$2"' _ "$base" "$wait" >/dev/null 2>&1 || got=$?
    echo "$got"
}
# asks BASE [NAME=VALUE...]: True or False, the same question put through video_claims.py.
asks() {
    local base="$1"; shift
    env "$@" VIDEO_CLAIM_DIR="$RUN/claims" python3 "$ASKS" "$SCRIPTS" "$base"
}
srt_cues() {  # srt_cues N -> N lines somebody wrote
    local i
    for i in $(seq 1 "$1"); do printf '%d\n00:00:%02d,000 --> 00:00:%02d,500\nWhere are you going, %d?\n\n' "$i" "$i" "$i" "$i"; done
}
# ours N: a transcript of PlexMind's own, with N lines.
ours() {
    local i
    printf '1\n00:00:00,000 --> 00:00:03,000\n{\\an8}<i>Brought to you by PlexMind</i>\n\n'
    for ((i = 0; i < $1; i++)); do
        printf '%d\n00:%02d:%02d,000 --> 00:%02d:%02d,900\nA line of the scene %d.\n\n' $((i + 2)) $(((10 + i * 3) / 60)) $(((10 + i * 3) % 60)) \
            $(((10 + i * 3) / 60)) $(((10 + i * 3) % 60)) "$i"
    done
}
library() {  # library NAME: a new, empty library; RUN is its folder
    RUN="$TEMP_ROOT/$1"
    mkdir -p "$RUN/movies" "$RUN/tv" "$RUN/data"
}
video() { mkdir -p "$RUN/movies/$1"; printf 'the film %s\n' "$1" > "$RUN/movies/$1/$1.mkv"; }
sub() { printf '%s/movies/%s/%s.%s.srt' "$RUN" "$1" "$1" "$2"; }
base() { printf '%s/movies/%s/%s' "$RUN" "$1" "$1"; }
cloud() {
    printf '%s' '{"api_url":"https://api.example.test/v1","model":"vendor/cloud-model","api_key":"'"$KEY"'","jobs":{"translation":"cloud"}}' > "$RUN/data/llm_cloud.json"
}
speech_settings() {
    env -u ASR_ROUTER -u LISTEN_FIRST_BATCH -u TARGET_LANGUAGES -u CHINESE_SCRIPT -u PLEX_URL -u PLEX_TOKEN \
        -u KNOWN_BILINGUAL_TITLES -u KNOWN_ENGLISH_REALITY_TITLES -u HUMAN_SUBTITLE_FIRST -u HUMAN_FIRST_DIR -u QUARANTINE_DIR \
        -u TRANSCRIPT_REDO_DIR -u TRANSCRIPT_REDO_PER_RUN -u TRANSCRIPT_REDO_TRANSLATIONS -u SIDE_BY_SIDE_JOBS \
        PATH="$TEMP_ROOT/bin-speech:$TEMP_ROOT/bin-media:$PATH" MOCK_REQUESTS="$RUN/requests.log" \
        MOVIE_DIR="$RUN/movies" TV_DIR="$RUN/tv" DATA_DIR="$RUN/data" VIDEO_CLAIM_DIR="$RUN/claims" \
        LIFETIME_STATS_FILE="$RUN/data/stats.env" \
        WHISPER_API_URL=http://speech.test:9000/asr DOCKER_BROKER_URL= RUN_NOW=1 MAX_RUNTIME_MINUTES=5 \
        SUBTITLE_FILE_MODE=0644 SUBTITLE_SYNC=off "$@"
}
chat_settings() {
    env -u LLM_API_KEY -u LLM_API_URL -u LLM_MODEL -u PLEX_URL -u PLEX_TOKEN -u CHINESE_SCRIPT -u SIDE_BY_SIDE_JOBS \
        PATH="$TEMP_ROOT/bin-chat:$TEMP_ROOT/bin-media:$PATH" MOCK_CHATS="$RUN/chats.log" \
        MOVIE_DIR="$RUN/movies" TV_DIR="$RUN/tv" DATA_DIR="$RUN/data" VIDEO_CLAIM_DIR="$RUN/claims" \
        LIFETIME_STATS_FILE="$RUN/data/translation_stats.env" \
        LLAMA_CPP_URL="http://llama.test:8080" LLAMA_CPP_MODEL="local-model" \
        TARGET_LANGUAGES=es-MX TRANSLATION_BATCH_CUES=4 RUN_NOW=1 MAX_RUNTIME_MINUTES=0 MANAGE_LLAMA_CPP_CONTAINER=0 \
        CHUNK_RETRY_ATTEMPTS=3 CHUNK_RETRY_DELAY_SECONDS=0 FAILED_RETRY_HOURS=24 HEALTH_RETRY_SECONDS=0 \
        CLOUD_RATE_LIMIT_WAIT_SECONDS=0 SUBTITLE_FILE_MODE=0644 "$@"
}
# run_job NAME SETTINGS SCRIPT [NAME=VALUE...]: one run over RUN. Sets rc; RUN/run.log has the run's own lines.
run_job() {
    local name="$1" settings="$2" script="$3" before=0
    shift 3
    [ ! -e "$RUN/data/$name.log" ] || before=$(wc -l < "$RUN/data/$name.log")
    : > "$RUN/requests.log"; : > "$RUN/chats.log"
    rc=0
    "$settings" LOG_FILE="$RUN/data/$name.log" "$@" bash "$ROOT_DIR/scripts/$script" >/dev/null 2>&1 || rc=$?
    tail -n "+$((before + 1))" "$RUN/data/$name.log" > "$RUN/run.log"
}
run_transcribe() { run_job transcription speech_settings transcribe.sh "$@"; }
run_translate() { run_job translation chat_settings translate.sh "$@"; }
# queue_old DAY: maintenance.sh redo-transcripts DAY
queue_old() {
    rc=0
    speech_settings LOG_FILE="$RUN/data/maintenance.log" bash "$ROOT_DIR/scripts/maintenance.sh" redo-transcripts "$1" > "$RUN/run.log" 2>&1 || rc=$?
}
logged() { grep -cF -- "$1" "$RUN/run.log" || true; }
asked_in_order() { [ "$(tr '\n' '|' < "$RUN/requests.log")" = "$1" ]; }
chats() { grep -c '^chat' "$RUN/chats.log" || true; }
leftovers() { find "$RUN/movies" -name '*.failed' -o -name '*.temp' -o -name '*.checkpoint' -o -name '*.ai.srt' -o -name '*.ai-*.srt'; }

# ------------------------------------------------------------------------------
# The library lock: together for the two, alone for everything else
# ------------------------------------------------------------------------------
library locks
hold shared 0
[ "$(take shared)" = 0 ] || fail "two jobs could not hold the library lock together"
[ "$(take "")" = 75 ] || fail "a job that takes the library alone got in beside one that shares it"
release
hold "" 0
[ "$(take shared)" = 75 ] || fail "a job that shares the library got in beside one that has it alone"
[ "$(take "")" = 75 ] || fail "two jobs had the library alone"
release
[ "$(take "")" = 0 ] || fail "a free library lock was not taken"

lock_mode() { env "$@" LOG_FILE="" bash -c 'source "$SCRIPTS/lib.sh"; library_lock_mode'; }
[ "$(lock_mode -u SIDE_BY_SIDE_JOBS)" = shared ] || fail "the two jobs do not share the library unless told otherwise"
[ "$(lock_mode SIDE_BY_SIDE_JOBS=1)" = shared ] || fail "SIDE_BY_SIDE_JOBS=1 does not share the library"
for off in 0 false No ' off '; do
    [ -z "$(lock_mode "SIDE_BY_SIDE_JOBS=$off")" ] || fail "SIDE_BY_SIDE_JOBS='$off' still shares the library"
done

# ------------------------------------------------------------------------------
# Claims: one job per video, in bash and in Python alike
# ------------------------------------------------------------------------------
FILM="/media/movies/Film (2020)/Film (2020)"
OTHER="/media/tv/Show/Season 01/Show - S01E01"
hold shared 0 "$FILM"
[ "$(claim "$FILM")" = 1 ] || fail "a video another job works on was claimed"
[ "$(claim "$OTHER")" = 0 ] || fail "a video nobody works on could not be claimed"
[ "$(asks "$FILM")" = False ] || fail "video_claims.py claimed a video a job holds"
[ "$(asks "$OTHER")" = True ] || fail "video_claims.py could not claim a video nobody works on"
# A media folder given with a slash at its end makes paths with two.
[ "$(claim "/media//movies/Film (2020)/Film (2020)")" = 1 ] || fail "the same video, its path written with two slashes, was claimed"
[ "$(asks "/media//movies/Film (2020)/Film (2020)")" = False ] || fail "video_claims.py claimed the same video written with two slashes"
[ "$(claim "$FILM" 0 SIDE_BY_SIDE_JOBS=0)" = 0 ] || fail "with the switch off a claim was refused"
[ "$(asks "$FILM" SIDE_BY_SIDE_JOBS=0)" = True ] || fail "with the switch off video_claims.py refused a claim"
release
# The stand-in was killed, not asked to let go: its claim went with it.
[ "$(claim "$FILM")" = 0 ] || fail "a claim outlived the job that held it"
[ "$(asks "$FILM")" = True ] || fail "video_claims.py still saw the claim of a job that is gone"

rm -f "$RUN/held"
VIDEO_CLAIM_DIR="$RUN/claims" python3 "$TEMP_ROOT/holds.py" "$SCRIPTS" "$FILM" "$RUN/held" &
HOLDER=$!
await "$RUN/held" "$HOLDER" "the Python stand-in"
[ "$(claim "$FILM")" = 1 ] || fail "a job claimed a video that video_claims.py holds"
# Waited for: granted once the other lets go.
( sleep 1; kill "$HOLDER" 2>/dev/null || true ) &
[ "$(claim "$FILM" 30)" = 0 ] || fail "a claim that was waited for was not granted once the other job let go"
wait
HOLDER=""

# Within one job: asked twice it is still the one claim, and a claim on
# another video lets go of the first.
step=0
DATA_DIR="$RUN/data" VIDEO_CLAIM_DIR="$RUN/claims" LOG_FILE="" bash -c '
    source "$SCRIPTS/lib.sh"
    other_job() { python3 "$ASKS" "$SCRIPTS" "$1"; }
    claim_video "$1" || exit 1
    [ "$(other_job "$1")" = False ] || exit 2
    first="$VIDEO_CLAIM_FD"
    claim_video "$1" || exit 3
    [ "$VIDEO_CLAIM_FD" = "$first" ] || exit 4
    claim_video "$2" || exit 5
    [ "$(other_job "$1")" = True ] || exit 6
    [ "$(other_job "$2")" = False ] || exit 7
    release_video
    [ "$(other_job "$2")" = True ] || exit 8
' _ "$FILM" "$OTHER" || step=$?
[ "$step" -eq 0 ] || fail "the claims of one job went wrong at step $step"
# A claims folder that cannot be made is said once, and the job goes on.
: > "$RUN/not-a-folder"
out=$(DATA_DIR="$RUN/data" VIDEO_CLAIM_DIR="$RUN/not-a-folder/claims" LOG_FILE="" bash -c \
    'source "$SCRIPTS/lib.sh"; claim_video "$1" && claim_video "$2" && echo went-on' _ "$FILM" "$OTHER" 2>&1)
[ "$(printf '%s\n' "$out" | grep -c 'cannot be written')" = 1 ] || fail "a claims folder that cannot be made was not reported once: $out"
[ "$(printf '%s\n' "$out" | grep -c '^went-on$')" = 1 ] || fail "a job stopped because the claims folder could not be made"

# ------------------------------------------------------------------------------
# A translation on a cloud API beside a transcription (a stand-in for it)
# ------------------------------------------------------------------------------
library translating
for title in Free Held; do video "$title"; srt_cues 4 > "$(sub "$title" en)"; done
cloud
# As transcription holds them: the library shared, the GPU, and the video it is on.
hold shared 1 "$(base Held)"
run_translate
[ "$rc" -eq 0 ] || fail "a cloud translation beside a transcription exited $rc"
grep -qxF 'Hola, 3.' "$(sub Free es-MX)" || fail "the video nobody worked on was not translated beside the transcription"
[ ! -e "$(sub Held es-MX)" ] || fail "a video that was being transcribed was translated"
[ "$(logged 'BUSY: Held.en.srt [es-MX]: its video is being transcribed right now; it is translated on a later run.')" = 1 ] || fail "the busy video was not reported"
[ "$(logged 'Left for a later run: 1 translation(s) of videos that were being transcribed.')" = 1 ] || fail "the run did not sum up what it left"
[ -z "$(leftovers)" ] || fail "the busy video was marked failed, or a half translation was left: $(leftovers)"
[ "$(logged 'Done. Fixed: 0 | Already OK: 1 | Errors: 0')" = 1 ] || fail "the order of the new translation was not checked: $(grep -F 'Done.' "$RUN/run.log")"
[ "$(logged 'looked at the library again')" = 0 ] || fail "a run of a few seconds looked at the library a second time"
[ ! -e "$RUN/data/plexmind_gpu.pid" ] || [ "$(cat "$RUN/data/plexmind_gpu.pid")" != "$$" ] || fail "unexpected GPU lock owner"

# Switched off, the translation wants the library alone, as it always did.
run_translate SIDE_BY_SIDE_JOBS=0
[ "$rc" -eq 75 ] || fail "with the switch off a translation beside a transcription exited $rc instead of 75"
[ "$(logged 'Another job already holds')" = 1 ] || fail "the held library lock was not reported"
[ "$(chats)" = 0 ] || fail "a run that was kept out asked the cloud API"

# On the local model it needs the GPU that transcription has.
rm -f "$RUN/data/llm_cloud.json"
run_translate
[ "$rc" -eq 75 ] || fail "a local-model translation beside a transcription exited $rc instead of 75"
[ "$(logged "Another job already holds $RUN/data/plexmind_gpu.lock")" = 1 ] || fail "the local-model translation was not kept out by the GPU lock"
[ "$(chats)" = 0 ] || fail "a local-model translation worked beside a transcription"
[ ! -e "$(sub Held es-MX)" ] || fail "a run that was kept out translated something"
cloud
release

# The transcription is done: the video it was on gets its turn.
run_translate
[ "$rc" -eq 0 ] || fail "the run after the transcription exited $rc"
grep -qxF 'Hola, 3.' "$(sub Held es-MX)" || fail "the video left for a later run was not translated on it"
[ "$(logged 'BUSY:')" = 0 ] || fail "a video was reported busy with no other job running"

# A job that rewrites many files has the library alone: no translation beside it.
video Later; srt_cues 4 > "$(sub Later en)"
hold "" 0
run_translate
[ "$rc" -eq 75 ] || fail "a translation beside a job that has the library alone exited $rc instead of 75"
[ ! -e "$(sub Later es-MX)" ] || fail "a translation worked beside a job that has the library alone"
release

# ------------------------------------------------------------------------------
# A transcription beside a translation that needs no GPU (a stand-in for it)
# ------------------------------------------------------------------------------
library transcribing
video Fresh
video Old
ours 8 > "$(sub Old en)"; touch -t 202506011200 "$(sub Old en)"
cp "$(sub Old en)" "$TEMP_ROOT/old.srt"
queue_old 2026-01-01
[ "$rc" -eq 0 ] || fail "maintenance.sh redo-transcripts exited $rc: $(tail -n 5 "$RUN/run.log")"
[ "$(logged 'Done. Queued: 1.')" = 1 ] || fail "the old transcript was not queued: $(tail -n 5 "$RUN/run.log")"

# As a translation on the agent holds them: the library shared, no GPU, and
# the video it is on, which here is the one whose transcript waits to be made again.
hold shared 0 "$(base Old)"
run_transcribe
[ "$rc" -eq 0 ] || fail "a transcription beside a translation exited $rc"
asked_in_order 'transcribe Fresh.mkv|' || fail "the run did not transcribe the new video and only that one: $(cat "$RUN/requests.log")"
grep -qF 'Spoken line number 3 of the scene.' "$(sub Fresh en)" || fail "the new video was not transcribed beside the translation"
[ "$(logged 'TRANSCRIPT REDO: Old.mkv is being translated right now; it stays on the queue for a later run.')" = 1 ] || fail "the busy transcript was not reported"
cmp -s "$(sub Old en)" "$TEMP_ROOT/old.srt" || fail "a transcript whose video was being translated was touched"
[ -z "$(find "$RUN/data/quarantine/transcript-redo" -type f 2>/dev/null)" ] || fail "the busy transcript was copied aside as if its turn had come"
[ "$(logged 'Left for a later run: 1 video(s) a translation was working on.')" = 1 ] || fail "the run did not sum up what it left"
[ -z "$(leftovers)" ] || fail "the busy video was marked failed, or something unfinished was left: $(leftovers)"

# Maintenance still wants the library alone, and waits for both.
queue_old 2026-01-01
[ "$rc" -eq 75 ] || fail "maintenance beside a running job exited $rc instead of 75"
# Switched off, so does transcription.
run_transcribe SIDE_BY_SIDE_JOBS=0
[ "$rc" -eq 75 ] || fail "with the switch off a transcription beside a translation exited $rc instead of 75"
[ "$(logged "Another job already holds $RUN/data/plexmind_media_mutation.lock")" = 1 ] || fail "the held library lock was not reported"
release

# A new video turns up while a translation is on it (a subtitle of it came with it).
video Held
hold shared 0 "$(base Held)"
run_transcribe TRANSCRIPT_REDO_PER_RUN=0
[ "$rc" -eq 0 ] || fail "the run with a busy new video exited $rc"
asked_in_order '' || fail "a video that was being translated was transcribed: $(cat "$RUN/requests.log")"
[ "$(logged 'BUSY: Held.mkv is being translated right now; it is transcribed on a later run.')" = 1 ] || fail "the busy video was not reported"
[ -z "$(leftovers)" ] || fail "the busy video was marked failed: $(leftovers)"
release

# A translation on the local model has the GPU: transcription waits, as before.
hold shared 1
run_transcribe
[ "$rc" -eq 75 ] || fail "a transcription beside a local-model translation exited $rc instead of 75"
[ "$(logged "Another job already holds $RUN/data/plexmind_gpu.lock")" = 1 ] || fail "transcription was not kept out by the GPU lock"
release

# Nothing is in the way any more: the old transcript is made again, the new video transcribed.
run_transcribe
[ "$rc" -eq 0 ] || fail "the run after the translation exited $rc"
asked_in_order 'transcribe Held.mkv|transcribe Old.mkv|' || fail "the videos left for a later run did not get their turn: $(cat "$RUN/requests.log")"
grep -qF 'Spoken line number 3 of the scene.' "$(sub Old en)" || fail "the old transcript was not made again on the later run"
[ "$(logged 'TRANSCRIPT REDO: Old.mkv: made again; the old transcript is kept as')" = 1 ] || fail "the transcript made again was not reported"

# ------------------------------------------------------------------------------
# Both jobs at once
# ------------------------------------------------------------------------------
# Ready has a subtitle somebody wrote. Fresh has none. Again has an old
# transcript that waits to be made again, and a subtitle for the hard of
# hearing that translation would otherwise take as its source right now.
library together
video Ready; srt_cues 4 > "$(sub Ready en)"
video Fresh
video Again
ours 8 > "$(sub Again en)"; touch -t 202506011200 "$(sub Again en)"
srt_cues 4 > "$(sub Again en.sdh)"
cloud
queue_old 2026-01-01
[ "$rc" -eq 0 ] && [ "$(logged 'Done. Queued: 1.')" = 1 ] || fail "the old transcript was not queued: $(tail -n 5 "$RUN/run.log")"

# The transcription starts and stays in the middle of Again.
GATE="$RUN/gate"
printf 'Again.mkv' > "$GATE"
: > "$RUN/requests.log"
speech_settings LOG_FILE="$RUN/data/transcription.log" GATE="$GATE" bash "$ROOT_DIR/scripts/transcribe.sh" >/dev/null 2>&1 &
JOB=$!
await "$GATE.reached" "$JOB" "the transcription"
[ "$(take shared)" = 0 ] || fail "the running transcription does not share the library"
[ "$(take "")" = 75 ] || fail "the running transcription lets a job have the library alone"
[ "$(claim "$(base Again)")" = 1 ] || fail "the transcription has no claim on the video it is working on"

# The translation runs from start to end meanwhile.
cp "$RUN/requests.log" "$RUN/requests.kept"
run_translate
cp "$RUN/requests.kept" "$RUN/requests.log"
[ "$rc" -eq 0 ] || fail "a translation beside a running transcription exited $rc"
kill -0 "$JOB" 2>/dev/null || fail "the transcription was not running while the translation ran"
grep -qxF 'Hola, 3.' "$(sub Ready es-MX)" || fail "a subtitle somebody wrote was not translated beside the transcription"
[ -s "$(sub Fresh es-MX)" ] || fail "the transcript the running transcription had just made was not translated"
[ ! -e "$(sub Again es-MX)" ] || fail "a video whose transcript was being made again was translated"
[ "$(logged 'WAIT: Again.en.srt [es-MX] is translated once its transcript has been made again.')" = 1 ] || fail "the transcript that was being made again was not left to wait"
[ "$(logged 'BUSY: Again.en.sdh.srt [es-MX]: its video is being transcribed right now; it is translated on a later run.')" = 1 ] || fail "the other subtitle of that video was not left for a later run"
[ -z "$(find "$RUN/movies" -name '*.failed' -o -name '*.temp' -o -name '*.checkpoint')" ] || fail "the translation left a failure marker or a half translation"

# The speech service answers: the transcription ends, and what it made of
# Again is judged by the transcript alone.
rm -f "$GATE"
job_rc=0
wait "$JOB" || job_rc=$?
JOB=""
[ "$job_rc" -eq 0 ] || fail "the transcription that ran beside a translation exited $job_rc"
cp "$RUN/data/transcription.log" "$RUN/run.log"
asked_in_order 'transcribe Fresh.mkv|transcribe Again.mkv|' || fail "the transcription did not take the new video and then the old transcript: $(cat "$RUN/requests.log")"
grep -qF 'Spoken line number 3 of the scene.' "$(sub Again en)" || fail "the old transcript was not made again"
[ "$(logged 'TRANSCRIPT REDO: Again.mkv: made again; the old transcript is kept as')" = 1 ] || fail "the transcript made again was not reported as made again: $(grep -F 'TRANSCRIPT REDO' "$RUN/run.log")"
[ "$(logged 'its audio is not')" = 0 ] || fail "a translation written meanwhile was taken for the new transcript"
[ -z "$(leftovers)" ] || fail "the two jobs left markers or unfinished files: $(leftovers)"

# On its next run the translation takes the video it left.
run_translate
[ "$rc" -eq 0 ] || fail "the translation after the transcription exited $rc"
[ -s "$(sub Again es-MX)" ] || fail "the video left for a later run was not translated on it"
[ "$(logged 'BUSY:')" = 0 ] && [ "$(logged 'WAIT:')" = 0 ] || fail "a video still waited with no other job running"

# ------------------------------------------------------------------------------
# What transcription makes meanwhile is translated by the run that is under way
# ------------------------------------------------------------------------------
# A long translation used to be stopped for the nightly transcription and
# started again after it, and so found the new transcripts. It now keeps
# running, and looks at the library again itself (QUEUE_REFRESH_MINUTES; here
# after every file).
library meanwhile
video Alpha; srt_cues 4 > "$(sub Alpha en)"
video Beta; srt_cues 4 > "$(sub Beta en)"
video Gamma
cloud
CHAT_GATE="$RUN/chat-gate"
: > "$CHAT_GATE"
: > "$RUN/chats.log"
chat_settings LOG_FILE="$RUN/data/translation.log" CHAT_GATE="$CHAT_GATE" QUEUE_REFRESH_MINUTES=0 \
    bash "$ROOT_DIR/scripts/translate.sh" >/dev/null 2>&1 &
JOB=$!
await "$CHAT_GATE.reached" "$JOB" "the translation"
[ "$(claim "$(base Alpha)")" = 1 ] || fail "the translation has no claim on the video it is working on"

# The translation is in the middle of Alpha. Transcription runs from start to end
# and makes the transcript of Gamma, which was on no queue when the translation began.
speech_settings LOG_FILE="$RUN/data/transcription.log" bash "$ROOT_DIR/scripts/transcribe.sh" >/dev/null 2>&1 \
    || fail "a transcription beside a running translation exited $?"
kill -0 "$JOB" 2>/dev/null || fail "the translation was not running while the transcription ran"
grep -qF 'Spoken line number 3 of the scene.' "$(sub Gamma en)" || fail "the new video was not transcribed beside the translation"
[ ! -e "$(sub Gamma es-MX)" ] || fail "the translation was not held where the test wants it"

rm -f "$CHAT_GATE"
job_rc=0
wait "$JOB" || job_rc=$?
JOB=""
[ "$job_rc" -eq 0 ] || fail "the translation that ran beside a transcription exited $job_rc"
cp "$RUN/data/translation.log" "$RUN/run.log"
grep -qxF 'Hola, 3.' "$(sub Alpha es-MX)" || fail "the file the translation was in the middle of was not finished"
grep -qxF 'Hola, 3.' "$(sub Beta es-MX)" || fail "a file that waited was lost when the library was looked at again"
[ -s "$(sub Gamma es-MX)" ] || fail "a transcript made while the translation ran was not translated by that run"
[ "$(logged 'QUEUE: looked at the library again')" -ge 1 ] || fail "the run did not say that it looked at the library again"
[ "$(logged 'Translation Session: Scanned:3 Done:3 Skip-Exist:0 ')" = 1 ] \
    || fail "a file had two turns, or one had none: $(grep -F 'Translation Session' "$RUN/run.log")"
[ -z "$(leftovers)" ] || fail "the two jobs left markers or unfinished files: $(leftovers)"

echo "side by side tests passed"
