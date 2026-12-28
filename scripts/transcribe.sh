#!/bin/bash
# ==============================================================================
# transcribe.sh — Library Transcription Backfill
# Version: 1.0.28 — PlexMind release line
#
# Scans Movies and TV directories, transcribes via Whisper ASR API.
# Features: language profiling, bilingual VIP handling, hallucination
# cleaning, validation, watermarking, confidence scoring, quarantine,
# retry/resume, lifetime stats.
# Requires: lib.sh, ffmpeg, ffprobe, curl, python3
# ==============================================================================

set -u

# --- CONFIGURATION ---
WHISPER_API_URL="${WHISPER_API_URL:-http://whisper:9000/asr}"
OUTPUT_FORMAT="${OUTPUT_FORMAT:-srt}"
TRANSCRIPTION_LANGUAGE="${TRANSCRIPTION_LANGUAGE:-en}"
LOG_FILE="${LOG_FILE:-/app/data/transcription.log}"
LIFETIME_STATS_FILE="${LIFETIME_STATS_FILE:-/app/data/lifetime_stats.env}"
MAX_FILE_SIZE_MB="${MAX_FILE_SIZE_MB:-54000}"
INITIAL_PROMPT="${INITIAL_PROMPT:-Hello! Welcome to the show. Dr. Smith, Mr. Jones... fuck, shit, damn, okay, alright.}"
CONFIDENCE_THRESHOLD="${CONFIDENCE_THRESHOLD:-30}"
HEALTH_CHECK_INTERVAL="${HEALTH_CHECK_INTERVAL:-10}"
LOG_RETENTION_DAYS="${LOG_RETENTION_DAYS:-7}"
MAX_RUNTIME_MINUTES="${MAX_RUNTIME_MINUTES:-0}"
TRANSCRIBE_AUDIO_EXT="${TRANSCRIBE_AUDIO_EXT:-mp3}"
TRANSCRIBE_AUDIO_CODEC="${TRANSCRIBE_AUDIO_CODEC:-libmp3lame}"
TRANSCRIBE_AUDIO_BITRATE="${TRANSCRIBE_AUDIO_BITRATE:-64k}"
WHISPER_UPLOAD_SPLIT_MB="${WHISPER_UPLOAD_SPLIT_MB:-50}"
WHISPER_SEGMENT_SECONDS="${WHISPER_SEGMENT_SECONDS:-600}"
# Whisper stuck on one line for two minutes or longer is asked once more, with
# its voice filter (see ask_again_if_stuck). 0 = its first answer stands.
WHISPER_STUCK_RETRY="${WHISPER_STUCK_RETRY:-1}"
# How many waiting videos are taken together (see LISTEN FIRST below): the
# language of every audio track without a tag is checked first, then the batch
# is transcribed one speech model at a time. 1 = one video at a time. Not set:
# 25 with the speech router, which loads a model per language, 1 without it.
LISTEN_FIRST_BATCH="${LISTEN_FIRST_BATCH:-}"
if [[ "$LISTEN_FIRST_BATCH" =~ ^[0-9]{1,4}$ ]]; then
    LISTEN_FIRST_BATCH=$((10#$LISTEN_FIRST_BATCH))
    [ "$LISTEN_FIRST_BATCH" -ge 1 ] || LISTEN_FIRST_BATCH=1
else
    case "$(printf '%s' "${ASR_ROUTER:-}" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')" in
        1|true|yes|on) LISTEN_FIRST_BATCH=25 ;;
        *) LISTEN_FIRST_BATCH=1 ;;
    esac
fi

# Bilingual / reality VIP lists (comma-separated env vars → arrays)
IFS=',' read -ra KNOWN_BILINGUAL_TITLES <<< "${KNOWN_BILINGUAL_TITLES:-90 Day Fiancé,Shogun,Shōgun,Squid Game}"
IFS=',' read -ra KNOWN_ENGLISH_REALITY_TITLES <<< "${KNOWN_ENGLISH_REALITY_TITLES:-Summer House,Vanderpump Rules}"

# --- LOAD SHARED LIBRARY ---
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${SCRIPT_DIR}/lib.sh" || { echo "FATAL: Cannot load lib.sh"; exit 1; }

mkdir -p "$(dirname "$LOG_FILE")"
prepare_log_file
acquire_lock "/tmp/transcription_backfill.lock"
# Shared with a translation run (SIDE_BY_SIDE_JOBS): one sent to the agent or
# a cloud API needs no GPU and works beside this run. A video is then worked
# on by the one that claims it first (claim_video). A translation on the local
# model is still kept out, and keeps this run out, by the GPU lock.
acquire_lock "${DATA_DIR}/plexmind_media_mutation.lock" "$(library_lock_mode)"
acquire_lock "${DATA_DIR}/plexmind_gpu.lock"

TEMP_AUDIO_FILE="/tmp/transcribe_temp_audio.${TRANSCRIBE_AUDIO_EXT}"

export TOTAL_SCANNED=0 ENGLISH_PROCESSED=0 VIP_PROCESSED=0 FOREIGN_PROCESSED=0
export SKIPPED_EXISTING=0 SKIPPED_FAILED=0 SKIPPED_SIZE=0 HALLUCINATIONS_CLEANED=0 FAILED_THIS_RUN=0
export SESSION_PROCESSING_SECONDS=0
FILES_SINCE_HEALTH_CHECK=0
# 1 while queued older transcripts are made again (OLDER TRANSCRIPTS below).
REDO_PASS=0 REDO_MADE=0 REDO_NOT_MADE=0
# Videos left for a later run because a translation was working on them.
SKIPPED_BUSY=0
# Videos left alone because they failed on an earlier run; empty until the
# library has been counted, so a run that dies first keeps the last count.
HELD_BACK=""

# --- LIFETIME STATS ---
if [ -f "$LIFETIME_STATS_FILE" ]; then
    load_numeric_stats "$LIFETIME_STATS_FILE"
fi
LIFETIME_SCANNED="${LIFETIME_SCANNED:-0}"
LIFETIME_ENGLISH_PROCESSED="${LIFETIME_ENGLISH_PROCESSED:-0}"
LIFETIME_BILINGUAL_PROCESSED="${LIFETIME_BILINGUAL_PROCESSED:-0}"
LIFETIME_FOREIGN_PROCESSED="${LIFETIME_FOREIGN_PROCESSED:-0}"
LIFETIME_SKIPPED_EXISTING="${LIFETIME_SKIPPED_EXISTING:-0}"
LIFETIME_SKIPPED_FAILED="${LIFETIME_SKIPPED_FAILED:-0}"
LIFETIME_SKIPPED_SIZE="${LIFETIME_SKIPPED_SIZE:-0}"
LIFETIME_HALLUCINATIONS_CLEANED="${LIFETIME_HALLUCINATIONS_CLEANED:-0}"
LIFETIME_PROCESSING_SECONDS="${LIFETIME_PROCESSING_SECONDS:-0}"

# --- CLEANUP TRAP ---
cleanup() {
    # A repeated Stop re-signals the job group; it must not kill the stats write or Whisper stop.
    trap '' INT TERM
    LIFETIME_SCANNED=$((LIFETIME_SCANNED + TOTAL_SCANNED))
    LIFETIME_ENGLISH_PROCESSED=$((LIFETIME_ENGLISH_PROCESSED + ENGLISH_PROCESSED))
    LIFETIME_BILINGUAL_PROCESSED=$((LIFETIME_BILINGUAL_PROCESSED + VIP_PROCESSED))
    LIFETIME_FOREIGN_PROCESSED=$((LIFETIME_FOREIGN_PROCESSED + FOREIGN_PROCESSED))
    LIFETIME_SKIPPED_EXISTING=$((LIFETIME_SKIPPED_EXISTING + SKIPPED_EXISTING))
    LIFETIME_SKIPPED_FAILED=$((LIFETIME_SKIPPED_FAILED + SKIPPED_FAILED + FAILED_THIS_RUN))
    LIFETIME_SKIPPED_SIZE=$((LIFETIME_SKIPPED_SIZE + SKIPPED_SIZE))
    LIFETIME_HALLUCINATIONS_CLEANED=$((LIFETIME_HALLUCINATIONS_CLEANED + HALLUCINATIONS_CLEANED))
    LIFETIME_PROCESSING_SECONDS=$((LIFETIME_PROCESSING_SECONDS + SESSION_PROCESSING_SECONDS))

    cat <<EOF > "$LIFETIME_STATS_FILE"
LIFETIME_SCANNED=$LIFETIME_SCANNED
LIFETIME_ENGLISH_PROCESSED=$LIFETIME_ENGLISH_PROCESSED
LIFETIME_BILINGUAL_PROCESSED=$LIFETIME_BILINGUAL_PROCESSED
LIFETIME_FOREIGN_PROCESSED=$LIFETIME_FOREIGN_PROCESSED
LIFETIME_SKIPPED_EXISTING=$LIFETIME_SKIPPED_EXISTING
LIFETIME_SKIPPED_FAILED=$LIFETIME_SKIPPED_FAILED
LIFETIME_SKIPPED_SIZE=$LIFETIME_SKIPPED_SIZE
LIFETIME_HALLUCINATIONS_CLEANED=$LIFETIME_HALLUCINATIONS_CLEANED
LIFETIME_PROCESSING_SECONDS=$LIFETIME_PROCESSING_SECONDS
EOF
    write_held_back transcribe "$HELD_BACK"

    log "========================================================="
    log "Session Finished! Scanned:${TOTAL_SCANNED} EN:${ENGLISH_PROCESSED} FGN:${FOREIGN_PROCESSED} VIP:${VIP_PROCESSED}"
    log "Hallucinations:${HALLUCINATIONS_CLEANED} Skip-Exist:${SKIPPED_EXISTING} New-Fail:${FAILED_THIS_RUN} Deferred-Fail:${SKIPPED_FAILED} Skip-Size:${SKIPPED_SIZE}"
    [ "$SKIPPED_BUSY" -eq 0 ] || log "Left for a later run: ${SKIPPED_BUSY} video(s) a translation was working on."
    log "========================================================="

    rm -f "$TEMP_AUDIO_FILE" "${WATERMARK_TMP_FILE:-}" /tmp/transcription_backfill.pid \
        /tmp/sample_*_$$.wav /tmp/profile_*_$$.json 2>/dev/null
    rm -rf "/tmp/plexmind-whisper-segments-$$" 2>/dev/null
    # Before the library-wide report, which a container stop may SIGKILL.
    stop_docker_container "Speech service" "${WHISPER_CONTAINER_NAME:-whisper-asr-webservice}"
    trap - INT TERM

    log "Running non-destructive end-of-session report..."
    generate_report
}
trap cleanup EXIT

# --- CALCULATE PENDING JOBS ---
calculate_pending_jobs() {
    log "Pre-scanning for pending jobs..."
    local TEMP_TOTAL=0 TEMP_PENDING=0 TEMP_BLOCKED=0

    while IFS= read -r -d '' VIDEO_FILE; do
        TEMP_TOTAL=$((TEMP_TOTAL+1))
        local VBASE DIR_PATH BASENAME_NO_EXT MARKER_REASON MARKER_COUNT
        VBASE="${VIDEO_FILE##*/}"
        DIR_PATH="${VIDEO_FILE%/*}"
        BASENAME_NO_EXT="${VBASE%.*}"

        # A transient failure with retries left is still pending work.
        if [ -f "${DIR_PATH}/${BASENAME_NO_EXT}.ai.failed" ] \
                && ! failed_marker_retryable "${DIR_PATH}/${BASENAME_NO_EXT}.ai.failed"; then
            # A subtitle that has turned up since settles the video; its
            # marker is stale (process_video removes it) and holds nothing back.
            if transcript_settled "$VIDEO_FILE" "${DIR_PATH}/${BASENAME_NO_EXT}" \
                    || existing_subtitle_source "$VIDEO_FILE" "${TRANSCRIPTION_LANGUAGE:-en}" >/dev/null; then
                continue
            fi
            TEMP_BLOCKED=$((TEMP_BLOCKED+1))
            log "HELD BACK: ${VBASE} (${MARKER_REASON:-UNKNOWN}, failed ${MARKER_COUNT:-0} time(s))"
            continue
        fi

        transcript_settled "$VIDEO_FILE" "${DIR_PATH}/${BASENAME_NO_EXT}" \
            || existing_subtitle_source "$VIDEO_FILE" "${TRANSCRIPTION_LANGUAGE:-en}" >/dev/null \
            || TEMP_PENDING=$((TEMP_PENDING+1))
    done < <(find "${ALL_MEDIA_DIRS[@]}" -type f \( -iname "*.mkv" -o -iname "*.mp4" -o -iname "*.avi" -o -iname "*.mov" -o -iname "*.wmv" -o -iname "*.m4v" \) -print0 2>/dev/null)

    log "LIBRARY: ${TEMP_TOTAL} videos, ${TEMP_PENDING} pending, ${TEMP_BLOCKED} held back by failure markers"
    HELD_BACK="$TEMP_BLOCKED"
    if [ "$TEMP_BLOCKED" -gt 0 ]; then
        local RETRY_DAYS="${TRANSCRIBE_FAILED_RETRY_DAYS:-30}"
        if [[ "$RETRY_DAYS" =~ ^[0-9]+$ ]] && [ "$RETRY_DAYS" -gt 0 ]; then
            log "Held-back videos failed on an earlier run; each is tried again ${RETRY_DAYS} days after its last failure, or once its .ai.failed file is removed."
        else
            log "Held-back videos failed on an earlier run; each is tried again once its .ai.failed file is removed."
        fi
    fi

    local TOTAL_LP=$(( LIFETIME_ENGLISH_PROCESSED + LIFETIME_BILINGUAL_PROCESSED + LIFETIME_FOREIGN_PROCESSED ))
    if [ "$TOTAL_LP" -gt 0 ] && [ "$LIFETIME_PROCESSING_SECONDS" -gt 0 ]; then
        local AVG=$(( LIFETIME_PROCESSING_SECONDS / TOTAL_LP ))
        local ETA=$(( TEMP_PENDING * AVG ))
        local D=$((ETA/86400)) H=$(((ETA%86400)/3600)) M=$(((ETA%3600)/60))
        local S=""; [ "$D" -gt 0 ] && S="${D}d "; S="${S}${H}h ${M}m"
        log "ETA: ${S} (Avg ${AVG}s/video)"
    fi

    if [ "$TEMP_PENDING" -eq 0 ]; then
        if [ "$TEMP_BLOCKED" -gt 0 ]; then
            log "Library fully transcribed, except ${TEMP_BLOCKED} video(s) held back by failure markers."
        else
            log "Library fully transcribed."
        fi
        # Older transcripts that wait to be made again are this run's work then.
        if transcript_redo_pending; then
            return 0
        fi
        run_subtitle_sync
        # A held-back video was reported as an error by the run it failed in.
        # The dashboard shows the count beside this run's result instead.
        exit 0
    fi
}

# --- SUBTITLE SYNC CHECK ---
# Downloaded subtitles can be timed for another release of the video. While
# Whisper is up anyway, check some against the audio (subtitle_sync.py): fix a
# plain shift or frame-rate drift, and transcribe again any video whose
# subtitle was for another cut.
run_subtitle_sync() {
    # In DATA_DIR, not /tmp: a video whose subtitle was moved away must still be
    # transcribed after a restart or a stop (see SYNC_PENDING below).
    local list="${DATA_DIR}/subtitle_sync_retranscribe.txt" deadline="" video count
    if [ "${MAX_RUNTIME_MINUTES:-0}" -gt 0 ] 2>/dev/null; then
        deadline=$((SCRIPT_STARTED_AT + MAX_RUNTIME_MINUTES * 60))
    fi
    log "Subtitle sync check: comparing downloaded subtitles with the audio..."
    python3 "$(script_helper subtitle_sync.py)" scan --retranscribe-file "$list" ${deadline:+--deadline "$deadline"} 2>&1 \
        | while IFS= read -r line; do log "SYNC: ${line}"; done
    [ -s "$list" ] || { rm -f "$list"; return 0; }
    count=$(wc -l < "$list")
    log "Transcribing again ${count} video(s) whose subtitle was for another release..."
    # Read the list first: something in process_video reads stdin, which
    # swallowed the rest of a list fed to the loop on stdin.
    local -a videos=() waiting=()
    local busy
    mapfile -t videos < "$list"
    SYNC_RETRANSCRIBE=1
    for video in "${videos[@]}"; do
        [ -n "$video" ] || continue
        check_runtime
        TOTAL_SCANNED=$((TOTAL_SCANNED+1))
        busy="$SKIPPED_BUSY"
        process_video "$video" < /dev/null
        release_video
        [ "$SKIPPED_BUSY" -eq "$busy" ] || waiting+=("$video")
    done
    SYNC_RETRANSCRIBE=0
    rm -f "$list"
    # A video a translation was working on stays listed for the next run.
    [ "${#waiting[@]}" -eq 0 ] || printf '%s\n' "${waiting[@]}" > "$list"
}

extract_audio() {
    local VIDEO_FILE="$1"
    local MAP_ARG="$2"
    local OUTPUT_FILE="$3"

    ffmpeg -nostdin -i "${VIDEO_FILE}" -map "${MAP_ARG}" \
        -vn -ar 16000 -ac 1 -codec:a "${TRANSCRIBE_AUDIO_CODEC}" -b:a "${TRANSCRIBE_AUDIO_BITRATE}" \
        -y "${OUTPUT_FILE}" -loglevel quiet
}

extract_bilingual_audio() {
    local VIDEO_FILE="$1"
    local OUTPUT_FILE="$2"
    local _bil_index _bil_lang

    rm -f "${OUTPUT_FILE}" 2>/dev/null
    read -r _bil_index _bil_lang <<< "$(pick_audio_track "${VIDEO_FILE}" foreign)"
    extract_audio "${VIDEO_FILE}" "0:${_bil_index:-a:0}" "${OUTPUT_FILE}"
    [ -s "${OUTPUT_FILE}" ] && log "  Audio: using track ${_bil_index:-a:0} [${_bil_lang:--}]."
    [ -s "${OUTPUT_FILE}" ]
}

stitch_segment_srts() {
    local SEGMENT_DIR="$1"
    local OUTPUT_FILE="$2"
    local SEGMENT_SECONDS="$3"

    python3 - "$SEGMENT_DIR" "$OUTPUT_FILE" "$SEGMENT_SECONDS" <<'PYEOF'
import glob
import os
import re
import sys

segment_dir, output_file, segment_seconds = sys.argv[1], sys.argv[2], float(sys.argv[3])

def ts_to_sec(ts):
    ts = ts.strip().replace(",", ".")
    h, m, s = ts.split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)

def sec_to_ts(value):
    value = max(0.0, value)
    h = int(value // 3600)
    m = int((value % 3600) // 60)
    s = value % 60
    return f"{h:02d}:{m:02d}:{s:06.3f}".replace(".", ",")

def parse_srt(path):
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        content = fh.read().replace("\r\n", "\n").replace("\r", "\n")
    cues = []
    for block in re.split(r"\n{2,}", content.strip()):
        lines = [line.strip() for line in block.splitlines()]
        ts_i = next((i for i, line in enumerate(lines) if " --> " in line), None)
        if ts_i is None:
            continue
        try:
            start, end = [part.strip() for part in lines[ts_i].split(" --> ", 1)]
            text = "\n".join(lines[ts_i + 1:]).strip()
        except Exception:
            continue
        if text:
            cues.append((ts_to_sec(start), ts_to_sec(end), text))
    return cues

output = []
for path in sorted(glob.glob(os.path.join(segment_dir, "chunk_*.srt"))):
    match = re.search(r"chunk_(\d+)\.srt$", os.path.basename(path))
    index = int(match.group(1)) if match else 0
    offset = index * segment_seconds
    for start, end, text in parse_srt(path):
        output.append((start + offset, end + offset, text))

with open(output_file, "w", encoding="utf-8") as fh:
    for idx, (start, end, text) in enumerate(output, 1):
        fh.write(f"{idx}\n{sec_to_ts(start)} --> {sec_to_ts(end)}\n{text}\n\n")
PYEOF
}

upload_whisper_audio() {
    local AUDIO_FILE="$1"
    local OUTPUT_FILE="$2"
    local API_URL_PARAMS="$3"
    WHISPER_UPLOAD_RESULT=""

    local AUDIO_SIZE_MB
    AUDIO_SIZE_MB=$(( $(stat -c%s "$AUDIO_FILE") / 1024 / 1024 ))
    if [ "$OUTPUT_FORMAT" = "srt" ] && [ "$AUDIO_SIZE_MB" -gt "$WHISPER_UPLOAD_SPLIT_MB" ]; then
        local SEGMENT_DIR="/tmp/plexmind-whisper-segments-$$"
        mkdir -p "$SEGMENT_DIR"
        log "  Audio exceeds safe upload size (${AUDIO_SIZE_MB}MB > ${WHISPER_UPLOAD_SPLIT_MB}MB); segmenting into ${WHISPER_SEGMENT_SECONDS}s chunks."

        if ! ffmpeg -nostdin -i "$AUDIO_FILE" -f segment -segment_time "$WHISPER_SEGMENT_SECONDS" \
            -reset_timestamps 1 -c copy "${SEGMENT_DIR}/chunk_%03d.${TRANSCRIBE_AUDIO_EXT}" -loglevel quiet; then
            rm -rf "$SEGMENT_DIR"
            return 2
        fi

        local CHUNK CHUNK_OUT HTTP_STATUS CURL_EXIT SPOKEN_CHUNKS=0
        for CHUNK in "${SEGMENT_DIR}"/chunk_*.${TRANSCRIBE_AUDIO_EXT}; do
            [ -f "$CHUNK" ] || continue
            throttle_if_needed
            CHUNK_OUT="${CHUNK%.*}.srt"
            log "  Uploading chunk ${CHUNK##*/}..."
            HTTP_STATUS=$(curl -s -w "%{http_code}" -o "$CHUNK_OUT" \
                --connect-timeout 60 --max-time 7200 \
                --retry 2 --retry-delay 2 --retry-connrefused --retry-max-time 14400 \
                -X POST -F "audio_file=@${CHUNK}" "${API_URL_PARAMS}")
            CURL_EXIT=$?
            if [ $CURL_EXIT -ne 0 ]; then
                rm -rf "$SEGMENT_DIR"
                return 10
            fi
            if [ "$HTTP_STATUS" != "200" ]; then
                rm -rf "$SEGMENT_DIR"
                WHISPER_UPLOAD_RESULT="$HTTP_STATUS"
                return 20
            fi
            # An answered chunk with no cues is a stretch without speech
            # (end credits, a short last chunk), not a failed file.
            if [ -s "$CHUNK_OUT" ] && grep -qF -- '-->' "$CHUNK_OUT"; then
                SPOKEN_CHUNKS=$((SPOKEN_CHUNKS + 1))
            else
                log "  Chunk ${CHUNK##*/} has no speech."
            fi
        done

        if [ "$SPOKEN_CHUNKS" -eq 0 ] || ! stitch_segment_srts "$SEGMENT_DIR" "$OUTPUT_FILE" "$WHISPER_SEGMENT_SECONDS"; then
            rm -rf "$SEGMENT_DIR"
            return 30
        fi
        rm -rf "$SEGMENT_DIR"
        return 0
    fi

    local HTTP_STATUS CURL_EXIT
    HTTP_STATUS=$(curl -s -w "%{http_code}" -o "${OUTPUT_FILE}" \
        --connect-timeout 60 --max-time 7200 \
        --retry 2 --retry-delay 2 --retry-connrefused --retry-max-time 14400 \
        -X POST -F "audio_file=@${AUDIO_FILE}" "${API_URL_PARAMS}")
    CURL_EXIT=$?
    if [ $CURL_EXIT -ne 0 ]; then
        return 10
    fi
    if [ "$HTTP_STATUS" != "200" ]; then
        WHISPER_UPLOAD_RESULT="$HTTP_STATUS"
        return 20
    fi
    return 0
}

# Whisper can get stuck. It hears music where the file begins, writes a stock
# line there ("Thank you for watching", in the language it was asked for), and
# because each stretch of audio is given the text before it, writes that line
# to the end: a 24-minute episode came back as one line 19 times, and nothing
# was left of it after the clean-up. With its voice filter Whisper is not
# given the stretches without a voice, so it has nothing to make that line of.
#
# The second ask is made only when the first answer is stuck, and its answer
# is used only when it is less stuck, so every other transcript stays as
# Whisper first wrote it. A model the router uses in Whisper's place has no
# such filter and would answer the same again: it is not asked.
ask_again_if_stuck() {
    local AUDIO_FILE="$1" OUTPUT_FILE="$2" API_URL_PARAMS="$3" LANG_CODE="${4:-}"
    [ "$WHISPER_STUCK_RETRY" = "1" ] && [ "$OUTPUT_FORMAT" = "srt" ] || return 0
    [ -s "$OUTPUT_FILE" ] && [ -s "$AUDIO_FILE" ] || return 0
    local STUCK AGAIN_STUCK AGAIN_FILE="/tmp/transcribe_again_$$.srt"
    STUCK=$(python3 "$(script_helper whisper_cues.py)" stuck "$OUTPUT_FILE" 2>/dev/null); STUCK="${STUCK:-0}"
    [ "$STUCK" -gt 0 ] 2>/dev/null || return 0
    [ -n "${ASR_ROUTES_READ:-}" ] || read_asr_routes
    if [ "$(asr_model_for "$LANG_CODE")" != "whisper" ]; then
        log "  Stuck: the same line for ${STUCK}s, from a model that has no voice filter; it is not asked again."
        return 0
    fi
    log "  Stuck: Whisper wrote the same line for ${STUCK}s; asking once more with its voice filter..."
    rm -f "$AGAIN_FILE"
    if upload_whisper_audio "$AUDIO_FILE" "$AGAIN_FILE" "${API_URL_PARAMS}&vad_filter=true" \
        && [ -s "$AGAIN_FILE" ] && grep -qF -- '-->' "$AGAIN_FILE"; then
        AGAIN_STUCK=$(python3 "$(script_helper whisper_cues.py)" stuck "$AGAIN_FILE" 2>/dev/null)
        if [ "${AGAIN_STUCK:-$STUCK}" -lt "$STUCK" ] 2>/dev/null && cat "$AGAIN_FILE" > "$OUTPUT_FILE"; then
            rm -f "$AGAIN_FILE"
            log "  Stuck: the second answer has $(grep -cF -- '-->' "$OUTPUT_FILE") line(s) and is used."
            return 0
        fi
    fi
    rm -f "$AGAIN_FILE"
    WHISPER_UPLOAD_RESULT=""
    log "  Stuck: the second answer was no better; the first is kept."
    return 0
}

# Records a failed Whisper upload. The marker counts every attempt; the video
# is quarantined once, by the failure that uses up its last retry.
record_transient_failure() {
    local VIDEO_FILE="$1" MARKER_FILE="$2" REASON="$3" MARKER_REASON MARKER_COUNT
    # A failure while Whisper itself is down says nothing about this video:
    # stop instead of spending its retries (and those of the videos after it).
    if ! health_check_api; then
        log "FATAL: Whisper API unrecoverable; ${VIDEO_FILE##*/} is not marked failed."
        exit 1
    fi
    FILES_SINCE_HEALTH_CHECK=0
    # Whisper answers but every upload fails (out of GPU memory, say): after a
    # few in a row it is Whisper, not the videos. Stop without spending their
    # retries; a whole backlog used to be quarantined in three nights.
    CONSECUTIVE_UPLOAD_FAILURES=$((CONSECUTIVE_UPLOAD_FAILURES + 1))
    if [ "$CONSECUTIVE_UPLOAD_FAILURES" -ge "${WHISPER_FAILURE_LIMIT:-3}" ]; then
        log "FATAL: ${CONSECUTIVE_UPLOAD_FAILURES} Whisper uploads failed in a row (${REASON}); stopping. ${VIDEO_FILE##*/} is not marked failed."
        local m
        for m in "${UPLOAD_FAILURE_MARKERS[@]}"; do unwrite_failed_marker "$m"; done
        exit 1
    fi
    UPLOAD_FAILURE_MARKERS+=("$MARKER_FILE")
    write_failed_marker "$MARKER_FILE" "$REASON"; FAILED_THIS_RUN=$((FAILED_THIS_RUN+1))
    read_failed_marker "$MARKER_FILE"
    if [ "$MARKER_COUNT" -ge "$MAX_RETRIES_SOFT" ]; then
        quarantine_video "$VIDEO_FILE" "$REASON"
    fi
}

CONSECUTIVE_UPLOAD_FAILURES=0
UPLOAD_FAILURE_MARKERS=()
# Takes back the failure count a run's breaker-stopped uploads added.
unwrite_failed_marker() {
    local marker="$1" MARKER_REASON MARKER_COUNT
    [ -f "$marker" ] || return 0
    read_failed_marker "$marker"
    if [ "${MARKER_COUNT:-1}" -le 1 ]; then
        rm -f "$marker"
    else
        printf '%s\n%s\n' "$MARKER_REASON" "$((MARKER_COUNT - 1))" > "$marker"
    fi
    FAILED_THIS_RUN=$((FAILED_THIS_RUN > 0 ? FAILED_THIS_RUN - 1 : 0))
}

# --- TITLE LISTS ---
# Prints bilingual or reality for a file name on one of the two title lists,
# which decide the language without a look at the audio; else nothing.
vip_kind() {
    local name="$1" t
    for t in "${KNOWN_BILINGUAL_TITLES[@]}"; do
        [[ "$name" == *"$t"* ]] && { echo bilingual; return; }
    done
    for t in "${KNOWN_ENGLISH_REALITY_TITLES[@]}"; do
        [[ "$name" == *"$t"* ]] && { echo reality; return; }
    done
}

# --- LANGUAGE PROFILER ---
# What is spoken in an audio track that has no language tag: five 30-second
# samples across the video go to the speech service with no language named,
# and the language it reports for each one is a vote.
# Sets PROFILE_LANG to "en", to another language code, to nothing for a video
# too short to sample, or to "?" when the speech service answered too few of
# the samples to tell; PROFILE_SENT to the samples sent and PROFILE_ANSWERS to
# those it answered.
profile_audio_language() {
    local VIDEO_FILE="$1" AUDIO_MAP="$2" DURATION
    PROFILE_LANG=""; PROFILE_ANSWERS=0; PROFILE_SENT=0
    DURATION=$(ffprobe -v error -show_entries format=duration \
        -of default=noprint_wrappers=1:nokey=1 "${VIDEO_FILE}" | awk '{print int($1)}')
    if ! { [ -n "$DURATION" ] && [ "$DURATION" -gt 300 ]; }; then
        log "Too short for profiling. Default: English."
        return 0
    fi
    # Each sample votes; a sample that could not be transcribed does not. A
    # song or one foreign scene must not decide the file.
    local FOREIGN_VOTES=0 ENGLISH_VOTES=0 FIRST_FOREIGN="" PERCENT
    for PERCENT in 15 30 50 70 85; do
        local ST=$(( DURATION * PERCENT / 100 ))
        local TS="/tmp/sample_${PERCENT}_$$.wav"
        local JSON_FILE="/tmp/profile_${PERCENT}_$$.json"
        ffmpeg -nostdin -ss "$ST" -i "${VIDEO_FILE}" \
            -map "$AUDIO_MAP" -t 30 -vn -acodec pcm_s16le -ar 16000 -ac 1 \
            -y "$TS" -loglevel quiet
        local DL CODE=""
        if [ -s "$TS" ]; then
            PROFILE_SENT=$((PROFILE_SENT+1))
            CODE=$(curl -s -w '%{http_code}' --connect-timeout 30 --max-time 300 -X POST -F "audio_file=@${TS}" \
                "${WHISPER_API_URL}?task=transcribe&output=json" -o "$JSON_FILE")
        fi
        # Only an answer to the sample is a vote. An error is not: the router's
        # "that model could not start" is JSON too, with no words in it, and
        # used to be read as a sample in which English was heard.
        [ "$CODE" = "200" ] || rm -f "$JSON_FILE"
        DL=$(python3 - "$JSON_FILE" <<'PYEOF'
import json, sys, unicodedata
path = sys.argv[1]
try:
    data = json.load(open(path, 'r', encoding='utf-8', errors='replace'))
except Exception:
    raise SystemExit  # no answer: no vote
lang = str(data.get('language') or '').strip().lower()
if lang:
    print(lang)
    raise SystemExit
text = str(data.get('text') or '')
letters = [c for c in text if unicodedata.category(c).startswith('L')]
non_ascii = [c for c in letters if ord(c) > 127]
if not letters or len(non_ascii) / max(len(letters), 1) < 0.25:
    print('en')
    raise SystemExit
hangul = sum(1 for c in non_ascii if '가' <= c <= '힯' or 'ᄀ' <= c <= 'ᇿ')
kana = sum(1 for c in non_ascii if '぀' <= c <= 'ヿ')
arabic = sum(1 for c in non_ascii if '؀' <= c <= 'ۿ')
cjk = sum(1 for c in non_ascii if '一' <= c <= '鿿')
if hangul >= max(kana, arabic, cjk): print('ko')
elif kana >= max(hangul, arabic, cjk): print('ja')
elif arabic >= max(hangul, kana, cjk): print('ar')
elif cjk: print('zh')
else: print('en')
PYEOF
        )
        DL=$(normalize_lang_code "$DL")
        # Chinese is all this listening says. Which Chinese, Mandarin or
        # Cantonese, is asked of the model that writes it down, when the
        # video's turn comes (tell_chinese_apart).
        [ "$DL" != "yue" ] || DL="zh"
        rm -f "$TS" "$JSON_FILE"
        if [ -z "$DL" ]; then
            log "  -> ${PERCENT}%: [no answer]"
        elif [ "$DL" != "en" ]; then
            log "  -> ${PERCENT}%: [${DL}]"
            FOREIGN_VOTES=$((FOREIGN_VOTES+1))
            [ -z "$FIRST_FOREIGN" ] && FIRST_FOREIGN="$DL"
        else
            log "  -> ${PERCENT}%: [en]"
            ENGLISH_VOTES=$((ENGLISH_VOTES+1))
        fi
    done
    PROFILE_ANSWERS=$((FOREIGN_VOTES + ENGLISH_VOTES))
    if [ "$PROFILE_SENT" -gt 0 ] && [ "$PROFILE_ANSWERS" -lt $(( (PROFILE_SENT + 1) / 2 )) ]; then
        # Fewer than half of the samples came back: that says something about
        # the speech service, nothing about the video. No verdict, and above
        # all not "English" (which this used to be).
        PROFILE_LANG="?"
    elif [ "$FOREIGN_VOTES" -ge 2 ] && [ "$FOREIGN_VOTES" -gt "$ENGLISH_VOTES" ]; then
        PROFILE_LANG="$FIRST_FOREIGN"
    else
        PROFILE_LANG="en"
    fi
}

# --- CHINESE: MANDARIN OR CANTONESE ---
# Cantonese is written down by its own speech model, as Cantonese
# (Title.yue.srt); the translation job then puts it into written Chinese
# (Title.zh.srt), the subtitle a Cantonese film is read with. Asked for as
# Chinese, Cantonese speech was filed as the Chinese subtitle as it stood.
#
# True when that can be done here: CANTONESE_AUDIO is not 0, and the speech
# router sends Cantonese (yue) to a model other than Whisper. A plain Whisper
# service, or a router told yue=whisper, is asked for Chinese, as before: not
# every Whisper model knows the code yue, and one that does not refuses the
# request.
# The router must also be one that takes a hint with /detect-language (it says
# so in /health): an older one would load Whisper for the question, for every
# Chinese video.
cantonese_route() {
    cantonese_apart || return 1
    [ -n "${ASR_ROUTES_READ:-}" ] || read_asr_routes
    [ -n "${ASR_NAMES_LANGUAGE:-}" ] && [ "$(asr_model_for yue)" != "whisper" ]
}

# Asks the speech service which Chinese is spoken in VIDEO: five 30-second
# samples go to its /detect-language with the hint zh. The router hands that
# to the model that writes Chinese down, which names the language itself, so
# no other model is loaded for the question. Sets CHINESE_KIND to yue or zh,
# or to nothing when fewer than two samples were answered with either, and
# CHINESE_VOTES to "<Cantonese> of <answers>". A sample in which another
# language or none was heard (a song, a scene in English) is no vote.
which_chinese() {
    local VIDEO_FILE="$1" AUDIO_MAP="$2" DURATION PERCENT ST TS JSON_FILE CODE DL cantonese=0 answers=0
    CHINESE_KIND=""; CHINESE_VOTES="0 of 0"
    DURATION=$(ffprobe -v error -show_entries format=duration \
        -of default=noprint_wrappers=1:nokey=1 "${VIDEO_FILE}" | awk '{print int($1)}')
    [ -n "$DURATION" ] && [ "$DURATION" -gt 90 ] || return 0
    for PERCENT in 15 30 50 70 85; do
        ST=$(( DURATION * PERCENT / 100 ))
        TS="/tmp/chinese_${PERCENT}_$$.wav"
        JSON_FILE="/tmp/chinese_${PERCENT}_$$.json"
        ffmpeg -nostdin -ss "$ST" -i "${VIDEO_FILE}" \
            -map "$AUDIO_MAP" -t 30 -vn -acodec pcm_s16le -ar 16000 -ac 1 \
            -y "$TS" -loglevel quiet
        CODE=""; DL=""
        if [ -s "$TS" ]; then
            CODE=$(curl -s -w '%{http_code}' --connect-timeout 30 --max-time 300 -X POST -F "audio_file=@${TS}" \
                "${WHISPER_API_URL%/asr}/detect-language?hint=zh" -o "$JSON_FILE")
        fi
        if [ "$CODE" = "200" ]; then
            DL=$(python3 -c '
import json, sys
try:
    print(str(json.load(open(sys.argv[1], encoding="utf-8", errors="replace")).get("language_code") or "").strip().lower())
except Exception:
    pass
' "$JSON_FILE" 2>/dev/null)
        fi
        rm -f "$TS" "$JSON_FILE"
        case "$(normalize_lang_code "$DL")" in
            yue) cantonese=$((cantonese+1)); answers=$((answers+1)) ;;
            zh)  answers=$((answers+1)) ;;
        esac
    done
    CHINESE_VOTES="${cantonese} of ${answers}"
    [ "$answers" -ge 2 ] || return 0
    if [ $((cantonese * 2)) -gt "$answers" ]; then CHINESE_KIND="yue"; else CHINESE_KIND="zh"; fi
}

# Sets SPOKEN_CHINESE to yue or zh for a video whose audio is Chinese. In
# this order: the track's tag or title (pick_audio_track prints yue or cmn
# for a track that says which), what an earlier run found out
# (audio_languages.tsv: yue, or cmn for Mandarin), and then the speech
# service's answer for five samples, which is remembered. When nothing says:
# zh, as Chinese has always been filed.
tell_chinese_apart() {
    local video="$1" audio_map="$2" raw_tag="$3"
    SPOKEN_CHINESE="zh"
    cantonese_route || return 0
    case "$raw_tag" in
        yue) SPOKEN_CHINESE="yue"; log "  Chinese: the audio track is marked Cantonese."; return 0 ;;
        cmn) log "  Chinese: the audio track is marked Mandarin."; return 0 ;;
    esac
    case "$(heard_audio_language "$video")" in
        yue) SPOKEN_CHINESE="yue"; log "  Chinese: Cantonese, as an earlier run heard."; return 0 ;;
        cmn) return 0 ;;
    esac
    which_chinese "$video" "$audio_map"
    case "$CHINESE_KIND" in
        yue)
            SPOKEN_CHINESE="yue"
            remember_audio_language "$video" yue
            log "  Chinese: Cantonese was heard in ${CHINESE_VOTES} samples; it is written down as Cantonese."
            ;;
        zh)
            remember_audio_language "$video" cmn
            log "  Chinese: Mandarin (Cantonese was heard in ${CHINESE_VOTES} samples)."
            ;;
        *)
            log "  Chinese: the speech service did not say whether this is Mandarin or Cantonese (${CHINESE_VOTES} samples); it is written down as Chinese."
            ;;
    esac
}

# --- A LANGUAGE CHECK THAT GOT NO ANSWER ---
# The video is left as it is, with no failure marker, and waits for a later
# run: guessing English here would put an English transcript on, say, a Chinese
# film. After two such videos in a row the check is not tried again in this
# run (each try costs five requests that may each wait for a model to load).
UNHEARD=0
UNHEARD_IN_A_ROW=0
language_check_down() { [ "$UNHEARD_IN_A_ROW" -ge 2 ]; }
leave_unheard() {
    local VIDEO_FILE="$1"
    UNHEARD=$((UNHEARD+1)); UNHEARD_IN_A_ROW=$((UNHEARD_IN_A_ROW+1))
    log "WARNING: the speech service answered ${PROFILE_ANSWERS} of ${PROFILE_SENT} language samples of ${VIDEO_FILE##*/}. It is left for a later run, not taken for English."
    if [ "$UNHEARD_IN_A_ROW" -eq 2 ]; then
        log "WARNING: two language checks in a row got no answer; videos with untagged audio are left for a later run from here on."
    fi
    # If the service is down altogether, stop rather than go on to time out
    # on every video after this one.
    health_check_api || { log "FATAL: API unrecoverable."; exit 1; }
}
skip_unheard() {
    UNHEARD=$((UNHEARD+1))
    log "Left for a later run (the language check is not answering): ${1##*/}"
}

# --- THE CHECKS THAT NEED NO SPEECH MODEL ---
# True when VIDEO needs nothing more: a subtitle settles it, or a failure of an
# earlier run holds it back. Counts and tidies up as it goes. With "peek" a
# retry that is due is not announced yet: the video then waits for its batch,
# and process_video announces the retry when its turn comes.
video_needs_nothing() {
    local VIDEO_FILE="$1" PEEK="${2:-}"
    [ -f "$VIDEO_FILE" ] || return 0
    local BASENAME_WITH_EXT="${VIDEO_FILE##*/}" DIR_PATH="${VIDEO_FILE%/*}"
    local BASE="${DIR_PATH}/${BASENAME_WITH_EXT%.*}" LANG_TAG="${TRANSCRIPTION_LANGUAGE}"
    local FAILED_MARKER_FILE="${BASE}.ai.failed" SUB_SOURCE MARKER_REASON MARKER_COUNT

    # A subtitle (from an earlier run, or from Bazarr) settles the video, so
    # a failure marker left beside it is stale.
    if transcript_settled "$VIDEO_FILE" "$BASE"; then
        rm -f "$FAILED_MARKER_FILE"
        SKIPPED_EXISTING=$((SKIPPED_EXISTING+1)); return 0
    fi
    # So does a subtitle in this language Plex can already show: a track
    # inside the file, or one Plex lists (including ones Plex downloaded).
    # After the sync check moved a subtitle away, Plex can still list it for a
    # while; only a track inside the file counts then.
    if SUB_SOURCE=$(existing_subtitle_source "$VIDEO_FILE" "$LANG_TAG") \
            && ! { [ "${SYNC_RETRANSCRIBE:-0}" = "1" ] && [ "$SUB_SOURCE" = "Plex" ]; }; then
        log "SKIP: ${BASENAME_WITH_EXT} already has a ${LANG_TAG} subtitle (${SUB_SOURCE})."
        rm -f "$FAILED_MARKER_FILE"
        SKIPPED_EXISTING=$((SKIPPED_EXISTING+1)); return 0
    fi

    # A failure is quarantined once, when it is recorded, not on every skip.
    if [ -f "$FAILED_MARKER_FILE" ]; then
        [ "$PEEK" = "peek" ] && failed_marker_retryable "$FAILED_MARKER_FILE" && return 1
        if ! retry_failed "$FAILED_MARKER_FILE"; then
            SKIPPED_FAILED=$((SKIPPED_FAILED+1)); return 0
        fi
    fi
    return 1
}

# --- PROCESS VIDEO ---
process_video() {
    local VIDEO_FILE="$1"
    [ ! -f "$VIDEO_FILE" ] && return

    local BASENAME_WITH_EXT DIR_PATH BASENAME_NO_EXT LANG_TAG
    BASENAME_WITH_EXT="${VIDEO_FILE##*/}"
    DIR_PATH="${VIDEO_FILE%/*}"
    BASENAME_NO_EXT="${BASENAME_WITH_EXT%.*}"
    LANG_TAG="${TRANSCRIPTION_LANGUAGE}"

    local FINAL_OUTPUT_FILE="${DIR_PATH}/${BASENAME_NO_EXT}.${LANG_TAG}.srt"
    local TEMP_OUTPUT_FILE="${DIR_PATH}/${BASENAME_NO_EXT}.ai.srt"
    local FAILED_MARKER_FILE="${DIR_PATH}/${BASENAME_NO_EXT}.ai.failed"

    # --- EXISTING SUBS AND RETRY CHECK ---
    # A video whose older transcript is being made again (OLDER TRANSCRIPTS
    # below) is here because it has one.
    if [ "$REDO_PASS" != 1 ]; then
        video_needs_nothing "$VIDEO_FILE" && return
        # From here on the video is this run's (transcribe_video lets go of
        # it). One a translation is working on right now waits for a later
        # run: no failure marker, it did not fail.
        if ! claim_video "${DIR_PATH}/${BASENAME_NO_EXT}"; then
            log "BUSY: ${BASENAME_WITH_EXT} is being translated right now; it is transcribed on a later run."
            SKIPPED_BUSY=$((SKIPPED_BUSY+1)); return
        fi
        # What a translation finished a moment ago may have settled it.
        if [ "${SYNC_RETRANSCRIBE:-0}" != "1" ] && transcript_settled "$VIDEO_FILE" "${DIR_PATH}/${BASENAME_NO_EXT}"; then
            SKIPPED_EXISTING=$((SKIPPED_EXISTING+1)); return
        fi
    fi

    # --- HEALTH CHECK ---
    FILES_SINCE_HEALTH_CHECK=$((FILES_SINCE_HEALTH_CHECK + 1))
    if [ "$FILES_SINCE_HEALTH_CHECK" -ge "$HEALTH_CHECK_INTERVAL" ]; then
        health_check_api || { log "FATAL: API unrecoverable."; exit 1; }
        FILES_SINCE_HEALTH_CHECK=0
    fi

    throttle_if_needed
    log "--------------------------------------------------------"
    log "Processing: ${BASENAME_WITH_EXT}"
    local START_JOB_TIME PROCESSING_MODE DETECTED_FOREIGN_LANG
    START_JOB_TIME=$(date +%s)
    PROCESSING_MODE="ENGLISH"
    DETECTED_FOREIGN_LANG=""

    # --- VIP CHECK ---
    local IS_BIL=false IS_REAL=false
    case "$(vip_kind "$BASENAME_WITH_EXT")" in
        bilingual) IS_BIL=true ;;
        reality) IS_REAL=true ;;
    esac

    # The track every step below uses (global: score_confidence samples it too).
    local AUDIO_INDEX AUDIO_TAG
    read -r AUDIO_INDEX AUDIO_TAG <<< "$(pick_audio_track "${VIDEO_FILE}")"
    AUDIO_MAP="0:${AUDIO_INDEX:-a:0}"
    [ "${AUDIO_TAG:--}" = "-" ] && AUDIO_TAG=""

    if [ "$IS_BIL" = true ]; then
        log "Step 1/5: Bilingual VIP!"; PROCESSING_MODE="BILINGUAL_VIP"
    elif [ "$IS_REAL" = true ]; then
        log "Step 1/5: English Reality VIP!"
    else
        # --- LANGUAGE PROFILER ---
        local PRIMARY_AUDIO_LANG
        PRIMARY_AUDIO_LANG=$(normalize_lang_code "$AUDIO_TAG")

        if [ "$PRIMARY_AUDIO_LANG" = "en" ]; then
            log "Step 1/5: Audio track ${AUDIO_INDEX} tagged [en]"
            log "Verdict: ENGLISH"
        elif [ -n "$PRIMARY_AUDIO_LANG" ]; then
            log "Step 1/5: Audio metadata language [${PRIMARY_AUDIO_LANG}]"
            log "Verdict: FOREIGN [${PRIMARY_AUDIO_LANG}]"
            PROCESSING_MODE="FOREIGN"
            DETECTED_FOREIGN_LANG="$PRIMARY_AUDIO_LANG"
        else
            # No usable tag. What was heard in the track stands in for one:
            # by this run's listening (LISTEN FIRST below), or by an earlier
            # run. Nothing heard yet: listen now.
            local HEARD="${LISTENED["$VIDEO_FILE"]:-}"
            [ -n "$HEARD" ] || HEARD=$(normalize_lang_code "$(heard_audio_language "$VIDEO_FILE")")
            if [ "$HEARD" = "-" ]; then
                log "Step 1/5: No language was heard in the untagged audio (see the listening above). Default: English."
                HEARD=""
            elif [ -n "$HEARD" ]; then
                log "Step 1/5: Audio track ${AUDIO_INDEX:-a:0} has no language tag; [${HEARD}] was heard in it."
            else
                if language_check_down; then
                    skip_unheard "$VIDEO_FILE"; return
                fi
                log "Step 1/5: AI Language Profiler..."
                profile_audio_language "$VIDEO_FILE" "$AUDIO_MAP"
                if [ "$PROFILE_LANG" = "?" ]; then
                    leave_unheard "$VIDEO_FILE"; return
                fi
                [ "$PROFILE_ANSWERS" -eq 0 ] || UNHEARD_IN_A_ROW=0
                HEARD="$PROFILE_LANG"
            fi
            if [ -n "$HEARD" ] && [ "$HEARD" != "en" ]; then
                log "Verdict: FOREIGN [${HEARD}]"; PROCESSING_MODE="FOREIGN"
                DETECTED_FOREIGN_LANG="$HEARD"
                # The track has no tag, so only listening tells what is
                # spoken. Remember it: a subtitle in that language then
                # settles the video, on this run and on every later one.
                # (It used to be transcribed again each night, over the
                # subtitle that was already there.)
                remember_audio_language "$VIDEO_FILE" "$HEARD"
                if has_subtitle_for_audio "${DIR_PATH}/${BASENAME_NO_EXT}" "$HEARD"; then
                    log "SKIP: ${BASENAME_WITH_EXT} already has a ${HEARD} subtitle beside it; its untagged audio is ${HEARD}, remembered for later runs."
                    rm -f "$FAILED_MARKER_FILE"
                    SKIPPED_EXISTING=$((SKIPPED_EXISTING+1)); return
                fi
            elif [ -n "$HEARD" ]; then
                log "Verdict: ENGLISH"
            fi
        fi
    fi

    # Chinese: Mandarin or Cantonese? Cantonese goes to its own speech model
    # and becomes Title.yue.srt (see CHINESE: MANDARIN OR CANTONESE above).
    if [ "$PROCESSING_MODE" = "FOREIGN" ] && chinese_family "$DETECTED_FOREIGN_LANG"; then
        tell_chinese_apart "$VIDEO_FILE" "$AUDIO_MAP" "$AUDIO_TAG"
        DETECTED_FOREIGN_LANG="$SPOKEN_CHINESE"
    fi

    # --- EXTRACT AUDIO ---
    [ -f "$TEMP_OUTPUT_FILE" ] && rm -f "$TEMP_OUTPUT_FILE"
    rm -f "${TEMP_AUDIO_FILE}"
    log "Step 2/5: Extracting audio..."

    if [ "$PROCESSING_MODE" = "BILINGUAL_VIP" ]; then
        extract_bilingual_audio "${VIDEO_FILE}" "${TEMP_AUDIO_FILE}"
    else
        # A failed ffmpeg (a full /tmp, say) can leave a partial file that
        # would be transcribed and published as the whole video.
        extract_audio "${VIDEO_FILE}" "$AUDIO_MAP" "${TEMP_AUDIO_FILE}" || rm -f "${TEMP_AUDIO_FILE}"
    fi

    if [ ! -s "${TEMP_AUDIO_FILE}" ]; then
        log "ERROR: No audio extracted."
        write_failed_marker "$FAILED_MARKER_FILE" "$FAIL_EMPTY_AUDIO"; FAILED_THIS_RUN=$((FAILED_THIS_RUN+1))
        quarantine_video "$VIDEO_FILE" "$FAIL_EMPTY_AUDIO"
        return
    fi

    local AUDIO_SIZE_MB=$(( $(stat -c%s "$TEMP_AUDIO_FILE") / 1024 / 1024 ))
    if [ "$AUDIO_SIZE_MB" -gt "$MAX_FILE_SIZE_MB" ]; then
        log "SKIP: Audio too large (${AUDIO_SIZE_MB}MB)."
        SKIPPED_SIZE=$((SKIPPED_SIZE+1))
        rm -f "$TEMP_AUDIO_FILE"
        return
    fi

    # --- API CALL ---
    local ENCODED_PROMPT="" PROMPT="$INITIAL_PROMPT" CAST_PROMPT=""
    # Whisper spells names it has been told about: start the prompt with the
    # show's title and cast from Plex.
    if [ "$PROCESSING_MODE" = "ENGLISH" ] && [ "${WHISPER_CAST_PROMPT:-0}" = "1" ]; then
        CAST_PROMPT=$(python3 "$(script_helper subtitle_review.py)" prompt "$VIDEO_FILE" "$INITIAL_PROMPT" < /dev/null 2>/dev/null) \
            && [ -n "$CAST_PROMPT" ] && { PROMPT="$CAST_PROMPT"; log "  Prompt: cast names from Plex"; }
    fi
    if [ -n "$PROMPT" ]; then
        ENCODED_PROMPT=$(python3 -c "import urllib.parse,sys; print(urllib.parse.quote(sys.argv[1]))" \
            "$PROMPT" 2>/dev/null \
            || printf '%s' "$PROMPT" | sed 's/ /%20/g; s/!/%21/g; s/,/%2C/g')
    fi

    local API_URL_PARAMS REQUEST_LANG=""
    case "$PROCESSING_MODE" in
        ENGLISH)
            API_URL_PARAMS="${WHISPER_API_URL}?task=transcribe&output=${OUTPUT_FORMAT}&language=en"
            [ -n "$ENCODED_PROMPT" ] && API_URL_PARAMS="${API_URL_PARAMS}&initial_prompt=${ENCODED_PROMPT}"
            REQUEST_LANG="en"
            ;;
        FOREIGN)
            API_URL_PARAMS="${WHISPER_API_URL}?task=transcribe&output=${OUTPUT_FORMAT}&language=${DETECTED_FOREIGN_LANG}"
            REQUEST_LANG="$DETECTED_FOREIGN_LANG"
            ;;
        BILINGUAL_VIP)
            API_URL_PARAMS="${WHISPER_API_URL}?task=transcribe&output=${OUTPUT_FORMAT}"
            ;;
    esac

    log "Step 3/5: Uploading audio (${AUDIO_SIZE_MB}MB)..."
    local UPLOAD_EXIT
    upload_whisper_audio "${TEMP_AUDIO_FILE}" "${TEMP_OUTPUT_FILE}" "${API_URL_PARAMS}"
    UPLOAD_EXIT=$?
    # While the audio is still here: one line over and over is asked again.
    [ $UPLOAD_EXIT -eq 0 ] && ask_again_if_stuck "${TEMP_AUDIO_FILE}" "${TEMP_OUTPUT_FILE}" "${API_URL_PARAMS}" "$REQUEST_LANG"
    # Keep audio for BILINGUAL_VIP — may need it for translate pass
    [ "$PROCESSING_MODE" != "BILINGUAL_VIP" ] && rm -f "$TEMP_AUDIO_FILE"

    if [ $UPLOAD_EXIT -eq 10 ]; then
        log "ERROR: Curl failed during Whisper upload."
        rm -f "$TEMP_OUTPUT_FILE" 2>/dev/null
        record_transient_failure "$VIDEO_FILE" "$FAILED_MARKER_FILE" "$FAIL_CURL_TIMEOUT"
        return
    fi
    if [ $UPLOAD_EXIT -eq 20 ]; then
        log "ERROR: API HTTP ${WHISPER_UPLOAD_RESULT:-unknown}"
        rm -f "$TEMP_OUTPUT_FILE" 2>/dev/null
        record_transient_failure "$VIDEO_FILE" "$FAILED_MARKER_FILE" "$FAIL_API_ERROR"
        return
    fi
    if [ $UPLOAD_EXIT -ne 0 ]; then
        log "ERROR: Whisper upload failed while preparing or stitching segmented audio."
        rm -f "$TEMP_OUTPUT_FILE" 2>/dev/null
        write_failed_marker "$FAILED_MARKER_FILE" "$FAIL_INVALID_OUTPUT"; FAILED_THIS_RUN=$((FAILED_THIS_RUN+1))
        return
    fi
    if [ ! -s "$TEMP_OUTPUT_FILE" ] || ! grep -qF -- '-->' "$TEMP_OUTPUT_FILE"; then
        log "ERROR: Invalid SRT output."
        rm -f "$TEMP_OUTPUT_FILE"
        write_failed_marker "$FAILED_MARKER_FILE" "$FAIL_INVALID_OUTPUT"; FAILED_THIS_RUN=$((FAILED_THIS_RUN+1))
        return
    fi

    # --- STEP 4: POST-PROCESSING ---
    log "Step 4/5: Post-processing..."
    local REM
    REM=$(clean_hallucinations "$TEMP_OUTPUT_FILE"); REM="${REM:-0}"
    [ "$REM" -gt 0 ] && { log "  Hallucinations: -${REM}"; HALLUCINATIONS_CLEANED=$((HALLUCINATIONS_CLEANED + REM)); }
    detect_music_cues "$TEMP_OUTPUT_FILE" "strip" >/dev/null
    normalize_timestamps "$TEMP_OUTPUT_FILE" >/dev/null
    # A speech model in a loop writes one mark hundreds of times: the run goes.
    local MARK_RUNS
    MARK_RUNS=$(python3 "$(script_helper whisper_cues.py)" marks "$TEMP_OUTPUT_FILE" 2>/dev/null); MARK_RUNS="${MARK_RUNS:-0}"
    [ "$MARK_RUNS" -gt 0 ] 2>/dev/null && log "  Marks: took a run of repeated marks out of ${MARK_RUNS} line(s)"
    # One line per sentence instead of Whisper's cut points, so a conversation
    # is not merged into one line. Lines in a script written without spaces
    # (Chinese, Japanese) stay as the speech model cut them.
    local RESEGMENTED
    RESEGMENTED=$(python3 "$(script_helper whisper_cues.py)" resegment "$TEMP_OUTPUT_FILE" 2>/dev/null); RESEGMENTED="${RESEGMENTED:-0}"
    [ "$RESEGMENTED" -gt 0 ] 2>/dev/null && log "  Lines: rebuilt ${RESEGMENTED} stretch(es) of speech at sentence ends"
    # An English dub can keep lines in another language as spoken: translate
    # those stretches of audio into English with Whisper.
    if [ "$PROCESSING_MODE" = "ENGLISH" ] && [ "${TRANSLATE_FOREIGN_LINES:-1}" = "1" ]; then
        local FOREIGN_LINES
        FOREIGN_LINES=$(python3 "$(script_helper whisper_cues.py)" foreign "$TEMP_OUTPUT_FILE" "$VIDEO_FILE" "$AUDIO_MAP" "$WHISPER_API_URL" < /dev/null 2>/dev/null); FOREIGN_LINES="${FOREIGN_LINES:-0}"
        [ "$FOREIGN_LINES" -gt 0 ] 2>/dev/null && log "  Foreign lines: translated ${FOREIGN_LINES} line(s) into English"
    fi
    # Lines Whisper stretched over silence, filler it made up over music, and
    # (English only) lines with another script mixed in.
    local TIDIED TIDY_FLAG=""
    [ "$PROCESSING_MODE" = "ENGLISH" ] || TIDY_FLAG="--keep-foreign-script"
    TIDIED=$(python3 "$(script_helper subtitle_tidy.py)" english "$TEMP_OUTPUT_FILE" ${TIDY_FLAG:+"$TIDY_FLAG"} 2>/dev/null); TIDIED="${TIDIED:-0}"
    [ "$TIDIED" -gt 0 ] 2>/dev/null && log "  Timing: shortened or dropped ${TIDIED} line(s) Whisper stretched or made up"
    local READABILITY_FIXES
    READABILITY_FIXES=$(format_srt_readability "$TEMP_OUTPUT_FILE"); READABILITY_FIXES="${READABILITY_FIXES:-0}"
    [ "$READABILITY_FIXES" -gt 0 ] && log "  Readability formatting: ${READABILITY_FIXES} cue adjustment(s)"

    # --- STEP 5: VALIDATE + FINALIZE ---
    log "Step 5/5: Validate & finalize..."
    if ! validate_srt "$TEMP_OUTPUT_FILE"; then
        log "ERROR: Validation failed."
        rm -f "$TEMP_OUTPUT_FILE"
        write_failed_marker "$FAILED_MARKER_FILE" "$FAIL_VALIDATION"; FAILED_THIS_RUN=$((FAILED_THIS_RUN+1))
        quarantine_video "$VIDEO_FILE" "$FAIL_VALIDATION"
        return
    fi

    verify_encoding "$TEMP_OUTPUT_FILE"
    apply_watermark "$TEMP_OUTPUT_FILE"

    local OUTPUT_LANG="$LANG_TAG"
    [ "$PROCESSING_MODE" = "FOREIGN" ] && [ -n "$DETECTED_FOREIGN_LANG" ] && OUTPUT_LANG="$DETECTED_FOREIGN_LANG"
    FINAL_OUTPUT_FILE="${DIR_PATH}/${BASENAME_NO_EXT}.${OUTPUT_LANG}.srt"
    # Speech models write Chinese in Simplified characters; the subtitle gets
    # the characters chosen for Chinese, when somebody chose.
    chinese_script_pass "$TEMP_OUTPUT_FILE" "$(chinese_script_of "$OUTPUT_LANG")"

    # Title.ai-<lang>.srt marks a finished transcript that resume_partial may
    # promote; bilingual output only learns its language after detection below.
    if [ "$PROCESSING_MODE" != "BILINGUAL_VIP" ]; then
        mv "${TEMP_OUTPUT_FILE}" "${DIR_PATH}/${BASENAME_NO_EXT}.ai-${OUTPUT_LANG}.srt" || return
        TEMP_OUTPUT_FILE="${DIR_PATH}/${BASENAME_NO_EXT}.ai-${OUTPUT_LANG}.srt"
    fi
    finalize_subtitle_permissions "${TEMP_OUTPUT_FILE}" || return
    mv "${TEMP_OUTPUT_FILE}" "${FINAL_OUTPUT_FILE}" || return
    # The transcript is final here; the bilingual pass below is best-effort.
    rm -f "$FAILED_MARKER_FILE"
    CONSECUTIVE_UPLOAD_FAILURES=0; UPLOAD_FAILURE_MARKERS=()
    log "SUCCESS: ${FINAL_OUTPUT_FILE}"
    # Speech in another language: noted, so the translation job makes
    # subtitles from this transcript that its viewers can read.
    [ "$PROCESSING_MODE" != "FOREIGN" ] || note_foreign_transcript "$FINAL_OUTPUT_FILE"

    # --- BILINGUAL VIP: detect non-Latin → rename + translate pass ---
    if [ "$PROCESSING_MODE" = "BILINGUAL_VIP" ]; then
        local FOREIGN_LANG_CODE
        FOREIGN_LANG_CODE=$(python3 - "${FINAL_OUTPUT_FILE}" <<'PYEOF'
import re, sys, unicodedata

def detect_lang(path):
    try:
        with open(path, 'r', encoding='utf-8', errors='replace') as f:
            text = f.read()
    except Exception:
        return ''
    text = re.sub(r'\d+\n[\d:,]+ --> [\d:,]+\n', '', text)
    chars = [c for c in text if unicodedata.category(c).startswith('L')]
    if not chars:
        return ''
    non_ascii = [c for c in chars if ord(c) > 127]
    if not non_ascii or len(non_ascii) / len(chars) < 0.3:
        return ''
    hangul = sum(1 for c in non_ascii if '\uac00' <= c <= '\ud7af' or '\u1100' <= c <= '\u11ff')
    kana   = sum(1 for c in non_ascii if '\u3040' <= c <= '\u30ff' or '\u30a0' <= c <= '\u30ff')
    arabic = sum(1 for c in non_ascii if '\u0600' <= c <= '\u06ff')
    cjk    = sum(1 for c in non_ascii if '\u4e00' <= c <= '\u9fff')
    if hangul >= max(kana, arabic, cjk):
        print('ko')
    elif kana >= max(hangul, arabic, cjk):
        print('ja')
    elif arabic >= max(hangul, kana, cjk):
        print('ar')
    elif cjk:
        print('zh')

detect_lang(sys.argv[1])
PYEOF
        )

        if [ -n "$FOREIGN_LANG_CODE" ]; then
            local FOREIGN_SRT="${DIR_PATH}/${BASENAME_NO_EXT}.${FOREIGN_LANG_CODE}.srt"
            mv "${FINAL_OUTPUT_FILE}" "${FOREIGN_SRT}"
            chinese_script_pass "${FOREIGN_SRT}" "$(chinese_script_of "$FOREIGN_LANG_CODE")"
            finalize_subtitle_permissions "${FOREIGN_SRT}" || return
            log "  Non-Latin detected [${FOREIGN_LANG_CODE}] — renamed to ${FOREIGN_SRT##*/}"

            # Translate pass → .en.srt
            if [ ! -s "${TEMP_AUDIO_FILE}" ]; then
                log "  Audio: re-extracting for bilingual translate pass..."
                extract_bilingual_audio "${VIDEO_FILE}" "${TEMP_AUDIO_FILE}" || true
            fi
            if [ -s "${TEMP_AUDIO_FILE}" ]; then
                log "  Translate pass [${FOREIGN_LANG_CODE}] → en..."
                local TRANSLATE_TMP="${DIR_PATH}/${BASENAME_NO_EXT}.translate_tmp.srt"
                local TRANSLATE_EXIT
                upload_whisper_audio "${TEMP_AUDIO_FILE}" "${TRANSLATE_TMP}" \
                    "${WHISPER_API_URL}?task=translate&output=${OUTPUT_FORMAT}&language=${FOREIGN_LANG_CODE}"
                TRANSLATE_EXIT=$?
                if [ "$TRANSLATE_EXIT" -eq 0 ] && [ -s "${TRANSLATE_TMP}" ] && grep -qF -- '-->' "${TRANSLATE_TMP}"; then
                    clean_hallucinations "${TRANSLATE_TMP}" >/dev/null
                    normalize_timestamps "${TRANSLATE_TMP}" >/dev/null
                    python3 "$(script_helper subtitle_tidy.py)" english "${TRANSLATE_TMP}" >/dev/null 2>&1 || true
                    format_srt_readability "${TRANSLATE_TMP}" >/dev/null
                    verify_encoding "${TRANSLATE_TMP}"
                    apply_watermark "${TRANSLATE_TMP}"
                    finalize_subtitle_permissions "${TRANSLATE_TMP}" || return
                    mv "${TRANSLATE_TMP}" "${FINAL_OUTPUT_FILE}" || return
                    log "  SUCCESS: English translation → ${FINAL_OUTPUT_FILE##*/}"
                else
                    log "  WARNING: Translate pass failed (${WHISPER_UPLOAD_RESULT:-exit ${TRANSLATE_EXIT}}) — .en.srt not created."
                    rm -f "${TRANSLATE_TMP}" 2>/dev/null
                fi
            else
                log "  WARNING: Translate pass skipped — bilingual audio could not be re-extracted."
            fi
        fi
        rm -f "${TEMP_AUDIO_FILE}" 2>/dev/null
    fi

    # Confidence check (non-blocking)
    local CONF CONF_LANG
    CONF_LANG="en"
    [ "$PROCESSING_MODE" = "FOREIGN" ] && [ -n "$DETECTED_FOREIGN_LANG" ] && CONF_LANG="$DETECTED_FOREIGN_LANG"
    [ "$PROCESSING_MODE" = "BILINGUAL_VIP" ] && CONF_LANG="auto"
    CONF=$(score_confidence "$VIDEO_FILE" "$FINAL_OUTPUT_FILE" "$CONF_LANG" | awk '/^[0-9]+$/ { v=$0 } END { print v }'); CONF="${CONF:-50}"
    [ "$CONF" -lt "$CONFIDENCE_THRESHOLD" ] && { log "WARNING: Low confidence ${CONF}/100"; quarantine_video "$VIDEO_FILE" "LOW_CONFIDENCE_${CONF}"; }

    case "$PROCESSING_MODE" in
        ENGLISH)       ENGLISH_PROCESSED=$((ENGLISH_PROCESSED+1)) ;;
        FOREIGN)       FOREIGN_PROCESSED=$((FOREIGN_PROCESSED+1)) ;;
        BILINGUAL_VIP) VIP_PROCESSED=$((VIP_PROCESSED+1)) ;;
    esac
    SESSION_PROCESSING_SECONDS=$(( SESSION_PROCESSING_SECONDS + $(date +%s) - START_JOB_TIME ))
    sleep 2
}

# ==============================================================================
# LISTEN FIRST
# ==============================================================================
# The speech router loads a model for the language of each request, and a
# 12 GB card holds its Chinese model only alone. A video whose audio track has
# no language tag needs two models: Whisper to name the language, then the
# model for that language. Taken one at a time, such videos make the router
# swap models twice for every video.
# With LISTEN_FIRST_BATCH above 1, waiting videos are taken that many
# together: the language check for all of them first, then the transcriptions
# one model at a time. A batch and not the whole library, so that a long
# backlog in one language cannot hold the others back for weeks, and a run
# that is cut short has not spent its time listening to videos it never
# reaches.
declare -A LISTENED=()   # video -> what this run heard in it: a language ("en" too), or "-" for none
BATCH=()
OUT_OF_TIME=0
ASR_ROUTE_LIST=""        # "en=cohere zh=qwen": the router's own account of its routes
ASR_ROUTES_READ=""       # 1 once the router has been asked
ASR_NAMES_LANGUAGE=""    # "qwen whisper": the models it lets name a language, when told a hint

# Prints the speech model a request in language LANG ("" when none is given)
# is answered by: "whisper", unless the router has another model for it.
asr_model_for() {
    local lang="$1" pair model="whisper"
    for pair in $ASR_ROUTE_LIST; do
        [ "${pair%%=*}" = "$lang" ] && model="${pair#*=}"
    done
    echo "$model"
}

# Asks the router which model each language goes to. A plain Whisper service,
# with one model for everything, has no such answer.
read_asr_routes() {
    local answer
    ASR_ROUTES_READ=1
    answer=$(curl -s --connect-timeout 5 --max-time 20 "${WHISPER_API_URL%/asr}/health" 2>/dev/null \
        | python3 -c '
import json, re, sys
try:
    health = json.load(sys.stdin)
    routes, names = health.get("routes"), health.get("names_language")
except Exception:
    routes = names = None
model = re.compile(r"[a-z][a-z0-9_-]{0,19}")
print(" ".join(f"{language}={engine}" for language, engine in sorted(routes.items())
               if re.fullmatch(r"[a-z]{2,3}", str(language)) and model.fullmatch(str(engine)))
      if isinstance(routes, dict) else "")
print(" ".join(str(name) for name in names if model.fullmatch(str(name))) if isinstance(names, list) else "")
' 2>/dev/null) || answer=""
    ASR_ROUTE_LIST=$(printf '%s\n' "$answer" | sed -n 1p)
    ASR_NAMES_LANGUAGE=$(printf '%s\n' "$answer" | sed -n 2p)
}

# Prints the language VIDEO will be transcribed in, as far as that is known
# without listening: "auto" for a bilingual title, "en", another language
# code, or "?" for a track with no usable tag in which nothing was heard yet.
planned_language() {
    local video="$1" tag lang
    case "$(vip_kind "${video##*/}")" in
        bilingual) echo auto; return ;;
        reality)   echo en; return ;;
    esac
    read -r _ tag <<< "$(pick_audio_track "$video" < /dev/null)"
    [ "${tag:--}" = "-" ] && tag=""
    lang=$(normalize_lang_code "$tag")
    if [ -z "$lang" ]; then
        lang="${LISTENED["$video"]:-}"
        [ -n "$lang" ] || lang=$(normalize_lang_code "$(heard_audio_language "$video")")
        [ "$lang" = "-" ] && lang="en"
    fi
    # Cantonese is asked for as Chinese where it cannot be told apart.
    if [ "$lang" = "yue" ] && ! cantonese_route; then lang="zh"; fi
    echo "${lang:-?}"
}

# Prints the place of a video in its batch, by the language it will be
# transcribed in. Whisper's videos come first: Whisper is loaded from the
# listening, and it shares a 12 GB card with Cohere, whose videos follow.
# Qwen takes the card alone and comes last. Without routes: by language.
batch_key() {
    local lang="$1" pair model="whisper"
    [ -n "$ASR_ROUTE_LIST" ] || { echo "5 ${lang}"; return; }
    for pair in $ASR_ROUTE_LIST; do
        [ "${pair%%=*}" = "$lang" ] && model="${pair#*=}"
    done
    case "$model" in
        whisper) echo "0 whisper" ;;
        cohere)  echo "1 cohere" ;;
        qwen)    echo "3 qwen" ;;
        *)       echo "2 ${model}" ;;
    esac
}

out_of_time() {
    [ "$OUT_OF_TIME" = 1 ] || log "Leaving the rest of the run's time for the subtitle sync check."
    OUT_OF_TIME=1
}

# Listens to one video of the batch. A language other than English is
# remembered for later runs too (audio_languages.tsv). English is kept for
# this run only: a video too short to sample, or one no sample could be cut
# from, also comes out as English, and that must not stick. A video the speech
# service did not answer for ("?") is not transcribed in this run at all.
listen_to() {
    local video="$1" index
    read -r index _ <<< "$(pick_audio_track "$video" < /dev/null)"
    log "Listening: ${video##*/}"
    profile_audio_language "$video" "0:${index:-a:0}"
    if [ "$PROFILE_LANG" = "?" ]; then
        LISTENED["$video"]="?"
        leave_unheard "$video"
    elif [ -z "$PROFILE_LANG" ]; then
        LISTENED["$video"]="-"
    elif [ "$PROFILE_ANSWERS" -eq 0 ]; then
        LISTENED["$video"]="-"
        log "  No sample could be cut from the audio. Default: English."
    else
        UNHEARD_IN_A_ROW=0
        LISTENED["$video"]="$PROFILE_LANG"
        log "  Heard: [${PROFILE_LANG}]"
        if [ "$PROFILE_LANG" != "en" ]; then
            remember_audio_language "$video" "$PROFILE_LANG"
            if has_subtitle_for_audio "${video%.*}" "$PROFILE_LANG"; then
                log "SKIP: ${video##*/} already has a ${PROFILE_LANG} subtitle beside it; its untagged audio is ${PROFILE_LANG}, remembered for later runs."
            fi
        fi
    fi
}

# Takes the waiting videos collected in BATCH: listens to those whose language
# is not known, then transcribes them all, one speech model at a time.
run_batch() {
    local -a videos=("${BATCH[@]}") langs=() keys=() order=()
    local i key count shown="" need=0
    BATCH=()
    [ "${#videos[@]}" -gt 0 ] || return 0

    for i in "${!videos[@]}"; do
        langs[i]=$(planned_language "${videos[$i]}")
        [ "${langs[$i]}" != "?" ] || need=$((need+1))
    done
    if [ "$need" -gt 0 ]; then
        log "--------------------------------------------------------"
        log "Listening first: ${need} of ${#videos[@]} waiting video(s) have audio with no language tag."
        for i in "${!videos[@]}"; do
            [ "${langs[$i]}" = "?" ] || continue
            if [ "$(runtime_left "$SYNC_RESERVE")" -le 0 ]; then out_of_time; return 0; fi
            if language_check_down; then
                skip_unheard "${videos[$i]}"
                TOTAL_SCANNED=$((TOTAL_SCANNED+1))
                continue
            fi
            throttle_if_needed
            listen_to "${videos[$i]}"
            langs[i]="${LISTENED["${videos[$i]}"]:-en}"
            [ "${langs[$i]}" != "-" ] || langs[i]="en"
            [ "${langs[$i]}" != "?" ] || TOTAL_SCANNED=$((TOTAL_SCANNED+1))
        done
    fi

    # A video whose language check got no answer ("?") takes no further part.
    for i in "${!videos[@]}"; do
        if [ "${langs[$i]}" = "?" ]; then
            keys[i]="-"
        else
            keys[i]=$(batch_key "${langs[$i]}")
        fi
    done
    mapfile -t order < <(printf '%s\n' "${keys[@]}" | grep -vx -- '-' | sort -u)
    if [ "${#order[@]}" -gt 1 ]; then
        for key in "${order[@]}"; do
            count=0
            for i in "${!videos[@]}"; do
                [ "${keys[$i]}" != "$key" ] || count=$((count+1))
            done
            shown="${shown:+${shown}, }${count} for ${key#* }"
        done
        log "Batch of ${#videos[@]} video(s), in this order: ${shown}."
    fi
    for key in "${order[@]}"; do
        for i in "${!videos[@]}"; do
            [ "${keys[$i]}" = "$key" ] || continue
            if [ "$(runtime_left "$SYNC_RESERVE")" -le 0 ]; then out_of_time; return 0; fi
            TOTAL_SCANNED=$((TOTAL_SCANNED+1))
            transcribe_video "${videos[$i]}" < /dev/null
        done
    done
}

# ==============================================================================
# OLDER TRANSCRIPTS
# ==============================================================================
# A transcript stays as it was made, so one made before a better speech model
# was switched on keeps the old model's mistakes. maintenance.sh
# redo-transcripts puts such transcripts on a queue (transcript_redo.py), and
# each run makes up to TRANSCRIPT_REDO_PER_RUN of them again: after the videos
# that have no subtitle, while the run has time left, the worst first.
# The old transcript is copied to QUARANTINE_DIR/transcript-redo first and
# stays in the library until the new one is whole.

# transcribe_video VIDEO: process_video, and for a transcript that is being
# made again the bookkeeping around it.
transcribe_video() {
    local video="$1" line
    if [ "$REDO_PASS" != 1 ]; then
        process_video "$video"
        release_video
        return
    fi
    # Held from before the old transcript is copied aside until the look at
    # what came out: that look goes by which subtitles of the video changed
    # meanwhile, and a translation written in between would be taken for the
    # new transcript. The video stays on the queue.
    if ! claim_video "${video%.*}"; then
        log "TRANSCRIPT REDO: ${video##*/} is being translated right now; it stays on the queue for a later run."
        SKIPPED_BUSY=$((SKIPPED_BUSY+1))
        return
    fi
    if ! line=$(transcript_redo_py begin "$video" 2>&1 < /dev/null); then
        log "TRANSCRIPT REDO: ${video##*/} is left as it is: ${line##*$'\n'}"
        release_video
        return
    fi
    local failed="$FAILED_THIS_RUN"
    process_video "$video"
    if line=$(transcript_redo_py settle "$video" 2>&1 < /dev/null); then
        REDO_MADE=$((REDO_MADE+1))
    else
        REDO_NOT_MADE=$((REDO_NOT_MADE+1))
        # A failure marker says "nothing here yet", and a failure makes the
        # run end with errors. This video still has the transcript it had.
        rm -f "${video%.*}.ai.failed"
        FAILED_THIS_RUN="$failed"
    fi
    release_video
    log "TRANSCRIPT REDO: ${video##*/}: ${line##*$'\n'}"
}

redo_older_transcripts() {
    local limit="${TRANSCRIPT_REDO_PER_RUN:-150}" summary="/tmp/transcript_redo_$$" scanned="$TOTAL_SCANNED" video
    local -a queue=()
    [ -s "${DATA_DIR}/transcript_redo.json" ] || return 0
    [[ "$limit" =~ ^[0-9]{1,5}$ ]] || limit=150
    mapfile -d '' -t queue < <(transcript_redo_py next "$((10#$limit))" 2>"$summary" < /dev/null)
    [ ! -s "$summary" ] || log "TRANSCRIPT REDO: $(cat "$summary")"
    rm -f "$summary"
    [ "${#queue[@]}" -gt 0 ] || return 0
    if [ "$OUT_OF_TIME" = 1 ]; then
        log "TRANSCRIPT REDO: this run has no time left for them."
        return 0
    fi
    REDO_PASS=1
    for video in "${queue[@]}"; do
        if [ "$(runtime_left "$SYNC_RESERVE")" -le 0 ]; then
            out_of_time
            break
        fi
        if [ "$LISTEN_FIRST_BATCH" -le 1 ]; then
            transcribe_video "$video" < /dev/null
            continue
        fi
        BATCH+=("$video")
        if [ "${#BATCH[@]}" -ge "$LISTEN_FIRST_BATCH" ]; then
            run_batch < /dev/null
            [ "$OUT_OF_TIME" != 1 ] || break
        fi
    done
    [ "$OUT_OF_TIME" = 1 ] || run_batch < /dev/null
    BATCH=()
    REDO_PASS=0
    # These videos were counted when the library was gone through.
    TOTAL_SCANNED="$scanned"
    log "TRANSCRIPT REDO: ${REDO_MADE} made again in this run, ${REDO_NOT_MADE} not; the rest wait for later runs."
}

# ==============================================================================
# MAIN
# ==============================================================================
log "========================================================="
log "Transcription Backfill v1.0.28 (containerized)"
log "Schedule: launched by PlexMind; max runtime: ${MAX_RUNTIME_MINUTES:-0}m; retention: ${LOG_RETENTION_DAYS}d; RUN_NOW=${RUN_NOW}"
log "========================================================="
check_dependencies curl ffmpeg ffprobe python3

# A recommendation batch writes this sentinel only while it holds
# plexmind_gpu.lock, which this run already holds (above), so one found now
# was left by a killed batch. Waiting on it would block every job forever.
PLEXMIND_SENTINEL="${DATA_DIR}/plexmind.running"
if [ -f "$PLEXMIND_SENTINEL" ]; then
    log "Removing a stale recommendation sentinel (no batch holds the GPU lock)."
    rm -f "$PLEXMIND_SENTINEL"
fi

ALL_MEDIA_DIRS=("${MOVIE_DIR}" "${TV_DIR}")
validate_media_directories || exit 1
# A video that carries a subtitle people made is not transcribed. A transcript
# of ours made before the video had one (or before that rule) steps aside, so
# there is one English subtitle and translations are made from that one.
# Before the speech model is started: this needs no GPU.
if [ "${HUMAN_SUBTITLE_FIRST:-1}" != "0" ]; then
    prefer_human_subtitles apply "${ALL_MEDIA_DIRS[@]}" \
        || log "WARNING: The check for transcripts beside a subtitle people made did not finish cleanly; see above."
fi
release_llama_gpu
start_docker_container "Speech service" "${WHISPER_CONTAINER_NAME:-whisper-asr-webservice}" || exit 1
wait_for_whisper_api

log "Checking for partial files from interrupted runs..."
resume_partial "${MOVIE_DIR}" "${TV_DIR}" >/dev/null
check_runtime
calculate_pending_jobs

# With a time cap, keep part of it (15%, at most 30 min) for the subtitle
# sync check, which used to be skipped by any run that did not finish.
SYNC_RESERVE=0
if [ "${MAX_RUNTIME_MINUTES:-0}" -gt 0 ] 2>/dev/null; then
    SYNC_RESERVE=$(( MAX_RUNTIME_MINUTES * 9 ))   # 15% of the cap, in seconds
    [ "$SYNC_RESERVE" -gt 1800 ] && SYNC_RESERVE=1800
fi
if [ "$LISTEN_FIRST_BATCH" -gt 1 ]; then
    read_asr_routes
    log "Listen first: waiting videos are taken ${LISTEN_FIRST_BATCH} together; the language of untagged audio is checked first, then each batch is transcribed one speech model at a time.${ASR_ROUTE_LIST:+ Models by language: ${ASR_ROUTE_LIST}; Whisper for the rest.}"
fi
while IFS= read -r -d '' VIDEO_FILE; do
    if [ "$(runtime_left "$SYNC_RESERVE")" -le 0 ]; then
        out_of_time
        break
    fi
    if [ "$LISTEN_FIRST_BATCH" -le 1 ]; then
        TOTAL_SCANNED=$((TOTAL_SCANNED+1))
        transcribe_video "$VIDEO_FILE" < /dev/null
        continue
    fi
    # Most videos are dealt with by the checks that need no speech model. The
    # rest wait until there are enough of them for a batch.
    if video_needs_nothing "$VIDEO_FILE" peek < /dev/null; then
        TOTAL_SCANNED=$((TOTAL_SCANNED+1))
        continue
    fi
    BATCH+=("$VIDEO_FILE")
    if [ "${#BATCH[@]}" -ge "$LISTEN_FIRST_BATCH" ]; then
        run_batch < /dev/null
        [ "$OUT_OF_TIME" != 1 ] || break
    fi
done < <(find "${ALL_MEDIA_DIRS[@]}" -type f \( -iname "*.mkv" -o -iname "*.mp4" -o -iname "*.avi" -o -iname "*.mov" -o -iname "*.wmv" -o -iname "*.m4v" \) -print0 2>/dev/null)
[ "$OUT_OF_TIME" = 1 ] || run_batch < /dev/null

# Every video without a subtitle has had its turn: older transcripts next.
redo_older_transcripts

run_subtitle_sync

# Only a failure of this run makes it end "with errors". A video held back
# by an earlier failure was reported then and is counted for the dashboard.
# A language check the speech service did not answer is a failure of this run:
# those videos got no failure marker and wait, but somebody should look.
if [ "$FAILED_THIS_RUN" -gt 0 ] || [ "$UNHEARD" -gt 0 ]; then
    UNHEARD_NOTE=""
    [ "$UNHEARD" -eq 0 ] || UNHEARD_NOTE="; ${UNHEARD} video(s) with untagged audio left for a later run because the language check got no answer"
    log "COMPLETED_WITH_ERRORS: ${FAILED_THIS_RUN} new failure(s), ${SKIPPED_FAILED} held back from earlier runs${UNHEARD_NOTE}."
    exit 2
fi
[ "$SKIPPED_FAILED" -gt 0 ] && log "COMPLETED: no new failures; ${SKIPPED_FAILED} video(s) held back from earlier runs."
exit 0
