#!/usr/bin/env bash
# translate.sh with translation switched to a cloud API (Settings > Cloud AI):
# requests go to the provider with the key in a header file and never on a
# command line, llama.cpp and the GPU lock are left alone, what only llama.cpp
# understands is taken out of the request, and a provider that turns the
# account away stops the run instead of marking every file failed. With the
# switch on Local nothing changes.
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
FIXTURE=$(mktemp -d)
trap 'rm -rf "$FIXTURE"' EXIT
mkdir -p "$FIXTURE/movies" "$FIXTURE/tv" "$FIXTURE/data" "$FIXTURE/bin"
LOG="$FIXTURE/data/translation.log"
REQUESTS="$FIXTURE/requests"
ARGV="$FIXTURE/argv"
# Made up for this test; no provider issued it.
KEY="sk-made-up-0123456789abcdef"

cp -R "$ROOT/scripts" "$FIXTURE/scripts"
cat > "$FIXTURE/scripts/fix_srt_ordering.py" <<'EOF'
EOF

# Records every call: its command line, the address, the Authorization header
# it was given through a file, and what the request carried.
cat > "$FIXTURE/bin/curl" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "$*" >> "$MOCK_ARGV_LOG"
out=""; wants_status=0; payload=""; url=""; header_file=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    -w) wants_status=1; shift 2 ;;
    -d) payload="${2#@}"; shift 2 ;;
    -H) case "$2" in @*) header_file="${2#@}" ;; esac; shift 2 ;;
    -X|--connect-timeout|--max-time) shift 2 ;;
    http://*|https://*) url="$1"; shift ;;
    *) shift ;;
  esac
done
auth="none"; [ -z "$header_file" ] || auth=$(cat "$header_file")
finish() {
  [ -z "$out" ] || [ "$out" = /dev/null ] || printf '%s' "$2" > "$out"
  [ "$wants_status" -eq 0 ] || printf '%s' "$1"
  exit 0
}
case "$url" in
  */models|*/key)
    printf 'check\t%s\t%s\n' "$url" "$auth" >> "$MOCK_REQUEST_LOG"
    finish "${MOCK_CHECK_STATUS:-200}" '{"data":[]}' ;;
esac
count=$(( $(cat "$MOCK_COUNT_FILE" 2>/dev/null || echo 0) + 1 ))
printf '%s\n' "$count" > "$MOCK_COUNT_FILE"
printf 'chat\t%s\t%s\t%s\n' "$url" "$auth" "$(jq -c '{model, keys: (keys | sort)}' "$payload")" >> "$MOCK_REQUEST_LOG"
if [ -n "${MOCK_CHAT_STATUS:-}" ] && [ "$count" -le "${MOCK_CHAT_STATUS_FIRST:-1000000}" ]; then
  finish "$MOCK_CHAT_STATUS" '{"error":{"message":"refused"}}'
fi
if [ "${MOCK_REFUSE_SAMPLING:-0}" = 1 ] && jq -e 'has("temperature")' "$payload" >/dev/null; then
  finish 400 '{"error":{"message":"temperature is not supported with this model"}}'
fi
# A batch asks with a JSON array on the last line of the user message and
# wants one back; "..., N?" becomes "Hola, N.". A single cue gets "Hola.".
last=$(jq -r '.messages[-1].content' "$payload" | tail -n 1)
if ! content=$(printf '%s' "$last" | jq -ce 'if type == "array" then [.[] | split(", ") | last | rtrimstr("?") | "Hola, \(.)."] else error("one cue") end' 2>/dev/null); then
  content='Hola.'
fi
finish 200 "$(jq -nc --arg c "$content" '{choices: [{finish_reason: "stop", message: {content: $c}}]}')"
EOF
chmod +x "$FIXTURE/bin/curl"

fail() { echo "FAIL: $*" >&2; exit 1; }
settings() { printf '%s' "$1" > "$FIXTURE/data/llm_cloud.json"; }
cloud_settings() {  # cloud_settings [API address]
  settings "{\"api_url\":\"${1:-https://api.example.test/v1}\",\"model\":\"vendor/cloud-model\",\"api_key\":\"$KEY\",\"jobs\":{\"translation\":\"cloud\"}}"
}
run_translate() {  # run_translate DIR [VAR=value...]; the given settings win
  local dir="$1"; shift
  rm -f "$FIXTURE/count" "$REQUESTS" "$ARGV" "$FIXTURE/data/plexmind_gpu.lock"
  if [ -e "$LOG" ]; then : > "$LOG"; fi
  set +e
  env -u LLM_API_KEY -u LLM_API_URL -u LLM_MODEL \
    PATH="$FIXTURE/bin:$PATH" MOCK_COUNT_FILE="$FIXTURE/count" MOCK_REQUEST_LOG="$REQUESTS" MOCK_ARGV_LOG="$ARGV" \
    MOVIE_DIR="$dir" TV_DIR="$FIXTURE/tv" DATA_DIR="$FIXTURE/data" \
    LOG_FILE="$LOG" LIFETIME_STATS_FILE="$FIXTURE/data/stats.env" \
    LLAMA_CPP_URL="http://llama.test:8080" LLAMA_CPP_MODEL="local-model" \
    TARGET_LANGUAGES=es-MX TRANSLATION_BATCH_CUES=1 RUN_NOW=1 MAX_RUNTIME_MINUTES=0 MANAGE_LLAMA_CPP_CONTAINER=0 \
    CHUNK_RETRY_ATTEMPTS=3 CHUNK_RETRY_DELAY_SECONDS=0 FAILED_RETRY_HOURS=24 HEALTH_RETRY_SECONDS=0 \
    CLOUD_RATE_LIMIT_WAIT_SECONDS=0 "$@" \
    bash "$FIXTURE/scripts/translate.sh" >/dev/null 2>&1
  RC=$?
  set -e
}
srt_cues() {  # srt_cues N -> N numbered cues
  local n="$1" i
  for i in $(seq 1 "$n"); do printf '%d\n00:00:%02d,000 --> 00:00:%02d,500\nWhere are you going, %d?\n\n' "$i" "$i" "$i" "$i"; done
}
movie() {  # movie NAME CUES -> a folder with NAME.en.srt
  mkdir -p "$FIXTURE/movies/$1"
  srt_cues "$2" > "$FIXTURE/movies/$1/$1.en.srt"
}
chats() { local n; n=$(grep -c '^chat' "$REQUESTS" 2>/dev/null) || true; echo "${n:-0}"; }
key_stays_private() {
  ! grep -qF "$KEY" "$ARGV" || fail "$1: the API key was on a command line"
  ! grep -qF "$KEY" "$LOG" || fail "$1: the API key was written to the log"
  local left
  left=$(find /tmp -maxdepth 1 -name 'llm_cloud_auth.*' -newer "$FIXTURE/bin/curl" 2>/dev/null | head -n 1)
  [ -z "$left" ] || fail "$1: the header file $left was left behind"
}

# A cloud run: one batch of four cues, sent to the provider with the key.
cloud_settings
movie Cloud 4
run_translate "$FIXTURE/movies/Cloud" TRANSLATION_BATCH_CUES=4
[ "$RC" -eq 0 ] || fail "cloud run exited $RC: $(tail -n 5 "$LOG")"
grep -qxF 'Hola, 3.' "$FIXTURE/movies/Cloud/Cloud.es-MX.srt" || fail "cloud run did not write the translation"
[ "$(chats)" -eq 1 ] || fail "cloud run took $(chats) chat requests instead of 1"
! grep -qF 'llama.test' "$REQUESTS" || fail "a cloud run asked llama.cpp"
grep -qF "chat"$'\t'"https://api.example.test/v1/chat/completions"$'\t'"Authorization: Bearer $KEY"$'\t' "$REQUESTS" \
  || fail "the chat request did not go to the provider with the key: $(cat "$REQUESTS")"
grep -qF "check"$'\t'"https://api.example.test/v1/models"$'\t'"Authorization: Bearer $KEY" "$REQUESTS" \
  || fail "the provider was not asked, with the key, before the run"
grep -qF '{"model":"vendor/cloud-model","keys":["max_tokens","messages","model","stream","temperature"]}' "$REQUESTS" \
  || fail "the request was not adapted for a cloud API: $(grep '^chat' "$REQUESTS")"
[ ! -e "$FIXTURE/data/plexmind_gpu.lock" ] || fail "a cloud run took the GPU lock"
[ -e "$FIXTURE/data/plexmind_media_mutation.lock" ] || fail "a cloud run did not take the media lock"
grep -qF 'LLM: translation is sent to api.example.test (model vendor/cloud-model)' "$LOG" || fail "the log does not say where translation went"
key_stays_private "cloud run"

# One cue per request works the same way.
movie Single 2
run_translate "$FIXTURE/movies/Single"
[ "$RC" -eq 0 ] || fail "one-cue cloud run exited $RC"
[ "$(chats)" -eq 2 ] || fail "one-cue cloud run took $(chats) requests instead of 2"
grep -qxF 'Hola.' "$FIXTURE/movies/Single/Single.es-MX.srt" || fail "one-cue cloud run did not write the translation"

# A key the provider rejects ends the run before any file is touched.
movie Rejected 1
run_translate "$FIXTURE/movies/Rejected" MOCK_CHECK_STATUS=401
[ "$RC" -eq 1 ] || fail "a rejected key exited $RC"
[ "$(chats)" -eq 0 ] || fail "requests were sent with a rejected key"
grep -qF 'rejected the API key. Check it under Settings > Cloud AI.' "$LOG" || fail "the rejected key is not explained"
[ ! -e "$FIXTURE/movies/Rejected/Rejected.es-MX.failed" ] || fail "a rejected key marked the file failed"
key_stays_private "rejected key"

# OpenRouter lists its models to anyone, so its key address is asked instead.
cloud_settings "https://openrouter.ai/api/v1"
run_translate "$FIXTURE/movies/Rejected" MOCK_CHECK_STATUS=401
[ "$RC" -eq 1 ] || fail "a key OpenRouter rejects exited $RC"
grep -qF "check"$'\t'"https://openrouter.ai/api/v1/key"$'\t' "$REQUESTS" || fail "OpenRouter was not asked about the key"
cloud_settings

# A model that refuses sampling settings is asked again without them, once,
# and the rest of the run leaves them out.
movie Plain 2
run_translate "$FIXTURE/movies/Plain" MOCK_REFUSE_SAMPLING=1
[ "$RC" -eq 0 ] || fail "run with a model refusing sampling settings exited $RC"
[ "$(chats)" -eq 3 ] || fail "refused sampling settings cost $(chats) requests instead of 3"
grep -qF 'refused the sampling settings for vendor/cloud-model' "$LOG" || fail "dropping the sampling settings was not logged"
tail -n 1 "$REQUESTS" | grep -qF '"keys":["max_tokens","messages","model","stream"]' || fail "later requests still carried sampling settings"

# A rate limit is waited out.
movie Slow 1
run_translate "$FIXTURE/movies/Slow" MOCK_CHAT_STATUS=429 MOCK_CHAT_STATUS_FIRST=2
[ "$RC" -eq 0 ] || fail "a passing rate limit exited $RC"
[ "$(chats)" -eq 3 ] || fail "a passing rate limit took $(chats) requests instead of 3"
grep -qF 'RATE LIMIT: api.example.test asked to slow down (HTTP 429)' "$LOG" || fail "the rate limit was not logged"
grep -qxF 'Hola.' "$FIXTURE/movies/Slow/Slow.es-MX.srt" || fail "nothing was translated after the rate limit passed"

# An account the provider turns away (no credit here) stops the run: the
# file is not marked failed, and the second file is not tried.
mkdir -p "$FIXTURE/movies/Broke/A" "$FIXTURE/movies/Broke/B"
srt_cues 1 > "$FIXTURE/movies/Broke/A/A.en.srt"
srt_cues 1 > "$FIXTURE/movies/Broke/B/B.en.srt"
run_translate "$FIXTURE/movies/Broke" MOCK_CHAT_STATUS=402
[ "$RC" -eq 1 ] || fail "a refused account exited $RC"
[ "$(chats)" -eq 1 ] || fail "a refused account was asked $(chats) times instead of once"
grep -qF 'FATAL: api.example.test refuses requests (HTTP 402' "$LOG" || fail "the refused account is not explained"
[ -z "$(find "$FIXTURE/movies/Broke" -name '*.failed')" ] || fail "a refused account marked a file failed"
key_stays_private "refused account"

# One forbidden answer may be about one line, so the file fails and the run
# goes on; nothing but forbidden answers is the account.
run_translate "$FIXTURE/movies/Broke" MOCK_CHAT_STATUS=403 MOCK_CHAT_STATUS_FIRST=3
[ "$RC" -eq 2 ] || fail "a run with one forbidden file exited $RC"
[ "$(find "$FIXTURE/movies/Broke" -name '*.failed' | wc -l)" -eq 1 ] || fail "one forbidden file was not marked failed alone"
[ "$(find "$FIXTURE/movies/Broke" -name '*.es-MX.srt' | wc -l)" -eq 1 ] || fail "the file after a forbidden one was not translated"
find "$FIXTURE/movies/Broke" \( -name '*.failed' -o -name '*.es-MX.*' \) -delete
run_translate "$FIXTURE/movies/Broke" MOCK_CHAT_STATUS=403
[ "$RC" -eq 1 ] || fail "an account that is always forbidden exited $RC"
[ "$(chats)" -eq 6 ] || fail "an always-forbidden account was asked $(chats) times instead of 6"
grep -qF 'FATAL: api.example.test refuses requests (HTTP 403' "$LOG" || fail "the forbidden account is not explained"

# OpenAI's newer models take max_completion_tokens.
cloud_settings "https://api.openai.com/v1"
movie Named 1
run_translate "$FIXTURE/movies/Named"
[ "$RC" -eq 0 ] || fail "run against api.openai.com exited $RC"
grep -qF '"keys":["max_completion_tokens","messages","model","stream","temperature"]' "$REQUESTS" || fail "max_tokens was not renamed for api.openai.com"

# With the switch on Local a saved key changes nothing: llama.cpp is asked,
# with its own request and no key, and the GPU lock is taken.
settings "{\"api_url\":\"https://api.example.test/v1\",\"model\":\"vendor/cloud-model\",\"api_key\":\"$KEY\",\"jobs\":{\"translation\":\"local\",\"recommendations\":\"cloud\"}}"
movie Local 1
run_translate "$FIXTURE/movies/Local"
[ "$RC" -eq 0 ] || fail "local run exited $RC"
grep -qF "chat"$'\t'"http://llama.test:8080/v1/chat/completions"$'\t'"none"$'\t' "$REQUESTS" || fail "a local run did not ask llama.cpp without a key"
! grep -qF 'example.test' "$REQUESTS" || fail "a local run asked the cloud API"
grep -qF '{"model":"local-model","keys":["chat_template_kwargs","max_tokens","messages","model","stream","temperature"]}' "$REQUESTS" \
  || fail "a local request changed: $(grep '^chat' "$REQUESTS")"
[ -e "$FIXTURE/data/plexmind_gpu.lock" ] || fail "a local run did not take the GPU lock"
key_stays_private "local run"

# A key in the environment alone keeps translation local, as before.
rm -f "$FIXTURE/data/llm_cloud.json"
movie Env 1
run_translate "$FIXTURE/movies/Env" LLM_API_KEY="$KEY"
[ "$RC" -eq 0 ] || fail "run with only LLM_API_KEY exited $RC"
! grep -qF 'example.test' "$REQUESTS" || fail "LLM_API_KEY alone sent translation to the cloud"
! grep -qF 'openrouter' "$REQUESTS" || fail "LLM_API_KEY alone sent translation to the cloud"

echo "translate cloud tests passed"
