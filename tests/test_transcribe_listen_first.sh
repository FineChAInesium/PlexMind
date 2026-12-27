#!/bin/bash
# Listen first. The speech router loads a model for the language of each
# request, and its Chinese model takes a 12 GB card alone. A video whose audio
# track has no language tag needs two models: Whisper to name the language,
# then the model for that language. One video at a time, that is two model
# swaps for every such video.
# With LISTEN_FIRST_BATCH above 1, waiting videos are taken that many together:
# every language check of the batch first, then the transcriptions one model at
# a time. These tests record the requests a run sends, in order, and count how
# often each model would have had to be loaded.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TEMP_ROOT="$(mktemp -d)"
trap 'rm -rf "$TEMP_ROOT"' EXIT
RUN=""
fail() {
    echo "FAIL: $*" >&2
    if [ -n "$RUN" ]; then
        echo "--- requests of the last run" >&2; cat "$RUN/requests.log" >&2 2>/dev/null || true
        echo "--- its log" >&2; tail -n 60 "$RUN/run.log" >&2 2>/dev/null || true
    fi
    exit 1
}

REAL_SLEEP="$(command -v sleep)"
mkdir -p "$TEMP_ROOT/bin"
# The audio track's language tag is in the file name: "Tagged-en", "Tagged-zh".
# Every other video has a track with no tag. "Short" videos are 100 seconds long.
cat > "$TEMP_ROOT/bin/ffprobe" <<'EOF'
#!/bin/sh
for last; do :; done
case "$*" in
  *'-select_streams a'*'-of json'*)
    case "$last" in
      *Tagged-en*) printf '{"streams":[{"index":1,"tags":{"language":"eng"},"disposition":{"default":1}}]}' ;;
      *Tagged-zh*) printf '{"streams":[{"index":1,"tags":{"language":"chi"},"disposition":{"default":1}}]}' ;;
      *) printf '{"streams":[{"index":1,"disposition":{"default":1}}]}' ;;
    esac ;;
  *format=duration*) case "$last" in *Short*) echo 100 ;; *) echo 1000 ;; esac ;;
  *'-of json'*) printf '{"streams":[]}' ;;
  *) echo 'aac,2,48000' ;;
esac
EOF
# Every piece of audio carries the name of the video it was cut from.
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
# The speech router: English to Cohere, Chinese to Qwen, the rest and every
# request that names no language to Whisper. It writes down what it is asked,
# in order: "<kind> <model> <language> <video>".
cat > "$TEMP_ROOT/bin/curl" <<'EOF'
#!/bin/sh
out=""; status=""; url=""; audio=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift ;;
    -w) status=1; shift ;;
    -F) case "$2" in audio_file=@*) audio="${2#audio_file=@}" ;; esac; shift ;;
    http*) url="$1" ;;
  esac
  shift
done
case "$url" in
  */health)
    printf 'health - - -\n' >> "$MOCK_REQUESTS"
    [ -n "${MOCK_NO_ROUTES:-}" ] || printf '{"status":"ok","routes":{"en":"cohere","zh":"qwen"},"running":[]}'
    exit 0 ;;
esac
if [ -z "$audio" ]; then
  [ -z "$status" ] || printf '200'
  exit 0
fi
video=$(sed -n 's/^audio of //p' "$audio" 2>/dev/null | head -n 1)
language=$(printf '%s' "$url" | sed -n 's/.*[?&]language=\([a-z]*\).*/\1/p')
case "$language" in en) model=cohere ;; zh) model=qwen ;; *) model=whisper ;; esac
case "$url" in
  *output=json*)
    # No language named: Whisper says what it hears, which the title tells.
    case "$video" in *Mandarin*) heard=zh ;; *Japanese*) heard=ja ;; *) heard=en ;; esac
    printf 'listen %s - %s\n' "$model" "$video" >> "$MOCK_REQUESTS"
    [ -z "${MOCK_LISTEN_SECONDS:-}" ] || "$REAL_SLEEP" "$MOCK_LISTEN_SECONDS"
    # MOCK_LISTEN_DOWN: Whisper cannot start, whatever the video. "Unanswered"
    # videos get no answer at all, "Patchy" ones for three samples of the five,
    # "Mostly" ones for two.
    answered=1
    [ -z "${MOCK_LISTEN_DOWN:-}" ] || answered=""
    case "$video" in
      *Unanswered*) answered="" ;;
      *Patchy*) case "$audio" in */sample_15_*|*/sample_30_*) ;; *) answered="" ;; esac ;;
      *Mostly*) case "$audio" in */sample_15_*|*/sample_30_*) answered="" ;; esac ;;
    esac
    if [ -z "$answered" ]; then
      # What the router says while a model cannot start: JSON, with no words.
      printf '{"detail": "whisper could not start: no reason given"}' > "$out"
      [ -z "$status" ] || printf '503'
      exit 0
    fi
    printf '{"language": "%s", "text": "words"}' "$heard" > "$out"
    [ -z "$status" ] || printf '200'
    exit 0 ;;
esac
case "$audio" in */confidence_sample_*) kind=confirm ;; *) kind=transcribe ;; esac
printf '%s %s %s %s\n' "$kind" "$model" "${language:--}" "$video" >> "$MOCK_REQUESTS"
if [ -n "$out" ] && [ "$out" != /dev/null ]; then
  for i in 1 2 3 4 5 6; do
    printf '%d\n00:00:%02d,000 --> 00:00:%02d,000\nSpoken line number %d of the scene.\n\n' "$i" $((i * 2)) $((i * 2 + 1)) "$i"
  done > "$out"
fi
[ -z "$status" ] || printf '200'
EOF
# The scripts pause between videos; the tests need not.
printf '#!/bin/sh\nexit 0\n' > "$TEMP_ROOT/bin/sleep"
chmod +x "$TEMP_ROOT/bin/"*

# library NAME VIDEO...: a library of its own, one folder per video. Sets RUN.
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

# run_transcribe [NAME=VALUE...]: one run over RUN. Sets rc; the requests it
# sent are in RUN/requests.log and its own lines of the log in RUN/run.log.
run_transcribe() {
    local before=0
    [ ! -e "$RUN/data/transcription.log" ] || before=$(wc -l < "$RUN/data/transcription.log")
    : > "$RUN/requests.log"
    rc=0
    env -u ASR_ROUTER -u LISTEN_FIRST_BATCH -u TARGET_LANGUAGES -u CHINESE_SCRIPT -u PLEX_URL -u PLEX_TOKEN \
        -u KNOWN_BILINGUAL_TITLES -u KNOWN_ENGLISH_REALITY_TITLES \
        PATH="$TEMP_ROOT/bin:$PATH" MOCK_REQUESTS="$RUN/requests.log" REAL_SLEEP="$REAL_SLEEP" \
        MOVIE_DIR="$RUN/movies" TV_DIR="$RUN/tv" DATA_DIR="$RUN/data" \
        LOG_FILE="$RUN/data/transcription.log" LIFETIME_STATS_FILE="$RUN/data/stats.env" \
        WHISPER_API_URL=http://router.test:9000/asr DOCKER_BROKER_URL= RUN_NOW=1 MAX_RUNTIME_MINUTES=5 \
        SUBTITLE_FILE_MODE=0644 SUBTITLE_SYNC=off "$@" \
        bash "$ROOT_DIR/scripts/transcribe.sh" >/dev/null 2>&1 || rc=$?
    tail -n "+$((before + 1))" "$RUN/data/transcription.log" > "$RUN/run.log"
}

count() { grep -c "^$1 " "$RUN/requests.log" || true; }
first_line() { awk -v kind="$1" '$1 == kind { print NR; exit }' "$RUN/requests.log"; }
last_line() { awk -v kind="$1" '$1 == kind { n = NR } END { print n + 0 }' "$RUN/requests.log"; }
logged() { grep -cF -- "$1" "$RUN/run.log" || true; }
heard() { cut -f2 "$RUN/data/audio_languages.tsv" 2>/dev/null | sort | uniq -c | awk '{ printf "%s%s=%s", sep, $2, $1; sep = " " }'; }
# How often MODEL had to be loaded for the requests of the run, by the router's
# rule for a 12 GB card: Whisper and Cohere fit together, Qwen only alone.
loads() {
    awk -v want="$1" '
        $1 != "listen" && $1 != "transcribe" && $1 != "confirm" { next }
        !($2 in up) {
            if ($2 == "qwen") split("", up); else delete up["qwen"]
            up[$2] = 1; n[$2]++
        }
        END { print n[want] + 0 }' "$RUN/requests.log"
}

ODD="Mandarin [3] & it's (2019)"

# --- One batch: every language check first, then one model at a time ---
library mixed "Mandarin One" "Tagged-en One" "Mandarin Two" "Japanese Film" "Plain Talk" \
    "Tagged-zh One" "$ODD" "Short Clip" "Shogun Night"
run_transcribe LISTEN_FIRST_BATCH=25
[ "$rc" -eq 0 ] || fail "the run exited $rc"
for pair in "Mandarin One:zh" "Mandarin Two:zh" "$ODD:zh" "Tagged-zh One:zh" "Japanese Film:ja" \
            "Plain Talk:en" "Tagged-en One:en" "Short Clip:en" "Shogun Night:en"; do
    [ -f "$(sub "${pair%:*}" "${pair##*:}")" ] || fail "no ${pair##*:} transcript for ${pair%:*}: $(find "$RUN/movies" -name '*.srt' | sort)"
done
# Five untagged videos long enough to sample, five samples each. The short one
# and the bilingual title are not listened to.
[ "$(count listen)" = 25 ] || fail "expected 25 language checks, got $(count listen)"
[ "$(last_line listen)" -lt "$(first_line transcribe)" ] \
    || fail "a language check came after the first transcription (line $(last_line listen) against $(first_line transcribe))"
order=$(awk '$1 == "transcribe" { print $2 }' "$RUN/requests.log" | uniq | tr '\n' ' ')
[ "$order" = "whisper cohere qwen " ] || fail "the transcriptions were not grouped by model, Whisper first and Qwen last: $order"
for model in whisper cohere qwen; do
    [ "$(loads "$model")" = 1 ] || fail "$model had to be loaded $(loads "$model") times for one batch"
done
[ "$(logged 'Listening first: 6 of 9 waiting video(s)')" = 1 ] || fail "the listening was not announced"
[ "$(logged 'in this order: 2 for whisper, 3 for cohere, 4 for qwen.')" = 1 ] || fail "the order of the batch was not logged"
[ "$(logged 'Models by language: en=cohere zh=qwen')" = 1 ] || fail "the router's routes were not read"
# A language other than English is remembered for later runs. English is not:
# a listen nobody answered also comes out as English.
[ "$(heard)" = "ja=1 zh=3" ] || fail "remembered languages: $(heard); $(cat "$RUN/data/audio_languages.tsv" 2>&1)"
if grep -qE 'Plain Talk|Short Clip|Shogun' "$RUN/data/audio_languages.tsv"; then
    fail "a video heard as English, too short to sample or on a title list was remembered"
fi
grep -qF "$(printf '\tzh\t')$RUN/movies/$ODD/$ODD.mkv" "$RUN/data/audio_languages.tsv" \
    || fail "a video with brackets and an apostrophe in its name was not remembered"

# --- The next run has nothing to do ---
run_transcribe LISTEN_FIRST_BATCH=25
[ "$rc" -eq 0 ] || fail "the second run exited $rc"
[ "$(count listen)$(count transcribe)" = 00 ] || fail "a finished library was listened to or transcribed again"
[ "$(logged 'LIBRARY: 9 videos, 0 pending')" = 1 ] || fail "finished videos still counted as pending"

# --- What an earlier run heard is not listened to again ---
rm -f "$(sub "Mandarin One" zh)"
run_transcribe LISTEN_FIRST_BATCH=25
[ "$rc" -eq 0 ] || fail "the run after a subtitle was removed exited $rc"
[ "$(count listen)" = 0 ] || fail "a video whose language an earlier run heard was listened to again"
[ "$(grep -c '^transcribe qwen zh Mandarin One.mkv$' "$RUN/requests.log")" = 1 ] || fail "the video was not transcribed in the language heard earlier"
[ -f "$(sub "Mandarin One" zh)" ] || fail "the removed transcript was not made again"
[ "$(logged 'has no language tag; [zh] was heard in it.')" = 1 ] || fail "the log does not say where the language came from"
# The same with one video at a time.
rm -f "$(sub "Mandarin Two" zh)"
run_transcribe LISTEN_FIRST_BATCH=1
[ "$(count listen)" = 0 ] && [ "$(count transcribe)" = 1 ] || fail "one video at a time: $(count listen) checks, $(count transcribe) transcriptions"

# --- Batches smaller than what is waiting ---
library pairs "Mandarin One" "Mandarin Two" "Mandarin Three" "Mandarin Four"
run_transcribe LISTEN_FIRST_BATCH=2
[ "$rc" -eq 0 ] || fail "the run in batches of two exited $rc"
[ "$(count listen)" = 20 ] && [ "$(count transcribe)" = 4 ] || fail "batches of two: $(count listen) checks, $(count transcribe) transcriptions"
[ "$(loads whisper)" = 2 ] && [ "$(loads qwen)" = 2 ] \
    || fail "two batches should load each model twice: Whisper $(loads whisper), Qwen $(loads qwen)"
[ "$(logged 'Listening first: 2 of 2 waiting video(s)')" = 2 ] || fail "the two batches were not taken one after the other"

# --- One video at a time: as it was ---
# Each untagged video is listened to and then transcribed before the next.
library single "Mandarin One" "Mandarin Two" "Mandarin Three"
run_transcribe LISTEN_FIRST_BATCH=1
[ "$rc" -eq 0 ] || fail "the run with one video at a time exited $rc"
[ "$(count listen)" = 15 ] && [ "$(count transcribe)" = 3 ] || fail "one at a time: $(count listen) checks, $(count transcribe) transcriptions"
[ "$(loads whisper)" = 3 ] && [ "$(loads qwen)" = 3 ] || fail "one at a time should swap for every video: Whisper $(loads whisper), Qwen $(loads qwen)"
[ "$(logged 'Listen')" = 0 ] || fail "one video at a time still announced a listening pass"
# The routes are read once all the same, when the first Chinese video comes:
# they say whether Cantonese can be told from Mandarin (this router takes no
# hint with /detect-language, so it is not asked).
[ "$(count health)" = 1 ] || fail "one video at a time asked the router for its routes $(count health) times, not once"
# Not set: one at a time without the speech router, 25 together with it.
library unset "Mandarin One" "Mandarin Two"
run_transcribe
[ "$(loads whisper)" = 2 ] && [ "$(logged 'Listen')" = 0 ] || fail "without the router, videos were not taken one at a time"
library router "Mandarin One" "Mandarin Two"
run_transcribe ASR_ROUTER=1
[ "$(loads whisper)" = 1 ] && [ "$(loads qwen)" = 1 ] || fail "with the router on, the videos were not taken together"
[ "$(logged 'waiting videos are taken 25 together')" = 1 ] || fail "with the router on, the batch size was not 25"
library nonsense "Mandarin One" "Mandarin Two"
run_transcribe ASR_ROUTER=1 LISTEN_FIRST_BATCH=many
[ "$(logged 'waiting videos are taken 25 together')" = 1 ] || fail "a batch size that is no number did not fall back to the default"

# --- A subtitle already there in the language heard ---
# It is left alone, as with one video at a time; the other video is transcribed.
library already "Mandarin One" "Mandarin Two"
printf '1\n00:00:01,000 --> 00:00:02,000\nA line somebody wrote.\n' > "$(sub "Mandarin One" zh)"
run_transcribe LISTEN_FIRST_BATCH=25
[ "$rc" -eq 0 ] || fail "the run over an existing subtitle exited $rc"
[ "$(count listen)" = 10 ] || fail "expected both videos to be listened to once, got $(count listen) checks"
[ "$(awk '$1 == "transcribe" { printf "%s;", $4 " " $5 }' "$RUN/requests.log")" = "Mandarin Two.mkv;" ] \
    || fail "transcribed: $(grep '^transcribe' "$RUN/requests.log")"
grep -qF 'A line somebody wrote.' "$(sub "Mandarin One" zh)" || fail "the subtitle already beside the video was replaced"
[ "$(logged 'SKIP: Mandarin One.mkv already has a zh subtitle beside it')" = 1 ] || fail "the skip was not logged once"
[ "$(heard)" = "zh=2" ] || fail "remembered languages: $(heard)"
run_transcribe LISTEN_FIRST_BATCH=25
[ "$(count listen)$(count transcribe)" = 00 ] || fail "a remembered video was listened to or transcribed again"

# --- Failure markers in a batch ---
# A retry that is due waits for its batch and is announced once; a spent
# marker holds its video back; a marker beside a subtitle is stale.
library markers "Tagged-en Retry" "Tagged-en Spent" "Tagged-en Done"
printf 'CURL_TIMEOUT\n1\n' > "$RUN/movies/Tagged-en Retry/Tagged-en Retry.ai.failed"
printf 'API_ERROR\n3\n' > "$RUN/movies/Tagged-en Spent/Tagged-en Spent.ai.failed"
printf 'VALIDATION_FAILED\n1\n' > "$RUN/movies/Tagged-en Done/Tagged-en Done.ai.failed"
printf '1\n00:00:01,000 --> 00:00:02,000\nAlready here.\n' > "$(sub "Tagged-en Done" en)"
run_transcribe LISTEN_FIRST_BATCH=25
[ "$rc" -eq 0 ] || fail "a run whose only failure is an earlier one, held back, exited $rc"
[ "$(logged 'RETRY: Transient failure (CURL_TIMEOUT), attempt 2/3.')" = 1 ] || fail "the retry was not announced exactly once"
[ -f "$(sub "Tagged-en Retry" en)" ] || fail "the retried video was not transcribed"
[ ! -e "$RUN/movies/Tagged-en Retry/Tagged-en Retry.ai.failed" ] || fail "a video that succeeded on retry kept its failure marker"
[ ! -e "$RUN/movies/Tagged-en Done/Tagged-en Done.ai.failed" ] || fail "a failure marker beside an existing subtitle was kept"
[ -f "$RUN/movies/Tagged-en Spent/Tagged-en Spent.ai.failed" ] || fail "a spent failure marker was removed"
[ "$(count transcribe)" = 1 ] || fail "expected one transcription, got $(count transcribe)"
[ "$(logged 'Scanned:3 ')" = 1 ] || fail "the three videos were not each counted once: $(grep -F 'Session Finished' "$RUN/run.log")"
[ "$(logged 'Skip-Exist:1 New-Fail:0 Deferred-Fail:1 ')" = 1 ] || fail "the skips were not each counted once: $(grep -F 'Skip-Exist' "$RUN/run.log")"

# --- Without the router's routes: grouped by language ---
library noroutes "Mandarin One" "Tagged-en One" "Mandarin Two" "Tagged-zh One" "Plain Talk"
run_transcribe LISTEN_FIRST_BATCH=25 MOCK_NO_ROUTES=1
[ "$rc" -eq 0 ] || fail "the run without routes exited $rc"
[ "$(count transcribe)" = 5 ] || fail "without routes: $(count transcribe) of 5 transcribed"
[ "$(awk '$1 == "transcribe" { print $3 }' "$RUN/requests.log" | uniq | tr '\n' ' ')" = "en zh " ] \
    || fail "without routes the batch was not grouped by language: $(awk '$1 == "transcribe" { print $3 }' "$RUN/requests.log" | tr '\n' ' ')"

# --- A run that is out of time while it listens ---
# Eight seconds are left for transcription and each language check takes two,
# so the first video uses them up. The run stops there, without an error, and
# keeps what it heard.
library capped "Mandarin One" "Mandarin Two" "Mandarin Three"
run_transcribe LISTEN_FIRST_BATCH=25 MAX_RUNTIME_MINUTES=10 MOCK_LISTEN_SECONDS=2 SCRIPT_STARTED_AT=$(( $(date +%s) - 600 + 90 + 8 ))
[ "$rc" -eq 0 ] || fail "the run that ran out of time exited $rc"
[ "$(count listen)" = 5 ] || fail "out of time: expected the first video's five checks, got $(count listen)"
[ "$(count transcribe)" = 0 ] || fail "out of time: a video was still transcribed"
[ "$(heard)" = "zh=1" ] || fail "out of time: what was heard was not kept: $(heard)"
[ "$(logged "Leaving the rest of the run's time for the subtitle sync check.")" = 1 ] || fail "out of time: not said once in the log"

# --- A language check the speech service does not answer ---
# While Whisper cannot load beside another model, the router answers each
# sample with "that model could not start": HTTP 503 and JSON with no words in
# it. That used to count as five samples of English, and a Chinese film got an
# English transcript. Now such a video is left as it is and waits; after two of
# them in a row the check is not tried again in the run; the run ends "with
# errors"; the videos whose language is known are transcribed all the same.
unheard_files() { find "$RUN/movies" -path "*$1*" \( -name '*.srt' -o -name '*.ai.failed' \) | sort | tr '\n' ' '; }
library down "Mandarin One" "Mandarin Two" "Mandarin Three" "Tagged-en One" "Tagged-zh One"
run_transcribe LISTEN_FIRST_BATCH=25 MOCK_LISTEN_DOWN=1
[ "$rc" -eq 2 ] || fail "a run whose language checks got no answer exited $rc, not 2"
[ "$(count listen)" = 10 ] || fail "the unanswered language check was tried with $(count listen) samples, not with two videos' ten"
[ -z "$(unheard_files Mandarin)" ] || fail "a video whose language nobody heard got a transcript or a failure marker: $(unheard_files Mandarin)"
[ -f "$(sub "Tagged-en One" en)" ] && [ -f "$(sub "Tagged-zh One" zh)" ] || fail "the tagged videos of the batch were not transcribed"
[ "$(count transcribe)" = 2 ] || fail "expected the two tagged videos to be transcribed, got $(count transcribe) transcriptions"
[ ! -s "$RUN/data/audio_languages.tsv" ] || fail "a language nobody heard was remembered: $(heard)"
[ "$(logged 'answered 0 of 5 language samples')" = 2 ] || fail "the unanswered checks were not each logged"
[ "$(logged 'two language checks in a row got no answer')" = 1 ] || fail "giving up on the language check was not logged once"
[ "$(logged 'Left for a later run (the language check is not answering)')" = 1 ] || fail "the video after the two was not left alone"
[ "$(logged 'Verdict: ENGLISH')" = 1 ] || fail "only the video tagged English may get that verdict: $(grep -F 'Verdict' "$RUN/run.log")"
[ "$(logged '; 3 video(s) with untagged audio left for a later run because the language check got no answer.')" = 1 ] \
    || fail "the end of the run does not say what was left: $(grep -F 'COMPLETED' "$RUN/run.log")"
[ "$(logged 'Scanned:5 ')" = 1 ] || fail "the five videos were not each counted once: $(grep -F 'Session Finished' "$RUN/run.log")"
# The next run, with the check answering again, takes them.
run_transcribe LISTEN_FIRST_BATCH=25
[ "$rc" -eq 0 ] || fail "the run after the language check came back exited $rc"
[ "$(count listen)" = 15 ] && [ "$(count transcribe)" = 3 ] || fail "after the check came back: $(count listen) checks, $(count transcribe) transcriptions"
[ "$(heard)" = "zh=3" ] || fail "after the check came back, remembered: $(heard)"
# The same with one video at a time.
library downsingle "Mandarin One" "Mandarin Two" "Mandarin Three" "Tagged-en One"
run_transcribe LISTEN_FIRST_BATCH=1 MOCK_LISTEN_DOWN=1
[ "$rc" -eq 2 ] || fail "one at a time: a run whose language checks got no answer exited $rc, not 2"
[ "$(count listen)" = 10 ] || fail "one at a time: the unanswered check was tried with $(count listen) samples"
[ -z "$(unheard_files Mandarin)" ] || fail "one at a time: a video nobody heard got a transcript or a marker: $(unheard_files Mandarin)"
[ -f "$(sub "Tagged-en One" en)" ] || fail "one at a time: the tagged video was not transcribed"
[ "$(logged '; 3 video(s) with untagged audio left for a later run')" = 1 ] || fail "one at a time: the end of the run does not say what was left"

# One video without an answer, between two that get one: only that one waits.
library oneout "Mandarin One" "Unanswered Mandarin" "Mandarin Two"
run_transcribe LISTEN_FIRST_BATCH=25
[ "$rc" -eq 2 ] || fail "a run with one unanswered language check exited $rc, not 2"
[ "$(count listen)" = 15 ] || fail "one unanswered check stopped the others: $(count listen) samples"
[ -f "$(sub "Mandarin One" zh)" ] && [ -f "$(sub "Mandarin Two" zh)" ] || fail "the videos that were heard were not transcribed"
[ -z "$(unheard_files Unanswered)" ] || fail "the unanswered video got a transcript or a marker: $(unheard_files Unanswered)"
[ "$(logged 'two language checks in a row')" = 0 ] || fail "one unanswered check was taken for the service being down"
[ "$(logged '; 1 video(s) with untagged audio left for a later run')" = 1 ] || fail "the end of the run does not say that one video was left"

# Fewer than half of the samples answered is no verdict; three of five are one.
library patchy "Patchy Mandarin" "Mostly Mandarin"
run_transcribe LISTEN_FIRST_BATCH=25
[ "$rc" -eq 2 ] || fail "a run with a mostly unanswered language check exited $rc, not 2"
[ "$(logged 'answered 2 of 5 language samples of Patchy Mandarin.mkv')" = 1 ] || fail "two answers of five were taken for a verdict"
[ -z "$(unheard_files Patchy)" ] || fail "a video with two answers of five got a transcript or a marker: $(unheard_files Patchy)"
[ -f "$(sub "Mostly Mandarin" zh)" ] || fail "three answers of five were not enough for a verdict"
[ "$(heard)" = "zh=1" ] || fail "with three answers of five, remembered: $(heard)"

echo "transcribe listen-first tests passed"
