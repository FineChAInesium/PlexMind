#!/bin/bash
# ==============================================================================
# maintenance.sh — Library Maintenance Utility
# Version: 1.0.22 — PlexMind release line
#
# Usage:
#   ./maintenance.sh audit       — Full library audit report
#   ./maintenance.sh report      — Dashboard from lifetime stats
#   ./maintenance.sh pgs-cleanup — Quarantine PGS subs that matching SRTs replace
#   ./maintenance.sh encoding    — Fix encoding on all SRT files (originals backed up)
#   ./maintenance.sh ordering    — Fix timestamp order in every *.es-MX/*.zh translation
#                                  (run once after upgrading; translate.sh now checks
#                                  only the files it writes)
#   ./maintenance.sh dedup       — Quarantine duplicate subtitle files
#   ./maintenance.sh human-first — Move PlexMind's own transcripts away from videos
#                                  that carry a full text subtitle of their own
#                                  (transcription does this by itself each run)
#   ./maintenance.sh human-first-list    — Only name them; nothing is moved
#   ./maintenance.sh human-first-restore — Put them all back, and leave them alone
#   ./maintenance.sh redo-transcripts DAY — Queue PlexMind's own transcripts last
#                                  written before DAY (2026-12-25, UTC) to be made
#                                  again with the speech model in use now;
#                                  transcription runs then work the queue off
#   ./maintenance.sh redo-transcripts-list DAY — Only name them; nothing is queued
#   ./maintenance.sh redo-transcripts-status   — How many wait, were made again or left
#   ./maintenance.sh redo-transcripts-stop     — Take the waiting ones off the queue
#   ./maintenance.sh redo-transcripts-restore  — Put the old transcripts back
#   ./maintenance.sh all         — Run everything
#
# Requires: lib.sh, python3
# ==============================================================================

set -uo pipefail

# --- CONFIGURATION ---
LOG_FILE="${LOG_FILE:-/app/data/maintenance.log}"
WHISPER_API_URL="${WHISPER_API_URL:-http://whisper:9000/asr}"

# --- LOAD SHARED LIBRARY ---
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${SCRIPT_DIR}/lib.sh" || { echo "FATAL: Cannot load lib.sh"; exit 1; }

mkdir -p "$(dirname "$LOG_FILE")"
prepare_log_file

# A single `srt_encoding.py check` classifies every SRT (the huge --limit turns
# off the audit's sampling), so verify_encoding, one python3 start per file,
# runs only for the few that are not plain UTF-8. Sets FIXED; fails when the
# check did not finish.
repair_library_encoding() {
    local ENC SRT CHECKED=""
    FIXED=0
    while IFS='|' read -r -d '' ENC SRT; do
        if [ "$ENC" = "checked" ]; then
            CHECKED="$SRT"
            continue
        fi
        verify_encoding "$SRT" || FIXED=$((FIXED+1))
    done < <(find "${ALL_DIRS[@]}" -type f -iname "*.srt" -print0 2>/dev/null \
        | python3 "$(script_helper srt_encoding.py)" check --limit 2147483647)
    [ -n "$CHECKED" ]
}

# Without paths fix_srt_ordering.py sweeps every script translation; this job
# already holds the media mutation lock the fixer would take. Fails when a
# file could not be checked or fixed.
fix_library_ordering() {
    PLEXMIND_MEDIA_LOCK_HELD=1 python3 "$(script_helper fix_srt_ordering.py)" 2>&1 | while IFS= read -r line; do log "$line"; done
    return "${PIPESTATUS[0]}"
}

ALL_DIRS=("${MOVIE_DIR}" "${TV_DIR}")
validate_media_directories || exit 1
MODE="${1:-help}"
EXIT_CODE=0

case "$MODE" in
    audit|report|help|human-first-list|redo-transcripts-list|redo-transcripts-status) ;;
    *) acquire_lock "${DATA_DIR}/plexmind_media_mutation.lock" ;;
esac

[ "$MODE" = help ] || throttle_if_needed

case "$MODE" in
    audit)
        REPORT_FILE="${REPORT_DIR}/audit_$(date '+%Y-%m-%d_%H%M%S').txt"
        log "Running full library audit..."
        audit_library "$REPORT_FILE" "${ALL_DIRS[@]}" || { log "ERROR: Library audit failed."; exit 2; }
        if [ -s "${DATA_DIR:-/app/data}/gui-settings-audit.txt" ]; then
            printf '\n\n' >> "$REPORT_FILE"
            cat "${DATA_DIR:-/app/data}/gui-settings-audit.txt" >> "$REPORT_FILE"
        fi
        log "Audit complete. Report: ${REPORT_FILE}"
        cat "$REPORT_FILE"
        ;;

    report)
        log "Generating dashboard report..."
        generate_report || { log "ERROR: Report generation failed."; exit 2; }
        REPORT_FILE="${REPORT_DIR}/report_$(date '+%Y-%m-%d').md"
        [ -f "$REPORT_FILE" ] && cat "$REPORT_FILE"
        ;;

    pgs-cleanup)
        log "Scanning for PGS subtitle files to clean up..."
        cleanup_pgs "${ALL_DIRS[@]}" || { log "ERROR: PGS cleanup failed."; exit 2; }
        log "PGS cleanup complete. Quarantined: ${PGS_DELETED_COUNT:-0} files."
        ;;

    encoding)
        log "Scanning SRT files for encoding issues..."
        repair_library_encoding || { log "ERROR: Encoding scan failed."; exit 2; }
        log "Encoding fix complete. Converted: ${FIXED} files."
        ;;

    ordering)
        log "Checking timestamp order in script translations..."
        fix_library_ordering || { log "ERROR: Some translations could not be checked or fixed; see above."; exit 2; }
        log "Ordering fix complete."
        ;;

    dedup)
        log "Scanning for duplicate subtitle files..."
        deduplicate_subs "${MOVIE_DIR}" || { log "ERROR: Movie deduplication failed."; exit 2; }
        deduplicate_subs "${TV_DIR}" || { log "ERROR: TV deduplication failed."; exit 2; }
        log "Dedup complete."
        ;;

    human-first)
        log "Looking for transcripts beside videos that carry a subtitle of their own..."
        prefer_human_subtitles apply "${ALL_DIRS[@]}" || { log "ERROR: Some transcripts could not be moved; see above."; exit 2; }
        log "Done. Moved: ${HUMAN_FIRST_MOVED}. They are in ${QUARANTINE_DIR}/human-first; human-first-restore puts them back."
        ;;

    human-first-list)
        log "Looking for transcripts beside videos that carry a subtitle of their own (nothing is moved)..."
        prefer_human_subtitles list "${ALL_DIRS[@]}" || { log "ERROR: The look did not finish; see above."; exit 2; }
        log "Done. Would move: ${HUMAN_FIRST_MOVED}."
        ;;

    human-first-restore)
        DATA_DIR="$DATA_DIR" HUMAN_FIRST_DIR="${HUMAN_FIRST_DIR:-${QUARANTINE_DIR}/human-first}" \
            python3 "$(script_helper human_first.py)" restore 2>&1 | while IFS= read -r line; do log "$line"; done
        [ "${PIPESTATUS[0]}" -eq 0 ] || { log "ERROR: Some transcripts could not be put back; see above."; exit 2; }
        ;;

    redo-transcripts|redo-transcripts-list)
        if [ -z "${2:-}" ]; then
            log "ERROR: Say which transcripts count as old: $0 $MODE 2026-12-25 queues those last written before that day (UTC), the day the better speech model was switched on."
            exit 1
        fi
        if [ "$MODE" = redo-transcripts ]; then
            log "Queueing PlexMind's own transcripts last written before $2, to be made again..."
            transcript_redo queue "$2" "${ALL_DIRS[@]}" || { log "ERROR: The transcripts could not be queued; see above."; exit 2; }
            log "Done. Queued: ${TRANSCRIPT_REDO_TOTAL}. Each transcription run makes up to ${TRANSCRIPT_REDO_PER_RUN:-150} of them again; redo-transcripts-stop takes the rest off the queue."
        else
            log "Looking for PlexMind's own transcripts last written before $2 (nothing is queued)..."
            transcript_redo list "$2" "${ALL_DIRS[@]}" || { log "ERROR: The look did not finish; see above."; exit 2; }
            log "Done. Would queue: ${TRANSCRIPT_REDO_TOTAL}."
        fi
        ;;

    redo-transcripts-status)
        transcript_redo status || { log "ERROR: The queue could not be read; see above."; exit 2; }
        ;;

    redo-transcripts-stop)
        transcript_redo stop || { log "ERROR: The queue could not be emptied; see above."; exit 2; }
        ;;

    redo-transcripts-restore)
        transcript_redo restore || { log "ERROR: Some transcripts could not be put back; see above."; exit 2; }
        ;;

    all)
        log "========================================================="
        log "Full Library Maintenance"
        log "========================================================="

        log "--- Phase 1: Encoding ---"
        repair_library_encoding || { log "ERROR: Encoding scan failed."; exit 2; }
        log "Encoding: fixed ${FIXED} files."

        # After the encoding repair, which converts what the fixer refuses to
        # read. A file it still cannot fix must not stop the other phases.
        THROTTLE_NEXT_CHECK=0; throttle_if_needed
        log "--- Phase 2: Ordering ---"
        fix_library_ordering || { log "WARNING: Some translations could not be checked or fixed; see above."; EXIT_CODE=2; }

        THROTTLE_NEXT_CHECK=0; throttle_if_needed
        log "--- Phase 3: Dedup ---"
        deduplicate_subs "${MOVIE_DIR}" || { log "ERROR: Movie deduplication failed."; exit 2; }
        deduplicate_subs "${TV_DIR}" || { log "ERROR: TV deduplication failed."; exit 2; }

        THROTTLE_NEXT_CHECK=0; throttle_if_needed
        log "--- Phase 4: PGS Cleanup ---"
        cleanup_pgs "${ALL_DIRS[@]}" || { log "ERROR: PGS cleanup failed."; exit 2; }

        THROTTLE_NEXT_CHECK=0; throttle_if_needed
        log "--- Phase 5: Audit ---"
        REPORT_FILE="${REPORT_DIR}/audit_$(date '+%Y-%m-%d_%H%M%S').txt"
        audit_library "$REPORT_FILE" "${ALL_DIRS[@]}" || { log "ERROR: Library audit failed."; exit 2; }
        if [ -s "${DATA_DIR:-/app/data}/gui-settings-audit.txt" ]; then
            printf '\n\n' >> "$REPORT_FILE"
            cat "${DATA_DIR:-/app/data}/gui-settings-audit.txt" >> "$REPORT_FILE"
        fi

        log "--- Phase 6: Dashboard ---"
        generate_report || { log "ERROR: Report generation failed."; exit 2; }

        log "========================================================="
        log "Maintenance complete."
        log "========================================================="
        cat "$REPORT_FILE"
        ;;

    help|*)
        echo "Usage: $0 {audit|report|pgs-cleanup|encoding|ordering|dedup|human-first|human-first-list|human-first-restore|redo-transcripts DAY|redo-transcripts-list DAY|redo-transcripts-status|redo-transcripts-stop|redo-transcripts-restore|all}"
        echo ""
        echo "  audit       Full library health audit"
        echo "  report      Dashboard from lifetime stats"
        echo "  pgs-cleanup Quarantine PGS/image subs that matching SRTs replace"
        echo "  encoding    Fix non-UTF-8 SRT files"
        echo "  ordering    Fix timestamp order in every es-MX/zh translation (run once after upgrading)"
        echo "  dedup       Quarantine duplicate subtitle files"
        echo "  human-first Move PlexMind's own transcripts away from videos that carry a subtitle of their own"
        echo "              (human-first-list only names them; human-first-restore puts them back)"
        echo "  redo-transcripts DAY  Queue PlexMind's own transcripts last written before DAY (2026-12-25, UTC)"
        echo "              to be made again with the speech model in use now"
        echo "              (-list DAY only names them; -status counts; -stop empties the queue; -restore puts the old ones back)"
        echo "  all         Run all maintenance tasks"
        exit 1
        ;;
esac

exit "$EXIT_CODE"
