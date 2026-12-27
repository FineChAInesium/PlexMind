#!/usr/bin/env bash
# A Cantonese transcript (Title.yue.srt) is put into written Chinese
# (Title.zh.srt) by the translation job: for Chinese only, with a prompt of its
# own, checked as Chinese-to-Chinese, and in place of an English subtitle of
# the same video. Nothing happens when nobody translates into Chinese or
# CANTONESE_AUDIO=0. All lines here are made up for the tests.
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
FIXTURE=$(mktemp -d)
RUNNER=""
stop_runner() { [ -z "$RUNNER" ] || { kill "$RUNNER" 2>/dev/null || true; wait "$RUNNER" 2>/dev/null || true; RUNNER=""; }; }
trap 'stop_runner; rm -rf "$FIXTURE"' EXIT
chmod 755 "$FIXTURE"
mkdir -p "$FIXTURE/movies" "$FIXTURE/tv" "$FIXTURE/data" "$FIXTURE/bin" "$FIXTURE/mock" "$FIXTURE/home"
LOG="$FIXTURE/data/translation.log"
PAYLOADS="$FIXTURE/mock/payloads"
KEY="sk-made-up-0123456789abcdef"   # made up for this test; no provider issued it

cp -R "$ROOT/scripts" "$FIXTURE/scripts"
cat > "$FIXTURE/scripts/fix_srt_ordering.py" <<'EOF'
EOF

# A cloud API. It keeps every request, and answers the way a model that does
# the job would: the Cantonese-only words of each line in their written form.
# MOCK_MODE=english answers in English instead; MOCK_MODE=same hands every
# line back as it came.
cat > "$FIXTURE/bin/curl" <<'EOF'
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
jq -c '{system: .messages[0].content, user: .messages[-1].content}' "$payload" >> "$MOCK_DIR/payloads"
case "$(jq -r '.messages[0].content' "$payload")" in
  *粵語*|*粤语*)
    written='gsub("嘅"; "的") | gsub("唔"; "不") | gsub("喺"; "在") | gsub("佢"; "他") | gsub("我哋"; "我們")'
    case "${MOCK_MODE:-written}" in
      english) written='"I do not know where he is."' ;;
      same) written='.' ;;
    esac ;;
  *英文字幕*) written='"你要去哪裡？"' ;;      # an English subtitle into Chinese
  *) written='"¿A dónde vas?"' ;;             # an English subtitle into Spanish
esac
last=$(jq -r '.messages[-1].content' "$payload" | tail -n 1)
if content=$(printf '%s' "$last" | jq -ce "if type == \"array\" then [.[] | $written] else error(\"one cue\") end" 2>/dev/null); then
  :
else
  content=$(jq -r '.messages[-1].content' "$payload" | sed '1d' | jq -Rrs "rtrimstr(\"\n\") | $written")
fi
finish 200 "$(jq -nc --arg c "$content" '{choices: [{finish_reason: "stop", message: {content: $c}}]}')"
EOF
# Google's CLI, as far as the agent's runner uses it: it rewrites the same way.
cat > "$FIXTURE/bin/agy" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "$*" >> "$MOCK_DIR/calls"
case "${1:-}" in
  --version) echo "9.9.9" ;;
  login) : ;;
  models) printf 'fake-model-low\tFake (Low)\n' ;;
  usage) printf '{"status":"SUCCESS","command":{"name":"usage","data":{"groups":[{"name":"Gemini Models","buckets":[{"window":"weekly","remaining_fraction":1,"reset_time":"2030-01-07T00:00:00Z"},{"window":"5h","remaining_fraction":1,"reset_time":"2030-01-01T05:00:00Z"}]}]}}}\n' ;;
  -p)
    cp TASK.md "$MOCK_DIR/last-task.md"
    jq -c '[.[] | gsub("嘅"; "的") | gsub("唔"; "不") | gsub("喺"; "在") | gsub("佢"; "他") | gsub("我哋"; "我們")]' cues.json > translated.json
    printf '{"status":"SUCCESS","error":null,"response":"done","num_turns":1,"duration_seconds":1,"usage":{"input_tokens":10,"output_tokens":20,"total_tokens":30}}\n' ;;
  *) exit 2 ;;
esac
EOF
chmod +x "$FIXTURE/bin/curl" "$FIXTURE/bin/agy"
chmod -R a+rX "$FIXTURE/bin" "$FIXTURE/scripts"
chmod 777 "$FIXTURE/mock" "$FIXTURE/home" "$FIXTURE/data"

fail() { echo "FAIL: $*" >&2; [ ! -s "$LOG" ] || tail -n 12 "$LOG" >&2; exit 1; }
cloud() { printf '%s' "{\"api_url\":\"https://api.example.test/v1\",\"model\":\"vendor/cloud-model\",\"api_key\":\"$KEY\",\"jobs\":{\"translation\":\"cloud\"}}" > "$FIXTURE/data/llm_cloud.json"; }
run_translate() {  # run_translate DIR [VAR=value...]
  local dir="$1"; shift
  rm -f "$PAYLOADS" "$FIXTURE/mock/calls"
  if [ -e "$LOG" ]; then : > "$LOG"; fi
  set +e
  env -u LLM_API_KEY -u LLM_API_URL -u LLM_MODEL -u CHINESE_SCRIPT -u CANTONESE_AUDIO -u SOURCE_LANG \
    PATH="$FIXTURE/bin:$PATH" MOCK_DIR="$FIXTURE/mock" \
    MOVIE_DIR="$dir" TV_DIR="$FIXTURE/tv" DATA_DIR="$FIXTURE/data" PLEX_URL= PLEX_TOKEN= \
    LOG_FILE="$LOG" LIFETIME_STATS_FILE="$FIXTURE/data/stats.env" \
    LLAMA_CPP_URL="http://llama.test:8080" LLAMA_CPP_MODEL="local-model" \
    TARGET_LANGUAGES=zh,es-MX TRANSLATION_BATCH_CUES=4 RUN_NOW=1 MAX_RUNTIME_MINUTES=0 MANAGE_LLAMA_CPP_CONTAINER=0 \
    CHUNK_RETRY_ATTEMPTS=2 CHUNK_RETRY_DELAY_SECONDS=0 FAILED_RETRY_HOURS=24 HEALTH_RETRY_SECONDS=0 \
    CLOUD_RATE_LIMIT_WAIT_SECONDS=0 AGENT_POLL_SECONDS=0.2 "$@" \
    bash "$FIXTURE/scripts/translate.sh" >/dev/null 2>&1
  RC=$?
  set -e
}
# Four lines as spoken; the third is long, as a line of dialogue can be.
LONG='呢個係我哋公司嘅新同事，佢今日第一日返工，大家要多啲關照佢，有咩唔明就問啦。'
cantonese() {  # cantonese FOLDER NAME -> FOLDER/NAME/NAME.yue.srt
  mkdir -p "$FIXTURE/movies/$1/$2"
  {
    printf '1\n00:00:01,000 --> 00:00:02,500\n你喺邊度呀？\n\n'
    printf '2\n00:00:03,000 --> 00:00:04,500\n我唔知佢嘅名。\n\n'
    printf '3\n00:00:05,000 --> 00:00:09,500\n%s\n\n' "$LONG"
    printf '4\n00:00:10,000 --> 00:00:11,500\n好，多謝。\n\n'
    printf '5\n00:00:12,000 --> 00:00:13,500\nSubtitles by PlexMind\n\n'
  } > "$FIXTURE/movies/$1/$2/$2.yue.srt"
}
english() {  # english FOLDER NAME -> FOLDER/NAME/NAME.en.srt
  mkdir -p "$FIXTURE/movies/$1/$2"
  for i in 1 2 3 4; do printf '%d\n00:00:%02d,000 --> 00:00:%02d,500\nWhere are you going, %d?\n\n' "$i" "$i" "$i" "$i"; done \
    > "$FIXTURE/movies/$1/$2/$2.en.srt"
}
asked() { local n; n=$(wc -l < "$PAYLOADS" 2>/dev/null) || true; echo "${n:-0}"; }

# --- Cantonese into written Chinese, and into nothing else ---
cloud
cantonese One Film
run_translate "$FIXTURE/movies/One"
[ "$RC" -eq 0 ] || fail "the run exited $RC"
OUT="$FIXTURE/movies/One/Film/Film.zh.srt"
[ -f "$OUT" ] || fail "no written-Chinese subtitle was made: $(find "$FIXTURE/movies/One" -type f | sort)"
grep -qxF '你在邊度呀？' "$OUT" || fail "line 1 was not put into written Chinese: $(sed -n 3p "$OUT")"
grep -qxF '我不知他的名。' "$OUT" || fail "line 2 was not put into written Chinese: $(sed -n 7p "$OUT")"
grep -qF '我們公司的新同事' "$OUT" || fail "the long line was turned away or lost: $(sed -n 11p "$OUT")"
grep -qxF '好，多謝。' "$OUT" || fail "a line that is already written Chinese did not stay as it is"
grep -qxF 'Subtitles by PlexMind' "$OUT" || fail "the watermark cue was not copied"
[ "$(grep -c -- '-->' "$OUT")" -eq 5 ] || fail "the subtitle does not have every cue"
cmp -s <(grep -- '-->' "$OUT") <(grep -- '-->' "$FIXTURE/movies/One/Film/Film.yue.srt") || fail "the timing is not the transcript's"
[ ! -e "$FIXTURE/movies/One/Film/Film.es-MX.srt" ] || fail "a Cantonese transcript was translated into Spanish"
[ -e "$FIXTURE/movies/One/Film/Film.yue.srt" ] || fail "the Cantonese transcript is gone"
[ "$(asked)" -eq 1 ] || fail "four lines took $(asked) requests instead of one batch"
grep -qF '粵語口語字幕' "$PAYLOADS" || fail "the model was not told the lines are Cantonese: $(cut -c1-200 "$PAYLOADS")"
grep -qF '書面中文' "$PAYLOADS" || fail "the model was not asked for written Chinese"
grep -qF '繁體字' "$PAYLOADS" || fail "the model was not asked for Traditional characters"
! grep -qF '英文字幕' "$PAYLOADS" || fail "the model was told the lines are English"
grep -qF 'LIBRARY: 0 source subs, 1 Cantonese transcript(s) to read as written Chinese' "$LOG" || fail "the log does not count the transcript: $(grep LIBRARY "$LOG")"
grep -qF 'Translating to [zh]: Film.yue.srt' "$LOG" || fail "the log does not name the file"
# Done is done.
run_translate "$FIXTURE/movies/One"
[ "$RC" -eq 0 ] && [ "$(asked)" -eq 0 ] || fail "a transcript that has its Chinese subtitle was worked on again (exit $RC, $(asked) requests)"

# --- Simplified, when that is the choice ---
cantonese Simple Film
printf '{"target_languages": ["zh"], "chinese_script": "simplified"}' > "$FIXTURE/data/translation_settings.json"
run_translate "$FIXTURE/movies/Simple"
rm -f "$FIXTURE/data/translation_settings.json"
[ "$RC" -eq 0 ] || fail "the Simplified run exited $RC"
grep -qF '书面中文' "$PAYLOADS" && grep -qF '简体字' "$PAYLOADS" || fail "the model was not asked for Simplified characters"
[ -f "$FIXTURE/movies/Simple/Film/Film.zh.srt" ] || fail "the Simplified run wrote nothing"

# --- An answer in another language is not the line ---
cantonese Wrong Film
run_translate "$FIXTURE/movies/Wrong" MOCK_MODE=english
[ "$RC" -eq 2 ] || fail "a run that got English back exited $RC"
[ ! -e "$FIXTURE/movies/Wrong/Film/Film.zh.srt" ] || fail "English was published as the written-Chinese subtitle"
[ -e "$FIXTURE/movies/Wrong/Film/Film.zh.failed" ] || fail "the file was not marked failed"
grep -qF 'missing_target_script' "$LOG" || fail "the log does not say why the answer was turned away: $(grep -i 'reject\|WARNING' "$LOG" | head -3)"

# --- Lines handed back as they came are a subtitle too (much Cantonese is written the same) ---
cantonese Same Film
run_translate "$FIXTURE/movies/Same" MOCK_MODE=same
[ "$RC" -eq 0 ] || fail "a run that got the lines back unchanged exited $RC"
grep -qxF '你喺邊度呀？' "$FIXTURE/movies/Same/Film/Film.zh.srt" || fail "unchanged lines were not accepted"

# --- An English subtitle of the same video: Chinese comes from the transcript ---
cantonese Both Film; english Both Film
run_translate "$FIXTURE/movies/Both"
[ "$RC" -eq 0 ] || fail "the run with both sources exited $RC"
grep -qxF '我不知他的名。' "$FIXTURE/movies/Both/Film/Film.zh.srt" || fail "Chinese was not made from the Cantonese transcript: $(sed -n 7p "$FIXTURE/movies/Both/Film/Film.zh.srt" 2>/dev/null)"
[ -f "$FIXTURE/movies/Both/Film/Film.es-MX.srt" ] || fail "Spanish was not made from the English subtitle"
! grep -qF '英文字幕' "$PAYLOADS" || fail "Chinese was asked for from the English subtitle too"
# A Chinese subtitle that is already there stays, whatever it was made from.
cantonese Kept Film
printf '1\n00:00:01,000 --> 00:00:02,500\n舊的字幕。\n\n' > "$FIXTURE/movies/Kept/Film/Film.zh.srt"
run_translate "$FIXTURE/movies/Kept"
[ "$(asked)" -eq 0 ] || fail "a video that has a Chinese subtitle was worked on"
grep -qxF '舊的字幕。' "$FIXTURE/movies/Kept/Film/Film.zh.srt" || fail "the Chinese subtitle that was there was replaced"

# --- Plex lists the transcript itself under Chinese: that is no reason to skip.
# A Chinese track inside the video is.
if command -v ffmpeg >/dev/null; then
  cantonese Listed Film
  ffmpeg -nostdin -v error -y -f lavfi -i color=c=black:s=64x64:d=2 -c:v mpeg4 "$FIXTURE/movies/Listed/Film/Film.mkv"
  jq -n --arg v "$FIXTURE/movies/Listed/Film/Film.mkv" --arg sig "$(stat -c '%s' "$FIXTURE/movies/Listed/Film/Film.mkv"):$(stat -c '%Y' "$FIXTURE/movies/Listed/Film/Film.mkv")" \
    '{($v): {sig: $sig, checked: (now | floor), embedded: [], plex: ["zh"]}}' > "$FIXTURE/data/subtitle_inventory.json"
  run_translate "$FIXTURE/movies/Listed"
  [ "$RC" -eq 0 ] || fail "the run for a transcript Plex lists exited $RC"
  [ -f "$FIXTURE/movies/Listed/Film/Film.zh.srt" ] || fail "a transcript Plex lists under Chinese was taken for a Chinese subtitle"
  rm -f "$FIXTURE/data/subtitle_inventory.json"
  cantonese Inside Film
  printf '1\n00:00:00,100 --> 00:00:01,500\n片內字幕。\n\n' > "$FIXTURE/mock/inside.srt"
  ffmpeg -nostdin -v error -y -f lavfi -i color=c=black:s=64x64:d=2 -i "$FIXTURE/mock/inside.srt" \
    -map 0 -map 1 -c:v mpeg4 -c:s srt -metadata:s:s:0 language=chi "$FIXTURE/movies/Inside/Film/Film.mkv"
  run_translate "$FIXTURE/movies/Inside"
  [ "$(asked)" -eq 0 ] || fail "a video with a Chinese subtitle inside was given another"
  [ ! -e "$FIXTURE/movies/Inside/Film/Film.zh.srt" ] || fail "a Chinese subtitle was written beside the one inside the video"
fi

# --- Nobody translates into Chinese, or the step is switched off: nothing ---
cantonese Off Film
run_translate "$FIXTURE/movies/Off" TARGET_LANGUAGES=es-MX
[ "$RC" -eq 0 ] && [ "$(asked)" -eq 0 ] || fail "a Cantonese transcript was worked on though nobody translates into Chinese (exit $RC, $(asked) requests)"
run_translate "$FIXTURE/movies/Off" CANTONESE_AUDIO=0
[ "$RC" -eq 0 ] && [ "$(asked)" -eq 0 ] || fail "CANTONESE_AUDIO=0 still worked on a Cantonese transcript"
[ -z "$(find "$FIXTURE/movies/Off" -name '*.zh.*')" ] || fail "something was written for a transcript that is not to be read"
# With an English subtitle beside it, Chinese then comes from that, as before.
english Off Film
run_translate "$FIXTURE/movies/Off" CANTONESE_AUDIO=0 TARGET_LANGUAGES=zh
[ "$RC" -eq 0 ] || fail "the run with the step off exited $RC"
grep -qF '英文字幕' "$PAYLOADS" || fail "with the step off, Chinese was not asked for from the English subtitle"

# --- The agent gets a task of its own for it ---
printf '%s' '{"jobs":{"translation":"agent"},"agent_model":"fake-model-low","agent_reserve_pct":25}' > "$FIXTURE/data/llm_cloud.json"
env PATH="$FIXTURE/bin:$PATH" MOCK_DIR="$FIXTURE/mock" HOME="$FIXTURE/home" PUID=0 \
  AGENT_WORK_DIR="$FIXTURE/data/agent" AGENT_CLI="$FIXTURE/bin/agy" AGENT_TASK_PAUSE_SECONDS=0 AGENT_HEARTBEAT_SECONDS=1 \
  python3 "$FIXTURE/scripts/agent_runner.py" > "$FIXTURE/runner.log" 2>&1 &
RUNNER=$!
tries=0
until [ "$(jq -r '.signed_in and (.models | length) == 1' "$FIXTURE/data/agent/status.json" 2>/dev/null)" = "true" ]; do
  tries=$((tries + 1)); [ "$tries" -lt 150 ] || fail "the agent's runner never got ready: $(tail -n 5 "$FIXTURE/runner.log")"
  sleep 0.2
done
cantonese Agent Film
run_translate "$FIXTURE/movies/Agent"
[ "$RC" -eq 0 ] || fail "the agent run exited $RC"
OUT="$FIXTURE/movies/Agent/Film/Film.zh.srt"
grep -qxF '我不知他的名。' "$OUT" || fail "the agent's written Chinese was not published: $(cat "$OUT" 2>/dev/null)"
grep -qF '我們公司的新同事' "$OUT" || fail "the agent's long line was lost"
[ "$(grep -c '^-p ' "$FIXTURE/mock/calls")" -eq 1 ] || fail "one file took more than one agent run"
TASK="$FIXTURE/mock/last-task.md"
grep -qF 'Rewrite the Cantonese subtitles of "Film" as standard written Chinese in Traditional Chinese characters.' "$TASK" || fail "the task does not say what to do: $(sed -n 3p "$TASK")"
grep -qF 'a JSON array of exactly 4 strings' "$TASK" || fail "the task does not say how many cues to return"
grep -qF 'Do not translate into English' "$TASK" || fail "the task does not keep the agent from translating"
! grep -qF 'in English' "$TASK" || fail "the task says the cues are English"
grep -qF '4/4 accepted' "$LOG" || fail "the log does not count the accepted cues: $(grep AGENT "$LOG")"
! grep -qF 'much longer or shorter' "$LOG" || fail "lines of ordinary length were counted as odd: $(grep AGENT "$LOG")"
stop_runner

echo "translate cantonese tests passed"
