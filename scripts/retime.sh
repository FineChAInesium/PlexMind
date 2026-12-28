#!/bin/bash
# ==============================================================================
# retime.sh — Subtitle re-time
# Version: 1.0.29 — PlexMind release line
#
# Works through the re-time queue (subtitle_retime.py): listens to each queued
# video with the speech model and moves the subtitles beside it that are out of step
# with the speech. Originals are copied to quarantine/retime-backups first.
#
# Videos are queued from the dashboard's Subtitle sync panel, or with
#   python3 subtitle_retime.py queue PATH [PATH ...]
#   python3 subtitle_retime.py queue --reported    (--again: also what the job has dealt with)
#
# Requires: lib.sh, python3, ffmpeg, a Whisper service with word timestamps
# ==============================================================================

set -uo pipefail

# --- CONFIGURATION ---
LOG_FILE="${LOG_FILE:-/app/data/retime.log}"
WHISPER_API_URL="${WHISPER_API_URL:-http://whisper:9000/asr}"
export WHISPER_API_URL

# --- LOAD SHARED LIBRARY ---
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${SCRIPT_DIR}/lib.sh" || { echo "FATAL: Cannot load lib.sh"; exit 1; }

mkdir -p "$(dirname "$LOG_FILE")"
prepare_log_file
acquire_lock "/tmp/subtitle_retime.lock"
acquire_lock "${DATA_DIR}/plexmind_media_mutation.lock"
acquire_lock "${DATA_DIR}/plexmind_gpu.lock"

WHISPER_STARTED=0
cleanup() {
    # A repeated Stop re-signals the job group; it must not kill the Whisper stop.
    trap '' INT TERM
    rm -f /tmp/subtitle_retime.pid 2>/dev/null
    [ "$WHISPER_STARTED" = 1 ] && stop_docker_container "Speech service" "${WHISPER_CONTAINER_NAME:-whisper-asr-webservice}"
    trap - INT TERM
}
trap cleanup EXIT

log "========================================================="
log "Subtitle re-time v1.0.29 (containerized)"
log "========================================================="
check_dependencies curl ffmpeg ffprobe python3

ALL_MEDIA_DIRS=("${MOVIE_DIR}" "${TV_DIR}")
validate_media_directories || exit 1

RETIME="$(script_helper subtitle_retime.py)"
PENDING=$(python3 "$RETIME" pending 2>/dev/null || echo 0)
if [ "${PENDING:-0}" -eq 0 ] 2>/dev/null; then
    log "Nothing is queued."
    exit 0
fi
log "${PENDING} video(s) queued."

release_llama_gpu
WHISPER_STARTED=1
start_docker_container "Speech service" "${WHISPER_CONTAINER_NAME:-whisper-asr-webservice}" || exit 1
wait_for_whisper_api

DEADLINE=""
if [ "${MAX_RUNTIME_MINUTES:-0}" -gt 0 ] 2>/dev/null; then
    DEADLINE=$((SCRIPT_STARTED_AT + MAX_RUNTIME_MINUTES * 60))
fi

python3 "$RETIME" run ${DEADLINE:+--deadline "$DEADLINE"} 2>&1 \
    | while IFS= read -r line; do log "RETIME: ${line}"; done
exit "${PIPESTATUS[0]}"
