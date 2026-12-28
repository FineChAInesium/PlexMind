#!/usr/bin/env bash
# A transcript of speech in another language (Title.ja.srt, noted by
# transcription) is a source for the translation job: a subtitle is made from
# it in the language chosen for such videos (English until changed) and in
# each translation language, each straight from the transcript. Only noted
# transcripts count. An older "English" transcript of the same speech gives
# way to the new English one, and a copy is kept. All lines here are made up
# for the tests.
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

# A cloud API. It keeps every request and answers in the language the system
# prompt asks for. MOCK_MODE=same hands every line back as it came.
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
  *粵語*|*粤语*) written='gsub("嘅"; "的") | gsub("唔"; "不") | gsub("喺"; "在") | gsub("佢"; "他")' ;;
  *"brief English"*) written='"Where are you going?"' ;;
  *"brief Traditional Chinese"*|*"brief Simplified Chinese"*) written='"你要去哪裡？"' ;;
  *"brief Mexican Spanish"*) written='"¿A dónde vas?"' ;;
  *"brief French"*) written='"Tu vas où ?"' ;;
  *英文字幕*) written='"從英文來的。"' ;;        # an English subtitle into Chinese
  *) written='"Del inglés."' ;;                 # an English subtitle into Spanish
esac
[ "${MOCK_MODE:-}" != same ] || written='.'
last=$(jq -r '.messages[-1].content' "$payload" | tail -n 1)
if content=$(printf '%s' "$last" | jq -ce "if type == \"array\" then [.[] | $written] else error(\"one cue\") end" 2>/dev/null); then
  :
else
  content=$(jq -r '.messages[-1].content' "$payload" | sed '1d' | jq -Rrs "rtrimstr(\"\n\") | $written")
fi
finish 200 "$(jq -nc --arg c "$content" '{choices: [{finish_reason: "stop", message: {content: $c}}]}')"
EOF
# Google's CLI, as far as the agent's runner uses it: it answers in the
# language its task names.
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
    sed -n 3p TASK.md >> "$MOCK_DIR/tasks"
    cp TASK.md "$MOCK_DIR/last-task.md"
    if grep -q 'into English' TASK.md; then line='Where are you going?'
    elif grep -q 'Chinese\.' TASK.md; then line='你要去哪裡？'
    else line='¿A dónde vas?'; fi
    jq -c --arg line "$line" '[.[] | $line]' cues.json > translated.json
    printf '{"status":"SUCCESS","error":null,"response":"done","num_turns":1,"duration_seconds":1,"usage":{"input_tokens":10,"output_tokens":20,"total_tokens":30}}\n' ;;
  *) exit 2 ;;
esac
EOF
chmod +x "$FIXTURE/bin/curl" "$FIXTURE/bin/agy"
chmod -R a+rX "$FIXTURE/bin" "$FIXTURE/scripts"
chmod 777 "$FIXTURE/mock" "$FIXTURE/home" "$FIXTURE/data"

fail() { echo "FAIL: $*" >&2; [ ! -s "$LOG" ] || tail -n 14 "$LOG" >&2; exit 1; }
cloud() { printf '%s' "{\"api_url\":\"https://api.example.test/v1\",\"model\":\"vendor/cloud-model\",\"api_key\":\"$KEY\",\"jobs\":{\"translation\":\"cloud\"}}" > "$FIXTURE/data/llm_cloud.json"; }
run_translate() {  # run_translate DIR [VAR=value...]
  local dir="$1"; shift
  rm -f "$PAYLOADS" "$FIXTURE/mock/calls" "$FIXTURE/mock/tasks"
  if [ -e "$LOG" ]; then : > "$LOG"; fi
  set +e
  env -u LLM_API_KEY -u LLM_API_URL -u LLM_MODEL -u CHINESE_SCRIPT -u CANTONESE_AUDIO -u SOURCE_LANG -u FOREIGN_INTO -u FOREIGN_TRANSCRIPT \
    PATH="$FIXTURE/bin:$PATH" MOCK_DIR="$FIXTURE/mock" \
    MOVIE_DIR="$dir" TV_DIR="$FIXTURE/tv" DATA_DIR="$FIXTURE/data" PLEX_URL= PLEX_TOKEN= \
    LOG_FILE="$LOG" LIFETIME_STATS_FILE="$FIXTURE/data/stats.env" \
    LLAMA_CPP_URL="http://llama.test:8080" LLAMA_CPP_MODEL="local-model" \
    TARGET_LANGUAGES=zh,es-MX TRANSLATION_BATCH_CUES=8 RUN_NOW=1 MAX_RUNTIME_MINUTES=0 MANAGE_LLAMA_CPP_CONTAINER=0 \
    CHUNK_RETRY_ATTEMPTS=2 CHUNK_RETRY_DELAY_SECONDS=0 FAILED_RETRY_HOURS=24 HEALTH_RETRY_SECONDS=0 \
    CLOUD_RATE_LIMIT_WAIT_SECONDS=0 AGENT_POLL_SECONDS=0.2 "$@" \
    bash "$FIXTURE/scripts/translate.sh" >/dev/null 2>&1
  RC=$?
  set -e
}
helper() { DATA_DIR="$FIXTURE/data" python3 "$FIXTURE/scripts/foreign_transcript.py" "$@"; }
noted() { helper note "$1" >/dev/null || fail "the transcript could not be noted: $1"; }
# Five lines as spoken, and the watermark.
japanese() {  # japanese FOLDER NAME -> FOLDER/NAME/NAME.ja.srt
  mkdir -p "$FIXTURE/movies/$1/$2"
  {
    printf '1\n00:00:01,000 --> 00:00:02,500\nどこへ行くの？\n\n'
    printf '2\n00:00:03,000 --> 00:00:04,500\n彼の名前は知らないよ。\n\n'
    printf '3\n00:00:05,000 --> 00:00:07,500\n今日は会社の新しい同僚が来ます。\n\n'
    printf '4\n00:00:08,000 --> 00:00:09,500\nはい、ありがとう。\n\n'
    printf '5\n00:00:10,000 --> 00:00:11,500\nまた明日ね。\n\n'
    printf '6\n00:00:12,000 --> 00:00:13,500\nSubtitles by PlexMind\n\n'
  } > "$FIXTURE/movies/$1/$2/$2.ja.srt"
  T="$FIXTURE/movies/$1/$2/$2"
}
# A subtitle of the same video in LANG, with timing of its own: what an older
# version made of the speech, or what was made from that.
older() {  # older FOLDER NAME LANG TEXT
  mkdir -p "$FIXTURE/movies/$1/$2"
  for i in 1 2 3 4 5 6; do printf '%d\n00:01:%02d,000 --> 00:01:%02d,700\n%s %d.\n\n' "$i" "$i" "$i" "$4" "$i"; done \
    > "$FIXTURE/movies/$1/$2/$2.$3.srt"
}
asked() { local n; n=$(wc -l < "$PAYLOADS" 2>/dev/null) || true; echo "${n:-0}"; }
lines_of() { grep -cxF "$2" "$1" 2>/dev/null || true; }

# --- A noted transcript: the chosen language and each translation language ---
cloud
japanese One Film; noted "$T.ja.srt"
run_translate "$FIXTURE/movies/One"
[ "$RC" -eq 0 ] || fail "the run exited $RC"
for made in en zh es-MX; do [ -f "$T.$made.srt" ] || fail "no $made subtitle was made: $(find "$FIXTURE/movies/One" -type f | sort)"; done
[ "$(lines_of "$T.en.srt" 'Where are you going?')" -eq 5 ] || fail "the English subtitle does not hold the answers: $(cat "$T.en.srt")"
[ "$(lines_of "$T.zh.srt" '你要去哪裡？')" -eq 5 ] || fail "the Chinese subtitle does not hold the answers"
[ "$(lines_of "$T.es-MX.srt" '¿A dónde vas?')" -eq 5 ] || fail "the Spanish subtitle does not hold the answers"
for made in en zh es-MX; do
  grep -qxF 'Subtitles by PlexMind' "$T.$made.srt" || fail "the watermark cue was not copied into $made"
  cmp -s <(grep -- '-->' "$T.$made.srt") <(grep -- '-->' "$T.ja.srt") || fail "the timing of $made is not the transcript's"
done
[ "$(asked)" -eq 3 ] || fail "three languages took $(asked) requests"
[ "$(grep -c 'in Japanese, written down from speech' "$PAYLOADS")" -eq 3 ] || fail "not every request said the lines are Japanese: $(cut -c1-160 "$PAYLOADS")"
grep -F 'brief Traditional Chinese' "$PAYLOADS" | grep -qF 'Write Traditional Chinese characters.' || fail "Chinese was not asked for in Traditional characters"
grep -qF 'Translate these Japanese subtitle cues into English.' "$PAYLOADS" || fail "the request does not name the two languages"
! grep -qF '英文字幕' "$PAYLOADS" || fail "the model was told the lines are English"
grep -qF 'LIBRARY: 0 source subs, 1 transcript(s) of another language to put into en and the translation languages' "$LOG" \
  || fail "the log does not count the transcript: $(grep LIBRARY "$LOG")"
grep -qF 'Translating to [en]: Film.ja.srt' "$LOG" || fail "the log does not name the file"
[ -s "$T.ja.srt" ] || fail "the transcript is gone"
# Done is done.
run_translate "$FIXTURE/movies/One"
[ "$RC" -eq 0 ] && [ "$(asked)" -eq 0 ] || fail "a transcript that has its subtitles was worked on again (exit $RC, $(asked) requests)"

# --- A subtitle in another language that nobody noted is not a transcript ---
japanese Plain Film
run_translate "$FIXTURE/movies/Plain"
[ "$RC" -eq 0 ] && [ "$(asked)" -eq 0 ] || fail "a Japanese subtitle that is no transcript was translated (exit $RC, $(asked) requests)"
[ -z "$(find "$FIXTURE/movies/Plain" -type f ! -name 'Film.ja.srt')" ] || fail "something was written beside it"

# --- Off, by the server's setting or the saved choice; another language chosen ---
japanese Off Film; noted "$T.ja.srt"
run_translate "$FIXTURE/movies/Off" FOREIGN_INTO=off
[ "$RC" -eq 0 ] && [ "$(asked)" -eq 0 ] || fail "FOREIGN_INTO=off still worked on a transcript (exit $RC, $(asked) requests)"
printf '{"foreign_into": "off"}' > "$FIXTURE/data/translation_settings.json"
run_translate "$FIXTURE/movies/Off" FOREIGN_INTO=en
[ "$RC" -eq 0 ] && [ "$(asked)" -eq 0 ] || fail "the saved choice Off did not win over the server's setting"
[ -z "$(find "$FIXTURE/movies/Off" -type f ! -name 'Film.ja.srt')" ] || fail "something was written though the step is off"
printf '{"foreign_into": "fr"}' > "$FIXTURE/data/translation_settings.json"
run_translate "$FIXTURE/movies/Off"
rm -f "$FIXTURE/data/translation_settings.json"
[ "$RC" -eq 0 ] || fail "the run with French chosen exited $RC"
[ "$(lines_of "$T.fr.srt" 'Tu vas où ?')" -eq 5 ] || fail "no subtitle in the chosen language: $(find "$FIXTURE/movies/Off" -type f | sort)"
[ -f "$T.zh.srt" ] && [ -f "$T.es-MX.srt" ] || fail "the translation languages were not made beside the chosen one"
[ ! -e "$T.en.srt" ] || fail "English was made though French is the choice"
grep -qF 'to put into fr and the translation languages' "$LOG" || fail "the log does not name the chosen language: $(grep LIBRARY "$LOG")"

# --- The chosen language is a translation language too: made once ---
japanese Chosen Film; noted "$T.ja.srt"
run_translate "$FIXTURE/movies/Chosen" FOREIGN_INTO=zh TARGET_LANGUAGES=zh
[ "$RC" -eq 0 ] && [ "$(asked)" -eq 1 ] || fail "one language took $(asked) requests (exit $RC)"
[ -f "$T.zh.srt" ] && [ ! -e "$T.en.srt" ] || fail "the wrong subtitles were made: $(find "$FIXTURE/movies/Chosen" -type f | sort)"

# --- A transcript is never put into its own language ---
mkdir -p "$FIXTURE/movies/Own/Film"; T="$FIXTURE/movies/Own/Film/Film"
for i in 1 2 3 4 5; do printf '%d\n00:00:%02d,000 --> 00:00:%02d,500\n你今天要去哪裡，第%d次？\n\n' "$i" "$i" "$i" "$i"; done > "$T.zh.srt"
cp "$T.zh.srt" "$FIXTURE/mock/own.zh.srt"
noted "$T.zh.srt"
run_translate "$FIXTURE/movies/Own"
[ "$RC" -eq 0 ] && [ "$(asked)" -eq 2 ] || fail "a Chinese transcript took $(asked) requests (exit $RC)"
[ -f "$T.en.srt" ] && [ -f "$T.es-MX.srt" ] || fail "a Chinese transcript did not get English and Spanish"
cmp -s "$T.zh.srt" "$FIXTURE/mock/own.zh.srt" || fail "the Chinese transcript itself was rewritten"
[ "$(grep -c 'in Chinese, written down from speech' "$PAYLOADS")" -eq 2 ] || fail "the requests do not say the lines are Chinese"

# --- What comes back in the language of the speech is not a translation ---
japanese Wrong Film; noted "$T.ja.srt"
run_translate "$FIXTURE/movies/Wrong" MOCK_MODE=same TARGET_LANGUAGES=zh
[ "$RC" -eq 2 ] || fail "a run that got the Japanese back exited $RC"
[ ! -e "$T.en.srt" ] && [ ! -e "$T.zh.srt" ] || fail "Japanese was published as a translation"
[ -e "$T.en.failed" ] && [ -e "$T.zh.failed" ] || fail "the files were not marked failed"
grep -qF 'missing_target_script' "$LOG" || fail "the log does not say why English was turned away: $(grep -i 'reject\|WARNING' "$LOG" | head -3)"
grep -qF 'source_language_left' "$LOG" || fail "the log does not say why Chinese was turned away: $(grep -i 'reject\|WARNING' "$LOG" | head -3)"

# --- An older "English" transcript of the same speech gives way ---
japanese Old Film; older Old Film en 'A misheard line'; older Old Film zh '舊的翻譯'
noted "$T.ja.srt"
helper gives-way "$T.en.srt" >/dev/null || fail "the old English file could not be noted"
run_translate "$FIXTURE/movies/Old"
[ "$RC" -eq 0 ] || fail "the run with a file that gives way exited $RC"
[ "$(lines_of "$T.en.srt" 'Where are you going?')" -eq 5 ] || fail "the old English file was not replaced: $(head -n 4 "$T.en.srt")"
KEPT=$(find "$FIXTURE/data/quarantine/translation-redo" -type f -name '*-Film.en.srt' 2>/dev/null | head -n 1)
[ -n "$KEPT" ] && grep -qxF 'A misheard line 3.' "$KEPT" || fail "no copy of the old English file was kept"
grep -qF '(Film.en.srt, made before the language of the speech was known, stays until the new one is ready)' "$LOG" || fail "the log does not say what is replaced"
grep -qF 'SUCCESS: en subtitle made from the ja transcript' "$LOG" || fail "the log does not report the replacement"
# Its translations are left to the redo, and nothing is made from the old English file.
grep -qxF '舊的翻譯 3.' "$T.zh.srt" || fail "the Chinese subtitle that was there was replaced outside a redo"
[ "$(lines_of "$T.es-MX.srt" '¿A dónde vas?')" -eq 5 ] || fail "Spanish was not made from the transcript"
! grep -qF '英文字幕' "$PAYLOADS" && ! grep -qF 'Del inglés' "$T.es-MX.srt" || fail "a subtitle was made from the old English file"
[ "$(asked)" -eq 2 ] || fail "English and Spanish took $(asked) requests"
! helper replaces "$T.en.srt" || fail "the new English subtitle still counts as one that gives way"
run_translate "$FIXTURE/movies/Old"
[ "$RC" -eq 0 ] && [ "$(asked)" -eq 0 ] || fail "the new English subtitle was made again (exit $RC, $(asked) requests)"
# A replacement that fails leaves the old file, and no marker in the library.
japanese Stays Film; older Stays Film en 'A misheard line'
noted "$T.ja.srt"; helper gives-way "$T.en.srt" >/dev/null
run_translate "$FIXTURE/movies/Stays" MOCK_MODE=same TARGET_LANGUAGES=en
[ "$RC" -eq 2 ] || fail "a replacement that failed exited $RC"
grep -qxF 'A misheard line 3.' "$T.en.srt" || fail "the old English file did not stay when its replacement failed"
[ ! -e "$T.en.failed" ] || fail "a failed replacement left a marker in the library"
[ -n "$(find "$FIXTURE/data/translation_redo" -name '*.failed' 2>/dev/null)" ] || fail "the failed replacement was not noted"

# --- An English subtitle that does not give way stays, and is not the source ---
japanese Human Film; older Human Film en 'A line people wrote'; noted "$T.ja.srt"
run_translate "$FIXTURE/movies/Human"
[ "$RC" -eq 0 ] || fail "the run beside an English subtitle exited $RC"
grep -qxF 'A line people wrote 3.' "$T.en.srt" || fail "an English subtitle that was there was replaced"
[ "$(lines_of "$T.zh.srt" '你要去哪裡？')" -eq 5 ] && [ "$(lines_of "$T.es-MX.srt" '¿A dónde vas?')" -eq 5 ] \
  || fail "the translation languages were not made from the transcript: $(head -n 3 "$T.zh.srt" 2>/dev/null)"
[ "$(asked)" -eq 2 ] || fail "two languages took $(asked) requests"
! grep -qF '英文字幕' "$PAYLOADS" || fail "Chinese was asked for from the English subtitle"

# --- Cantonese: Chinese is the rewrite, the rest come from the transcript ---
mkdir -p "$FIXTURE/movies/Canto/Film"; T="$FIXTURE/movies/Canto/Film/Film"
{
  printf '1\n00:00:01,000 --> 00:00:02,500\n你喺邊度呀？\n\n'
  printf '2\n00:00:03,000 --> 00:00:04,500\n我唔知佢嘅名。\n\n'
  printf '3\n00:00:05,000 --> 00:00:06,500\n好，多謝。\n\n'
} > "$T.yue.srt"
noted "$T.yue.srt"
run_translate "$FIXTURE/movies/Canto"
[ "$RC" -eq 0 ] || fail "the Cantonese run exited $RC"
grep -qxF '我不知他的名。' "$T.zh.srt" || fail "Chinese is not the written-Chinese rewrite: $(cat "$T.zh.srt" 2>/dev/null)"
[ "$(lines_of "$T.en.srt" 'Where are you going?')" -eq 3 ] || fail "a noted Cantonese transcript got no English"
[ "$(lines_of "$T.es-MX.srt" '¿A dónde vas?')" -eq 3 ] || fail "a noted Cantonese transcript got no Spanish"
[ "$(grep -c 'in Cantonese, written down from speech' "$PAYLOADS")" -eq 2 ] || fail "the requests do not say the lines are Cantonese"
grep -qF '粵語口語字幕' "$PAYLOADS" || fail "Chinese was not asked for as a rewrite"

# --- Transcription's note (lib.sh) ---
japanese Lib Film
(
  export DATA_DIR="$FIXTURE/data"; SCRIPT_DIR="$FIXTURE/scripts"
  log() { printf '%s\n' "$*" >> "$FIXTURE/mock/lib.log"; }
  eval "$(sed -n '/^script_helper() {/,/^}/p; /^note_foreign_transcript() {/,/^}/p' "$FIXTURE/scripts/lib.sh")"
  note_foreign_transcript "$T.ja.srt"
  note_foreign_transcript "$FIXTURE/movies/Lib/Film/Missing.ja.srt"
  note_foreign_transcript "$FIXTURE/movies/One/Film/Film.en.srt"
)
helper list | tr '\0' '\n' | grep -qxF "ja	$T.ja.srt" || fail "lib.sh did not note the transcript"
[ "$(grep -c 'WARNING: Missing.ja.srt could not be noted' "$FIXTURE/mock/lib.log")" -eq 1 ] || fail "a transcript that could not be noted was not reported"
! grep -qF 'Film.en.srt' "$FIXTURE/mock/lib.log" || fail "an English transcript was reported as a problem"

# --- The agent: one task for each language, worded for a transcript ---
agent() { printf '%s' '{"jobs":{"translation":"agent"},"agent_model":"fake-model-low","agent_reserve_pct":25'"${1:+,\"agent_redo\":\"$1\"}"'}' > "$FIXTURE/data/llm_cloud.json"; }
agent
env PATH="$FIXTURE/bin:$PATH" MOCK_DIR="$FIXTURE/mock" HOME="$FIXTURE/home" PUID=0 \
  AGENT_WORK_DIR="$FIXTURE/data/agent" AGENT_CLI="$FIXTURE/bin/agy" AGENT_TASK_PAUSE_SECONDS=0 AGENT_HEARTBEAT_SECONDS=1 \
  python3 "$FIXTURE/scripts/agent_runner.py" > "$FIXTURE/runner.log" 2>&1 &
RUNNER=$!
tries=0
until [ "$(jq -r '.signed_in and (.models | length) == 1' "$FIXTURE/data/agent/status.json" 2>/dev/null)" = "true" ]; do
  tries=$((tries + 1)); [ "$tries" -lt 150 ] || fail "the agent's runner never got ready: $(tail -n 5 "$FIXTURE/runner.log")"
  sleep 0.2
done
tasks_run() { local n; n=$(grep -c '^-p ' "$FIXTURE/mock/calls" 2>/dev/null) || true; echo "${n:-0}"; }
japanese Agent Film; noted "$T.ja.srt"
run_translate "$FIXTURE/movies/Agent"
[ "$RC" -eq 0 ] || fail "the agent run exited $RC"
[ "$(lines_of "$T.en.srt" 'Where are you going?')" -eq 5 ] || fail "the agent's English was not published: $(cat "$T.en.srt" 2>/dev/null)"
[ "$(lines_of "$T.zh.srt" '你要去哪裡？')" -eq 5 ] || fail "the agent's Chinese was not published"
[ "$(lines_of "$T.es-MX.srt" '¿A dónde vas?')" -eq 5 ] || fail "the agent's Spanish was not published"
[ "$(tasks_run)" -eq 3 ] || fail "three languages took $(tasks_run) agent runs"
grep -qxF 'Translate the subtitles of "Film" from Japanese into English.' "$FIXTURE/mock/tasks" || fail "the task does not name the two languages: $(cat "$FIXTURE/mock/tasks")"
grep -qxF 'Translate the subtitles of "Film" from Japanese into Traditional Chinese.' "$FIXTURE/mock/tasks" || fail "no task for Chinese: $(cat "$FIXTURE/mock/tasks")"
grep -qxF 'Translate the subtitles of "Film" from Japanese into Mexican Spanish.' "$FIXTURE/mock/tasks" || fail "no task for Spanish: $(cat "$FIXTURE/mock/tasks")"
grep -qF 'a JSON array of 5 strings. Each string is one subtitle cue in Japanese' "$FIXTURE/mock/last-task.md" || fail "the task does not say what the cues are"
grep -qF '5/5 accepted' "$LOG" || fail "the log does not count the accepted cues: $(grep AGENT "$LOG")"
! grep -qF 'much longer or shorter' "$LOG" || fail "lines of ordinary length were counted as odd: $(grep AGENT "$LOG")"

# --- The redo: what was made from the old English file is made again from the transcript ---
agent all
japanese Redo Film; older Redo Film en 'A misheard line'; older Redo Film zh '舊的翻譯'
noted "$T.ja.srt"; helper gives-way "$T.en.srt" >/dev/null
DATA_DIR="$FIXTURE/data" python3 "$FIXTURE/scripts/translation_redo.py" again "$T.zh.srt" >/dev/null || fail "the old Chinese translation could not be noted for the redo"
run_translate "$FIXTURE/movies/Redo" TARGET_LANGUAGES=zh
[ "$RC" -eq 0 ] || fail "the redo run exited $RC"
[ "$(lines_of "$T.en.srt" 'Where are you going?')" -eq 5 ] || fail "the old English file was not replaced on the agent"
[ "$(lines_of "$T.zh.srt" '你要去哪裡？')" -eq 5 ] || fail "the Chinese translation of the old English file was not made again: $(head -n 4 "$T.zh.srt")"
[ "$(tasks_run)" -eq 2 ] || fail "English and Chinese took $(tasks_run) agent runs"
! grep -qF 'into Traditional Chinese.' <(grep -v 'from Japanese' "$FIXTURE/mock/tasks") || fail "Chinese was made again from the English file: $(cat "$FIXTURE/mock/tasks")"
grep -qF 'REDO: 1 translation(s) made again; none is left to make again.' "$LOG" || fail "the redo's count is wrong: $(grep REDO "$LOG")"
[ -n "$(find "$FIXTURE/data/quarantine/translation-redo" -type f -name '*-Film.zh.srt' 2>/dev/null)" ] || fail "no copy of the old Chinese translation was kept"
run_translate "$FIXTURE/movies/Redo" TARGET_LANGUAGES=zh
[ "$RC" -eq 0 ] && [ "$(tasks_run)" -eq 0 ] || fail "what the agent made was made again (exit $RC, $(tasks_run) runs)"
stop_runner

echo "translate foreign tests passed"
