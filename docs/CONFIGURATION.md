# Configuration reference

PlexMind runs with no settings beyond your media folders: `setup.sh` or the
Unraid template sets those, sign in with Plex connects the server, and the
API key and webhook secret are generated on first start
(`data/secrets.json`). Everything below is optional. Put a line in `.env`
(Compose) or add a variable to the container (Unraid) only to change a default.

Values shown are the defaults.

## Plex and access

| Setting | Default | What it does |
|---|---|---|
| `PLEX_URL`, `PLEX_TOKEN` | from sign-in | Set both to skip sign in with Plex. A `PLEX_TOKEN` here always wins over the saved sign-in. |
| `PLEXMIND_API_KEY` | generated | Key for scripts and other tools (`X-API-Key` header). Generated into `data/secrets.json` when unset. |
| `PLEXMIND_WEBHOOK_SECRET` | generated | Secret in the Plex webhook URL. Generated into `data/secrets.json` when unset. |
| `PLEXMIND_SESSION_DAYS` | 30 | How long a dashboard login lasts. |
| `PLEXMIND_SECURE_COOKIE` | 0 | 1 when the dashboard is only reached over HTTPS. |
| `PLEXMIND_ADMIN_USERNAME` | from Plex | Display name for the server owner. |

## Settings explained

| Setting | What it does | Default |
|---|---|---|
| `CORS_ORIGINS` | Comma-separated browser origins allowed to call the API from another site. | blank (same-origin only) |
| `TMDB_API_KEY` | Optional metadata enrichment. | unset |
| `TVDB_API_KEY` | Optional TV metadata fallback. | unset |
| `OMDB_API_KEY` | Optional IMDb/OMDB enrichment. | unset |
| `LLAMA_CPP_URL` | llama.cpp base URL for recommendations. | `http://llama-cpp:8080` |
| `LLM_API_KEY` | Use a cloud AI instead of local llama.cpp: the API key of any provider with an OpenAI-compatible chat API (OpenRouter, OpenAI, Groq, ...). The dashboard sets the same thing under Settings > Cloud AI, with a Local/Cloud switch per job (see [Cloud AI](#cloud-ai) below); a key saved there wins over this one. With only this variable set, recommendations go to the cloud API and subtitle translation stays local. The key is only used with the address in `LLM_API_URL`. | unset (local) |
| `LLM_API_URL` | Base URL of the cloud API, including the version path (e.g. `https://api.openai.com/v1`, `https://api.groq.com/openai/v1`). An address saved on the dashboard wins. | `https://openrouter.ai/api/v1` |
| `LLM_MODEL` | The cloud model, by the provider's name for it, for every job sent to the cloud API. A model saved under Settings > Cloud AI wins. The model chosen under Settings > Model stays the llama.cpp model. | `deepseek/deepseek-v4.1-flash-1017` |
| `LLAMA_CPP_API_URL` | Optional explicit script endpoint; otherwise derived from `LLAMA_CPP_URL`. | derived |
| `MOVIES_HOST_PATH` / `TV_HOST_PATH` | Host directories bind-mounted into the containers. | platform-specific |
| `LLAMA_CPP_MODEL_ALIAS` | Recommendation and translation model alias. The model used until one is chosen on the dashboard. | `gemma-4-12b-it-Q5_K_M` in Compose |
| `LLAMA_CPP_HOST_PORT` | Host port for the bundled llama.cpp sidecar. | `11435` |
| `LLAMA_CPP_BIND_ADDRESS` | Host address for that port. llama.cpp has no API key and PlexMind uses the Docker network, so it stays on loopback unless a LAN client needs it. | `127.0.0.1` |
| `WHISPER_API_URL` | Whisper ASR endpoint used by scripts. | `http://whisper:9000/asr` |
| `WHISPER_IMAGE` | Whisper ASR Docker image. | Digest-pinned; see `.env.example` |
| `WHISPER_MODEL` | Whisper model: `tiny`, `base`, `small`, `medium`, `large`, `turbo`. | `turbo` |
| `WHISPER_DEVICE` | Whisper device. Use `cuda` or `cpu`. | `cuda` |
| `WHISPER_HOST_PORT` | Host port for the bundled Whisper sidecar. | `9001` |
| `WHISPER_BIND_ADDRESS` | Host address for that port. Set `0.0.0.0` if Bazarr or another LAN client uses Whisper. | `127.0.0.1` |
| `WHISPER_TMP_DIR` | Whisper `/tmp` scratch space: a host directory, or blank for the `whisper-tmp` Docker volume. | `whisper-tmp` volume |
| `TRANSLATION_BATCH_CUES` | Consecutive subtitle cues per llama.cpp translation request; `1` sends one cue per request. | `8` |
| `TRANSLATION_MAX_FALLBACK_PCT` | Fail a file only if more than this percentage of its cues kept their original line. | `10` |
| `CHUNK_RETRY_ATTEMPTS` | Attempts per cue before it keeps its original line (or, for llama.cpp errors, the file stops and resumes later). | `3` |
| `FAILED_RETRY_HOURS` | Hours before a failed file is tried again. | `24` |
| `TRANSCRIBE_FAILED_RETRY_DAYS` | Days before transcription retries a video that failed permanently (validation, no usable audio); `0` never retries. | `30` |
| `SUBTITLE_INVENTORY_TTL_HOURS` | Transcription and translation skip a video that already has a full subtitle in that language: a `.srt` beside it, a track inside the file, or any subtitle Plex lists for it (including ones Plex downloaded). Forced tracks don't count, and languages match on their base (any Spanish covers `es-MX`). The answer is cached per file for this many hours. | `24` |
| `HUMAN_SUBTITLE_FIRST` | A subtitle people made comes before PlexMind's own transcript. Each transcription run looks for transcripts of its own beside videos that hold a full text subtitle in the same language, and moves them to `DATA_DIR/quarantine/human-first`. A transcript of its own carries the watermark and reads like a speech model wrote it: the watermark job stamps every subtitle in the library, so a file with italics, speaker dashes, sounds in brackets, music notes or speaker names on 1% of its lines or more is taken for people's work and left alone. The video then has one subtitle in that language, and translations are made from it. A track is full with at least 20 lines and 40% of the transcript's (`HUMAN_FIRST_MIN_SHARE`); forced, commentary, signs-and-songs and picture (PGS) tracks never count. Translations stay; those the local model made from the transcript are noted for the [agent's redo](#agent). Nothing is deleted: `docker exec plexmind /app/maintenance.sh human-first-list` names what would move, and `human-first-restore` puts the transcripts back and leaves them alone from then on. `0` switches it off. | `1` |
| `TRANSCRIPT_REDO_PER_RUN` | Older transcripts made again in one transcription run. A transcript stays as it was made, so one from before a better speech model was switched on keeps the old model's mistakes. `docker exec plexmind /app/maintenance.sh redo-transcripts 2026-12-25` queues PlexMind's own transcripts last written before that day (UTC); `redo-transcripts-list 2026-12-25` only names them. Each run then makes this many again, the worst first, after the videos that have no subtitle and while it has time left. The old transcript is copied to `DATA_DIR/quarantine/transcript-redo` first and stays in the library until the new one is whole; a video whose new transcript does not come out keeps the old one, is tried once more, and is then left as it is, and a new transcript with less than half the old one's text is not taken. `redo-transcripts-status` counts, `redo-transcripts-stop` takes the rest off the queue, `redo-transcripts-restore` puts the old transcripts back and leaves them alone from then on. `0` pauses the queue. | `150` |
| `TRANSCRIPT_REDO_TRANSLATIONS` | What happens to translations made from a transcript that was made again. They stay where they are. `local`: those the local model made are noted for the [agent's redo](#agent), which makes them again from the new transcript. `all`: those the agent or a cloud model made are noted too. Translation leaves a transcript alone while it waits to be made again. | `local` |
| `SUBTITLE_SYNC` | After each transcription run, compare downloaded subtitles with the audio. `fix` shifts or rescales a mistimed subtitle and replaces one made for another cut with a Whisper transcript (originals go to quarantine); `report` only lists them on the Subtitle sync page; `off` skips the check. The setting on the Subtitle sync page overrides this. | `fix` |
| `TRANSLATE_FOREIGN_LINES` | Translate lines spoken in another language inside an English audio track into English (Whisper, same timing). | `1` |
| `WHISPER_STUCK_RETRY` | Whisper can get stuck: it writes a made-up line where a file begins with music, then that line for every stretch after it. When its answer holds the same line three or more times in a row over two minutes or longer, ask once more with Whisper's voice filter and use the second answer if it is less stuck. `0`: the first answer stands. Cohere and Qwen are not asked again. | `1` |
| `WHISPER_CAST_PROMPT` | Start Whisper's prompt with the show's title and cast from Plex, so it spells their names (Porsha, not Portia). Being tested; `scripts/subtitle_review.py review` checks a transcript's names with the LLM and reports what it would change. | `0` |
| `REVIEW_VERIFY` | `subtitle_review.py review` asks the LLM a second time about each edit its checks keep, and only suggests the ones it doubts. Off: in a 6-episode trial it mostly doubted correct names (Helena → Helaena, Damon → Daemon). | `0` |
| `SUBTITLE_SYNC_MAX_PER_RUN` | Subtitles checked per transcription run, about 15 s of GPU time each. | `200` |
| (no setting) | **Subtitle re-time.** The Subtitle sync page's Re-time buttons queue a video for the `retime` job, which listens to the whole video with Whisper and moves each subtitle beside it to where its lines are spoken (a shift, another frame rate, or another edit). A subtitle in a language the video has no audio for is lined up with one of those by the timing of its lines, and left alone when too few lines start together to be sure. It needs a Whisper service that returns word timestamps (`word_timestamps=true`), uses `WHISPER_API_URL` and `WHISPER_CONTAINER_NAME` like transcription, and copies each original to `DATA_DIR/quarantine/retime-backups` first. It never runs on its own. | |
| `THROTTLE_GPU_TEMP` / `THROTTLE_CPU_TEMP` / `THROTTLE_NVME_TEMP` / `THROTTLE_DISK_TEMP` / `THROTTLE_RAM_PCT` | Jobs hold while a sensor is at its limit (degrees C, or percent of memory used). Blank turns that sensor off; a sensor that can't be read is skipped. Translation checks between batches, recommendations between users, maintenance between phases, and transcription between files and upload chunks, so a Whisper upload in progress finishes first. Hard drive temperatures need `UNRAID_EMHTTP_DIR=/var/local/emhttp`. | blank |
| `THROTTLE_RESUME_MARGIN` / `THROTTLE_CHECK_SECONDS` | Jobs resume once every enabled sensor is this far below its limit; sensors are read at most this often. | `5` / `30` |
| `LLAMA_ON_DEMAND` | Start llama.cpp when needed and stop it when idle. | `0` |
| `LLAMA_IDLE_STOP_MINUTES` | Idle minutes before an on-demand llama.cpp is stopped. | `15` |
| `LLAMA_STARTUP_TIMEOUT_SECONDS` | How long to wait for an on-demand llama.cpp to load its model. | `180` |
| `LLAMA_CPP_PARALLEL` | llama.cpp request slots (`--parallel`). | `1` |
| `GPU_PROBE_CONTAINERS` | Containers the GPU-busy check runs `nvidia-smi` in, in order. | `llama-cpp` |
| `PLEXMIND_GPU_PROBE_CONTAINERS` | Extra containers the broker may run the fixed GPU probe in. | blank |
| `PGS_CLEANUP_ALLOW_UNKNOWN` | Let PGS cleanup act on image subtitles with no language tag. | `0` |
| `PGS_CLEANUP_ALLOW_GENERATED` | `1` lets PlexMind's own Whisper or LLM subtitles replace authored image subtitles in PGS cleanup; by default only other text subtitles (with at least 20 cues, or any forced track) replace them. | `0` |
| `OMDB_NOT_FOUND_TTL_SECONDS` | How long an OMDb "not found" is cached. Errors and rate limits are never cached. | `604800` (7 days) |
| `TARGET_LANGUAGES` | Comma-separated subtitle translation targets. | `zh,es-MX` |
| `CHINESE_SCRIPT` | `traditional` or `simplified`: the characters Chinese (`zh`) subtitles are written in. The switch on the Translate page wins. See [Chinese: Traditional or Simplified](#chinese-traditional-or-simplified). | blank (translations into `zh` are Traditional) |
| `CANTONESE_AUDIO` | With the [speech router](#speech-router): Cantonese speech is written down as Cantonese (`Title.yue.srt`), and translation then puts it into written Chinese (`Title.zh.srt`) while Chinese is a translation language. `0`: Cantonese is transcribed as Chinese, as before. See [Cantonese](#cantonese). | `1` |
| `FOREIGN_INTO` | The language a film or show in another language gets a subtitle in, made from PlexMind's transcript of it; the translation languages are made from that transcript too. `off`: such videos stay as transcribed. The choice on the Translate page wins. See [Videos in another language](#videos-in-another-language). | `en` |
| `MAX_RECOMMENDATIONS` | Picks per user. | `10` |
| `CANDIDATE_POOL_SIZE` | Prefiltered candidate count before LLM. | `40` |
| `MIN_HISTORY_ITEMS` | Minimum watch history before batch generation. | `3` |
| `REC_REFRESH_DAYS` | A user's picks are kept while they are newer than this and untouched; older ones are replaced even if none were watched. A mid-month refresh no longer delays the next monthly one. | `14` |
| `SUPPRESSION_DAYS` | Days before a shown recommendation can return. | `60` |
| `GPU_THRESHOLD_PCT` | Pause batch work at or above this GPU utilization. | `30` |
| `GPU_BACKOFF_MINUTES` | Wait time before checking a busy GPU again. | `30` |
| `GPU_BUSY_SAMPLES` | Consecutive GPU readings that must all be at or above the threshold before work backs off. | `3` |
| `GPU_SAMPLE_INTERVAL_SECONDS` | Seconds between those readings. | `5` |
| `SCRIPT_START_RATE_LIMIT` | Rate limit for script Start buttons. | `60/hour` |
| `WHISPER_CONTAINER_NAME` | Exact dedicated Whisper container to manage. | `whisper-asr-webservice` in Compose |
| `ASR_ROUTER` | `1` sends everything PlexMind asks of Whisper (transcription, the sync check, re-time) to the optional [speech router](#speech-router), which picks the speech model by the language of the audio. | `0` |
| `ASR_CONTAINER_NAME` / `ASR_ROUTER_URL` | The router's container, which jobs then start and stop in place of Whisper's, and its `/asr` address. Set the address when the two containers are not on one Docker network. | `plexmind-asr` / `http://<container>:9000/asr` |
| `LISTEN_FIRST_BATCH` | Transcription takes this many waiting videos together: it first checks the language of every audio track that has no language tag, then transcribes the batch one speech model at a time. With the speech router that is a model swap or two for the batch in place of two for every untagged video. `1` takes one video at a time. | `25` with `ASR_ROUTER=1`, otherwise `1` |
| `LLAMA_CPP_CONTAINER_NAME` | Exact llama.cpp container identity when lifecycle management is enabled. | `llama-cpp` |
| `MANAGE_LLAMA_CPP_CONTAINER` | Manage llama.cpp per translation job. Keep `0` for the shared recommendation service. | `0` |
| `START_SIDECAR_CONTAINERS` | Start AI sidecars before script jobs. | `1` |
| `STOP_SIDECAR_CONTAINERS` | Stop AI sidecars when script jobs exit. | `1` |
| `ALLOW_EMPTY_MEDIA_ROOTS` | Permit intentionally empty media roots. Leave disabled in production. | `0` |
| `LOG_RETENTION_DAYS` | Retain dated script logs under `/app/data/logs`. | `7` |
| `MAX_RUNTIME_MINUTES` | Optional per-run cap for scripts. `0` means no cap. | `0` |
| `TRANSCRIBE_START_HOUR` / `TRANSCRIBE_END_HOUR` | Window in which PlexMind starts transcription. A running translation on the local model is paused for it and resumes afterwards; one on the agent or a cloud API keeps running beside it. | `5` / `12` |
| `TRANSLATE_START_HOUR` / `TRANSLATE_END_HOUR` | Window in which PlexMind starts translation. A run keeps going through the backlog after the window closes (set `MAX_RUNTIME_MINUTES` to cap it). On the local model it pauses for transcription and the monthly recommendation batch. | `23` / `3` |
| `SIDE_BY_SIDE_JOBS` | Transcription runs at the same time as a translation that needs no GPU (one sent to the agent or a cloud API). `0`: one job at a time. See [Transcription beside translation](#transcription-beside-translation). | `1` |
| `MONTHLY_RETRY_HOURS` / `MONTHLY_RETRY_LIMIT` | A monthly recommendation batch that was skipped or failed is retried hourly, up to this many times within this many hours. | `72` / `12` |
| `TZ` | Timezone used by the PlexMind script scheduler and logs. Unraid sets it to the server's timezone. | `UTC` |

The dashboard's **Throttle** page sets the `THROTTLE_*` limits too; once saved there they replace the ones here, and running jobs pick them up.

## Videos in another language

A film or show that is not in English is transcribed in the language spoken: a Japanese episode gets `Title.ja.srt`. The translation job then makes subtitles from that transcript.

- **One in the language you choose for such videos.** English until you change it: **Translate → Videos in another language**, or `FOREIGN_INTO`. **Off** leaves these videos as transcribed.
- **One in each translation language.** Each is made straight from the transcript, not from the English one.
- **Any language.** It covers every transcript PlexMind makes of speech that is not English. A language that is the transcript's own is left out: a Chinese film gets no second Chinese subtitle.
- **What is left alone.** A video that already has a subtitle in a language, beside it, inside the file or listed by Plex, gets none in that language. A subtitle in another language that people made is never taken for a transcript: only the ones transcription made count, and it notes each as it makes it.
- **An older English "transcript" of such a video.** Earlier versions asked for English whatever was spoken. When a transcript is made again (`maintenance.sh redo-transcripts`) and the speech turns out to be in another language, the old English file gives way: the translation of the new transcript takes its place once it is ready, and the old file is kept under `quarantine/translation-redo/`. The translations made from the old file are made again from the transcript by the [agent's redo](#agent), when that is switched on.
- **Cantonese.** Chinese for a Cantonese video is the [written-Chinese step](#cantonese) below. Its English and other languages are made from the Cantonese transcript like any other.
- **Transcripts made before this release** are not noted. To have one picked up:

  ```bash
  docker exec plexmind python3 /app/foreign_transcript.py note "/media/tv/Show/Season 01/Show - S01E01.ja.srt"
  # an English file PlexMind made of the same speech, to be replaced:
  docker exec plexmind python3 /app/foreign_transcript.py gives-way "/media/tv/Show/Season 01/Show - S01E01.en.srt"
  # what is noted:
  docker exec plexmind python3 /app/foreign_transcript.py show
  ```

## Cantonese

Cantonese is spoken with words of its own (`嘅`, `唔`, `喺`, `佢`), and Chinese subtitles are not written that way: a Cantonese film's Chinese subtitle is standard written Chinese, which a Mandarin reader reads too. So Cantonese audio takes two steps.

1. **Transcription** asks the speech model for Cantonese and saves what was said as `Title.yue.srt`.
2. **Translation** rewrites that file as written Chinese, `Title.zh.srt`: one line for each line, with the same timing, in the [characters you chose](#chinese-traditional-or-simplified). The local model, a cloud AI or the agent does it, whichever translation is set to.

- **Needs.** The [speech router](#speech-router) with Cantonese on a model that knows it apart from Mandarin (Qwen by default), from an image built with this release or later. Without the router, or with `ASR_ROUTES=default,yue=whisper`, or with `CANTONESE_AUDIO=0`, Cantonese is transcribed as Chinese as before. Step 2 needs `zh` among the translation languages; without it you get the Cantonese transcript only.
- **How PlexMind knows it is Cantonese.** In this order:
  - The audio track's language tag: `yue`.
  - The track's title, for a track tagged Chinese or not tagged. A Matroska file can only tag a track `chi`, so the title is where a release says which: `Cantonese`, `粵語`, `廣東話` (and `Mandarin`, `國語`, `普通話` for the other). A title that names both says nothing.
  - What an earlier run heard.
  - Otherwise it listens: five 30-second samples go to the model Chinese is routed to, which names the language of each. Cantonese when more than half of the answers say so, and at least two do. The answer is kept, so each video is listened to once.
- **Which subtitle the Chinese comes from.** From the Cantonese transcript when there is one, not from an English subtitle of the same video. Other languages still come from the English subtitle; a Cantonese transcript is not translated into anything else.
- **Left alone.** A video with an English subtitle inside gets no transcript, in any language. A video with a Chinese or a Cantonese subtitle beside it counts as transcribed, so transcripts made before this are not made again. A video with a Chinese subtitle inside it gets no `Title.zh.srt`.
- **In Plex** the video then has two subtitles: the Cantonese transcript and the written Chinese one.
- **Checks.** A rewritten line must still be Chinese, and is looked at again when it is far longer or shorter than the line it came from. A line that needs no change comes back as it was: much of Cantonese is written the same.
- **Tried on.** One recording, an article read aloud in Cantonese for 11.6 minutes, as a video with untagged audio: Qwen named Cantonese in 5 of 5 samples, the transcript came out as 252 lines, and the agent rewrote all 252 without losing or moving one. Of 32 videos whose audio is tagged or was heard as Chinese, none came out Cantonese. Cantonese film dialogue has not been tried, nor how Plex labels a `.yue.srt` file. The figures are in the [changelog](../CHANGELOG.md).

## Chinese: Traditional or Simplified

The language code `zh` does not say which characters a subtitle is written in, so PlexMind lets you choose.

- **Where.** Translate > Translation Settings > **Chinese characters**: Traditional or Simplified. The switch is shown only while `zh` is one of the translation languages. `CHINESE_SCRIPT=traditional` or `simplified` sets the same thing for the server; the switch wins.
- **Default.** Traditional, as translations into `zh` have always been.
- **Translations into `zh`.** The model is asked for the chosen characters (the local model, a cloud AI and the agent alike), and the finished file is then put into them throughout. A model asked for one kind still writes some of the other.
- **Chinese speech PlexMind transcribes.** Speech models write Simplified characters whatever they are asked, so the transcript is converted. This happens while `zh` is a translation language, or when `CHINESE_SCRIPT` is set; otherwise a transcript is left as the model wrote it.
- **Left alone.** Subtitles already in the library, whether downloaded or made by PlexMind earlier. Timing, tags and lines in other languages. A code that names its own characters keeps them: `zh-TW`, `zh-HK` and `zh-Hant` are Traditional; `zh-CN`, `zh-SG` and `zh-Hans` are Simplified.
- **How.** Character by character, with OpenCC's dictionaries, Traditional in the forms Taiwan uses (`裡`, `為`, `著`, `臺`). Words are not swapped for regional ones (`软件` becomes `軟件`, not `軟體`), so a line keeps its length. A line is converted when it holds a character only the other script uses; a line with none follows the rest of the file. So in a file that is already right, a name written with a character both scripts share (`于`, `里`, `后`) is not guessed at.
- **How good.** Several Simplified characters stand for two or more Traditional ones, and a dictionary can only choose by the words around them. Tried on 350,000 lines of Traditional subtitles people wrote, put into Simplified and back: about 1 line in 100 came back with a character written differently. About half of those are another accepted spelling (`計畫`/`計劃`, `台`/`臺`, `了解`/`瞭解`); the rest are slips, mostly in names (`里`, `托`) and in pairs such as `只`/`隻`, `准`/`準`, `乾`/`幹`. A translation is asked for in the right characters to begin with, so only its stray lines are converted; a transcript is converted whole.

## Cloud AI

Everything runs on this server unless you switch a job to a cloud AI. **Settings > Cloud AI** on the dashboard takes the provider's API address, its key and the model, and has a Local/Cloud switch for each job:

| Job | On Cloud | What is sent to the provider |
|---|---|---|
| Recommendations | Needs no GPU and waits for none. | Titles that user watched, their likes, dislikes and notes on earlier picks, and the unwatched library titles to choose from, with genres and ratings. No account names. |
| Subtitle translation | Takes no GPU lock and does not start llama.cpp, so a recommendation batch on llama.cpp can run beside it. It still does not run beside transcription or maintenance. | The subtitle lines, and what Plex says about the film or episode: title, plot summary, genres and character names. |

Transcription is listed on the card too, as Local only. It always runs on this server, as do subtitle re-time and the Model Trial: they need the audio and Whisper's timing of every line, and a cloud LLM or the agent works on text.

Below the switches the card has one box for each service a job can go to, and each box says which jobs are set to it: **Cloud**, a provider's API that you pay per use with your own key, and **Agent** (next section), Google's Antigravity on your own plan, with no API key.

- Any provider with an OpenAI-compatible chat API works: the address is its base URL, usually ending in `/v1`.
- The key is kept in `data/llm_cloud.json`, readable by PlexMind only, and is never shown again; the page shows its last four characters. Leave the key field empty to keep it.
- A key belongs to the address it was entered for. Changing the address to another host asks for that host's key.
- **Test the address and key** asks the provider whether the address, key and model work, without saving.
- A change needs no restart: recommendations follow at the next request or batch, translation at its next run. A job that is running finishes where it started.
- `LLM_API_KEY`, `LLM_API_URL` and `LLM_MODEL` do the same from `.env`; a value saved on the dashboard wins. With only the variables set, recommendations go to the cloud API and translation stays local.
- When the provider rejects the key, has no credit left or keeps answering with a rate limit, a translation run stops and says so in its log; the files it had not finished are not marked failed.

## Agent

Subtitle translation has a third choice beside Local and Cloud: **Agent**. PlexMind then hands each subtitle file, whole, to Google's Antigravity CLI (`agy`), which translates it on your own Antigravity plan. No API key is involved. The CLI runs in a small companion container, signed in with your Google account; PlexMind never sees that sign-in.

It suits new episodes as they arrive. It does not suit a backlog: in a trial, one half-hour episode in one language took about four minutes and about 2.6% of the plan's 5-hour allowance (0.65% of the weekly one). That is your allowance for your own Antigravity work too.

Set it up once:

1. Start the companion. With Compose: `docker compose --profile agent up -d agent`. On Unraid or plain Docker:

   ```bash
   docker run -d --name plexmind-agent --restart unless-stopped \
     --cap-drop ALL --cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add KILL --cap-add SETGID --cap-add SETUID \
     --security-opt no-new-privileges:true \
     -e PUID=99 -e PGID=100 \
     -v /mnt/user/appdata/plexmind-suite/data/agent:/work \
     -v plexmind-agent-home:/home/agent \
     ghcr.io/finechainesium/plexmind:agent
   ```

   `/work` is the `agent` folder inside PlexMind's data folder; it is the only thing the two containers share. At first start the companion fetches the CLI from Google with Google's own installer (about 130 MB), into its home volume.
2. Sign in, yourself: `docker exec -it plexmind-agent agy login --no-browser`, and follow what it prints. The sign-in stays in the companion's home volume.
3. On the dashboard, **Settings > Cloud AI** now shows an **Agent** box and a third side on the Subtitle translation switch. Pick Agent, choose a model if you want one other than the CLI's default, and save.

How it behaves:

- One file is one task. PlexMind writes the cues and the instructions into `data/agent/tasks/`, the CLI writes its translation there, and PlexMind checks every line as it checks its own model's: a line that fails keeps its source text, and a file with too many of those fails (`TRANSLATION_MAX_FALLBACK_PCT`).
- What is sent to Google: the subtitle lines, and what Plex says about the film or episode (title, plot summary, genres, character names).
- Like Cloud, an Agent run takes no GPU lock and does not start llama.cpp.
- **Allowance to keep free** (25% unless changed): while less than that share of the 5-hour or weekly allowance is left, the companion takes no task and the translation run stops, without marking files failed. The same happens when the CLI is signed out or the companion is not running. Nothing falls back to llama.cpp on its own; switch translation back to Local for that.
- **Redo translations the local model made** (off unless chosen): see [below](#redoing-older-translations).
- One task at a time, with a pause after each (`AGENT_TASK_PAUSE_SECONDS`, 30). Paid credits beyond the plan stay off (`useG1Credits` is written as `false` in the CLI's settings at first start; after that the settings file is yours).
- The CLI runs with a fixed command and prompt. Its settings deny shell commands and anything in its own home folder, and allow file reads and writes under `/work` only. The companion gets no Docker socket, no media folders and none of PlexMind's other data.
- Recommendations cannot go to the agent: they are many small requests, which is not what the CLI is for.

Google's terms for Antigravity apply to your use of it. They allow running the unmodified CLI in headless mode from your own scripts on your own plan, which is what the companion does; they forbid using the plan's sign-in in other software, sharing a plan, and using the CLI as a general model proxy. PlexMind keeps to that: it never reads or forwards the sign-in, and only hands the CLI whole-file tasks. Check the current terms yourself before relying on this: [terms](https://antigravity.google/terms), [FAQ](https://antigravity.google/docs/faq).

Companion settings (environment of the `plexmind-agent` container): `PUID`/`PGID` (the user it runs as; 1000/1000), `AGENT_TASK_PAUSE_SECONDS` (30), `AGENT_RESERVE_PCT` (25, used when PlexMind names none), `AGENT_TASK_MAX_AGE_HOURS` (6), `AGENT_INSTALL_CLI` (1; 0 never fetches the CLI). On PlexMind's side, `AGENT_TASK_TIMEOUT_MINUTES` (30) is how long one file may take.

#### Redoing older translations

A translation run only adds what is missing, so the translations the local model made before you switched to the agent stay as they are. **Redo translations the local model made**, in the Agent box, has the agent make them again:

- **For what people watch next**: the next five episodes after the last one each viewer watched, in shows watched in the last 45 days. This is the first group of the translation queue, and it moves as people watch.
- **For the whole library, most wanted first**: the same, then everything else in queue order. At a few percent of the 5-hour allowance per episode this takes a long time on a large library.

How it behaves:

- It runs at the end of each translation run, after everything new, and only while translation is set to Agent.
- Only translations PlexMind made are replaced. It tells them by their timing: a PlexMind translation has its source's cues with the same start times (the source may have lost cues to a later clean-up). A subtitle people made or timed never matches, and is left alone.
- A translation whose source file was replaced afterwards (transcribed again, or swapped for a downloaded subtitle) no longer matches either. One the local model made from this version on is still known: `data/translation_made.jsonl` notes it with the file's size and time, and it is made again as long as nothing else has written the file. An older one is left alone, because nothing shows who made it. To have it made again, say that it is PlexMind's own:

  ```bash
  docker exec plexmind python3 /app/translation_redo.py again "/media/tv/Show/Season 01/Episode.zh.srt"
  ```

  The next redo that covers the episode replaces it like any other, keeping a copy. Several files can be named at once.
- Only the file PlexMind writes is looked at, `Title.<language>.srt`. Flagged files such as `Title.zh.hi.srt` and other spellings of a language are not touched.
- The translation that was there is copied to `data/quarantine/translation-redo/<date>/` before it is replaced, and `kept.log` in that folder lists where each one came from. Nothing is deleted; clear the folder yourself when you are sure.
- `data/translation_made.jsonl` notes what made each translation since 1.0.17 (local, cloud or agent). A translation the agent or a cloud model made is not made again.
- New episodes come first. The redo pauses while less than the share kept free plus `AGENT_REDO_MARGIN_PCT` (20 points) of the 5-hour or weekly allowance is left: with 25% kept free, it works down to 45% and leaves the rest for new episodes and for you. Set the margin in PlexMind's environment.
- A redo that fails leaves the translation that is there. It is tried again after `FAILED_RETRY_HOURS`, and its marker is kept under `data/translation_redo/`, not in the library.
- Without Plex, "what people watch next" is not known and nothing is redone; the whole-library choice then works in name order.

## Transcription beside translation

Transcription needs the GPU. A translation sent to the [agent](#agent) or a [cloud API](#cloud-ai) does not, so the two run at the same time. Nothing needs setting up.

- Transcription starts in its window while such a translation runs, and no longer pauses it. Such a translation starts while transcription has the GPU busy.
- One job works on a video at a time. The job that finds a video taken writes a `BUSY` line to its log and takes the video on a later run. Nothing is marked failed.
- A translation on the local model takes turns with transcription as before, since both need the GPU: transcription pauses it, and it resumes afterwards.
- Watermark, maintenance and re-time still have the library to themselves. The weekly maintenance pauses a translation as before, and waits while transcription runs.
- A translation that runs for hours is no longer started again each morning, so it looks at the library again itself, every hour (`QUEUE_REFRESH_MINUTES`, 60, in PlexMind's environment). An episode transcribed meanwhile, or a new one with a subtitle of its own, is then translated in its order.
- The agent still translates one file at a time. This adds no second translation.

`SIDE_BY_SIDE_JOBS=0` in PlexMind's environment goes back to one job at a time.

## Speech router

Transcription runs on Whisper. The speech router is an optional container that takes Whisper's place and picks the speech model by the language of the audio. It is a first version: off unless you switch it on, and tested on one server (an RTX 3060 with 12 GB).

| Audio | Goes to | Why |
|---|---|---|
| English | Cohere Transcribe 2 | Closer to subtitles people made: on 12 English titles, 11.6% of its words differed from theirs against 15.4% for Whisper turbo, and it was the closer of the two on 10 of the 12. It is also several times faster. |
| Japanese | Cohere Transcribe 2 | One 24-minute episode, set against the 246 lines of the subtitle people made for it: Cohere had a line starting within half a second of 87% of them and none for 8; Whisper turbo (with its voice filter, without which it got stuck on one line) 52% and 34. In a sample of 26 lines where the two differed, read against the English subtitle, Cohere's text was right on 23 and Whisper's on 18. |
| Arabic, Dutch, French, German, Greek, Italian, Korean, Polish, Portuguese, Spanish, Vietnamese | Cohere Transcribe 2 | Not measured here. Cohere's published error rate is lower than Whisper turbo's in each of them: see [the table](ACCURACY.md#with-the-speech-router). |
| Chinese | Qwen3-ASR 1.7B, with its aligner for the timing | On 5 episodes of a Chinese drama, 12.3% of its characters were wrong against 22.9% for Whisper turbo. |
| Cantonese | Qwen3-ASR 1.7B | Not measured here. Qwen's published error rate on Cantonese is less than half of Whisper's. It is written down as Cantonese and then put into written Chinese: see [Cantonese](#cantonese). |
| Any other language, speech translated into English, and naming the language of an untagged track | Whisper | As before: the same engine (faster-whisper), model and settings as the Whisper service's defaults, so these come out as they did. |

Nothing is chosen per file by hand. PlexMind already knows the language before it transcribes (from the audio track's tag, or by having Whisper listen to five samples when there is none) and sends it with every request; the router picks from that. If fewer than half of those samples get an answer, the video is left for a later run rather than taken for English, and the run ends "completed with errors". The sync check and re-time use the same address, so they follow the same table. Whisper's answer for an untagged track is taken as far as "Chinese"; whether that is Mandarin or Cantonese is asked of Qwen ([Cantonese](#cantonese)).

What to know before switching it on:

- **GPU memory.** Cohere needs about 5.5 GB, Whisper 4 GB and Qwen 8.4 GB. Each model is loaded when first needed and unloaded after ten idle minutes. Cohere and Whisper fit a 12 GB card together; Qwen takes it alone, so the router swaps models when Chinese follows another language: 7 to 12 seconds each time. After every request a model gives back the working memory it no longer needs, so it does not sit on memory the next model needs. Before a model is started beside another, the router asks the card how much is free (other programs, a Plex transcode for one, use it too) and stops the other when that is not enough; a model that still cannot start gets the card to itself and one more try, and the log says why. To keep that rare, transcription takes waiting videos 25 at a time (`LISTEN_FIRST_BATCH`): Whisper first names the language of every audio track that has no tag, then the batch is transcribed one model at a time, Qwen last. Below 12 GB, route Chinese back to Whisper (`ASR_ROUTES=default,zh=whisper,yue=whisper`).
- **Disk.** The image is about 9 GB (PyTorch and the CUDA libraries); the three models are about 10 GB.
- **Names.** Cohere takes no prompt, so the name hints PlexMind gives Whisper (`WHISPER_CAST_PROMPT`) do nothing for English files while the router is on.
- **Songs.** Cohere writes the words of songs. In the Japanese test episode that was 49 lines for the opening and ending songs, where the subtitle people made has none.
- **Speed.** Cohere is several times faster than Whisper turbo (a 22-minute episode in 20 seconds against 76). Qwen is somewhat slower (a 47-minute episode in under 4 minutes against 3).
- **Timing of Chinese lines.** Qwen's text is better than Whisper's; its line ends are its weaker side. About one in five was more than half a second off in our tests. The aligner sometimes stretches one word over the silence next to it; the router shortens such a word before it cuts the lines. It also now and then leaves the first or last character of a sentence in the middle of a pause, where it would show as a line of one character while nobody speaks. A line of one to three characters that stands at least 1.5 seconds from the lines on both sides, with no voice heard at its moment, goes back to the sentence the punctuation says it belongs to; a lone sound ("mm", "ah") with no voice at its moment is left out. A lone word that is a sentence or a clause of its own stays where it is, and so does one close to other speech: the voice detector misses some short, quiet words that were really said. In our test episode this took the lines of one to three characters that the human subtitle has nothing near from 37 to 10.
- **A stretch with no lines.** A model now and then passes over a stretch of talk. A voice detector (on the CPU) checks every stretch of 30 seconds or more that got no line, and where it hears speech the router listens once more with the same model.
- **Chinese characters.** Every one of these models writes Simplified characters. PlexMind then puts the transcript into the characters you chose, as it does after Whisper: see [Chinese: Traditional or Simplified](#chinese-traditional-or-simplified).
- Cohere and Qwen return words with times, not subtitle lines. The router cuts the lines: at sentence ends, at pauses, and before a line grows too long. PlexMind's own clean-up and line formatting then run as they do after Whisper, with one difference: lines in a script written without spaces (Chinese, Japanese, Thai) stay as the speech model cut them, where lines in other scripts are rebuilt one sentence each.
- A model can fall into a loop and write one mark hundreds of times. The router leaves a run of ten or more marks out of the text, and PlexMind does the same with any transcript.
- If a model's folder is missing or a model cannot start, Whisper answers instead and the router's log says so.
- The router downloads nothing. It runs as an ordinary user with no capabilities, reads its models read-only, and gets no Docker socket, no media and none of PlexMind's data: PlexMind sends it the audio.

Set it up:

1. Download the models into one folder (any machine with Python; `pip install -U huggingface_hub` brings the `hf` command). If Hugging Face asks you to accept a model's terms, do that on the model's page first, and read each model's licence there.

   ```bash
   hf download CohereLabs/cohere-transcribe-2.0 --local-dir /mnt/user/appdata/asr-models/cohere-transcribe-2.0
   hf download Qwen/Qwen3-ASR-1.7B --local-dir /mnt/user/appdata/asr-models/Qwen3-ASR-1.7B
   hf download Qwen/Qwen3-ForcedAligner-0.6B --local-dir /mnt/user/appdata/asr-models/Qwen3-ForcedAligner-0.6B
   ```

   Whisper's model is the one your Whisper service already downloaded: the router reads the same cache folder (`WHISPER_CACHE_DIR`), where the service's default engine, faster-whisper, keeps it in a folder named `models--mobiuslabsgmbh--faster-whisper-large-v3-turbo` (for `turbo`). If your cache holds only a `.pt` file from the older engine, fetch that folder with `hf download mobiuslabsgmbh/faster-whisper-large-v3-turbo --cache-dir <the cache folder>`.
2. Build the image and create the container. PlexMind starts it for a job and stops it afterwards, as it does Whisper. With Compose, set `ASR_MODELS_DIR` in `.env` to the folder from step 1, then:

   ```bash
   docker compose --profile asr build asr
   docker compose --profile asr create asr
   ```

   On Unraid or plain Docker, from a copy of this repository:

   ```bash
   docker build -f Dockerfile.asr -t plexmind-asr .
   docker create --name plexmind-asr --gpus all --memory 14g \
     --network <the Docker network PlexMind is on> \
     --cap-drop ALL --security-opt no-new-privileges:true \
     -v /mnt/user/appdata/asr-models:/models:ro \
     -v /mnt/user/appdata/whisper-asr-webservice/cache:/whisper-cache:ro \
     plexmind-asr
   ```

   Where PlexMind reaches its other containers by the server's address and a port, give the router one too (`-p 9002:9000` in place of `--network`) and set `ASR_ROUTER_URL=http://<server-ip>:9002/asr` in step 3. Like Whisper, the router has no key of its own: keep that port on your LAN.
3. Set `ASR_ROUTER=1` for PlexMind (`.env` with Compose, a variable on the container on Unraid) and recreate the PlexMind container. If you set `PLEXMIND_ALLOWED_CONTAINERS` yourself, the router's name is added to it.

The dashboard then shows the router in Whisper's place: the speech tile reads **Speech router** and names the model each language goes to, and **Transcribe > Transcription Settings** lists them, with the Whisper model the router uses for everything else.

To go back, set `ASR_ROUTER=0` and recreate PlexMind. The Whisper container and its settings are never changed.

The router's own settings (environment of the `plexmind-asr` container):

| Setting | Default | What it does |
|---|---|---|
| `ASR_ROUTES` | `zh` and `yue` to `qwen`; `ar de el en es fr it ja ko nl pl pt vi` to `cohere` | Which language goes to which model, as `language=model` pairs (`en=cohere,zh=qwen`). A language not named goes to Whisper. What you set takes the place of the whole table; begin with `default` to change single languages of it: `default,zh=whisper` sends Chinese back to Whisper. Cohere can be given `ar de el en es fr it ja ko nl pl pt vi zh`; Qwen `zh en yue fr de it ja ko pt ru es`. English and Japanese on Cohere and Chinese on Qwen were measured on real videos; the others follow published figures. |
| `ASR_GPU_BUDGET_GB` | the card's memory less 1 GB | How much GPU memory the models may hold together. Lower it when something else shares the card. |
| `ASR_IDLE_SECONDS` | `600` | Unload a model that has not been used for this long. `0` keeps them loaded. |
| `ASR_GAP_RETRY_SECONDS` | `30` | Listen again to a stretch this long that has speech and no line. `0` turns that off. |
| `ASR_QWEN_BATCH` | `2` | Qwen's batch size. 2 keeps it inside 12 GB; larger is faster on a larger card. |
| `ASR_WHISPER_MODEL` | `turbo` | The Whisper model, as in the Whisper service. Compose passes `WHISPER_MODEL`. |

Every answer carries an `Asr-Engine` header naming the model that made it, and the router's log (`docker logs plexmind-asr`) has one line per request: the model, the language, the length of the audio, how long it took, the GPU memory in use and, where it is not zero, how much working memory the model kept afterwards.

## Every setting, with its default

```
# --- OPTIONAL: API KEYS ---

# TMDB API key — enriches recommendations with ratings/metadata
# Get one free at https://www.themoviedb.org/settings/api
TMDB_API_KEY=

# OMDB API key — adds IMDB/Rotten Tomatoes/Metascore data
# Get one free (1k/day) at https://www.omdbapi.com/apikey.aspx
OMDB_API_KEY=

# TVDB API key — TV show metadata (status, network, etc.)
# Free tier has limited data; leave blank to skip
TVDB_API_KEY=

# --- MEDIA PATHS ---

# Paths to your movie and TV library on the host machine
MOVIES_HOST_PATH=/path/to/Movies
TV_HOST_PATH=/path/to/TV Shows

# Optional persistent cache paths for bundled sidecars
LLAMA_CPP_MODELS_DIR=./models   # setup.sh uses /mnt/user/appdata/llama-cpp/models on Unraid
# Host port for the bundled llama.cpp service.
LLAMA_CPP_HOST_PORT=11435
# Host address that port listens on. PlexMind reaches llama.cpp over the Docker
# network, and llama.cpp has no API key; set 0.0.0.0 only if a LAN client needs it.
LLAMA_CPP_BIND_ADDRESS=127.0.0.1
WHISPER_CACHE_DIR=./data/whisper-cache
WHISPER_MODEL_CACHE_DIR=/whisper-cache
# Whisper's /tmp scratch space. Blank uses the whisper-tmp Docker volume; set a
# dedicated host directory to keep it elsewhere (not the host's /tmp).
WHISPER_TMP_DIR=
WHISPER_MEM_LIMIT=12g
# Host port for the bundled Whisper service.
WHISPER_HOST_PORT=9001
# Host address that port listens on. PlexMind reaches Whisper over the Docker
# network; set 0.0.0.0 if Bazarr or another LAN client uses it.
WHISPER_BIND_ADDRESS=127.0.0.1

# --- AI MODELS ---

# Default model for recommendations + translation: a GGUF file name in LLAMA_CPP_MODELS_DIR,
# without .gguf. PlexMind is model-agnostic, and the dashboard's Settings page can switch
# to any other GGUF in that folder; the choice there is remembered and overrides this.
LLAMA_CPP_MODEL_ALIAS=gemma-4-12b-it-Q5_K_M
LLAMA_CPP_MAX_TOKENS=768
CHUNK_RETRY_ATTEMPTS=3
CHUNK_RETRY_DELAY_SECONDS=2
FAILED_RETRY_HOURS=24
# Transcription retries a permanently failed video after this many days (0 = never).
TRANSCRIBE_FAILED_RETRY_DAYS=30
# Hours a video's embedded/Plex subtitle languages are cached before they are checked again.
SUBTITLE_INVENTORY_TTL_HOURS=24
# Hold jobs while hot or short of memory. A blank limit turns that sensor off.
# Temperatures in degrees C; RAM in percent used. Example: 80 / 90 / 70 / 50 / 90.
THROTTLE_GPU_TEMP=
THROTTLE_CPU_TEMP=
THROTTLE_NVME_TEMP=
# Needs UNRAID_EMHTTP_DIR=/var/local/emhttp (Unraid only).
THROTTLE_DISK_TEMP=
THROTTLE_RAM_PCT=
# Jobs resume once every enabled sensor is this far below its limit.
THROTTLE_RESUME_MARGIN=5
THROTTLE_CHECK_SECONDS=30
# A cue the model cannot translate keeps its English line; the whole file
# fails only if more than this percentage of its cues fall back.
TRANSLATION_MAX_FALLBACK_PCT=10
# Consecutive subtitle cues sent per llama.cpp request (JSON array, exact item
# count enforced); cues a batch does not deliver are retried one per request.
# 1 = one cue per request. A batch may generate up to N x 256 tokens, which must
# fit in the llama.cpp context (LLAMA_CPP_CTX_SIZE, 8192 in Compose).
TRANSLATION_BATCH_CUES=8

# Whisper model for transcription (tiny, base, small, medium, large, turbo)
WHISPER_MODEL=turbo

# Whisper Docker image (use cpu variant if no GPU)
# Digest-pinned image used for both CUDA and CPU modes.
WHISPER_IMAGE=onerahmet/openai-whisper-asr-webservice@sha256:3deb30cfd3d5614fd3885e6dfbef7dfcf95fe897300ecc703f7f3b3682b717ae

# Whisper device (cuda or cpu)
WHISPER_DEVICE=cuda

# --- RECOMMENDATIONS ---

# How many recommendations per user
MAX_RECOMMENDATIONS=10

# How many pre-filtered candidates to show the LLM
CANDIDATE_POOL_SIZE=40

# Minimum watch history items to generate recommendations
MIN_HISTORY_ITEMS=3
# Replace a user's picks once they are this many days old, even if none were watched
REC_REFRESH_DAYS=14

# Days before a recommendation can reappear
SUPPRESSION_DAYS=60

# Cache TTL in seconds
CACHE_TTL_SECONDS=3600

# GPU load threshold % — batch run pauses above this
GPU_THRESHOLD_PCT=30

# Minutes to wait before re-checking GPU utilization
GPU_BACKOFF_MINUTES=30

# The GPU only counts as busy when this many readings, this many seconds apart,
# are all at or above GPU_THRESHOLD_PCT (ignores momentary spikes, e.g.
# PlexMind's own llama.cpp requests).
GPU_BUSY_SAMPLES=3
GPU_SAMPLE_INTERVAL_SECONDS=5

# Minimum % watched to count as "watched" (0.0–1.0)
MIN_WATCH_PCT=0.70

# --- SCRIPT LIFECYCLE ---

# Container names used by PlexMind-managed script jobs.
# Transcription starts/stops Whisper; translation starts/stops llama.cpp.
WHISPER_CONTAINER_NAME=whisper-asr-webservice
LLAMA_CPP_CONTAINER_NAME=llama-cpp
MANAGE_LLAMA_CPP_CONTAINER=0
# On-demand llama.cpp: start it via the broker when recommendations or
# translation need it, and stop it after this many idle minutes to free VRAM.
LLAMA_ON_DEMAND=0
LLAMA_IDLE_STOP_MINUTES=15
LLAMA_STARTUP_TIMEOUT_SECONDS=180
# llama.cpp request slots; PlexMind sends one request at a time.
LLAMA_CPP_PARALLEL=1
# GPU-busy checks exec nvidia-smi in these containers, in order. With
# LLAMA_ON_DEMAND=1 add an always-running GPU container (e.g. Plex) here and in
# PLEXMIND_GPU_PROBE_CONTAINERS, or scheduled jobs defer while llama.cpp is stopped.
GPU_PROBE_CONTAINERS=llama-cpp
PLEXMIND_GPU_PROBE_CONTAINERS=
START_SIDECAR_CONTAINERS=1
STOP_SIDECAR_CONTAINERS=1
ALLOW_EMPTY_MEDIA_ROOTS=0

# --- SCRIPT LOGS ---

# Keep script logs for this many days under /app/data/logs
LOG_RETENTION_DAYS=7

# Optional per-run cap. Use 0 for no cap, or pass via docker exec/cron.
MAX_RUNTIME_MINUTES=0

# --- TRANSCRIPTION ---

# Extract compressed 16 kHz mono audio before uploading to Whisper.
TRANSCRIBE_AUDIO_EXT=mp3
TRANSCRIBE_AUDIO_CODEC=libmp3lame
TRANSCRIBE_AUDIO_BITRATE=64k
WHISPER_UPLOAD_SPLIT_MB=50
WHISPER_SEGMENT_SECONDS=600
SUBTITLE_MAX_LINE_CHARS=42
SUBTITLE_MAX_LINES=2
SUBTITLE_MAX_CPS=20
SUBTITLE_MIN_CUE_SECONDS=1.0
SUBTITLE_MAX_CUE_SECONDS=7.0
SUBTITLE_MIN_GAP_SECONDS=0.04

# Time window for transcription (24h format, local time)
TRANSCRIBE_START_HOUR=5
TRANSCRIBE_END_HOUR=12

# Comma-separated bilingual VIP titles (auto-detect + translate)
KNOWN_BILINGUAL_TITLES=90 Day Fiancé,Shogun,Shōgun,Squid Game

# Comma-separated English reality titles (skip language profiling)
KNOWN_ENGLISH_REALITY_TITLES=Summer House,Vanderpump Rules

# --- TRANSLATION ---

# Time window for translation (24h format, local time)
TRANSLATE_START_HOUR=23
TRANSLATE_END_HOUR=3
# A skipped or failed monthly recommendation batch is retried hourly.
MONTHLY_RETRY_HOURS=72
MONTHLY_RETRY_LIMIT=12

# Target languages (comma-separated ISO codes)
TARGET_LANGUAGES=zh,es-MX
# Characters for Chinese (zh) subtitles: traditional or simplified. The switch on
# the dashboard's Translate page wins. Blank: translations into zh are Traditional,
# and transcribed Chinese is converted only while zh is a translation language.
CHINESE_SCRIPT=
# With the speech router: Cantonese speech is written down as Cantonese
# (Title.yue.srt) and then put into written Chinese (Title.zh.srt) by translation.
# 0: Cantonese is transcribed as Chinese.
CANTONESE_AUDIO=1
# The language a film or show in another language gets a subtitle in, made from
# PlexMind's transcript of it. off: such videos stay as transcribed. The choice
# on the dashboard's Translate page wins.
FOREIGN_INTO=en

# --- WATERMARK ---

# Set false to disable watermarking on newly generated subtitles.
ENABLE_WATERMARK=true

# Subtitle watermark text (SRT/ASS format), written exactly as given. Keep the
# single quotes so {\an8} reaches the subtitle with one backslash.
WATERMARK_TEXT='{\an8}<i>Brought to you by PlexMind</i>'
WATERMARK_SEARCH=PlexMind

# Final subtitle permissions. Optional UID/GID values change ownership when
# the scripts worker has permission; blank values preserve current ownership.
SUBTITLE_FILE_MODE=0644
SUBTITLE_UID=
SUBTITLE_GID=

# Replaced image subtitles are moved to DATA_DIR/quarantine/pgs; forced/SDH
# tracks only count as replaced by an SRT of the same kind.
# Unknown-language PGS tracks are preserved unless explicitly opted in.
PGS_CLEANUP_ALLOW_UNKNOWN=0
# 1 lets PlexMind's own Whisper/LLM subtitles replace (quarantine) authored image subtitles.
PGS_CLEANUP_ALLOW_GENERATED=0

# Start button rate limit for GUI-owned script jobs. Raise on trusted LANs if needed.
SCRIPT_START_RATE_LIMIT=60/hour

# Allowed CORS origins (comma-separated). Leave blank to disable cross-origin requests.
# Example for LAN access: http://192.168.1.10:8000,http://localhost:8000
CORS_ORIGINS=

# Set 1 when the dashboard is only reached over HTTPS (reverse proxy) to mark
# the session cookie Secure. Browsers will not send a Secure cookie over plain
# http://, so keep 0 for direct LAN access.
PLEXMIND_SECURE_COOKIE=0

# Set to true to disable the web dashboard (API-only mode)
PLEXMIND_NO_GUI=false

# --- GENERAL ---

# Timezone
TZ=UTC
```
