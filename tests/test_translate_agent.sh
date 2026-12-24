#!/usr/bin/env bash
# translate.sh with translation handed to the agent (Settings > Cloud AI), run
# against the real companion program (scripts/agent_runner.py) and a stand-in
# for Google's CLI: each file is one task with a fixed command, llama.cpp and
# the GPU lock are left alone, a file the agent gets wrong is marked failed
# alone, and an agent that cannot work (allowance under the reserve, signed
# out, not running) ends the run without marking anything failed.
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
FIXTURE=$(mktemp -d)
RUNNER=""
stop_runner() { [ -z "$RUNNER" ] || { kill "$RUNNER" 2>/dev/null || true; wait "$RUNNER" 2>/dev/null || true; RUNNER=""; }; }
trap 'stop_runner; rm -rf "$FIXTURE"' EXIT
# The runner may be started as root here and must reach its stand-in CLI.
chmod 755 "$FIXTURE"
mkdir -p "$FIXTURE/movies" "$FIXTURE/tv" "$FIXTURE/data" "$FIXTURE/bin" "$FIXTURE/mock" "$FIXTURE/home"
LOG="$FIXTURE/data/translation.log"
AGENT="$FIXTURE/data/agent"
CALLS="$FIXTURE/mock/calls"

cp -R "$ROOT/scripts" "$FIXTURE/scripts"
cat > "$FIXTURE/scripts/fix_srt_ordering.py" <<'EOF'
EOF

# llama.cpp and cloud APIs are reached with curl; an agent run asks neither.
cat > "$FIXTURE/bin/curl" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$MOCK_DIR/curl"
exit 7
EOF

# Google's CLI, as far as the runner uses it. "-p" does the task in the
# current folder the way $MOCK_DIR/mode says.
cat > "$FIXTURE/bin/agy" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "$*" >> "$MOCK_DIR/calls"
envelope() { printf '{"status":"%s","error":%s,"response":"%s","num_turns":1,"duration_seconds":1,"usage":{"input_tokens":10,"output_tokens":20,"total_tokens":30}}\n' "$1" "$2" "$3"; }
case "${1:-}" in
  --version) echo "9.9.9" ;;
  login) [ -e "$MOCK_DIR/signed-in" ] || { echo "Error: not signed in; run 'agy login' to sign in" >&2; exit 1; } ;;
  models) printf 'fake-model-low\tFake (Low)\nfake-model-high\tFake (High)\n' ;;
  usage)
    printf '{"status":"SUCCESS","command":{"name":"usage","data":{"groups":[{"name":"Gemini Models","buckets":[{"window":"weekly","remaining_fraction":1,"reset_time":"2030-01-07T00:00:00Z"},{"window":"5h","remaining_fraction":%s,"reset_time":"2030-01-01T05:00:00Z"}]}]}}}\n' \
      "$(cat "$MOCK_DIR/allowance" 2>/dev/null || echo 1)" ;;
  -p)
    cp TASK.md "$MOCK_DIR/last-task.md"
    jq length cues.json >> "$MOCK_DIR/task-sizes"
    mode=$(cat "$MOCK_DIR/mode" 2>/dev/null || echo ok)
    if [ "$mode" = "short-once" ]; then
      if [ -e "$MOCK_DIR/was-short" ]; then mode=ok; else : > "$MOCK_DIR/was-short"; mode=short; fi
    fi
    case "$mode" in
      quota) envelope ERROR '"quota exhausted for this model"' ""; exit 1 ;;
      none) envelope SUCCESS null "0" ;;
      short) jq -c '[.[1:][] | "¿A dónde vas?"]' cues.json > translated.json; envelope SUCCESS null "done" ;;
      *) jq -c '[.[] | split(", ") | last | rtrimstr("?") | "¿A dónde vas, \(.)?"]' cues.json > translated.json
         envelope SUCCESS null "done" ;;
    esac ;;
  *) exit 2 ;;
esac
EOF
chmod +x "$FIXTURE/bin/curl" "$FIXTURE/bin/agy"
chmod -R a+rX "$FIXTURE/bin" "$FIXTURE/scripts"
chmod 777 "$FIXTURE/mock" "$FIXTURE/home" "$FIXTURE/data"

fail() { echo "FAIL: $*" >&2; [ ! -s "$FIXTURE/runner.log" ] || { echo "--- runner log" >&2; tail -n 15 "$FIXTURE/runner.log" >&2; }; exit 1; }
status_field() { jq -r "$1" "$AGENT/status.json" 2>/dev/null || true; }
# start_runner JQ_TEST: the companion program, waited for until its status file passes JQ_TEST.
start_runner() {
  stop_runner
  rm -f "$AGENT/status.json"
  env PATH="$FIXTURE/bin:$PATH" MOCK_DIR="$FIXTURE/mock" HOME="$FIXTURE/home" PUID=0 \
    AGENT_WORK_DIR="$AGENT" AGENT_CLI="$FIXTURE/bin/agy" AGENT_TASK_PAUSE_SECONDS=0 AGENT_HEARTBEAT_SECONDS=1 \
    python3 "$FIXTURE/scripts/agent_runner.py" > "$FIXTURE/runner.log" 2>&1 &
  RUNNER=$!
  local tries=0
  until [ "$(status_field "$1")" = "true" ]; do
    tries=$((tries + 1))
    [ "$tries" -lt 150 ] || fail "the runner's status never passed: $1 ($(cat "$AGENT/status.json" 2>/dev/null))"
    sleep 0.2
  done
}
agent_settings() {
  printf '%s' '{"jobs":{"translation":"agent"},"agent_model":"fake-model-low","agent_reserve_pct":25}' > "$FIXTURE/data/llm_cloud.json"
}
run_translate() {  # run_translate DIR [VAR=value...]
  local dir="$1"; shift
  rm -f "$CALLS" "$FIXTURE/mock/curl" "$FIXTURE/mock/task-sizes" "$FIXTURE/data/plexmind_gpu.lock"
  if [ -e "$LOG" ]; then : > "$LOG"; fi
  set +e
  env -u LLM_API_KEY -u LLM_API_URL -u LLM_MODEL \
    PATH="$FIXTURE/bin:$PATH" MOCK_DIR="$FIXTURE/mock" \
    MOVIE_DIR="$dir" TV_DIR="$FIXTURE/tv" DATA_DIR="$FIXTURE/data" \
    LOG_FILE="$LOG" LIFETIME_STATS_FILE="$FIXTURE/data/stats.env" \
    LLAMA_CPP_URL="http://llama.test:8080" LLAMA_CPP_MODEL="local-model" \
    TARGET_LANGUAGES=es-MX RUN_NOW=1 MAX_RUNTIME_MINUTES=0 MANAGE_LLAMA_CPP_CONTAINER=0 \
    FAILED_RETRY_HOURS=24 HEALTH_RETRY_SECONDS=0 AGENT_POLL_SECONDS=0.2 "$@" \
    bash "$FIXTURE/scripts/translate.sh" >/dev/null 2>&1
  RC=$?
  set -e
}
srt_cues() {  # srt_cues N -> N numbered cues
  local n="$1" i
  for i in $(seq 1 "$n"); do printf '%d\n00:00:%02d,000 --> 00:00:%02d,500\nWhere are you going, %d?\n\n' "$i" "$i" "$i" "$i"; done
}
movie() {  # movie FOLDER NAME CUES -> FOLDER/NAME/NAME.en.srt
  mkdir -p "$FIXTURE/movies/$1/$2"
  srt_cues "$3" > "$FIXTURE/movies/$1/$2/$2.en.srt"
}
tasks_run() { local n; n=$(grep -c '^-p ' "$CALLS" 2>/dev/null) || true; echo "${n:-0}"; }
nothing_failed() { [ -z "$(find "$FIXTURE/movies/$1" -name '*.failed')" ] || fail "$2: a file was marked failed"; }

: > "$FIXTURE/mock/signed-in"
agent_settings

# --- One file, one task ---
start_runner '.signed_in and .cli == "9.9.9" and (.models | length) == 2 and (.allowance | length) == 2'
grep -q '"command(\*)"' "$FIXTURE/home/.gemini/antigravity-cli/settings.json" || fail "the CLI's settings do not deny shell commands"
grep -q '"useG1Credits": false' "$FIXTURE/home/.gemini/antigravity-cli/settings.json" || fail "the CLI's settings do not keep paid credits off"
movie One Film 4
printf '5\n00:00:09,000 --> 00:00:09,500\nSubtitles by PlexMind\n\n' >> "$FIXTURE/movies/One/Film/Film.en.srt"
run_translate "$FIXTURE/movies/One"
[ "$RC" -eq 0 ] || fail "agent run exited $RC: $(tail -n 8 "$LOG")"
OUT="$FIXTURE/movies/One/Film/Film.es-MX.srt"
grep -qxF '¿A dónde vas, 3?' "$OUT" || fail "the agent's translation was not written: $(cat "$OUT" 2>/dev/null)"
grep -qxF 'Subtitles by PlexMind' "$OUT" || fail "the watermark cue was not copied"
[ "$(grep -c -- '-->' "$OUT")" -eq 5 ] || fail "the translation does not have every cue"
[ "$(tasks_run)" -eq 1 ] || fail "one file took $(tasks_run) agent runs instead of 1"
[ "$(cat "$FIXTURE/mock/task-sizes")" = "4" ] || fail "the watermark cue was handed to the agent"
grep -qxF -- '-p Read TASK.md in this folder and carry it out. --mode accept-edits --output-format json --print-timeout 30m --model fake-model-low' "$CALLS" \
  || fail "the CLI was not run with the fixed command: $(grep '^-p' "$CALLS")"
grep -qF 'into Mexican Spanish' "$FIXTURE/mock/last-task.md" || fail "the task does not name the language"
grep -qF 'a JSON array of exactly 4 strings' "$FIXTURE/mock/last-task.md" || fail "the task does not say how many cues to return"
grep -qF 'never "coger"' "$FIXTURE/mock/last-task.md" || fail "the task lost the rule for Mexican Spanish"
[ ! -e "$FIXTURE/mock/curl" ] || fail "an agent run used curl: $(cat "$FIXTURE/mock/curl")"
[ ! -e "$FIXTURE/data/plexmind_gpu.lock" ] || fail "an agent run took the GPU lock"
[ -e "$FIXTURE/data/plexmind_media_mutation.lock" ] || fail "an agent run did not take the media lock"
grep -qF 'LLM: translation is handed to the agent (Antigravity CLI, fake-model-low)' "$LOG" || fail "the log does not say the agent translates"
grep -qF 'AGENT: finished in' "$LOG" || fail "the log does not say how the agent's run went"
grep -qF '4/4 accepted' "$LOG" || fail "the log does not count the accepted cues"
[ -z "$(ls -A "$AGENT/tasks")" ] || fail "the task folder was left behind: $(ls "$AGENT/tasks")"
[ "$(status_field '.state')" = "idle" ] || fail "the runner is not idle after its task"

# --- A file the agent gets wrong fails alone ---
movie Two A 3
movie Two B 3
printf 'short-once' > "$FIXTURE/mock/mode"
run_translate "$FIXTURE/movies/Two"
[ "$RC" -eq 2 ] || fail "a run with one unusable file exited $RC: $(tail -n 8 "$LOG")"
[ "$(find "$FIXTURE/movies/Two" -name '*.failed' | wc -l)" -eq 1 ] || fail "the unusable file was not marked failed alone"
[ "$(find "$FIXTURE/movies/Two" -name '*.es-MX.srt' | wc -l)" -eq 1 ] || fail "the file after an unusable one was not translated"
grep -qF "The agent's file cannot be used (item_count_2_of_3)" "$LOG" || fail "the unusable file is not explained: $(grep -i agent "$LOG")"
[ -z "$(find "$FIXTURE/movies/Two" -name '*.temp*')" ] || fail "a failed file left its unfinished output behind"

# --- A run that writes nothing ---
movie Three Empty 2
printf 'none' > "$FIXTURE/mock/mode"
run_translate "$FIXTURE/movies/Three"
[ "$RC" -eq 2 ] || fail "a run where the agent wrote nothing exited $RC"
grep -qF 'The agent did not deliver this file: the agent finished without writing translated.json' "$LOG" || fail "the empty run is not explained"
[ -e "$FIXTURE/movies/Three/Empty/Empty.es-MX.failed" ] || fail "the file the agent wrote nothing for was not marked failed"

# --- Out of allowance in the middle of a run: stop, mark nothing ---
movie Four A 2
movie Four B 2
printf 'quota' > "$FIXTURE/mock/mode"
run_translate "$FIXTURE/movies/Four"
[ "$RC" -eq 0 ] || fail "a run that met the end of the allowance exited $RC: $(tail -n 8 "$LOG")"
[ "$(tasks_run)" -eq 1 ] || fail "the agent was asked $(tasks_run) times after its allowance ran out, instead of once"
grep -qF "STOPPED: the agent cannot work now (the agent's allowance is used up for now" "$LOG" || fail "the used-up allowance is not explained: $(grep -i agent "$LOG")"
nothing_failed Four "used-up allowance"
[ -z "$(find "$FIXTURE/movies/Four" -name '*.es-MX.*')" ] || fail "a run that met the end of the allowance left files behind"
printf 'ok' > "$FIXTURE/mock/mode"

# --- Allowance under the reserve: the agent holds the task, the run stops ---
printf '0.10' > "$FIXTURE/mock/allowance"
start_runner '.signed_in and ((.allowance // []) | map(select(.window == "5h"))[0].remaining_pct == 10)'
run_translate "$FIXTURE/movies/Four"
[ "$RC" -eq 0 ] || fail "a run held back by the reserve exited $RC: $(tail -n 8 "$LOG")"
[ "$(tasks_run)" -eq 0 ] || fail "the agent ran a task with its allowance under the reserve"
grep -qF 'STOPPED: the agent cannot work now (10% of the 5h allowance is left (Gemini Models), under the 25% kept free' "$LOG" \
  || fail "the reserve is not explained: $(grep -i agent "$LOG")"
nothing_failed Four "reserve"
rm -f "$FIXTURE/mock/allowance"

# --- Signed out: nothing is asked, nothing is marked ---
rm -f "$FIXTURE/mock/signed-in"
start_runner '(.signed_in | not) and .cli == "9.9.9" and (.note | test("agy login"))'
run_translate "$FIXTURE/movies/Four"
[ "$RC" -eq 1 ] || fail "a run with a signed-out agent exited $RC"
grep -qF 'ERROR: The agent is not ready (Sign in inside the agent container: agy login --no-browser); nothing was translated.' "$LOG" \
  || fail "the signed-out agent is not explained: $(grep -i agent "$LOG")"
[ "$(tasks_run)" -eq 0 ] || fail "a signed-out agent was given a task"
nothing_failed Four "signed out"
[ ! -e "$FIXTURE/mock/curl" ] || fail "llama.cpp was asked in the agent's place"

# --- No agent container at all ---
stop_runner
rm -f "$AGENT/status.json"
run_translate "$FIXTURE/movies/Four"
[ "$RC" -eq 1 ] || fail "a run without an agent exited $RC"
grep -qF 'ERROR: The agent is not ready (no agent container answers' "$LOG" || fail "the missing agent is not explained"
nothing_failed Four "no agent"
[ ! -e "$FIXTURE/data/plexmind_gpu.lock" ] || fail "a run without an agent took the GPU lock"

echo "translate agent tests passed"
