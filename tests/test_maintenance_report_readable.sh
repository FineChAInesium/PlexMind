#!/usr/bin/env bash
# The dashboard shows the newest audit or report, and it is another user than
# the jobs that write them. Under lib.sh's umask a report was the job's alone
# to read, and the Maintenance page answered "Could not read the maintenance
# reports". What a job writes is now readable, and so are the reports left
# from before. The audit also stops calling a translation missing when the
# video carries that language inside or Plex lists it.
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
FIXTURE=$(mktemp -d)
trap 'rm -rf "$FIXTURE"' EXIT
fail() { echo "FAIL: $*" >&2; cat "$FIXTURE/run.log" >&2 2>/dev/null || true; exit 1; }
REPORTS="$FIXTURE/data/reports"
mkdir -p "$FIXTURE/movies" "$FIXTURE/tv" "$REPORTS"

film() {  # film NAME: an English subtitle and a file to stand for the video
  local i
  mkdir -p "$FIXTURE/movies/$1"
  for i in 1 2 3 4 5; do printf '%d\n00:00:%02d,000 --> 00:00:%02d,500\nLine number %d is here.\n\n' "$i" "$i" "$i" "$i"; done \
    > "$FIXTURE/movies/$1/$1.en.srt"
  printf 'not really a video: %s' "$1" > "$FIXTURE/movies/$1/$1.mkv"
}
noted() {  # noted NAME EMBEDDED PLEX: what the translation job noted about NAME's video
  local video="$FIXTURE/movies/$1/$1.mkv"
  jq -n --arg v "$video" --arg sig "$(stat -c '%s' "$video"):$(stat -c '%Y' "$video")" --argjson embedded "$2" --argjson plex "$3" \
    '{($v): {sig: $sig, checked: 1, embedded: $embedded, plex: $plex}}'
}
mode() { stat -c '%a' "$1"; }
run_maintenance() {  # run_maintenance MODE [VAR=value...]; sets rc
  rc=0
  env -u PLEX_URL -u PLEX_TOKEN -u REPORT_DIR "${@:2}" MOVIE_DIR="$FIXTURE/movies" TV_DIR="$FIXTURE/tv" DATA_DIR="$FIXTURE/data" \
    LOG_FILE="$FIXTURE/data/maintenance.log" TARGET_LANGUAGES=es-MX,zh \
    bash "$ROOT/scripts/maintenance.sh" "$1" > "$FIXTURE/run.log" 2>&1 || rc=$?
}

film Covered    # Spanish inside the video, Chinese listed by Plex: nothing is missing
film Half       # Spanish listed by Plex; Chinese is missing
film Bare       # nothing noted: both are missing
film Done       # both translations are beside it
printf '1\n00:00:01,000 --> 00:00:01,500\nHecho.\n\n' > "$FIXTURE/movies/Done/Done.es-MX.srt"
printf '1\n00:00:01,000 --> 00:00:01,500\n好了。\n\n' > "$FIXTURE/movies/Done/Done.zh.srt"
{ noted Covered '["es"]' '["zh"]'; noted Half '[]' '["es"]'; } | jq -s 'add' > "$FIXTURE/data/subtitle_inventory.json"

# Left from before: the job's alone to read, in a folder that is the job's alone.
printf 'an older audit\n' > "$REPORTS/audit_2020-01-01_000000.txt"
printf 'an older report\n' > "$REPORTS/report_2020-01-01.md"
printf 'not a report\n' > "$REPORTS/notes.txt"
chmod 600 "$REPORTS"/*
chmod 700 "$REPORTS"

# --- An audit: readable, and it opens up what was there. ---
run_maintenance audit
[ "$rc" -eq 0 ] || fail "maintenance.sh audit exited $rc"
AUDIT=$(find "$REPORTS" -name 'audit_*.txt' ! -name 'audit_2020-*' -print -quit)
[ -n "$AUDIT" ] || fail "the audit wrote no report"
[ "$(mode "$AUDIT")" = 644 ] || fail "the new audit has mode $(mode "$AUDIT"): the dashboard could not read it"
[ "$(mode "$REPORTS")" = 755 ] || fail "the reports folder has mode $(mode "$REPORTS"): the dashboard could not list it"
[ "$(mode "$REPORTS/audit_2020-01-01_000000.txt")" = 644 ] || fail "the audit left from before was not opened up"
[ "$(mode "$REPORTS/report_2020-01-01.md")" = 644 ] || fail "the report left from before was not opened up"
[ "$(mode "$REPORTS/notes.txt")" = 600 ] || fail "a file that is no report was opened up as well"

# --- What it calls missing. ---
grep -qF "  [MISSING zh] $FIXTURE/movies/Half/Half.en.srt" "$AUDIT" || fail "the one missing language was not named alone: $(grep -F MISSING "$AUDIT")"
grep -qF "  [MISSING es-MX zh] $FIXTURE/movies/Bare/Bare.en.srt" "$AUDIT" || fail "both missing languages were not named: $(grep -F MISSING "$AUDIT")"
! grep -qF 'Covered.en.srt' <(grep -F '[MISSING' "$AUDIT") || fail "a video that has both languages was listed as missing them"
! grep -qF 'Done.en.srt' <(grep -F '[MISSING' "$AUDIT") || fail "a video with both translations beside it was listed"
grep -qF '  Total: 2 files missing translations' "$AUDIT" || fail "the total is wrong: $(grep -F 'Total:' "$AUDIT")"
grep -qF '  Not listed: 3 translation(s) with no file of their own' "$AUDIT" || fail "what was left out was not counted: $(grep -F 'Not listed' "$AUDIT" || true)"
grep -qE '^Missing translations: +2$' "$AUDIT" || fail "the summary is wrong: $(grep -F 'Missing translations' "$AUDIT")"

# --- Without the notes everything without a file is missing, as before. ---
rm -f "$FIXTURE/data/subtitle_inventory.json" "$AUDIT"
run_maintenance audit
[ "$rc" -eq 0 ] || fail "maintenance.sh audit without notes exited $rc"
AUDIT=$(find "$REPORTS" -name 'audit_*.txt' ! -name 'audit_2020-*' -print -quit)
grep -qF '  Total: 3 files missing translations' "$AUDIT" || fail "without notes the total is wrong: $(grep -F 'Total:' "$AUDIT")"
grep -qF "  [MISSING es-MX zh] $FIXTURE/movies/Covered/Covered.en.srt" "$AUDIT" || fail "without notes the video was not listed"
! grep -qF 'Not listed:' "$AUDIT" || fail "something was left out without a note to say so"

# --- The daily report is readable too. ---
run_maintenance report
[ "$rc" -eq 0 ] || fail "maintenance.sh report exited $rc"
REPORT="$REPORTS/report_$(date '+%Y-%m-%d').md"
[ -s "$REPORT" ] || fail "no report was written"
[ "$(mode "$REPORT")" = 644 ] || fail "the new report has mode $(mode "$REPORT"): the dashboard could not read it"

echo "maintenance report tests passed"
