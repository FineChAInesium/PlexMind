#!/bin/bash
# ==============================================================================
# translate.sh — SRT Translation Backfill via llama.cpp LLM
# Version: 1.0.31 — PlexMind release line
#
# Finds .en.srt files, translates to target languages using llama.cpp's OpenAI-compatible chat API,
# or a cloud API with the same protocol when Settings sends translation there (llm_route.py),
# or hands each file whole to the agent companion when Settings says so (agent_task.py).
# A video with no .en.srt is translated from an English text subtitle inside the
# file or held by Plex, if it has one (see subtitle_inventory.py).
# Sends TRANSLATION_BATCH_CUES consecutive cues per request as a JSON array and
# requires a JSON array of exactly that many translations back; any cue the
# batch does not deliver is retried one cue per request. The SRT envelope is
# always rebuilt from the source cue, so the model cannot merge cues or move
# dialogue across timestamps.
#
# Requires: lib.sh, curl, jq, python3
# ==============================================================================

set -u

# --- CONFIGURATION ---
LLAMA_CPP_URL="${LLAMA_CPP_URL:-http://llama-cpp:8080}"
LLAMA_CPP_API_URL="${LLAMA_CPP_API_URL:-${LLAMA_CPP_URL%/}/v1/chat/completions}"
LLAMA_CPP_MODEL="${LLAMA_CPP_MODEL:-gemma-4-12b-it-Q5_K_M}"
LLAMA_CPP_MAX_TOKENS="${LLAMA_CPP_MAX_TOKENS:-768}"
CHUNK_RETRY_ATTEMPTS="${CHUNK_RETRY_ATTEMPTS:-3}"
CHUNK_RETRY_DELAY_SECONDS="${CHUNK_RETRY_DELAY_SECONDS:-2}"
FAILED_RETRY_HOURS="${FAILED_RETRY_HOURS:-24}"
# A cue the model cannot translate keeps its source line; a file fails only
# when more than this percentage of its cues had to fall back.
TRANSLATION_MAX_FALLBACK_PCT="${TRANSLATION_MAX_FALLBACK_PCT:-10}"
# Consecutive cues per llama.cpp request; 1 sends one cue per request.
TRANSLATION_BATCH_CUES="${TRANSLATION_BATCH_CUES:-8}"
case "$CHUNK_RETRY_ATTEMPTS:$CHUNK_RETRY_DELAY_SECONDS:$FAILED_RETRY_HOURS:$TRANSLATION_MAX_FALLBACK_PCT" in
    *[!0-9:]*|0:*) echo "FATAL: Translation retry settings must be non-negative integers and attempts must be at least 1." >&2; exit 2 ;;
esac
case "$TRANSLATION_BATCH_CUES:$LLAMA_CPP_MAX_TOKENS" in
    *[!0-9:]*|*:*:*|0*|*:0*) echo "FATAL: TRANSLATION_BATCH_CUES and LLAMA_CPP_MAX_TOKENS must be positive integers." >&2; exit 2 ;;
esac
SOURCE_LANG="${SOURCE_LANG:-en}"
# The language a film or show in another language gets a subtitle in, made
# from PlexMind's transcript of it (see TRANSCRIPTS OF OTHER LANGUAGES below);
# "off" leaves such videos as transcribed. This is the server's setting: the
# choice on the dashboard's Translate page comes first (refresh_foreign_into).
FOREIGN_INTO_FROM_ENV="${FOREIGN_INTO:-$SOURCE_LANG}"
FOREIGN_INTO=""
# Cue alignment is a correctness boundary, not a tuning knob: one chunk is
# one cue, and checkpoints and the SRT envelope are per cue. Batched requests
# return one JSON item per cue instead of free text, which small models would
# merge or shift between timestamps.
CHUNK_SIZE=1
LOG_FILE="${LOG_FILE:-/app/data/translation.log}"
LIFETIME_STATS_FILE="${LIFETIME_STATS_FILE:-/app/data/translation_stats.env}"

# Whisper URL required by lib.sh but unused here
WHISPER_API_URL="${WHISPER_API_URL:-http://whisper:9000/asr}"

# Target languages (comma-separated env var → array)
IFS=',' read -ra TARGET_LANGUAGES <<< "${TARGET_LANGUAGES:-zh,es-MX}"
TARGET_LANGUAGES_FROM_ENV="$(IFS=,; echo "${TARGET_LANGUAGES[*]}")"

HEALTH_CHECK_INTERVAL="${HEALTH_CHECK_INTERVAL:-5}"
LOG_RETENTION_DAYS="${LOG_RETENTION_DAYS:-7}"
MAX_RUNTIME_MINUTES="${MAX_RUNTIME_MINUTES:-0}"

# --- LOAD SHARED LIBRARY ---
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${SCRIPT_DIR}/lib.sh" || { echo "FATAL: Cannot load lib.sh"; exit 1; }

mkdir -p "$(dirname "$LOG_FILE")"
prepare_log_file
acquire_lock "/tmp/translation_backfill.lock"
# Shared with a transcription run (SIDE_BY_SIDE_JOBS): a translation sent to
# the agent or a cloud API needs no GPU and works beside it. A video is then
# worked on by the one that claims it first (claim_video). A run on the local
# model is still kept out, and keeps transcription out, by the GPU lock below.
acquire_lock "${DATA_DIR}/plexmind_media_mutation.lock" "$(library_lock_mode)"

# --- WHERE TRANSLATION IS SENT ---
# llama.cpp, or a cloud API when Settings (Cloud AI) or LLM_API_KEY sends
# translation there, or the agent companion; llm_route.py holds the rules.
# Decided once, for the whole run: a cloud or agent run takes no GPU lock and
# starts no llama.cpp, so it cannot change sides halfway. A change in Settings
# applies from the next run.
LLM_CLOUD=0
# The agent (Google's Antigravity CLI in its companion container) gets each
# file as one task: a folder under AGENT_DIR it reads the cues from and
# writes the translation to. Nothing is asked of it one line at a time.
LLM_AGENT=0
AGENT_MODEL=""
AGENT_DIR="${DATA_DIR:-/app/data}/agent"
AGENT_TASK_TIMEOUT_MINUTES="${AGENT_TASK_TIMEOUT_MINUTES:-30}"
case "$AGENT_TASK_TIMEOUT_MINUTES" in ''|*[!0-9]*|0*) AGENT_TASK_TIMEOUT_MINUTES=30 ;; esac
export AGENT_TASK_TIMEOUT_MINUTES
# The task the agent is working on for this run, called off if the run ends first.
AGENT_OPEN_TASK=""
# Set when the agent can take no more work now (signed out, allowance used
# up, container gone): the run ends there, and no file is marked failed.
AGENT_STOPPED=0
AGENT_STOP_REASON=""
# Which translations the local model made earlier the agent makes again once
# a run has nothing new left: "off", "next_up" (the episodes people are about
# to watch) or "all". Set under Settings > Cloud AI. translation_redo.py says
# which files those are, and copies each one aside before it is replaced.
AGENT_REDO="off"
# 1 while process_subtitle replaces a translation instead of adding one.
REDO=0
REDO_DONE=0
# Set when the redo ends early: the allowance has no room for it, or what the
# agent made could not be noted (the next run would make the same file again).
REDO_PAUSED=0
LLM_NAME="llama.cpp"
CHAT_URL="$LLAMA_CPP_API_URL"
MODELS_URL="${LLAMA_CPP_API_URL%/v1/chat/completions}/v1/models"
CHAT_MODEL="$LLAMA_CPP_MODEL"
# The cloud API's Authorization header, for `curl -H @file`: the key is never
# on a command line, where any process in the container could read it. mktemp
# makes the file new and readable by this user only.
LLM_AUTH_FILE=$(mktemp /tmp/llm_cloud_auth.XXXXXX) || LLM_AUTH_FILE=""
CURL_AUTH=()
# Set once the provider has refused a request for its sampling settings and
# then taken it without them: some hosted models accept only their defaults.
CLOUD_PLAIN_SAMPLING=0
# HTTP status of the last request, for telling a refusal of the account (key,
# credit, rate limit) from a problem with one file. A 403 can be either: some
# providers answer it for one line their moderation refuses, so it counts
# against the account only after several in a row with nothing accepted between.
LAST_HTTP_STATUS=""
CLOUD_FORBIDDEN_STREAK=0

resolve_llm_route() {
    local answer mode url model host redo=""
    if [ -z "$LLM_AUTH_FILE" ] || ! answer=$(umask 077; python3 "${SCRIPT_DIR}/llm_route.py" export translation "$LLM_AUTH_FILE" 2>/dev/null); then
        log "WARNING: The cloud AI settings could not be read; translation uses llama.cpp."
        return 0
    fi
    { IFS= read -r mode; IFS= read -r url; IFS= read -r model; IFS= read -r host; IFS= read -r redo; } <<< "$answer"
    if [ "$mode" = "agent" ]; then
        LLM_AGENT=1
        LLM_NAME="the agent"
        AGENT_MODEL="$model"
        case "$redo" in next_up|all) AGENT_REDO="$redo" ;; esac
        return 0
    fi
    if [ "$mode" != "cloud" ] || [ -z "$url" ] || [ -z "$model" ] || [ ! -s "$LLM_AUTH_FILE" ]; then
        return 0
    fi
    LLM_CLOUD=1
    LLM_NAME="${host:-the cloud API}"
    CHAT_URL="${url%/}/chat/completions"
    MODELS_URL="${url%/}/models"
    # OpenRouter lists its models to anyone, so that list says nothing about
    # the key; this address does (llm_client.check_cloud asks it too).
    case "$host" in openrouter.ai|*.openrouter.ai) MODELS_URL="${url%/}/key" ;; esac
    CHAT_MODEL="$model"
    CURL_AUTH=(-H "@${LLM_AUTH_FILE}")
}
trap '[ -z "$LLM_AUTH_FILE" ] || rm -f "$LLM_AUTH_FILE"' EXIT
resolve_llm_route
# Nothing is kept in /tmp for a local run.
if [ "$LLM_CLOUD" -eq 0 ] && [ -n "$LLM_AUTH_FILE" ]; then rm -f "$LLM_AUTH_FILE"; LLM_AUTH_FILE=""; fi
# A cloud or agent run leaves the GPU alone: recommendations on llama.cpp can run beside it.
[ "$LLM_CLOUD" -eq 1 ] || [ "$LLM_AGENT" -eq 1 ] || acquire_lock "${DATA_DIR}/plexmind_gpu.lock"

TEMP_JSON_PAYLOAD="/tmp/llama_cpp_payload.json"
TEMP_RESPONSE_FILE="/tmp/llama_cpp_response.json"

export TOTAL_FILES_SCANNED=0 TRANSLATIONS_PROCESSED=0 SKIPPED_EXISTING=0 SKIPPED_PLEX=0 SKIPPED_FAILED=0 FAILED_THIS_RUN=0
export SESSION_PROCESSING_SECONDS=0
FILES_SINCE_HEALTH_CHECK=0
TRANSLATED_FILES=()
# The video each of them belongs to (DIR/Title), and the translations left
# for a later run because transcription was working on their video.
TRANSLATED_BASES=()
SKIPPED_BUSY=0
# Videos with a translation and no source file beside them: a redo looks at these too.
REDO_SOURCE_VIDEOS=()
# Set when the count finds nothing new to translate and a redo is still to run.
NOTHING_PENDING=0
# Translations left alone because they failed on an earlier run; empty until
# the library has been counted, so a run that dies first keeps the last count.
HELD_BACK=""

# --- LIFETIME STATS ---
if [ -f "$LIFETIME_STATS_FILE" ]; then load_numeric_stats "$LIFETIME_STATS_FILE"; fi
LIFETIME_SCANNED="${LIFETIME_SCANNED:-0}"
LIFETIME_PROCESSED="${LIFETIME_PROCESSED:-0}"
LIFETIME_SKIPPED_EXISTING="${LIFETIME_SKIPPED_EXISTING:-0}"
LIFETIME_SKIPPED_FAILED="${LIFETIME_SKIPPED_FAILED:-0}"
LIFETIME_PROCESSING_SECONDS="${LIFETIME_PROCESSING_SECONDS:-0}"

# --- CHINESE: TRADITIONAL OR SIMPLIFIED ---
# The characters the file being translated is written in: traditional or
# simplified for a Chinese target, empty for any other. Set for each file by
# process_subtitle. The code zh does not say which; the choice is made on the
# dashboard's Translate page (or with CHINESE_SCRIPT) and is Traditional
# until changed.
ZH_SCRIPT=""

# The prompts' own name for a target: zh-Hans stands for zh in Simplified
# characters.
prompt_lang() {
    if [ "$1" = "zh" ] && [ "$ZH_SCRIPT" = "simplified" ]; then printf 'zh-Hans'; else printf '%s' "$1"; fi
}

# --- CANTONESE TRANSCRIPTS ---
# Transcription writes Cantonese speech down as Cantonese (Title.yue.srt:
# CANTONESE_AUDIO, transcribe.sh). A Cantonese film is read with a subtitle in
# written Chinese, so each such transcript is put into written Chinese here
# (Title.zh.srt, in the characters chosen for Chinese), when Chinese is one of
# the translation languages. It is a source like the English subtitles, for
# Chinese only, and SOURCE_LANG is yue while one is worked on.
cantonese_source() {
    local is=1
    shopt -s nocasematch
    [[ "${1##*/}" == *.yue.srt ]] && is=0
    shopt -u nocasematch
    return "$is"
}

chinese_target() {
    case "$1" in zh|zh-*) return 0 ;; esac
    return 1
}

# True when this run takes Cantonese transcripts: CANTONESE_AUDIO is not 0 and
# Chinese is a translation language.
wants_written_chinese() {
    local tl
    cantonese_apart || return 1
    for tl in "${TARGET_LANGUAGES[@]}"; do chinese_target "$tl" && return 0; done
    return 1
}

# The prompts for a Cantonese source, in the characters of the file being
# written (ZH_SCRIPT). $1: system, batch, user or batch-user.
cantonese_prompt() {
    if [ "$ZH_SCRIPT" = "simplified" ]; then
        case "$1" in
            system) echo "你是专业字幕编辑。输入是一句粤语口语字幕。将它改写为通顺、精简的书面中文（现代标准汉语），用简体字。保留原意和语气，人名、地名照原样；粤语特有的字词（例如「嘅、咗、喺、唔、冇、佢、乜嘢、点解」）要换成书面语的说法。本来已经是书面语的句子照原样输出。只输出改写后的对白；不要输出编号、时间戳、标签、解释或 Markdown。" ;;
            batch)  echo "你是专业字幕编辑。输入是一个 JSON 字符串数组，每个元素是一条粤语口语字幕。将每个元素改写为通顺、精简的书面中文（现代标准汉语），用简体字，只输出一个 JSON 字符串数组：元素数量和顺序与输入完全相同，第 N 个元素只包含第 N 条字幕的改写。保留原意和语气，人名、地名照原样；粤语特有的字词（例如「嘅、咗、喺、唔、冇、佢、乜嘢、点解」）要换成书面语的说法；本来已经是书面语的句子照原样输出。保留换行和 <i> 等格式标签；每个元素只改写该元素本身；即使句子延续到下一个元素，也绝不可把文字移到相邻元素。不要合并、拆分或省略字幕，不要输出编号、时间戳、解释或 Markdown。" ;;
            user)   printf '将以下粤语字幕改写为书面中文（简体字），只输出改写后的文字：\n' ;;
            batch-user) printf '将以下粤语字幕改写为书面中文（简体字），只输出改写后的文字（JSON 字符串数组，共 %s 个元素）：\n' "$2" ;;
        esac
    else
        case "$1" in
            system) echo "你是專業字幕編輯。輸入是一句粵語口語字幕。將它改寫為通順、精簡的書面中文（現代標準漢語），用繁體字。保留原意和語氣，人名、地名照原樣；粵語特有的字詞（例如「嘅、咗、喺、唔、冇、佢、乜嘢、點解」）要換成書面語的說法。本來已經是書面語的句子照原樣輸出。只輸出改寫後的對白；不要輸出編號、時間戳、標籤、解釋或 Markdown。" ;;
            batch)  echo "你是專業字幕編輯。輸入是一個 JSON 字串陣列，每個元素是一條粵語口語字幕。將每個元素改寫為通順、精簡的書面中文（現代標準漢語），用繁體字，只輸出一個 JSON 字串陣列：元素數量和順序與輸入完全相同，第 N 個元素只包含第 N 條字幕的改寫。保留原意和語氣，人名、地名照原樣；粵語特有的字詞（例如「嘅、咗、喺、唔、冇、佢、乜嘢、點解」）要換成書面語的說法；本來已經是書面語的句子照原樣輸出。保留換行和 <i> 等格式標籤；每個元素只改寫該元素本身；即使句子延續到下一個元素，也絕不可把文字移到相鄰元素。不要合併、拆分或省略字幕，不要輸出編號、時間戳、解釋或 Markdown。" ;;
            user)   printf '將以下粵語字幕改寫為書面中文（繁體字），只輸出改寫後的文字：\n' ;;
            batch-user) printf '將以下粵語字幕改寫為書面中文（繁體字），只輸出改寫後的文字（JSON 字串陣列，共 %s 個元素）：\n' "$2" ;;
        esac
    fi
}

# --- TRANSCRIPTS OF OTHER LANGUAGES ---
# Transcription writes speech down in its own language: a Japanese episode
# gets Title.ja.srt, and nothing its viewers can read. Each such transcript
# is a source here: a subtitle is made from it in the language chosen for
# videos in another language (FOREIGN_INTO: English until changed on the
# Translate page) and in each translation language, each straight from the
# transcript, not one from another. Which subtitle files are transcripts is
# noted by transcription as it makes them (foreign_transcript.py); a subtitle
# in another language that people made is never taken for one.
# While one is worked on SOURCE_LANG is its language and FOREIGN_TRANSCRIPT
# is 1: the prompts, the agent's task and the checks of what comes back
# (translation_cue.py) go by both.
declare -A FOREIGN_SOURCES=()   # transcript -> the language it is in
declare -A FOREIGN_OF=()        # DIR/Title of its video -> the transcript
# Subtitles PlexMind made of such speech before it knew the language (an
# "English" transcript of Japanese speech, by an older version). The
# translation of the new transcript takes their place; a copy is kept.
declare -A GIVES_WAY=()
FOREIGN_WANTED=()
# The two languages as a prompt names them; set for each file by process_subtitle.
FOREIGN_FROM=""
FOREIGN_TO=""

foreign_on() { [ -n "$FOREIGN_INTO" ] && [ "$FOREIGN_INTO" != "off" ]; }

foreign_source() { [ -n "$1" ] && [ -n "${FOREIGN_SOURCES["$1"]:-}" ]; }

# The choice saved on the Translate page, else the server's FOREIGN_INTO.
# Picked up between files, like the languages.
refresh_foreign_into() {
    local saved
    saved=$(jq -r '.foreign_into // empty | strings' "${DATA_DIR}/translation_settings.json" 2>/dev/null)
    [ -n "$saved" ] || saved="$FOREIGN_INTO_FROM_ENV"
    case "${saved,,}" in off|0|no|none|false) saved="off" ;; esac
    [[ "$saved" == "off" || "$saved" =~ ^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})?$ ]] || return 0
    [ "$saved" != "$FOREIGN_INTO" ] || return 0
    if [ -n "$FOREIGN_INTO" ]; then
        if [ "$saved" = "off" ]; then
            log "FOREIGN: videos in another language are left as transcribed from now on."
        else
            log "FOREIGN: videos in another language now get a subtitle in ${saved}."
        fi
    fi
    FOREIGN_INTO="$saved"
}

# zh-TW is zh, es-MX is es, and Mandarin (cmn) is filed as zh.
same_language() {
    local one="${1%%-*}" other="${2%%-*}"
    one="${one,,}"; other="${other,,}"
    [ "$one" != "cmn" ] || one="zh"
    [ "$other" != "cmn" ] || other="zh"
    [ -n "$one" ] && [ "$one" = "$other" ]
}

in_library() {
    local dir
    for dir in "${ALL_MEDIA_DIRS[@]}"; do
        [ -n "$dir" ] && [[ "$1" == "${dir%/}/"* ]] && return 0
    done
    return 1
}

# FOREIGN_WANTED: the languages a transcript in LANG is put into. The chosen
# one first, then the translation languages; never its own.
foreign_wanted() {
    local lang="$1" tl seen=" "
    FOREIGN_WANTED=()
    foreign_on || return 0
    for tl in "$FOREIGN_INTO" "${TARGET_LANGUAGES[@]}"; do
        [ -n "$tl" ] || continue
        same_language "$tl" "$lang" && continue
        case "$seen" in *" ${tl} "*) continue ;; esac
        seen+="${tl} "
        FOREIGN_WANTED+=("$tl")
    done
}

# The noted transcripts under this run's folders, and the subtitles that give
# way. Read again whenever the queue is made: transcription may be noting new
# ones beside this run.
load_foreign_transcripts() {
    FOREIGN_SOURCES=(); FOREIGN_OF=(); GIVES_WAY=()
    foreign_on || return 0
    local entry lang path base
    while IFS= read -r -d '' entry; do
        lang="${entry%%$'\t'*}"; path="${entry#*$'\t'}"
        [ -n "$lang" ] && [ -n "$path" ] && [ "$path" != "$entry" ] || continue
        in_library "$path" || continue
        # One in the language subtitles are translated from is a source already.
        same_language "$lang" "$SOURCE_LANG" && continue
        FOREIGN_SOURCES["$path"]="$lang"
        base="${path%.*}"; base="${base%.*}"
        FOREIGN_OF["$base"]="$path"
    done < <(python3 "${SCRIPT_DIR}/foreign_transcript.py" list 2>/dev/null)
    [ "${#FOREIGN_SOURCES[@]}" -gt 0 ] || return 0
    while IFS= read -r -d '' path; do
        [ -z "$path" ] || GIVES_WAY["$path"]=1
    done < <(python3 "${SCRIPT_DIR}/foreign_transcript.py" giving-way 2>/dev/null)
}

# The prompts for a transcript of another language. They are in English
# whatever the two languages are. $1: system, batch, user or batch-user.
foreign_prompt() {
    local rule=""
    case "$ZH_SCRIPT" in
        traditional) rule=" Write Traditional Chinese characters." ;;
        simplified) rule=" Write Simplified Chinese characters." ;;
    esac
    case "$1" in
        system) echo "You are a professional subtitle translator. The input is one subtitle cue in ${FOREIGN_FROM}, written down from speech by a speech model. Translate it into natural, brief ${FOREIGN_TO}.${rule} Translate slang, innuendo and profanity by their real meaning, with a natural equivalent; never word for word. Where a word is plainly a mishearing of one that sounds the same, translate the word that was meant. Write the names of people and places the way ${FOREIGN_TO} subtitles write them. Output only the translated dialogue, without cue numbers, timestamps, labels, explanations, or Markdown." ;;
        batch)  echo "You are a professional subtitle translator. The input is a JSON array of strings, each one subtitle cue in ${FOREIGN_FROM}, written down from speech by a speech model. Translate every element into natural, brief ${FOREIGN_TO} and output only a JSON array of strings with the same number of elements in the same order: element N holds only the translation of cue N.${rule} Translate slang, innuendo and profanity by their real meaning, with a natural equivalent; never word for word. Where a word is plainly a mishearing of one that sounds the same, translate the word that was meant. Write the names of people and places the way ${FOREIGN_TO} subtitles write them. Keep line breaks and formatting tags such as <i>. Each element translates only its own text: even if a sentence continues into the next element, never move words to a neighbouring element. Do not merge, split, or drop cues, and do not add cue numbers, timestamps, explanations, or Markdown." ;;
        user)   printf 'Translate this %s subtitle cue into %s. Output only the translation:\n' "$FOREIGN_FROM" "$FOREIGN_TO" ;;
        batch-user) printf 'Translate these %s subtitle cues into %s. Output only the translations, as a JSON array of %s strings:\n' "$FOREIGN_FROM" "$FOREIGN_TO" "$2" ;;
    esac
}

# --- SYSTEM PROMPTS ---
get_system_prompt() {
    local lang; lang=$(prompt_lang "$1")
    if [ "$SOURCE_LANG" = "yue" ] && chinese_target "$1"; then cantonese_prompt system; return; fi
    if [ "${FOREIGN_TRANSCRIPT:-0}" = "1" ]; then foreign_prompt system; return; fi
    case "$lang" in
        "zh")    echo "你是專業字幕翻譯員。將一句英文字幕翻譯為精簡的繁體中文。俚語、雙關語和粗話要按真正的意思，譯成中文裡自然的說法，絕不逐字直譯。只輸出翻譯後的對白；不要輸出編號、時間戳、標籤、解釋或 Markdown。" ;;
        "zh-Hans") echo "你是专业字幕翻译员。将一句英文字幕翻译为精简的简体中文。俚语、双关语和粗话要按真正的意思，译成中文里自然的说法，绝不逐字直译。只输出翻译后的对白；不要输出编号、时间戳、标签、解释或 Markdown。" ;;
        "es-MX") echo "Eres traductor profesional de subtítulos. Traduce una sola entrada al español de México de forma breve. Traduce la jerga, los dobles sentidos y las groserías por su significado real, con un equivalente natural en México; nunca palabra por palabra. Usa «agarrar» o «tomar», nunca «coger», que en México es vulgar. Devuelve solamente el diálogo traducido: sin números, marcas de tiempo, etiquetas, explicaciones ni Markdown." ;;
        *)       echo "Translate one subtitle cue to $lang. Translate slang, innuendo and profanity by their real meaning, using a natural equivalent; never word for word. Output only the translated dialogue, without cue numbers, timestamps, labels, explanations, or Markdown." ;;
    esac
}

get_batch_system_prompt() {
    local lang; lang=$(prompt_lang "$1")
    if [ "$SOURCE_LANG" = "yue" ] && chinese_target "$1"; then cantonese_prompt batch; return; fi
    if [ "${FOREIGN_TRANSCRIPT:-0}" = "1" ]; then foreign_prompt batch; return; fi
    case "$lang" in
        "zh")    echo "你是專業字幕翻譯員。輸入是一個 JSON 字串陣列，每個元素是一條英文字幕。將每個元素翻譯為精簡的繁體中文，只輸出一個 JSON 字串陣列：元素數量和順序與輸入完全相同，第 N 個元素只包含第 N 條字幕的譯文。俚語、雙關語和粗話要按真正的意思，譯成中文裡自然的說法，絕不逐字直譯。保留換行和 <i> 等格式標籤；每個元素只翻譯該元素本身的英文；即使句子延續到下一個元素，也絕不可把文字移到相鄰元素。不要合併、拆分或省略字幕，不要輸出編號、時間戳、解釋或 Markdown。" ;;
        "zh-Hans") echo "你是专业字幕翻译员。输入是一个 JSON 字符串数组，每个元素是一条英文字幕。将每个元素翻译为精简的简体中文，只输出一个 JSON 字符串数组：元素数量和顺序与输入完全相同，第 N 个元素只包含第 N 条字幕的译文。俚语、双关语和粗话要按真正的意思，译成中文里自然的说法，绝不逐字直译。保留换行和 <i> 等格式标签；每个元素只翻译该元素本身的英文；即使句子延续到下一个元素，也绝不可把文字移到相邻元素。不要合并、拆分或省略字幕，不要输出编号、时间戳、解释或 Markdown。" ;;
        "es-MX") echo "Eres traductor profesional de subtítulos. La entrada es un arreglo JSON de cadenas; cada elemento es un subtítulo en inglés. Traduce cada elemento al español de México de forma breve y devuelve solamente un arreglo JSON de cadenas con la misma cantidad de elementos y en el mismo orden: el elemento N contiene solo la traducción del subtítulo N. Traduce la jerga, los dobles sentidos y las groserías por su significado real, con un equivalente natural en México; nunca palabra por palabra. Usa «agarrar» o «tomar», nunca «coger», que en México es vulgar. Conserva los saltos de línea y las etiquetas de formato como <i>. Cada elemento traduce solo su propio texto: aunque la oración continúe en el siguiente, nunca muevas palabras a otro elemento. No combines, dividas ni omitas subtítulos, y no agregues números, marcas de tiempo, explicaciones ni Markdown." ;;
        *)       echo "The input is a JSON array of strings, each one subtitle cue. Translate every element to $lang and output only a JSON array of strings with the same number of elements in the same order: element N holds only the translation of cue N. Translate slang, innuendo and profanity by their real meaning, using a natural equivalent; never word for word. Keep line breaks and formatting tags such as <i>. Each element translates only its own text: even if a sentence continues into the next element, never move words to a neighbouring element. Do not merge, split, or drop cues, and do not add cue numbers, timestamps, explanations, or Markdown." ;;
    esac
}

# The model chosen in the dashboard, picked up at the start of each file. It
# names a llama.cpp model, so a cloud run keeps the model it started with.
refresh_llm_model() {
    local saved
    [ "$LLM_CLOUD" -eq 0 ] && [ "$LLM_AGENT" -eq 0 ] || return 0
    saved=$(jq -r '.model // empty' "${DATA_DIR}/llm_model.json" 2>/dev/null)
    if [ -n "$saved" ] && [ "$saved" != "$LLAMA_CPP_MODEL" ]; then
        LLAMA_CPP_MODEL="$saved"
        CHAT_MODEL="$saved"
        log "MODEL: now using ${saved}."
    fi
}

# Languages saved on the dashboard, picked up between files so a change
# reaches a translation that is already running (it can run for weeks).
refresh_target_languages() {
    local saved
    saved=$(jq -r '.target_languages // empty | if type == "array" then join(",") else . end' \
        "${DATA_DIR}/translation_settings.json" 2>/dev/null)
    [ -n "$saved" ] || saved="${TARGET_LANGUAGES_FROM_ENV}"
    [[ "$saved" =~ ^[a-z]{2,3}(-[A-Za-z]{2,8})?(,[a-z]{2,3}(-[A-Za-z]{2,8})?){0,9}$ ]] || return 0
    if [ "$saved" != "$(IFS=,; echo "${TARGET_LANGUAGES[*]}")" ]; then
        IFS=',' read -ra TARGET_LANGUAGES <<< "$saved"
        log "LANGUAGES: now translating into ${saved}."
    fi
}

# What the model should know about the title, in the prompt's own language.
# Set for each file by process_subtitle.
SHOW_CONTEXT=""
SHOW_CONTEXT_VIDEO=""

show_context_note() {
    [ -n "$SHOW_CONTEXT" ] || return 0
    case "$(prompt_lang "$1")" in
        "zh")    printf '\n背景資料，僅供理解劇情與統一人名，不要翻譯或輸出：\n%s' "$SHOW_CONTEXT" ;;
        "zh-Hans") printf '\n背景资料，仅供理解剧情与统一人名，不要翻译或输出：\n%s' "$SHOW_CONTEXT" ;;
        "es-MX") printf '\nContexto, solo para entender la trama y mantener los nombres; no lo traduzcas ni lo incluyas:\n%s' "$SHOW_CONTEXT" ;;
        *)       printf '\nBackground, only for understanding the story and keeping names consistent. Do not translate or output it:\n%s' "$SHOW_CONTEXT" ;;
    esac
}

# --- PROGRESS BAR ---
draw_progress() {
    local current=$1 total=$2
    [ "${total:-0}" -le 0 ] && total=1
    local pct=$(( (current * 100) / total ))
    local filled=$(( (pct * 40) / 100 ))
    local empty=$(( 40 - filled ))
    printf "\r[%s%s] %d%% (%d/%d chunks)" \
        "$(printf "%${filled}s" | tr ' ' '#')" \
        "$(printf "%${empty}s" | tr ' ' '-')" \
        "$pct" "$current" "$total" >&2
    if (( current % 10 == 0 || current == total )); then
        echo "$(date '+%Y-%m-%d %H:%M:%S') - Progress: ${pct}% (${current}/${total})" >> "$LOG_FILE"
    fi
}

# --- CLEANUP TRAP ---
cleanup() {
    LIFETIME_SCANNED=$((LIFETIME_SCANNED + TOTAL_FILES_SCANNED))
    LIFETIME_PROCESSED=$((LIFETIME_PROCESSED + TRANSLATIONS_PROCESSED))
    LIFETIME_SKIPPED_EXISTING=$((LIFETIME_SKIPPED_EXISTING + SKIPPED_EXISTING))
    LIFETIME_SKIPPED_FAILED=$((LIFETIME_SKIPPED_FAILED + SKIPPED_FAILED + FAILED_THIS_RUN))
    LIFETIME_PROCESSING_SECONDS=$((LIFETIME_PROCESSING_SECONDS + SESSION_PROCESSING_SECONDS))

    cat <<EOF > "$LIFETIME_STATS_FILE"
LIFETIME_SCANNED=$LIFETIME_SCANNED
LIFETIME_PROCESSED=$LIFETIME_PROCESSED
LIFETIME_SKIPPED_EXISTING=$LIFETIME_SKIPPED_EXISTING
LIFETIME_SKIPPED_FAILED=$LIFETIME_SKIPPED_FAILED
LIFETIME_PROCESSING_SECONDS=$LIFETIME_PROCESSING_SECONDS
EOF
    write_held_back translate "$HELD_BACK"

    echo ""
    log "========================================================="
    log "Translation Session: Scanned:${TOTAL_FILES_SCANNED} Done:${TRANSLATIONS_PROCESSED} Skip-Exist:${SKIPPED_EXISTING} Skip-Plex:${SKIPPED_PLEX} New-Fail:${FAILED_THIS_RUN} Deferred-Fail:${SKIPPED_FAILED}"
    [ "$SKIPPED_BUSY" -eq 0 ] || log "Left for a later run: ${SKIPPED_BUSY} translation(s) of videos that were being transcribed."
    log "Lifetime Total: ${LIFETIME_PROCESSED}"
    log "========================================================="
    rm -f "$TEMP_JSON_PAYLOAD" "${TEMP_JSON_PAYLOAD}.cloud" "$TEMP_RESPONSE_FILE" "$LLM_AUTH_FILE" /tmp/translation_backfill.pid 2>/dev/null
    # The pre-scan's list, when a run is stopped in the middle of it.
    [ -z "${PENDING_PAIRS_FILE:-}" ] || rm -f "$PENDING_PAIRS_FILE" 2>/dev/null
    # A run stopped while the agent works on its file: the agent stops too,
    # so the allowance is not spent on a translation nobody collects.
    [ -z "$AGENT_OPEN_TASK" ] || python3 "${SCRIPT_DIR}/agent_task.py" cancel "$AGENT_OPEN_TASK" >/dev/null 2>&1
    if [ "$LLM_CLOUD" -eq 1 ] || [ "$LLM_AGENT" -eq 1 ]; then
        :  # llama.cpp was not used: nothing to count down or stop
    elif [ "${LLAMA_ON_DEMAND:-0}" = "1" ]; then
        # Start the shared idle countdown; the recommendation worker stops
        # llama.cpp once nobody has used it for LLAMA_IDLE_STOP_MINUTES.
        touch "${DATA_DIR:-/app/data}/llama_last_used" 2>/dev/null || true
    elif [ "${MANAGE_LLAMA_CPP_CONTAINER:-0}" = "1" ]; then
        stop_docker_container "llama.cpp" "${LLAMA_CPP_CONTAINER_NAME:-llama-cpp}"
    fi
}
trap cleanup EXIT

# --- LLM HEALTH CHECK ---
# The cloud API's answer to a signed request for its model list. Not every
# provider has that list: only no answer at all, or a refusal of the key,
# counts against it.
cloud_api_status() {
    curl -s -o /dev/null -w "%{http_code}" --connect-timeout 10 --max-time 30 \
        ${CURL_AUTH[@]+"${CURL_AUTH[@]}"} "$MODELS_URL" 2>/dev/null
}

# 0 if the cloud API is there and takes the key, 1 if it cannot be reached,
# 2 if it refuses the key.
cloud_api_check() {
    case "$(cloud_api_status)" in
        401|403) return 2 ;;
        ""|000) return 1 ;;
        *) return 0 ;;
    esac
}

# Why the agent cannot take a task now; empty when it can.
agent_problem() {
    python3 "${SCRIPT_DIR}/agent_task.py" ready 2>/dev/null
}

# --- AGENT: ONE FILE, ONE TASK ---
# Hands the cues of chunk files $4... to the agent as task $2 and writes each
# translation it accepts to $1/<position of the chunk file>.cue. A cue with
# no .cue file keeps its source line (process_subtitle counts those).
# Returns 0 when the agent delivered a usable file, 1 when this file failed,
# 2 when the agent itself cannot work now: the file is not at fault then.
agent_translate_file() {
    local out_dir="$1" task_dir="$2" target_lang="$3"
    shift 3
    local made waited summary status title="${BASENAME_NO_EXT:-subtitles}"
    made=$(AGENT_TASK_CONTEXT="$SHOW_CONTEXT" SOURCE_LANG="$SOURCE_LANG" ZH_SCRIPT="$ZH_SCRIPT" \
        python3 "${SCRIPT_DIR}/agent_task.py" make "$task_dir" "$target_lang" "$title" "$@" 2>&1)
    status=$?
    if [ "$status" -eq 3 ]; then
        return 0  # nothing but cues that are copied as they are
    elif [ "$status" -ne 0 ]; then
        log "ERROR: Could not write the agent's task: ${made:0:200}"
        return 1
    fi
    case "$made" in
        done) log "AGENT: an earlier run already has this file's translation; using it." ;;
        waiting) log "AGENT: the agent already has this file from an interrupted run; waiting for it." ;;
        *) log "AGENT: handed the file to the agent${AGENT_MODEL:+ (model ${AGENT_MODEL})}; waiting up to ${AGENT_TASK_TIMEOUT_MINUTES} min." ;;
    esac
    AGENT_OPEN_TASK="$task_dir"
    # The agent's own limit, a rest it may be taking after the last file, and some slack.
    waited=$(python3 "${SCRIPT_DIR}/agent_task.py" wait "$task_dir" "$(( AGENT_TASK_TIMEOUT_MINUTES * 60 + 300 ))" 2>&1)
    status=$?
    AGENT_OPEN_TASK=""
    if [ "$status" -eq 2 ]; then
        AGENT_STOP_REASON="${waited:0:300}"
        # Not left for the agent to pick up later, outside a translation run.
        python3 "${SCRIPT_DIR}/agent_task.py" cancel "$task_dir" >/dev/null 2>&1
        return 2
    elif [ "$status" -ne 0 ]; then
        log "ERROR: The agent did not deliver this file: ${waited:0:300}"
        rm -rf "$task_dir"
        return 1
    fi
    summary=$(python3 "${SCRIPT_DIR}/agent_task.py" collect "$task_dir" "$target_lang" "$out_dir" "$@" 2>&1)
    status=$?
    rm -rf "$task_dir"
    if [ "$status" -ne 0 ] && [ "$status" -ne 1 ]; then
        log "ERROR: The agent's file cannot be used (${summary:0:200})."
        return 1
    fi
    log "AGENT: ${waited:0:60}; ${summary:0:400}."
    return 0
}

health_check_llm() {
    local STATUS
    if [ "$LLM_AGENT" -eq 1 ]; then
        STATUS=$(agent_problem) && return 0
        log "HEALTH CHECK: the agent is not ready (${STATUS:-no answer}). Waiting ${HEALTH_RETRY_SECONDS:-60}s..."
        sleep "${HEALTH_RETRY_SECONDS:-60}"
        STATUS=$(agent_problem) && { log "HEALTH CHECK: the agent is ready again."; return 0; }
        log "HEALTH CHECK: the agent is still not ready (${STATUS:-no answer})."
        return 1
    fi
    if [ "$LLM_CLOUD" -eq 1 ]; then
        cloud_api_check; STATUS=$?
        if [ "$STATUS" -eq 1 ]; then
            log "HEALTH CHECK: ${LLM_NAME} cannot be reached. Waiting ${HEALTH_RETRY_SECONDS:-60}s..."
            sleep "${HEALTH_RETRY_SECONDS:-60}"
            cloud_api_check; STATUS=$?
            [ "$STATUS" -ne 0 ] || log "HEALTH CHECK: ${LLM_NAME} answers again."
        fi
        case "$STATUS" in
            0) return 0 ;;
            2) log "HEALTH CHECK: ${LLM_NAME} rejected the API key. Check it under Settings > Cloud AI."; return 1 ;;
            *) log "HEALTH CHECK: ${LLM_NAME} still cannot be reached."; return 1 ;;
        esac
    fi
    STATUS=$(curl -s -o /dev/null -w "%{http_code}" --connect-timeout 5 "$MODELS_URL" 2>/dev/null)
    if [ "$STATUS" -eq 200 ]; then return 0; fi

    log "HEALTH CHECK: llama.cpp unresponsive (HTTP ${STATUS}). Waiting ${HEALTH_RETRY_SECONDS:-60}s..."
    sleep "${HEALTH_RETRY_SECONDS:-60}"
    STATUS=$(curl -s -o /dev/null -w "%{http_code}" --connect-timeout 5 "$MODELS_URL" 2>/dev/null)
    if [ "$STATUS" -eq 200 ]; then
        log "HEALTH CHECK: llama.cpp recovered."; return 0
    fi
    log "HEALTH CHECK: llama.cpp still down."; return 1
}

# --- LLM REQUEST ---
# What only llama.cpp understands is taken out of a request for a cloud API:
# chat_template_kwargs (hosted APIs refuse fields they do not know) and the
# JSON schema (they want an object at its root, not an array; the reply is
# checked just as strictly without it). OpenAI's newer models take
# max_completion_tokens in place of max_tokens.
cloud_payload() {
    local filter='del(.chat_template_kwargs, .response_format)'
    case "$CHAT_URL" in
        *://api.openai.com/*) filter+=' | if has("max_tokens") then .max_completion_tokens = .max_tokens | del(.max_tokens) else . end' ;;
    esac
    [ "$CLOUD_PLAIN_SAMPLING" -eq 0 ] || filter+=' | del(.temperature, .seed)'
    jq -c "$filter" "$TEMP_JSON_PAYLOAD" > "${TEMP_JSON_PAYLOAD}.cloud" \
        && mv -f "${TEMP_JSON_PAYLOAD}.cloud" "$TEMP_JSON_PAYLOAD"
}

post_payload() {
    HTTP_STATUS=$(curl -s -w "%{http_code}" -o "$TEMP_RESPONSE_FILE" \
        --connect-timeout 30 --max-time 600 -X POST -H "Content-Type: application/json" \
        ${CURL_AUTH[@]+"${CURL_AUTH[@]}"} -d @"$TEMP_JSON_PAYLOAD" "${CHAT_URL}")
    CURL_EXIT=$?
    LAST_HTTP_STATUS="$HTTP_STATUS"
    case "$HTTP_STATUS" in
        200) CLOUD_FORBIDDEN_STREAK=0 ;;
        403) CLOUD_FORBIDDEN_STREAK=$((CLOUD_FORBIDDEN_STREAK + 1)) ;;
    esac
}

# Sends TEMP_JSON_PAYLOAD and sets the caller's HTTP_STATUS and CURL_EXIT; the
# reply is in TEMP_RESPONSE_FILE. With a cloud API it also waits out a rate
# limit, and drops the sampling settings for a model that refuses them.
llm_request() {
    local pause tries=0
    [ "$LLM_CLOUD" -eq 0 ] || cloud_payload
    post_payload
    [ "$LLM_CLOUD" -eq 1 ] || return 0
    if [ "$CURL_EXIT" -eq 0 ] && [ "$HTTP_STATUS" = "400" ] && [ "$CLOUD_PLAIN_SAMPLING" -eq 0 ]; then
        # The same request once more without temperature and seed.
        CLOUD_PLAIN_SAMPLING=1
        cloud_payload
        post_payload
        if [ "$CURL_EXIT" -eq 0 ] && [ "$HTTP_STATUS" = "200" ]; then
            log "WARNING: ${LLM_NAME} refused the sampling settings for ${CHAT_MODEL}; its defaults are used from now on."
        else
            # It was refused for something else: sampling settings go on being sent.
            CLOUD_PLAIN_SAMPLING=0
        fi
    fi
    while [ "$CURL_EXIT" -eq 0 ] && [ "$HTTP_STATUS" = "429" ] && [ "$tries" -lt "${CLOUD_RATE_LIMIT_RETRIES:-4}" ]; do
        tries=$((tries + 1))
        pause=$(( ${CLOUD_RATE_LIMIT_WAIT_SECONDS:-20} * tries ))
        log "RATE LIMIT: ${LLM_NAME} asked to slow down (HTTP 429); waiting ${pause}s (${tries}/${CLOUD_RATE_LIMIT_RETRIES:-4})."
        sleep "$pause"
        post_payload
    done
}

# True when the cloud API's last answer refused the account rather than the
# request: a rejected key, no credit left, or a rate limit that outlasted the
# waits. Every file would fail the same way, so the run stops instead.
cloud_refuses_account() {
    [ "$LLM_CLOUD" -eq 1 ] || return 1
    case "$LAST_HTTP_STATUS" in
        401|402|429) return 0 ;;
        403) [ "$CLOUD_FORBIDDEN_STREAK" -lt "${CLOUD_FORBIDDEN_LIMIT:-6}" ] || return 0 ;;
    esac
    return 1
}

# --- SOURCE NAMES ---
# Sets DIR_PATH and BASENAME_NO_EXT (the name without .en[.hi|.sdh].srt) for
# source subtitle $1 without forking: both library walks call it per file.
split_source_path() {
    local name="${1##*/}" lang="$SOURCE_LANG"
    DIR_PATH="${1%/*}"
    # A Cantonese transcript is a source whatever SOURCE_LANG is (see above),
    # and so is a noted transcript of any other language.
    ! cantonese_source "$1" || lang="yue"
    ! foreign_source "$1" || lang="${FOREIGN_SOURCES["$1"]}"
    shopt -s nocasematch
    [[ "$name" =~ ^(.*)\."$lang"(\.hi|\.sdh)?\.srt$ ]] && name="${BASH_REMATCH[1]}"
    shopt -u nocasematch
    BASENAME_NO_EXT="$name"
}

# --- WHAT IS LEFT TO DO ---
# True if BASE in DIR already has an .srt in target language LANG.
# Only this video's own files: BASE.LANG.srt, BASE.LANG.<flag>.srt or
# BASE.<flag>.LANG.srt. A loose BASE*.LANG.srt also matched a neighbour
# (Show - S01E1 for S01E10, Movie for "Movie - Extended") and skipped it for good.
translation_exists() {
    local dir="$1" base="$2" lang="$3" f
    shopt -s nullglob nocaseglob
    local ex=( "${dir}/${base}.${lang}.srt" "${dir}/${base}.${lang}".{hi,sdh,cc,forced}.srt
               "${dir}/${base}".{hi,sdh,cc,forced}".${lang}.srt" )
    shopt -u nullglob nocaseglob
    for f in "${ex[@]}"; do [ -e "$f" ] && return 0; done
    return 1
}

# True if LANG's translation failed less than FAILED_RETRY_HOURS ago: it is
# held back until they have passed. Sets HELD_WAIT_HOURS, the hours left.
translation_held_back() {
    local marker="$1/$2.$3.failed" age
    [ -f "$marker" ] || return 1
    age=$(( $(date +%s) - $(stat -c %Y "$marker" 2>/dev/null || echo 0) ))
    [ "$age" -lt $((FAILED_RETRY_HOURS * 3600)) ] || return 1
    HELD_WAIT_HOURS=$(( (FAILED_RETRY_HOURS * 3600 - age + 3599) / 3600 ))
}

# True if LANG is still to do: no .srt yet, and no failure still waiting out
# FAILED_RETRY_HOURS.
translation_due() {
    translation_held_back "$1" "$2" "$3" && return 1
    ! translation_exists "$1" "$2" "$3"
}

# Videos whose only source is inside the file or held by Plex. Sets
# EXISTING_SOURCE_VIDEOS, EXISTING_SOURCE_PENDING and EXISTING_SOURCE_HELD
# (translations of theirs held back by an earlier failure). Nothing is
# extracted until a video's turn comes, so this stays cheap on a large library.
# With "again" (a later look in the same run) what is held back is not named
# a second time.
find_existing_source_videos() {
    EXISTING_SOURCE_VIDEOS=()
    EXISTING_SOURCE_PENDING=0
    EXISTING_SOURCE_HELD=0
    REDO_SOURCE_VIDEOS=()
    local video name dir base tl due sidecars again="${1:-}"
    while IFS= read -r -d '' video; do
        name="${video##*/}"; dir="${video%/*}"; base="${name%.*}"
        # [.] makes each one a glob, so nocaseglob matches it as the .srt walk would.
        shopt -s nullglob nocaseglob
        sidecars=( "${dir}/${base}.${SOURCE_LANG}"[.]srt "${dir}/${base}.${SOURCE_LANG}"[.]sdh.srt "${dir}/${base}.${SOURCE_LANG}"[.]hi.srt "${dir}/${base}"[.]hi."${SOURCE_LANG}".srt "${dir}/${base}"[.]sdh."${SOURCE_LANG}".srt )
        shopt -u nullglob nocaseglob
        [ ${#sidecars[@]} -eq 0 ] || continue   # the .srt walk translates this one

        if [ "$AGENT_REDO" != "off" ]; then
            for tl in "${TARGET_LANGUAGES[@]}"; do
                if [ -f "${dir}/${base}.${tl}.srt" ]; then REDO_SOURCE_VIDEOS+=("$video"); break; fi
            done
        fi

        due=()
        for tl in "${TARGET_LANGUAGES[@]}"; do
            if translation_held_back "$dir" "$base" "$tl"; then
                EXISTING_SOURCE_HELD=$((EXISTING_SOURCE_HELD+1))
                [ -n "$again" ] || log "HELD BACK: ${name} [${tl}] failed on an earlier run; tried again in about ${HELD_WAIT_HOURS}h."
            elif ! translation_exists "$dir" "$base" "$tl"; then
                due+=("$tl")
            fi
        done
        [ ${#due[@]} -gt 0 ] || continue
        existing_text_source "$video" "$SOURCE_LANG" >/dev/null || continue

        local pending=0
        for tl in "${due[@]}"; do
            existing_subtitle_source "$video" "$tl" >/dev/null || pending=$((pending+1))
        done
        [ "$pending" -gt 0 ] || continue
        EXISTING_SOURCE_VIDEOS+=("$video")
        EXISTING_SOURCE_PENDING=$((EXISTING_SOURCE_PENDING + pending))
    done < <(find "${ALL_MEDIA_DIRS[@]}" -type f \( -iname "*.mkv" -o -iname "*.mp4" -o -iname "*.avi" -o -iname "*.mov" -o -iname "*.wmv" -o -iname "*.m4v" \) -print0 2>/dev/null)
}

# --- WHAT THE PRE-SCAN CALLS PENDING ---
# A translation with no file beside the video is not always work. The video
# may carry that language inside, or Plex may list it: the work loop then
# leaves it alone. Or its transcript waits to be made again. Counted all the
# same, they made a library that was nearly done look weeks from it.
#
# note_pending SUB DIR BASE LANG RULE remembers one such translation. RULE is
# "any" when a subtitle Plex lists counts as well as one inside the video, and
# "inside" when only the second does (process_subtitle has the reasons).
# sort_pending then asks once for all of them, from what earlier runs noted
# (known_subtitle_sources: no video is probed here), and sets PENDING_DUE,
# PENDING_COVERED and PENDING_WAITING. With no answer nothing counts as
# covered: what does not wait is due, which is what the count used to say.
PENDING_PAIRS_FILE=""
PENDING_RULES=()
PENDING_WAITS=()
note_pending() {
    local video=""
    if [ -n "$PENDING_PAIRS_FILE" ]; then
        video=$(video_for_subtitle "$2" "$3") || video=""
        printf '%s\t%s\0' "$4" "$video" >> "$PENDING_PAIRS_FILE"
    fi
    PENDING_RULES+=("$5")
    if transcript_redo_waiting "$1"; then PENDING_WAITS+=(1); else PENDING_WAITS+=(0); fi
}

sort_pending() {
    PENDING_DUE=0 PENDING_COVERED=0 PENDING_WAITING=0
    local answers=() i n=${#PENDING_RULES[@]}
    if [ "$n" -gt 0 ] && [ -n "$PENDING_PAIRS_FILE" ]; then
        mapfile -t answers < <(known_subtitle_sources < "$PENDING_PAIRS_FILE")
        [ "${#answers[@]}" -eq "$n" ] || answers=()
    fi
    for ((i = 0; i < n; i++)); do
        # In the order process_subtitle asks: a transcript that waits is left
        # with a WAIT line before anyone looks inside the video, so the number
        # here is the number of those lines.
        if [ "${PENDING_WAITS[i]}" = 1 ]; then PENDING_WAITING=$((PENDING_WAITING+1)); continue; fi
        case "${answers[i]:-}:${PENDING_RULES[i]}" in
            embedded:*|Plex:any) PENDING_COVERED=$((PENDING_COVERED+1)) ;;
            *) PENDING_DUE=$((PENDING_DUE+1)) ;;
        esac
    done
    [ -z "$PENDING_PAIRS_FILE" ] || rm -f "$PENDING_PAIRS_FILE"
    PENDING_PAIRS_FILE=""
    PENDING_RULES=()
    PENDING_WAITS=()
    # The work loop reads the queue of transcripts to make again when its first
    # file comes up, as before: what was read here was for the count.
    TRANSCRIPT_REDO_READ=0
    TRANSCRIPT_REDO_WAITING=()
}

# --- CALCULATE PENDING ---
calculate_pending_jobs() {
    log "Pre-scanning for pending translations..."
    local TEMP_TOTAL=0 TEMP_PENDING=0 TEMP_HELD=0 RULE
    load_foreign_transcripts
    PENDING_RULES=()
    PENDING_WAITS=()
    PENDING_PAIRS_FILE=$(mktemp /tmp/translate_pending.XXXXXX) || PENDING_PAIRS_FILE=""

    while IFS= read -r -d '' SUB_FILE; do
        TEMP_TOTAL=$((TEMP_TOTAL+1))
        local DIR_PATH BASENAME_NO_EXT
        split_source_path "$SUB_FILE"
        # Its translations come from the transcript of what is spoken (below).
        [ -z "${FOREIGN_OF["${DIR_PATH}/${BASENAME_NO_EXT}"]:-}" ] || continue

        for TL in "${TARGET_LANGUAGES[@]}"; do
            if translation_held_back "$DIR_PATH" "$BASENAME_NO_EXT" "$TL"; then
                TEMP_HELD=$((TEMP_HELD+1))
                log "HELD BACK: ${SUB_FILE##*/} [${TL}] failed on an earlier run; tried again in about ${HELD_WAIT_HOURS}h."
            elif ! translation_exists "$DIR_PATH" "$BASENAME_NO_EXT" "$TL"; then
                TEMP_PENDING=$((TEMP_PENDING+1))
                note_pending "$SUB_FILE" "$DIR_PATH" "$BASENAME_NO_EXT" "$TL" any
            fi
        done
    done < <(find "${ALL_MEDIA_DIRS[@]}" -type f \( -iname "*.${SOURCE_LANG}.srt" -o -iname "*.${SOURCE_LANG}.sdh.srt" -o -iname "*.${SOURCE_LANG}.hi.srt" -o -iname "*.hi.${SOURCE_LANG}.srt" -o -iname "*.sdh.${SOURCE_LANG}.srt" \) -print0 2>/dev/null)

    # Cantonese transcripts, for the Chinese translation languages only.
    local CANTONESE_TOTAL=0
    if wants_written_chinese; then
        while IFS= read -r -d '' SUB_FILE; do
            CANTONESE_TOTAL=$((CANTONESE_TOTAL+1))
            local DIR_PATH BASENAME_NO_EXT
            split_source_path "$SUB_FILE"
            for TL in "${TARGET_LANGUAGES[@]}"; do
                chinese_target "$TL" || continue
                if translation_held_back "$DIR_PATH" "$BASENAME_NO_EXT" "$TL"; then
                    TEMP_HELD=$((TEMP_HELD+1))
                    log "HELD BACK: ${SUB_FILE##*/} [${TL}] failed on an earlier run; tried again in about ${HELD_WAIT_HOURS}h."
                elif ! translation_exists "$DIR_PATH" "$BASENAME_NO_EXT" "$TL"; then
                    TEMP_PENDING=$((TEMP_PENDING+1))
                    # Plex files the Cantonese transcript itself under Chinese.
                    RULE=inside
                    ! has_subtitle_in "${DIR_PATH}/${BASENAME_NO_EXT}" zh || RULE=any
                    note_pending "$SUB_FILE" "$DIR_PATH" "$BASENAME_NO_EXT" "$TL" "$RULE"
                fi
            done
        done < <(find "${ALL_MEDIA_DIRS[@]}" -type f -iname "*.yue.srt" -print0 2>/dev/null)
    fi

    # Transcripts of other languages: the chosen language and each translation
    # language, straight from the transcript.
    local FOREIGN_NOTE=""
    if [ "${#FOREIGN_SOURCES[@]}" -gt 0 ]; then
        for SUB_FILE in "${!FOREIGN_SOURCES[@]}"; do
            local DIR_PATH BASENAME_NO_EXT
            split_source_path "$SUB_FILE"
            foreign_wanted "${FOREIGN_SOURCES["$SUB_FILE"]}"
            for TL in "${FOREIGN_WANTED[@]}"; do
                # Cantonese into Chinese is the step above, and counted there.
                if cantonese_source "$SUB_FILE" && chinese_target "$TL"; then continue; fi
                if translation_held_back "$DIR_PATH" "$BASENAME_NO_EXT" "$TL"; then
                    TEMP_HELD=$((TEMP_HELD+1))
                    log "HELD BACK: ${SUB_FILE##*/} [${TL}] failed on an earlier run; tried again in about ${HELD_WAIT_HOURS}h."
                elif ! translation_exists "$DIR_PATH" "$BASENAME_NO_EXT" "$TL" \
                    || [ -n "${GIVES_WAY["${DIR_PATH}/${BASENAME_NO_EXT}.${TL}.srt"]:-}" ]; then
                    TEMP_PENDING=$((TEMP_PENDING+1))
                    # What Plex lists may be the very subtitle that gives way.
                    RULE=any
                    [ -z "${GIVES_WAY["${DIR_PATH}/${BASENAME_NO_EXT}.${TL}.srt"]:-}" ] || RULE=inside
                    note_pending "$SUB_FILE" "$DIR_PATH" "$BASENAME_NO_EXT" "$TL" "$RULE"
                fi
            done
        done
        FOREIGN_NOTE=", ${#FOREIGN_SOURCES[@]} transcript(s) of another language to put into ${FOREIGN_INTO} and the translation languages"
    fi

    find_existing_source_videos
    sort_pending
    # TEMP_PENDING stays the wider count, and decides below whether the run goes
    # on: a note that has gone stale must not end a run that has work. What
    # people read, and the time it will take, is what is really left to make.
    local TEMP_DUE=$((PENDING_DUE + EXISTING_SOURCE_PENDING))
    TEMP_PENDING=$((TEMP_PENDING + EXISTING_SOURCE_PENDING))
    local CANTONESE_NOTE=""
    [ "$CANTONESE_TOTAL" -eq 0 ] || CANTONESE_NOTE=", ${CANTONESE_TOTAL} Cantonese transcript(s) to read as written Chinese"
    local NOT_COUNTED=""
    [ "$PENDING_COVERED" -eq 0 ] || NOT_COUNTED="${PENDING_COVERED} that the video has inside or Plex lists, as last noted"
    [ "$PENDING_WAITING" -eq 0 ] || NOT_COUNTED="${NOT_COUNTED:+${NOT_COUNTED}; }${PENDING_WAITING} that wait for their transcript to be made again"
    log "LIBRARY: ${TEMP_TOTAL} source subs${CANTONESE_NOTE}${FOREIGN_NOTE}, ${#EXISTING_SOURCE_VIDEOS[@]} videos with a source inside the file or in Plex, ${TEMP_DUE} pending translations${NOT_COUNTED:+ (not counted: ${NOT_COUNTED})}"
    HELD_BACK=$((TEMP_HELD + EXISTING_SOURCE_HELD))
    [ "$HELD_BACK" -gt 0 ] && log "HELD BACK: ${HELD_BACK} translation(s) failed on an earlier run; each is tried again ${FAILED_RETRY_HOURS}h after it failed, or once its .failed file is removed."

    if [ "$TEMP_DUE" -gt 0 ] && [ "$LIFETIME_PROCESSED" -gt 0 ] && [ "$LIFETIME_PROCESSING_SECONDS" -gt 0 ]; then
        local AVG=$(( LIFETIME_PROCESSING_SECONDS / LIFETIME_PROCESSED ))
        local ETA=$(( TEMP_DUE * AVG ))
        local D=$((ETA/86400)) H=$(((ETA%86400)/3600)) M=$(((ETA%3600)/60))
        local S=""; [ "$D" -gt 0 ] && S="${D}d "; S="${S}${H}h ${M}m"
        log "ETA: ${S} (Avg ${AVG}s/file)"
    fi

    if [ "$TEMP_PENDING" -eq 0 ]; then
        if [ "$HELD_BACK" -gt 0 ]; then
            log "Library fully translated, except ${HELD_BACK} translation(s) held back by an earlier failure."
        else
            log "Library fully translated!"
        fi
        # The agent may still have older translations to make again.
        if [ "$AGENT_REDO" != "off" ]; then NOTHING_PENDING=1; return 0; fi
        exit 0
    fi
}

# --- MODEL OUTPUT ERRORS ---
# llama.cpp answers HTTP 500 when its chat-output parser rejects what the
# model generated ("does not match the expected peg-native format"). That is
# a bad sample, not an outage: resample it, then treat it like a rejected cue.
is_model_output_error() {
    local status="$1" response_file="$2" message
    [ "$status" = "500" ] || return 1
    message=$(jq -r '.error.message? // empty' < "$response_file" 2>/dev/null)
    case "$message" in
        *peg-native*|*"does not match the expected"*) return 0 ;;
    esac
    return 1
}

# --- TOKEN BUDGET ---
# max_tokens for translating CHARS characters of English in ITEMS cues, scaled
# by attempt and capped at CAP. A translation needs about one token per 3-4
# source characters, so this leaves 3-4x headroom, while a reply that loops
# (sung "pa-pa-pa..." lyrics) stops in seconds instead of running to the cap.
token_budget() {
    local chars="$1" items="$2" attempt="$3" cap="$4" budget
    budget=$(( (16 + 24 * items + chars) * attempt ))
    printf '%s' "$(( budget < cap ? budget : cap ))"
}

# --- TRANSLATE CHUNK ---
# Appends the translated cue to $6. It never writes subtitle text to stdout,
# so log() output (which echoes to stdout) cannot leak into the .srt.
# $7 is the cue's kind from `translation_cue.py classify`, if that ran.
translate_chunk() {
    local _prev_chunk="$1" curr_chunk="$2" sys_prompt="$3" diagnostic_key="$4" target_lang="$5" out_file="$6" cue_kind="${7:-}"
    local cue_id cue_timestamp source_dialogue previous_dialogue=""
    cue_id=$(printf '%s\n' "$curr_chunk" | sed -n '1p')
    cue_timestamp=$(printf '%s\n' "$curr_chunk" | sed -n '2p')
    source_dialogue=$(printf '%s\n' "$curr_chunk" | sed '1,2d')
    [ -z "$_prev_chunk" ] || previous_dialogue=$(printf '%s\n' "$_prev_chunk" | sed '1,2d')

    # The PlexMind watermark cue is copied verbatim, never translated. Only an
    # unclassified cue needs the helper to tell.
    if [ "$cue_kind" = "passthrough" ] || { [ -z "$cue_kind" ] \
        && python3 "${SCRIPT_DIR}/translation_cue.py" passthrough "$source_dialogue"; }; then
        printf '%s\n%s\n%s\n\n' "$cue_id" "$cue_timestamp" "$source_dialogue" >> "$out_file"
        return 0
    fi

    local user_message
    user_message=$(get_user_message "$target_lang" "$source_dialogue")

    local attempt HTTP_STATUS CURL_EXIT finish_reason rejection_reason="unknown" translated_file="/tmp/llama_translated_$$.txt"
    for attempt in $(seq 1 "$CHUNK_RETRY_ATTEMPTS"); do
        rm -f "$TEMP_RESPONSE_FILE" "$translated_file"
        rejection_reason="unknown"
        local retry_instruction="" temperature="0.1"
        if [ "$attempt" -gt 1 ]; then
            retry_instruction=" Previous output was invalid or untranslated. Return only a non-empty translation of the supplied dialogue in the requested target language."
            # Resample (new seed, warmer) instead of replaying a near-greedy reply.
            temperature="0.$(( attempt * 2 - 1 < 7 ? attempt * 2 - 1 : 7 ))"
        fi
        local contextual_prompt
        contextual_prompt="${sys_prompt}${retry_instruction}$(show_context_note "$target_lang")"
        if [ -n "$previous_dialogue" ]; then
            contextual_prompt+=$'\nThe previous source cue is context only. Do not translate or repeat it:\n'"${previous_dialogue}"
        fi
        # Each retry gets a larger allowance, so a long cue cut short once can
        # still succeed; the last attempt gets all of LLAMA_CPP_MAX_TOKENS. So
        # does every request to a cloud API: a hosted model that thinks before
        # it answers needs the room, and the tight allowance is there to stop
        # a small local model that loops.
        local max_tokens="$LLAMA_CPP_MAX_TOKENS"
        [ "$attempt" -ge "$CHUNK_RETRY_ATTEMPTS" ] || [ "$LLM_CLOUD" -eq 1 ] \
            || max_tokens=$(token_budget "${#source_dialogue}" 1 "$attempt" "$LLAMA_CPP_MAX_TOKENS")
        jq -n --arg model "$CHAT_MODEL" --arg sys "$contextual_prompt" --arg user_msg "$user_message" \
            --argjson max_tokens "$max_tokens" \
            --argjson temperature "$temperature" --argjson attempt "$attempt" \
            '{model: $model, stream: false, temperature: $temperature, max_tokens: $max_tokens, chat_template_kwargs: {enable_thinking: false}, messages: [{role: "system", content: $sys}, {role: "user", content: $user_msg}]}
             + (if $attempt > 1 then {seed: $attempt} else {} end)' \
            > "$TEMP_JSON_PAYLOAD"

        llm_request
        if [ "$CURL_EXIT" -eq 0 ] && [ "$HTTP_STATUS" = "200" ]; then
            # Blank lines would end the SRT cue early, so they are dropped too.
            jq -r '.choices[0].message.content // empty' < "$TEMP_RESPONSE_FILE" \
                | sed '/^```/d; /^\[TARGET TO TRANSLATE\]/d; /^\[PREVIOUS CONTEXT/d; /^[[:space:]]*$/d' > "$translated_file"
            finish_reason=$(jq -r '.choices[0].finish_reason // "unknown"' < "$TEMP_RESPONSE_FILE")
            if [ "$finish_reason" = "length" ]; then
                # Cut off at max_tokens: the translation is incomplete, or the
                # reply loops. Either way it is retried, not published.
                rejection_reason="truncated"
            elif rejection_reason=$(python3 "${SCRIPT_DIR}/translation_cue.py" validate "$source_dialogue" "$translated_file" "$target_lang"); then
                {
                    printf '%s\n%s\n' "$cue_id" "$cue_timestamp"
                    cat "$translated_file"
                    printf '\n'
                } >> "$out_file"
                rm -f "$translated_file"
                return 0
            fi
            log "WARNING: Translation validation rejected cue on attempt ${attempt}/${CHUNK_RETRY_ATTEMPTS} (reason=${rejection_reason:-unknown}, finish=${finish_reason})."
        elif [ "$CURL_EXIT" -eq 0 ] && is_model_output_error "$HTTP_STATUS" "$TEMP_RESPONSE_FILE"; then
            rejection_reason="unparseable_model_output"
            log "WARNING: llama.cpp could not parse the model output on attempt ${attempt}/${CHUNK_RETRY_ATTEMPTS} (HTTP ${HTTP_STATUS})."
        else
            rejection_reason="request_failed_curl_${CURL_EXIT}_http_${HTTP_STATUS:-none}"
            log "WARNING: ${LLM_NAME} request failed on chunk attempt ${attempt}/${CHUNK_RETRY_ATTEMPTS} (curl=${CURL_EXIT}, HTTP=${HTTP_STATUS:-none})."
            # Asking again cannot help when the account itself is refused.
            cloud_refuses_account && break
            # Only a failed request may be an outage worth waiting out; a
            # rejected or unparseable sample is resampled at once.
            [ "$attempt" -lt "$CHUNK_RETRY_ATTEMPTS" ] && sleep "$CHUNK_RETRY_DELAY_SECONDS"
        fi
    done

    local diagnostic_dir="${DATA_DIR:-/app/data}/translation-failures"
    mkdir -p "$diagnostic_dir"
    jq -n --arg source_file "${SOURCE_FILE:-unknown}" --arg target_language "$target_lang" \
        --arg cue_id "$cue_id" --arg cue_timestamp "$cue_timestamp" --arg source_dialogue "$source_dialogue" \
        --arg previous_context "$previous_dialogue" --arg rejection_reason "${rejection_reason:-unknown}" \
        --argjson response "$(jq -c . "$TEMP_RESPONSE_FILE" 2>/dev/null || printf '{}')" \
        '{source_file: $source_file, target_language: $target_language, cue_id: $cue_id,
          cue_timestamp: $cue_timestamp, source_dialogue: $source_dialogue,
          previous_context: $previous_context, rejection_reason: $rejection_reason,
          finish_reason: ($response.choices[0].finish_reason // null),
          content: ($response.choices[0].message.content // null), error: ($response.error // null)}' \
        > "${diagnostic_dir}/${diagnostic_key}.json" 2>/dev/null || true
    chmod 600 "${diagnostic_dir}/${diagnostic_key}.json" 2>/dev/null || true
    rm -f "$translated_file"
    case "$rejection_reason" in
        request_failed_*)
            # llama.cpp is unreachable or erroring: stop and resume later
            # rather than filling the file with untranslated lines.
            log "ERROR: Cue translation request failed after ${CHUNK_RETRY_ATTEMPTS} attempts (reason=${rejection_reason}); diagnostic=${diagnostic_key}.json"
            return 1
            ;;
    esac
    # One stubborn cue must not fail the whole file: keep the source line
    # for this cue. process_subtitle fails the file if too many cues fall back.
    printf '%s\n%s\n%s\n\n' "$cue_id" "$cue_timestamp" "$source_dialogue" >> "$out_file"
    CUE_FALLBACKS=$((CUE_FALLBACKS + 1))
    log "WARNING: Cue ${cue_id} kept in the source language after ${CHUNK_RETRY_ATTEMPTS} attempts (reason=${rejection_reason:-unknown}); diagnostic=${diagnostic_key}.json"
    return 0
}

# --- USER MESSAGES ---
# Small models sometimes echo a bare English line back unchanged; for Chinese,
# restate the target language next to the dialogue itself.
get_user_message() {
    local lang dialogue="$2"; lang=$(prompt_lang "$1")
    if [ "$SOURCE_LANG" = "yue" ] && chinese_target "$1"; then cantonese_prompt user; printf '%s' "$dialogue"; return; fi
    if [ "${FOREIGN_TRANSCRIPT:-0}" = "1" ]; then foreign_prompt user; printf '%s' "$dialogue"; return; fi
    case "$lang" in
        "zh") printf '將以下英文字幕翻譯成繁體中文，只輸出譯文：\n%s' "$dialogue" ;;
        "zh-Hans") printf '将以下英文字幕翻译成简体中文，只输出译文：\n%s' "$dialogue" ;;
        *)    printf '%s' "$dialogue" ;;
    esac
}

get_batch_user_message() {
    local lang count="$2" sources="$3"; lang=$(prompt_lang "$1")
    if [ "$SOURCE_LANG" = "yue" ] && chinese_target "$1"; then cantonese_prompt batch-user "$count"; printf '%s' "$sources"; return; fi
    if [ "${FOREIGN_TRANSCRIPT:-0}" = "1" ]; then foreign_prompt batch-user "$count"; printf '%s' "$sources"; return; fi
    case "$lang" in
        "zh") printf '將以下英文字幕翻譯成繁體中文，只輸出譯文（JSON 字串陣列，共 %s 個元素）：\n%s' "$count" "$sources" ;;
        "zh-Hans") printf '将以下英文字幕翻译成简体中文，只输出译文（JSON 字符串数组，共 %s 个元素）：\n%s' "$count" "$sources" ;;
        *)    printf '%s' "$sources" ;;
    esac
}

# --- TRANSLATE BATCH ---
# Sends consecutive cues (chunk files $5...) in one request and requires a
# JSON array of exactly as many translations back. Each accepted item is
# written to $1/<item index>.cue; process_subtitle sends every other cue
# through translate_chunk, so a failed batch behaves like per-cue requests.
# An unusable reply is saved as diagnostic $4.json.
# Returns 0 if every item was accepted, 1 if some were, 2 if none were usable.
translate_batch() {
    local batch_dir="$1" context="$2" target_lang="$3" diagnostic_key="$4"
    shift 4
    local count=$# sources sys_prompt user_message per_cue_tokens
    sources=$(python3 "${SCRIPT_DIR}/translation_cue.py" batch-sources "$@") || return 2
    sys_prompt="$(get_batch_system_prompt "$target_lang")$(show_context_note "$target_lang")"
    if [ -n "$context" ]; then
        sys_prompt+=$'\nThe lines just before this batch, for consistent names and tone. They are context only. Do not translate or repeat them:\n'"${context}"
    fi
    user_message=$(get_batch_user_message "$target_lang" "$count" "$sources")
    # A batch that runs out of tokens is redone one cue per request, so the
    # budget follows the batch's text (its JSON array) rather than a flat cap.
    per_cue_tokens=$(( LLAMA_CPP_MAX_TOKENS < 256 ? LLAMA_CPP_MAX_TOKENS : 256 ))
    # A cloud API gets the whole allowance, as in translate_chunk.
    local batch_tokens=$((per_cue_tokens * count))
    [ "$LLM_CLOUD" -eq 1 ] || batch_tokens=$(token_budget "${#sources}" "$count" 1 "$batch_tokens")
    jq -n --arg model "$CHAT_MODEL" --arg sys "$sys_prompt" --arg user_msg "$user_message" \
        --argjson max_tokens "$batch_tokens" --argjson count "$count" \
        '{model: $model, stream: false, temperature: 0.1, max_tokens: $max_tokens, chat_template_kwargs: {enable_thinking: false},
          response_format: {type: "json_schema", json_schema: {name: "subtitle_translations",
              schema: {type: "array", items: {type: "string"}, minItems: $count, maxItems: $count}}},
          messages: [{role: "system", content: $sys}, {role: "user", content: $user_msg}]}' \
        > "$TEMP_JSON_PAYLOAD"

    local HTTP_STATUS CURL_EXIT finish_reason="none" summary="" validate_status=3 cue_range
    rm -f "$TEMP_RESPONSE_FILE"
    llm_request
    if [ "$CURL_EXIT" -eq 0 ] && [ "$HTTP_STATUS" = "200" ]; then
        jq -r '.choices[0].message.content // empty' < "$TEMP_RESPONSE_FILE" > "${batch_dir}/content.txt"
        finish_reason=$(jq -r '.choices[0].finish_reason // "unknown"' < "$TEMP_RESPONSE_FILE")
        summary=$(python3 "${SCRIPT_DIR}/translation_cue.py" batch-validate "${batch_dir}/content.txt" "$target_lang" "$batch_dir" "$@")
        validate_status=$?
        [ "$validate_status" -eq 0 ] && return 0
    elif [ "$CURL_EXIT" -eq 0 ] && is_model_output_error "$HTTP_STATUS" "$TEMP_RESPONSE_FILE"; then
        summary="unparseable_model_output"
    else
        # llama.cpp says why it refused the request, e.g. an unsupported json_schema.
        local error_message=""
        [ -s "$TEMP_RESPONSE_FILE" ] && error_message=$(jq -r '.error.message? // empty | split("\n") | join(" ") | .[:200]' < "$TEMP_RESPONSE_FILE" 2>/dev/null)
        summary="request_failed_curl_${CURL_EXIT}_http_${HTTP_STATUS:-none}${error_message:+: ${error_message}}"
    fi
    cue_range="$(sed -n '1p' "$1")-$(sed -n '1p' "${!#}")"
    if [ "$validate_status" -eq 1 ]; then
        log "WARNING: Batch of cues ${cue_range}: ${summary:-validation failed}; retrying those one cue per request."
        return 1
    fi
    local diagnostic_dir="${DATA_DIR:-/app/data}/translation-failures"
    mkdir -p "$diagnostic_dir"
    jq -n --arg source_file "${SOURCE_FILE:-unknown}" --arg target_language "$target_lang" --arg cue_range "$cue_range" \
        --arg rejection_reason "${summary:-invalid_batch_response}" \
        --argjson response "$(jq -c . "$TEMP_RESPONSE_FILE" 2>/dev/null || printf '{}')" \
        '{source_file: $source_file, target_language: $target_language, cue_range: $cue_range,
          rejection_reason: $rejection_reason, finish_reason: ($response.choices[0].finish_reason // null),
          content: ($response.choices[0].message.content // null | if type == "string" then .[:2000] else . end),
          error: ($response.error // null)}' \
        > "${diagnostic_dir}/${diagnostic_key}.json" 2>/dev/null || true
    chmod 600 "${diagnostic_dir}/${diagnostic_key}.json" 2>/dev/null || true
    log "WARNING: Batch of cues ${cue_range} unusable (reason=${summary:-invalid_batch_response}, finish=${finish_reason}); translating them one cue per request; diagnostic=${diagnostic_key}.json"
    return 2
}

# --- PROCESS SUBTITLE ---
process_subtitle() {
    # OUTPUT_DIR: where the translation goes when the source is not beside the video.
    local SOURCE_FILE="$1" TARGET_LANG="$2" OUTPUT_DIR="${3:-}"
    # A Cantonese transcript is read as written Chinese and as nothing else.
    # Exported for this file: the prompts, the agent's task and the checks of
    # what comes back (translation_cue.py) all go by the source language.
    local -x SOURCE_LANG="$SOURCE_LANG"
    # 1 for a transcript of speech in another language (see TRANSCRIPTS OF
    # OTHER LANGUAGES): exported for this file like SOURCE_LANG.
    local -x FOREIGN_TRANSCRIPT=0
    local foreign_lang=""
    ! foreign_source "$SOURCE_FILE" || foreign_lang="${FOREIGN_SOURCES["$SOURCE_FILE"]}"
    if cantonese_source "$SOURCE_FILE"; then
        if chinese_target "$TARGET_LANG"; then
            wants_written_chinese || return 0
        else
            # Into any other language only as a noted transcript.
            [ -n "$foreign_lang" ] && foreign_on || return 0
            FOREIGN_TRANSCRIPT=1
        fi
        SOURCE_LANG="yue"
    elif [ -n "$foreign_lang" ]; then
        foreign_on && ! same_language "$foreign_lang" "$TARGET_LANG" || return 0
        SOURCE_LANG="$foreign_lang"
        FOREIGN_TRANSCRIPT=1
    fi
    local DIR_PATH BASENAME_NO_EXT
    split_source_path "$SOURCE_FILE"
    [ -n "$OUTPUT_DIR" ] && DIR_PATH="$OUTPUT_DIR"
    # The Chinese subtitle of a Cantonese video is made from its Cantonese
    # transcript, which has a turn of its own, and not from an English
    # subtitle of it: that would be a translation of a translation.
    if [ "$SOURCE_LANG" != "yue" ] && [ "$REDO" -eq 0 ] && chinese_target "$TARGET_LANG" \
        && wants_written_chinese && has_subtitle_in "${DIR_PATH}/${BASENAME_NO_EXT}" yue; then
        return 0
    fi
    # The same for a video whose speech PlexMind wrote down in any other
    # language: its subtitles come from that transcript, which has a turn of
    # its own, and not from a subtitle beside it that may itself be one of them.
    if [ "$FOREIGN_TRANSCRIPT" -eq 0 ] && [ "$SOURCE_LANG" != "yue" ] && [ -z "$OUTPUT_DIR" ] \
        && [ -n "${FOREIGN_OF["${DIR_PATH}/${BASENAME_NO_EXT}"]:-}" ]; then
        return 0
    fi

    local FINAL_OUTPUT_FILE="${DIR_PATH}/${BASENAME_NO_EXT}.${TARGET_LANG}.srt"
    local FAILED_MARKER_FILE="${DIR_PATH}/${BASENAME_NO_EXT}.${TARGET_LANG}.failed"
    # A subtitle PlexMind made of this speech before it knew the language
    # gives way to the translation of the transcript, on any run: it is no
    # redo for the agent's allowance to wait for. AGAIN: the subtitle that is
    # there is replaced, for this reason or as a redo.
    local GIVING_WAY=0 AGAIN="$REDO"
    if [ "$FOREIGN_TRANSCRIPT" -eq 1 ] && [ "$REDO" -eq 0 ] && [ -n "${GIVES_WAY["$FINAL_OUTPUT_FILE"]:-}" ] \
        && python3 "${SCRIPT_DIR}/foreign_transcript.py" replaces "$FINAL_OUTPUT_FILE" 2>/dev/null; then
        GIVING_WAY=1; AGAIN=1
    fi
    # A redo that fails leaves the translation that is there, and says so in
    # DATA_DIR: a .failed file in the library would mean "nothing here yet".
    if [ "$AGAIN" -eq 1 ]; then
        mkdir -p "${DATA_DIR}/translation_redo"
        FAILED_MARKER_FILE="${DATA_DIR}/translation_redo/$(printf '%s' "$FINAL_OUTPUT_FILE" | sha256sum | cut -c1-16).failed"
    fi

    if [ -f "$FAILED_MARKER_FILE" ]; then
        local marker_age=$(( $(date +%s) - $(stat -c %Y "$FAILED_MARKER_FILE" 2>/dev/null || echo 0) ))
        if [ "$marker_age" -lt $((FAILED_RETRY_HOURS * 3600)) ]; then
            SKIPPED_FAILED=$((SKIPPED_FAILED+1)); return
        fi
        log "RETRY: Expired failure marker for ${SOURCE_FILE##*/} [${TARGET_LANG}]."
        rm -f "$FAILED_MARKER_FILE"
    fi

    # A redo is here because the translation exists: neither check applies.
    if [ "$AGAIN" -eq 0 ] && translation_exists "$DIR_PATH" "$BASENAME_NO_EXT" "$TARGET_LANG"; then SKIPPED_EXISTING=$((SKIPPED_EXISTING+1)); return; fi
    # A transcript that waits to be made again (maintenance.sh redo-transcripts)
    # is translated after that: a translation made now would be of the old text.
    if [ "$REDO" -eq 0 ] && transcript_redo_waiting "$SOURCE_FILE"; then
        log "WAIT: ${SOURCE_FILE##*/} [${TARGET_LANG}] is translated once its transcript has been made again."
        return
    fi
    # From here on the video is this run's, until the work loop lets go of it
    # (SIDE_BY_SIDE_JOBS): the source is read now and once more when the
    # translation is whole, and a transcription that runs beside this job may
    # be about to replace it or move it away. One it is working on right now
    # waits for a later run: no failure marker, nothing failed.
    if ! claim_video "${DIR_PATH}/${BASENAME_NO_EXT}"; then
        log "BUSY: ${SOURCE_FILE##*/} [${TARGET_LANG}]: its video is being transcribed right now; it is translated on a later run."
        SKIPPED_BUSY=$((SKIPPED_BUSY+1)); return
    fi
    # What that transcription did before it let go.
    if [ ! -e "$SOURCE_FILE" ]; then
        log "SKIP: ${SOURCE_FILE##*/} [${TARGET_LANG}] has moved or gone since the queue was made."
        return
    fi
    if [ "$AGAIN" -eq 0 ] && translation_exists "$DIR_PATH" "$BASENAME_NO_EXT" "$TARGET_LANG"; then SKIPPED_EXISTING=$((SKIPPED_EXISTING+1)); return; fi
    # The subtitle that gave way a moment ago may be gone or replaced by now.
    if [ "$GIVING_WAY" -eq 1 ] && ! python3 "${SCRIPT_DIR}/foreign_transcript.py" replaces "$FINAL_OUTPUT_FILE" 2>/dev/null; then
        SKIPPED_EXISTING=$((SKIPPED_EXISTING+1)); return
    fi
    # So does a subtitle in this language Plex can already show: a track
    # inside the video, or one Plex lists (including ones Plex downloaded).
    local VIDEO_FILE="" SUB_SOURCE=""
    VIDEO_FILE=$(video_for_subtitle "$DIR_PATH" "$BASENAME_NO_EXT") || VIDEO_FILE=""
    if [ "$REDO" -eq 0 ] && [ -n "$VIDEO_FILE" ] && SUB_SOURCE=$(existing_subtitle_source "$VIDEO_FILE" "$TARGET_LANG"); then
        if [ "$SUB_SOURCE" = "embedded" ]; then
            SKIPPED_PLEX=$((SKIPPED_PLEX+1)); return
        elif [ "$GIVING_WAY" -eq 1 ]; then
            :   # what Plex lists is the subtitle that gives way
        elif [ "$SOURCE_LANG" = "yue" ] && chinese_target "$TARGET_LANG" \
            && ! has_subtitle_in "${DIR_PATH}/${BASENAME_NO_EXT}" zh; then
            # Plex files a Cantonese subtitle under Chinese, and the transcript
            # being read here is one it lists: for a Cantonese source only a
            # track inside the video counts, or a Chinese subtitle file beside it.
            :
        else
            SKIPPED_PLEX=$((SKIPPED_PLEX+1)); return
        fi
    fi

    if [ "$SHOW_CONTEXT_VIDEO" != "${VIDEO_FILE:-}" ] || [ -z "${VIDEO_FILE:-}" ]; then
        SHOW_CONTEXT=""
        [ -n "${VIDEO_FILE:-}" ] && SHOW_CONTEXT=$(python3 "${SCRIPT_DIR}/translation_plan.py" context "$VIDEO_FILE" 2>/dev/null)
        SHOW_CONTEXT_VIDEO="${VIDEO_FILE:-}"
    fi

    # A translation into zh is Traditional unless Simplified was chosen.
    ZH_SCRIPT=$(chinese_script_of "$TARGET_LANG")
    [ -n "$ZH_SCRIPT" ] || [ "$TARGET_LANG" != "zh" ] || ZH_SCRIPT="traditional"
    if [ "$FOREIGN_TRANSCRIPT" -eq 1 ]; then
        FOREIGN_FROM=$(python3 "${SCRIPT_DIR}/agent_task.py" spoken "$SOURCE_LANG" 2>/dev/null) || FOREIGN_FROM=""
        FOREIGN_TO=$(python3 "${SCRIPT_DIR}/agent_task.py" name "$TARGET_LANG" "$ZH_SCRIPT" 2>/dev/null) || FOREIGN_TO=""
        [ -n "$FOREIGN_FROM" ] || FOREIGN_FROM="the language with the code ${SOURCE_LANG}"
        [ -n "$FOREIGN_TO" ] || FOREIGN_TO="the language with the code ${TARGET_LANG}"
    fi

    local SYSTEM_PROMPT
    SYSTEM_PROMPT=$(get_system_prompt "$TARGET_LANG")

    # Health check
    FILES_SINCE_HEALTH_CHECK=$((FILES_SINCE_HEALTH_CHECK + 1))
    if [ "$FILES_SINCE_HEALTH_CHECK" -ge "$HEALTH_CHECK_INTERVAL" ]; then
        health_check_llm || { log "FATAL: ${LLM_NAME} unrecoverable."; exit 1; }
        FILES_SINCE_HEALTH_CHECK=0
    fi

    log "--------------------------------------------------------"
    refresh_llm_model
    if [ "$GIVING_WAY" -eq 1 ]; then
        log "Translating to [${TARGET_LANG}]: ${SOURCE_FILE##*/} (${FINAL_OUTPUT_FILE##*/}, made before the language of the speech was known, stays until the new one is ready)"
    elif [ "$REDO" -eq 1 ]; then
        log "Translating again to [${TARGET_LANG}]: ${SOURCE_FILE##*/} (the translation there stays until the new one is ready)"
    else
        log "Translating to [${TARGET_LANG}]: ${SOURCE_FILE##*/}"
    fi

    local TEMP_FINAL_FILE="${DIR_PATH}/${BASENAME_NO_EXT}.${TARGET_LANG}.temp"
    local CHECKPOINT_FILE="${TEMP_FINAL_FILE}.checkpoint"
    local SOURCE_SIGNATURE
    SOURCE_SIGNATURE="cue-v3-context:$(stat -c '%s:%Y' "$SOURCE_FILE")"
    local START_JOB_TIME
    START_JOB_TIME=$(date +%s)

    # Structural chunk splitting via Python
    local total_blocks
    total_blocks=$(grep -c -- "-->" "$SOURCE_FILE")
    [ "${total_blocks:-0}" -eq 0 ] && total_blocks=1
    local total_chunks=$(( (total_blocks + CHUNK_SIZE - 1) / CHUNK_SIZE ))

    local chunk_success=true processed_chunks=0
    CUE_FALLBACKS=0
    local CHUNK_DIR="/tmp/srt_chunks_$$"
    # A killed run can leave chunks behind under a reused PID.
    rm -rf "$CHUNK_DIR"
    mkdir -p "$CHUNK_DIR"

    python3 - "$SOURCE_FILE" "$CHUNK_DIR" "$CHUNK_SIZE" <<'PYEOF'
import sys, re, os
srt_path, chunk_dir, chunk_size = sys.argv[1], sys.argv[2], int(sys.argv[3])
with open(srt_path, 'r', encoding='utf-8', errors='replace') as f:
    content = f.read()
content = content.replace('\r\n', '\n').replace('\r', '\n')
blocks = [b.strip() for b in re.split(r'\n{2,}', content.strip()) if ' --> ' in b]
for ci in range(0, len(blocks), chunk_size):
    chunk = '\n\n'.join(blocks[ci:ci+chunk_size]) + '\n\n'
    with open(os.path.join(chunk_dir, f'chunk_{ci//chunk_size:05d}.txt'), 'w', encoding='utf-8') as f:
        f.write(chunk)
PYEOF

    local chunk_files
    chunk_files=$(ls "$CHUNK_DIR"/chunk_*.txt 2>/dev/null | sort)
    if [ -z "$chunk_files" ]; then
        log "ERROR: Failed to split SRT."
        rm -rf "$CHUNK_DIR" "$TEMP_FINAL_FILE"
        touch "$FAILED_MARKER_FILE"
        return
    fi

    local -a chunk_list cue_kinds
    mapfile -t chunk_list <<< "$chunk_files"
    # Watermark cues are copied verbatim: never batched or sent as context.
    mapfile -t cue_kinds < <(python3 "${SCRIPT_DIR}/translation_cue.py" classify "${chunk_list[@]}")
    if [ "${#cue_kinds[@]}" -ne "${#chunk_list[@]}" ]; then
        log "WARNING: Could not classify cues; translating one cue per request."
        cue_kinds=()
    fi

    # Where a batch may stop without cutting a sentence in half.
    local -a cue_ends
    mapfile -t cue_ends < <(python3 "${SCRIPT_DIR}/translation_cue.py" sentence-ends "${chunk_list[@]}")
    [ "${#cue_ends[@]}" -eq "${#chunk_list[@]}" ] || cue_ends=()

    # Checkpoint: signature, cues done, .temp size and fallbacks at that point.
    local previous_chunk="" resume_chunk=0
    if [ -s "$TEMP_FINAL_FILE" ] && [ -f "$CHECKPOINT_FILE" ]; then
        local checkpoint_signature="" checkpoint_bytes="" checkpoint_fallbacks="" temp_bytes
        read -r checkpoint_signature resume_chunk checkpoint_bytes checkpoint_fallbacks < "$CHECKPOINT_FILE" || true
        temp_bytes=$(stat -c %s "$TEMP_FINAL_FILE")
        if [ "$checkpoint_signature" != "$SOURCE_SIGNATURE" ] || ! [[ "$resume_chunk" =~ ^[0-9]+$ ]] \
            || [ "$resume_chunk" -gt "${#chunk_list[@]}" ] || ! [[ "$checkpoint_bytes" =~ ^[0-9]*$ ]] \
            || [ "$temp_bytes" -lt "${checkpoint_bytes:-0}" ]; then
            resume_chunk=0; rm -f "$TEMP_FINAL_FILE" "$CHECKPOINT_FILE"
        else
            # Bytes past the checkpoint are a cue appended just before a crash;
            # it is translated again, so drop them rather than duplicate it.
            if [ "$temp_bytes" -gt "${checkpoint_bytes:-$temp_bytes}" ]; then
                python3 -c 'import os, sys; os.truncate(sys.argv[1], int(sys.argv[2]))' "$TEMP_FINAL_FILE" "$checkpoint_bytes"
            fi
            [[ "$checkpoint_fallbacks" =~ ^[0-9]+$ ]] && CUE_FALLBACKS="$checkpoint_fallbacks"
            log "RESUME: Continuing at chunk ${resume_chunk}/${total_chunks}."
        fi
    fi
    [ "$resume_chunk" -eq 0 ] && true > "$TEMP_FINAL_FILE"
    local chunk_index="$resume_chunk" batch_failures=0 source_hash
    source_hash=$(printf '%s' "${SOURCE_FILE}:${TARGET_LANG}" | sha256sum | cut -c1-16)
    # The agent translates the whole file before any cue is written.
    local agent_cue_dir="${CHUNK_DIR}/agent"
    if [ "$LLM_AGENT" -eq 1 ] && [ "$chunk_index" -lt "${#chunk_list[@]}" ]; then
        local agent_status=1
        if [ "${#cue_kinds[@]}" -eq 0 ]; then
            log "ERROR: Could not tell which cues to translate; nothing was handed to the agent."
        else
            AGENT_STOP_REASON=""
            agent_translate_file "$agent_cue_dir" "${AGENT_DIR}/tasks/${source_hash}-${TARGET_LANG}" "$TARGET_LANG" "${chunk_list[@]}"
            agent_status=$?
        fi
        if [ "$agent_status" -eq 2 ]; then
            # Signed out, out of allowance or gone: every file would fail the
            # same way, and none of them is at fault.
            rm -rf "$CHUNK_DIR"
            [ "$resume_chunk" -gt 0 ] || rm -f "$TEMP_FINAL_FILE"
            log "STOPPED: the agent cannot work now (${AGENT_STOP_REASON:-no reason given}); ${SOURCE_FILE##*/} and the rest wait for the next run."
            AGENT_STOPPED=1
            return
        elif [ "$agent_status" -ne 0 ]; then
            rm -rf "$CHUNK_DIR"
            [ "$resume_chunk" -gt 0 ] || rm -f "$TEMP_FINAL_FILE" "$CHECKPOINT_FILE"
            FAILED_THIS_RUN=$((FAILED_THIS_RUN+1)); touch "$FAILED_MARKER_FILE"
            return
        fi
    fi
    draw_progress "$resume_chunk" "$total_chunks"
    if [ "$chunk_index" -gt 0 ] && [ "${cue_kinds[chunk_index-1]:-}" != "passthrough" ]; then
        previous_chunk=$(cat "${chunk_list[chunk_index-1]}")
    fi
    while [ "$chunk_index" -lt "${#chunk_list[@]}" ]; do
        throttle_if_needed
        local batch_start="$chunk_index" batch_size=1 batch_dir=""
        # Three unusable batches in a row: this server cannot batch, so stop
        # paying a failed request per batch for the rest of the file.
        if [ "$LLM_AGENT" -eq 0 ] && [ "$batch_failures" -lt 3 ] && [ "${cue_kinds[batch_start]:-}" = "translate" ]; then
            while [ "$batch_size" -lt "$TRANSLATION_BATCH_CUES" ] \
                && [ "${cue_kinds[batch_start+batch_size]:-}" = "translate" ]; do
                batch_size=$((batch_size+1))
            done
            # Pull back to the last sentence end, unless that leaves a small batch.
            local fitted="$batch_size" smallest=$(( TRANSLATION_BATCH_CUES > 3 ? TRANSLATION_BATCH_CUES / 2 : 2 ))
            while [ "$fitted" -gt "$smallest" ] && [ "${cue_ends[batch_start+fitted-1]:-1}" != "1" ]; do
                fitted=$((fitted-1))
            done
            [ "${cue_ends[batch_start+fitted-1]:-1}" = "1" ] && batch_size="$fitted"
        fi
        if [ "$batch_size" -gt 1 ]; then
            local context="" k
            local -a recent_chunks=()
            for k in $((batch_start-3)) $((batch_start-2)) $((batch_start-1)); do
                if [ "$k" -ge 0 ] && [ "${cue_kinds[k]:-}" = "translate" ]; then
                    recent_chunks+=("${chunk_list[k]}")
                fi
            done
            [ ${#recent_chunks[@]} -eq 0 ] \
                || context=$(python3 "${SCRIPT_DIR}/translation_cue.py" recent "$TEMP_FINAL_FILE" "${recent_chunks[@]}")
            batch_dir="${CHUNK_DIR}/batch"
            rm -rf "$batch_dir"; mkdir -p "$batch_dir"
            local batch_key
            printf -v batch_key '%s-%s-batch-%05d' "$source_hash" "$TARGET_LANG" "$batch_start"
            translate_batch "$batch_dir" "${context%$'\n'}" "$TARGET_LANG" "$batch_key" "${chunk_list[@]:batch_start:batch_size}"
            if [ $? -eq 2 ]; then
                batch_failures=$((batch_failures+1))
                [ "$batch_failures" -eq 3 ] && log "WARNING: 3 batches in a row were unusable; translating the rest of this file one cue per request."
            else
                batch_failures=0
            fi
        fi
        while [ "$chunk_index" -lt $((batch_start + batch_size)) ]; do
            local cc batch_cue="${batch_dir}/$((chunk_index - batch_start)).cue"
            cc=$(cat "${chunk_list[chunk_index]}")
            # An empty .cue is a write the helper did not finish, not a translation.
            if [ -n "$batch_dir" ] && [ -s "$batch_cue" ]; then
                cat "$batch_cue" >> "$TEMP_FINAL_FILE"
            elif [ "$LLM_AGENT" -eq 1 ] && [ "${cue_kinds[chunk_index]:-}" = "translate" ]; then
                if [ -s "${agent_cue_dir}/${chunk_index}.cue" ]; then
                    cat "${agent_cue_dir}/${chunk_index}.cue" >> "$TEMP_FINAL_FILE"
                else
                    # A line the agent's file did not deliver keeps its source text.
                    printf '%s\n\n' "$cc" >> "$TEMP_FINAL_FILE"
                    CUE_FALLBACKS=$((CUE_FALLBACKS + 1))
                fi
            else
                local diagnostic_key
                diagnostic_key=$(printf '%s-%s-%05d' "$source_hash" "$TARGET_LANG" "$chunk_index")
                if ! translate_chunk "$previous_chunk" "$cc" "$SYSTEM_PROMPT" "$diagnostic_key" "$TARGET_LANG" "$TEMP_FINAL_FILE" "${cue_kinds[chunk_index]:-}"; then
                    chunk_success=false; break 2
                fi
                # Past the fallback limit the file is discarded anyway (below);
                # stop paying a full generation per remaining cue for it.
                [ $((CUE_FALLBACKS * 100)) -gt $((total_chunks * TRANSLATION_MAX_FALLBACK_PCT)) ] && break 2
            fi
            processed_chunks=$((chunk_index+1))
            printf '%s %s %s %s\n' "$SOURCE_SIGNATURE" "$processed_chunks" "$(stat -c %s "$TEMP_FINAL_FILE")" "$CUE_FALLBACKS" > "$CHECKPOINT_FILE"
            draw_progress "$processed_chunks" "$total_chunks"
            [ "${cue_kinds[chunk_index]:-}" = "passthrough" ] || previous_chunk="$cc"
            chunk_index=$((chunk_index+1))
        done
    done
    rm -rf "$CHUNK_DIR"
    echo ""

    if [[ "$chunk_success" == true ]] && [ $((CUE_FALLBACKS * 100)) -gt $((total_chunks * TRANSLATION_MAX_FALLBACK_PCT)) ]; then
        # Mostly untranslated: discard it so the retry starts fresh instead
        # of resuming into a finished-but-English file.
        log "ERROR: ${CUE_FALLBACKS}/${total_chunks} cues stayed untranslated (limit ${TRANSLATION_MAX_FALLBACK_PCT}%); discarding output."
        rm -f "$TEMP_FINAL_FILE" "$CHECKPOINT_FILE"
        FAILED_THIS_RUN=$((FAILED_THIS_RUN+1)); touch "$FAILED_MARKER_FILE"
        return
    fi

    if [[ "$chunk_success" == true && -s "$TEMP_FINAL_FILE" ]]; then
        if python3 - "$SOURCE_FILE" "$TEMP_FINAL_FILE" <<'PYEOF'
import re, sys
pattern = re.compile(r"^\s*(\d{2}:\d{2}:\d{2},\d{3}\s+-->\s+\d{2}:\d{2}:\d{2},\d{3})\s*$", re.M)
source = open(sys.argv[1], encoding="utf-8", errors="replace").read()
output = open(sys.argv[2], encoding="utf-8", errors="replace").read()
raise SystemExit(0 if pattern.findall(source) and pattern.findall(output) == pattern.findall(source) else 1)
PYEOF
        then
            # Checked before anything rewrites the .temp: if the permissions
            # cannot be set, the .temp still matches its checkpoint, so a later
            # run resumes at its last cue and publishes it without llama.cpp.
            if ! finalize_subtitle_permissions "$TEMP_FINAL_FILE"; then
                log "ERROR: Finished translation kept unpublished as ${TEMP_FINAL_FILE##*/}."
                FAILED_THIS_RUN=$((FAILED_THIS_RUN+1)); return
            fi
            verify_encoding "$TEMP_FINAL_FILE"
            normalize_timestamps "$TEMP_FINAL_FILE" >/dev/null
            # A model asked for one kind of Chinese characters still writes
            # some of the other: the file gets the chosen ones throughout.
            chinese_script_pass "$TEMP_FINAL_FILE" "$ZH_SCRIPT"
            # Two short lines instead of one long one; timing is untouched.
            python3 "${SCRIPT_DIR}/subtitle_tidy.py" wrap "$TEMP_FINAL_FILE" "$TARGET_LANG" >/dev/null 2>&1 || true

            # The translation a redo replaces is copied aside first, never deleted.
            local kept=""
            if [ "$AGAIN" -eq 1 ] && ! kept=$(python3 "${SCRIPT_DIR}/translation_redo.py" keep "$FINAL_OUTPUT_FILE" 2>&1); then
                log "ERROR: Could not keep a copy of ${FINAL_OUTPUT_FILE##*/} (${kept:0:200}); it stays as it is."
                rm -f "$TEMP_FINAL_FILE" "$CHECKPOINT_FILE"
                FAILED_THIS_RUN=$((FAILED_THIS_RUN+1)); touch "$FAILED_MARKER_FILE"
                return
            fi

            # Either repair may have replaced the file, so its final permissions
            # are applied again before it is published.
            if ! { finalize_subtitle_permissions "$TEMP_FINAL_FILE" && mv -f "$TEMP_FINAL_FILE" "$FINAL_OUTPUT_FILE"; }; then
                # A repaired .temp no longer matches its checkpoint.
                log "ERROR: Could not publish ${FINAL_OUTPUT_FILE##*/}; discarding output."
                rm -f "$TEMP_FINAL_FILE" "$CHECKPOINT_FILE"
                FAILED_THIS_RUN=$((FAILED_THIS_RUN+1)); touch "$FAILED_MARKER_FILE"
                return
            fi
            rm -f "$CHECKPOINT_FILE" "$FAILED_MARKER_FILE"
            TRANSLATED_FILES+=("$FINAL_OUTPUT_FILE")
            TRANSLATED_BASES+=("${DIR_PATH}/${BASENAME_NO_EXT}")
            # What made it: a later redo leaves the agent's and a cloud model's alone.
            local made_by="local" made_with="$CHAT_MODEL" noted=1
            if [ "$LLM_AGENT" -eq 1 ]; then made_by="agent"; made_with="$AGENT_MODEL"; elif [ "$LLM_CLOUD" -eq 1 ]; then made_by="cloud"; fi
            python3 "${SCRIPT_DIR}/translation_redo.py" record "$FINAL_OUTPUT_FILE" "$made_by" "$made_with" >/dev/null 2>&1 || noted=0
            if [ "$REDO" -eq 1 ]; then
                REDO_DONE=$((REDO_DONE+1))
                log "SUCCESS: ${TARGET_LANG} translation made again by the agent (${CUE_FALLBACKS} cue(s) kept in the source language); the one it replaces is kept as ${kept}."
                if [ "$noted" -eq 0 ]; then
                    log "ERROR: Could not note that the agent made ${FINAL_OUTPUT_FILE##*/} (${DATA_DIR}/translation_made.jsonl); no more translations are made again this run."
                    REDO_PAUSED=1
                fi
            elif [ "$GIVING_WAY" -eq 1 ]; then
                log "SUCCESS: ${TARGET_LANG} subtitle made from the ${SOURCE_LANG} transcript (${CUE_FALLBACKS} cue(s) kept in the source language); the one it replaces is kept as ${kept}."
            else
                log "SUCCESS: ${TARGET_LANG} translation complete (${CUE_FALLBACKS} cue(s) kept in the source language)."
            fi
            TRANSLATIONS_PROCESSED=$((TRANSLATIONS_PROCESSED+1))
            SESSION_PROCESSING_SECONDS=$(( SESSION_PROCESSING_SECONDS + $(date +%s) - START_JOB_TIME ))
        else
            # Resuming a finished .temp would only fail this check again.
            log "ERROR: Complete translation does not preserve every source timestamp; discarding output."
            rm -f "$TEMP_FINAL_FILE" "$CHECKPOINT_FILE"
            FAILED_THIS_RUN=$((FAILED_THIS_RUN+1)); touch "$FAILED_MARKER_FILE"
        fi
    else
        # The LLM itself went away: that says nothing about this file.
        if ! health_check_llm; then
            log "FATAL: ${LLM_NAME} stopped answering; partial output kept, ${SOURCE_FILE##*/} not marked failed."
            exit 1
        fi
        # Nor does a cloud API that turns the account away: every file after
        # this one would be marked failed for the same reason.
        if cloud_refuses_account; then
            log "FATAL: ${LLM_NAME} refuses requests (HTTP ${LAST_HTTP_STATUS}: the key, the account's credit or its rate limit; see Settings > Cloud AI); partial output kept, ${SOURCE_FILE##*/} not marked failed."
            exit 1
        fi
        log "ERROR: Chunk failure; partial output retained for resume."; FAILED_THIS_RUN=$((FAILED_THIS_RUN+1)); touch "$FAILED_MARKER_FILE"
    fi
}

# --- TRANSLATE FROM A SUBTITLE INSIDE THE VIDEO OR HELD BY PLEX ---
# The source is kept in DATA_DIR, not the library, so Plex does not list a
# second English subtitle. It stays there until every language is done: a
# fresh copy would not match an interrupted translation's checkpoint.
translate_from_existing_source() {
    local video="$1" name="${1##*/}" dir="${1%/*}" base tl message
    base="${name%.*}"
    local cache_dir
    cache_dir="${DATA_DIR}/translation_sources/$(printf '%s' "$video" | sha256sum | cut -c1-16)"
    local source_file="${cache_dir}/${base}.${SOURCE_LANG}.srt"

    if [ ! -s "$source_file" ] || [ "$video" -nt "$source_file" ]; then
        if ! message=$(extract_text_source "$video" "$SOURCE_LANG" "$source_file"); then
            log "ERROR: Could not read the ${SOURCE_LANG} subtitle of ${name}: ${message}"
            for tl in "${TARGET_LANGUAGES[@]}"; do
                if translation_due "$dir" "$base" "$tl"; then
                    touch "${dir}/${base}.${tl}.failed"
                    FAILED_THIS_RUN=$((FAILED_THIS_RUN+1))
                fi
            done
            return
        fi
        log "SOURCE: ${name} has no ${SOURCE_LANG} .srt file; using its ${message} subtitle."
    fi

    for tl in "${TARGET_LANGUAGES[@]}"; do
        check_runtime
        process_subtitle "$source_file" "$tl" "$dir"
        [ "$AGENT_STOPPED" -eq 0 ] || return 0
    done

    for tl in "${TARGET_LANGUAGES[@]}"; do
        translation_exists "$dir" "$base" "$tl" || existing_subtitle_source "$video" "$tl" >/dev/null || return 0
    done
    rm -f "$source_file"
    rmdir "$cache_dir" 2>/dev/null || true
}

# --- MAKE OLDER TRANSLATIONS AGAIN ---
# With translation on the agent and "redo" switched on (Settings > Cloud AI), a
# run that has nothing new left goes on to replace translations the local
# model made, most wanted first. New translations always come first: the redo
# starts after them, and stops while the allowance is within
# AGENT_REDO_MARGIN_PCT of the share the agent leaves alone.

# redo_one SOURCE LANG DIR BASE [OUTPUT_DIR]: DIR/BASE.LANG.srt again from
# SOURCE, if translation_redo.py says it is a machine's translation of it.
redo_one() {
    local source="$1" tl="$2" translation="$3/$4.$2.srt" reason
    [ -f "$translation" ] || return 0
    # Not from a transcript that is about to be made again: the translation
    # would be of the old text, and would then count as done.
    ! transcript_redo_waiting "$source" || return 0
    # Before the look at the two files: a transcript that transcription has
    # just made again, and has not yet looked at, would make its translation
    # read as "not made from this source", and that is written down.
    if ! claim_video "$3/$4"; then
        log "BUSY: ${translation##*/}: its video is being transcribed right now; it is looked at on a later run."
        SKIPPED_BUSY=$((SKIPPED_BUSY+1)); return 0
    fi
    python3 "${SCRIPT_DIR}/translation_redo.py" wanted "$source" "$translation" >/dev/null 2>&1 || return 0
    if ! reason=$(python3 "${SCRIPT_DIR}/translation_redo.py" budget 2>/dev/null); then
        log "REDO: stopping for now: ${reason:-the allowance of the agent could not be read}."
        REDO_PAUSED=1
        return 0
    fi
    process_subtitle "$source" "$tl" "${5:-}"
}

# The same for a video whose source is inside the file or held by Plex. The
# source is pulled out only for a translation not looked at before.
redo_from_existing_source() {
    local video="$1" name="${1##*/}" dir="${1%/*}" base tl made_here=0
    base="${name%.*}"
    local cache_dir
    cache_dir="${DATA_DIR}/translation_sources/$(printf '%s' "$video" | sha256sum | cut -c1-16)"
    local source_file="${cache_dir}/${base}.${SOURCE_LANG}.srt"
    for tl in "${TARGET_LANGUAGES[@]}"; do
        [ -f "${dir}/${base}.${tl}.srt" ] || continue
        python3 "${SCRIPT_DIR}/translation_redo.py" settled "${dir}/${base}.${tl}.srt" >/dev/null 2>&1 && continue
        if [ ! -s "$source_file" ] || [ "$video" -nt "$source_file" ]; then
            extract_text_source "$video" "$SOURCE_LANG" "$source_file" >/dev/null || break
            made_here=1
        fi
        redo_one "$source_file" "$tl" "$dir" "$base" "$dir"
        [ "$AGENT_STOPPED" -eq 0 ] && [ "$REDO_PAUSED" -eq 0 ] || break
    done
    # A copy pulled out for this look is not left behind. One that was there
    # already belongs to a new translation still under way.
    if [ "$made_here" -eq 1 ]; then
        rm -f "$source_file"
        rmdir "$cache_dir" 2>/dev/null || true
    fi
}

redo_older_translations() {
    local summary="/tmp/translation_redo_$$" item tl
    local -a queue=()
    mapfile -d '' queue < <({
        find "${ALL_MEDIA_DIRS[@]}" -type f \( -iname "*.${SOURCE_LANG}.srt" -o -iname "*.${SOURCE_LANG}.sdh.srt" -o -iname "*.${SOURCE_LANG}.hi.srt" -o -iname "*.hi.${SOURCE_LANG}.srt" -o -iname "*.sdh.${SOURCE_LANG}.srt" \) -print0 2>/dev/null
        # Transcripts of other languages: what was made from them is theirs to make again.
        [ ${#FOREIGN_SOURCES[@]} -eq 0 ] || printf '%s\0' "${!FOREIGN_SOURCES[@]}"
        [ ${#REDO_SOURCE_VIDEOS[@]} -eq 0 ] || printf '%s\0' "${REDO_SOURCE_VIDEOS[@]}"
    } | python3 "${SCRIPT_DIR}/translation_plan.py" order --upto "$AGENT_REDO" 2>"$summary")
    log "REDO: looking for translations the local model made, to make them again with the agent ($(cat "$summary" 2>/dev/null))."
    rm -f "$summary"
    REDO=1
    for item in "${queue[@]}"; do
        check_runtime
        [ -e "$item" ] || continue
        refresh_target_languages
        case "$item" in
            *.[sS][rR][tT])
                local DIR_PATH BASENAME_NO_EXT
                local -a redo_langs=("${TARGET_LANGUAGES[@]}")
                split_source_path "$item"
                if foreign_source "$item"; then
                    foreign_wanted "${FOREIGN_SOURCES["$item"]}"
                    redo_langs=()
                    for tl in "${FOREIGN_WANTED[@]}"; do
                        # Cantonese into Chinese is not made again here, as before.
                        if cantonese_source "$item" && chinese_target "$tl"; then continue; fi
                        redo_langs+=("$tl")
                    done
                elif [ -n "${FOREIGN_OF["${DIR_PATH}/${BASENAME_NO_EXT}"]:-}" ]; then
                    # Made again from the transcript of what is spoken, on its own turn.
                    redo_langs=()
                fi
                for tl in "${redo_langs[@]}"; do
                    check_runtime
                    redo_one "$item" "$tl" "$DIR_PATH" "$BASENAME_NO_EXT"
                    [ "$AGENT_STOPPED" -eq 0 ] && [ "$REDO_PAUSED" -eq 0 ] || break
                done
                ;;
            *) redo_from_existing_source "$item" ;;
        esac
        release_video
        [ "$AGENT_STOPPED" -eq 0 ] && [ "$REDO_PAUSED" -eq 0 ] || break
    done
    release_video
    REDO=0
    if [ "$AGENT_STOPPED" -eq 0 ] && [ "$REDO_PAUSED" -eq 0 ]; then
        log "REDO: ${REDO_DONE} translation(s) made again; none is left to make again."
    else
        log "REDO: ${REDO_DONE} translation(s) made again; the rest wait for the next run."
    fi
}

# ==============================================================================
# MAIN
# ==============================================================================
log "========================================================="
log "Translation Backfill v1.0.31 (containerized)"
log "Schedule: launched by PlexMind; max runtime: ${MAX_RUNTIME_MINUTES:-0}m; retention: ${LOG_RETENTION_DAYS}d; RUN_NOW=${RUN_NOW}"
log "========================================================="
check_dependencies curl jq python3

# Wait for PlexMind to finish if it's holding the GPU (a cloud or agent run needs none)
PLEXMIND_SENTINEL="${DATA_DIR}/plexmind.running"
if [ "$LLM_CLOUD" -eq 0 ] && [ "$LLM_AGENT" -eq 0 ] && [ -f "$PLEXMIND_SENTINEL" ]; then
    log "PlexMind is running — waiting before using llama.cpp..."
    while [ -f "$PLEXMIND_SENTINEL" ]; do
        sleep 30
        check_runtime
    done
    log "PlexMind finished — proceeding."
fi

ALL_MEDIA_DIRS=("${MOVIE_DIR}" "${TV_DIR}")
validate_media_directories || exit 1
# Rejected-batch diagnostics are for looking into a problem, not an archive:
# keep two weeks (they piled up to tens of thousands of files).
find "${DATA_DIR:-/app/data}/translation-failures" -type f -name '*.json' -mtime +14 -delete 2>/dev/null || true
if [ "$LLM_AGENT" -eq 1 ]; then
    log "LLM: translation is handed to the agent (Antigravity CLI, ${AGENT_MODEL:-its own default model}), one whole file at a time, as set under Settings > Cloud AI. llama.cpp and the GPU are not used."
    # Asked before the library is walked. Nothing falls back to llama.cpp:
    # that would start the GPU model unasked.
    AGENT_NOT_READY=$(agent_problem) || { log "ERROR: The agent is not ready (${AGENT_NOT_READY:-no answer}); nothing was translated."; exit 1; }
    # Task folders an interrupted run left behind, once they are a week old.
    find "${AGENT_DIR}/tasks" -mindepth 1 -maxdepth 1 -type d -mtime +7 -exec rm -rf {} + 2>/dev/null || true
elif [ "$LLM_CLOUD" -eq 1 ]; then
    log "LLM: translation is sent to ${LLM_NAME} (model ${CHAT_MODEL}), as set under Settings > Cloud AI. llama.cpp and the GPU are not used."
    # Asked before the library is walked: a wrong key fails here, at once.
    health_check_llm || { log "ERROR: ${LLM_NAME} is not ready; nothing was translated."; exit 1; }
elif [ "${LLAMA_ON_DEMAND:-0}" = "1" ]; then
    # Hold a shared lease for the whole run so the idle reaper never stops
    # llama.cpp mid-translation (it needs the exclusive lock to stop it).
    exec {LLAMA_LEASE_FD}>>"${DATA_DIR:-/app/data}/llama_lifecycle.lock"
    flock -s "$LLAMA_LEASE_FD"
    start_docker_container "llama.cpp" "${LLAMA_CPP_CONTAINER_NAME:-llama-cpp}" || exit 1
elif [ "${MANAGE_LLAMA_CPP_CONTAINER:-0}" = "1" ]; then
    start_docker_container "llama.cpp" "${LLAMA_CPP_CONTAINER_NAME:-llama-cpp}" || exit 1
else
    log "llama.cpp lifecycle is externally managed; waiting for the configured endpoint."
fi

if [ "$LLM_CLOUD" -eq 0 ] && [ "$LLM_AGENT" -eq 0 ]; then
    LLAMA_READY=0
    for LLAMA_ATTEMPT in $(seq 1 "${LLAMA_STARTUP_ATTEMPTS:-60}"); do
        if curl -sS --fail --connect-timeout 3 --max-time 5 "$MODELS_URL" >/dev/null 2>&1; then
            LLAMA_READY=1
            log "llama.cpp API ready after ${LLAMA_ATTEMPT} probe(s)."
            break
        fi
        sleep "${LLAMA_STARTUP_INTERVAL_SECONDS:-2}"
    done
    if [ "$LLAMA_READY" -ne 1 ]; then
        log "ERROR: llama.cpp did not become ready after ${LLAMA_STARTUP_ATTEMPTS:-60} probes."
        exit 1
    fi
fi
refresh_foreign_into
calculate_pending_jobs

# Most wanted first: subtitle files and videos with an embedded or Plex source together.
# make_work_queue: WORK_QUEUE, without what this run has had its turn at.
WORK_QUEUE=()
declare -A QUEUE_DONE=()
QUEUE_MADE_AT=0
QUEUE_SAID=""
make_work_queue() {
    local said="/tmp/translation_queue_$$" item
    local -a found=()
    local -A queued=()
    QUEUE_MADE_AT=$(date +%s)
    load_foreign_transcripts
    mapfile -d '' found < <({
        find "${ALL_MEDIA_DIRS[@]}" -type f \( -iname "*.${SOURCE_LANG}.srt" -o -iname "*.${SOURCE_LANG}.sdh.srt" -o -iname "*.${SOURCE_LANG}.hi.srt" -o -iname "*.hi.${SOURCE_LANG}.srt" -o -iname "*.sdh.${SOURCE_LANG}.srt" \) -print0 2>/dev/null
        # Cantonese transcripts take their turn in the same order.
        ! wants_written_chinese || find "${ALL_MEDIA_DIRS[@]}" -type f -iname "*.yue.srt" -print0 2>/dev/null
        # So do the transcripts of other languages.
        [ ${#FOREIGN_SOURCES[@]} -eq 0 ] || printf '%s\0' "${!FOREIGN_SOURCES[@]}"
        [ ${#EXISTING_SOURCE_VIDEOS[@]} -eq 0 ] || printf '%s\0' "${EXISTING_SOURCE_VIDEOS[@]}"
    } | python3 "${SCRIPT_DIR}/translation_plan.py" order 2>"$said")
    WORK_QUEUE=()
    for item in "${found[@]}"; do
        # A noted Cantonese transcript is found both ways: one turn.
        [ -z "${queued["$item"]:-}" ] || continue
        queued["$item"]=1
        [ -n "${QUEUE_DONE["$item"]:-}" ] || WORK_QUEUE+=("$item")
    done
    QUEUE_SAID=$(cat "$said" 2>/dev/null)
    rm -f "$said"
}

# A run on the agent or a cloud API is no longer stopped and started again for
# the nightly transcription (SIDE_BY_SIDE_JOBS), and that was when a long run
# looked at the library again. It now does so itself, every
# QUEUE_REFRESH_MINUTES (0: after every file): what has turned up since, a
# transcript the transcription beside it has made or a new episode with a
# subtitle of its own, is taken in its order, ahead of less wanted work that
# was already waiting.
QUEUE_REFRESH_MINUTES="${QUEUE_REFRESH_MINUTES:-60}"
case "$QUEUE_REFRESH_MINUTES" in ''|*[!0-9]*) QUEUE_REFRESH_MINUTES=60 ;; esac
QUEUE_REFRESH_MINUTES=$((10#$QUEUE_REFRESH_MINUTES))
queue_is_old() {
    side_by_side || return 1
    [ "$LLM_CLOUD" -eq 1 ] || [ "$LLM_AGENT" -eq 1 ] || return 1
    [ $(( $(date +%s) - QUEUE_MADE_AT )) -ge $((QUEUE_REFRESH_MINUTES * 60)) ]
}

if [ "$NOTHING_PENDING" -eq 0 ]; then
    make_work_queue
    log "QUEUE: ${QUEUE_SAID}"
fi

QUEUE_AT=0
while [ "$QUEUE_AT" -lt "${#WORK_QUEUE[@]}" ]; do
    WORK_ITEM="${WORK_QUEUE[$QUEUE_AT]}"
    QUEUE_AT=$((QUEUE_AT+1))
    QUEUE_DONE["$WORK_ITEM"]=1
    check_runtime
    if [ ! -e "$WORK_ITEM" ]; then
        log "SKIP: ${WORK_ITEM##*/} has moved or gone since the queue was made."
        continue
    fi
    refresh_target_languages
    refresh_foreign_into
    TOTAL_FILES_SCANNED=$((TOTAL_FILES_SCANNED+1))
    case "$WORK_ITEM" in
        *.[sS][rR][tT])
            ITEM_LANGUAGES=("${TARGET_LANGUAGES[@]}")
            # A transcript of another language: the chosen language first,
            # then the translation languages.
            if foreign_source "$WORK_ITEM"; then
                foreign_wanted "${FOREIGN_SOURCES["$WORK_ITEM"]}"
                ITEM_LANGUAGES=("${FOREIGN_WANTED[@]}")
            fi
            for LANG in "${ITEM_LANGUAGES[@]}"; do
                check_runtime
                process_subtitle "$WORK_ITEM" "$LANG"
                [ "$AGENT_STOPPED" -eq 0 ] || break
            done
            ;;
        *) translate_from_existing_source "$WORK_ITEM" ;;
    esac
    release_video
    [ "$AGENT_STOPPED" -eq 0 ] || break
    if queue_is_old; then
        find_existing_source_videos again
        make_work_queue
        QUEUE_AT=0
        log "QUEUE: looked at the library again: ${#WORK_QUEUE[@]} item(s) wait for their turn (${QUEUE_SAID})."
    fi
done
release_video

# Everything new is done (or waits for the agent): older translations next.
if [ "$LLM_AGENT" -eq 1 ] && [ "$AGENT_REDO" != "off" ] && [ "$AGENT_STOPPED" -eq 0 ]; then
    redo_older_translations
fi

# Fix timestamp ordering in the SRT files this run wrote;
# `maintenance.sh ordering` sweeps the whole library.
if [ "${#TRANSLATED_FILES[@]}" -gt 0 ] && [ -f "${SCRIPT_DIR}/fix_srt_ordering.py" ]; then
    log "Running SRT timestamp ordering fix on ${#TRANSLATED_FILES[@]} new translation(s)..."
    # This run already holds the media mutation lock the fixer would take.
    if ! side_by_side; then
        PLEXMIND_MEDIA_LOCK_HELD=1 python3 "${SCRIPT_DIR}/fix_srt_ordering.py" "${TRANSLATED_FILES[@]}" 2>&1 | while IFS= read -r line; do log "$line"; done
    else
        # A transcription may run beside this job: the files of one video at
        # a time, while this run has that video. One that is being transcribed
        # is waited for a minute, then left to `maintenance.sh ordering`.
        ORDER_FIXED=0; ORDER_OK=0; ORDER_ERRORS=0; ORDER_AT=0
        while [ "$ORDER_AT" -lt "${#TRANSLATED_FILES[@]}" ]; do
            ORDER_BASE="${TRANSLATED_BASES[$ORDER_AT]}"
            ORDER_GROUP=()
            while [ "$ORDER_AT" -lt "${#TRANSLATED_FILES[@]}" ] && [ "${TRANSLATED_BASES[$ORDER_AT]}" = "$ORDER_BASE" ]; do
                ORDER_GROUP+=("${TRANSLATED_FILES[$ORDER_AT]}")
                ORDER_AT=$((ORDER_AT+1))
            done
            if ! claim_video "$ORDER_BASE" 60; then
                log "  LEFT: ${ORDER_BASE##*/} is being transcribed; the order of its ${#ORDER_GROUP[@]} new translation(s) is not checked in this run."
                continue
            fi
            while IFS= read -r line; do
                if [[ "$line" =~ ^Done\.\ Fixed:\ ([0-9]+)\ \|\ Already\ OK:\ ([0-9]+)\ \|\ Errors:\ ([0-9]+) ]]; then
                    ORDER_FIXED=$((ORDER_FIXED + BASH_REMATCH[1])); ORDER_OK=$((ORDER_OK + BASH_REMATCH[2])); ORDER_ERRORS=$((ORDER_ERRORS + BASH_REMATCH[3]))
                else
                    log "$line"
                fi
            done < <(PLEXMIND_MEDIA_LOCK_HELD=1 python3 "${SCRIPT_DIR}/fix_srt_ordering.py" "${ORDER_GROUP[@]}" 2>&1)
        done
        release_video
        log "Done. Fixed: ${ORDER_FIXED} | Already OK: ${ORDER_OK} | Errors: ${ORDER_ERRORS}"
    fi
    log "SRT ordering fix complete."
fi

# Only a failure of this run makes it end "with errors". A translation held
# back by an earlier failure was reported then and is counted for the dashboard.
if [ "$FAILED_THIS_RUN" -gt 0 ]; then
    log "COMPLETED_WITH_ERRORS: ${FAILED_THIS_RUN} new failure(s), ${SKIPPED_FAILED} held back from earlier runs."
    exit 2
fi
[ "$SKIPPED_FAILED" -gt 0 ] && log "COMPLETED: no new failures; ${SKIPPED_FAILED} translation(s) held back from earlier runs."
exit 0
