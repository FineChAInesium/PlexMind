# PlexMind

**Your Plex server, with a brain. On your own GPU.**

[![Live demo](https://img.shields.io/badge/demo-try_it-blue?style=for-the-badge)](https://finechainesium.github.io/PlexMind/)
[![Unraid](https://img.shields.io/badge/Unraid-template-orange?style=for-the-badge)](templates/PlexMind.xml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green?style=for-the-badge)](LICENSE)

- 🎯 **Picks people actually want.** Each user gets movies and shows matched to *everything* they watch, not just their last title, explained in one line, and delivered straight into Plex.
- 🎙️ **Subtitles for everything.** Whisper writes subtitles for videos that have none.
- 🌍 **In your languages.** A local model translates subtitles, slang and all, checked line by line.
- ⏱️ **In step with the picture.** A downloaded subtitle that runs early, late or was made for another cut is put back in step by listening to the audio.
- 🧹 **A tidy library.** Duplicate and replaced subtitles are quarantined, never deleted.
- ☁️ **A cloud AI, only if you want one.** Recommendations and translation each have a Local/Cloud switch. Both start on Local.
- 🤝 **Or an agent on a plan you already have.** Subtitle translation can be handed, one whole file at a time, to Google's Antigravity CLI on your own Antigravity plan.
- 👂 **A speech model picked by language, if you want one.** An optional speech router sends English audio to Cohere Transcribe 2 and Chinese audio to Qwen3-ASR, and keeps Whisper for everything else. Still on your own GPU.

No cloud, no subscription, nothing leaves your server, unless you switch a job to a cloud AI or the agent yourself.

![Dashboard](docs/images/dashboard.png)

## Install

### Unraid

1. Add the template: `https://raw.githubusercontent.com/FineChAInesium/PlexMind/main/templates/PlexMind.xml`
2. Set your Movies and TV folders, and where your llama.cpp and Whisper containers are.
3. Open `http://[unraid-ip]:8000` and **Sign in with Plex**.

No model yet? `./setup.sh --model /mnt/user/appdata/llama-cpp/models` downloads one that fits your GPU.

### Docker Compose

```bash
git clone https://github.com/FineChAInesium/PlexMind.git && cd PlexMind && ./setup.sh
```

`setup.sh` signs you in with Plex, finds your libraries, downloads a model sized for your GPU and starts everything. Then open `http://<server>:8000` and sign in with Plex.

No tokens to copy. No API keys to make.

That is the whole install. Languages, schedules, the sync check, re-time and Cloud AI are all set from the dashboard afterwards. Only the optional [agent](#agent-optional) and [speech router](#speech-router-optional) each add a container of their own.

## Bring any model

PlexMind works with any GGUF llama.cpp can run. The default is **Gemma 4 12B**, which made a third of the translation errors of the runner-up in blind tests. Want to try another? **Model Trial** runs real translation and recommendation work on it on your GPU, next to the current model, and won't let you switch to one that doesn't fit or breaks. [More on models →](docs/MODELS.md)

## What it does

### Recommendations

- Picks for every Plex user, from their whole watch history, each with a one-line reason.
- They arrive in Plex: the owner's Watchlist, and `PlexMind Movies` and `PlexMind TV Pilots` playlists for everyone else. A TV pick is the pilot episode.
- Ratings given in Plex count for the person who gave them (through a Plex webhook), and picks nobody watched are replaced after 14 days.
- A monthly run for everyone, or one person at any time from the dashboard.

### Subtitles

- **Transcribe.** Whisper writes an English subtitle for a video that has none. What Whisper makes up over music or silence is dropped, long lines are broken in two, and lines spoken in another language are put into English.
- **Translate.** Into the languages you pick on the dashboard, wrapped to two lines. Chinese in Traditional or Simplified characters, as you choose. A video that already has a subtitle in a language, beside it, inside it or from Plex, is skipped. The model on your server does it unless you switch translation to a cloud AI or to the agent (both below); every line is checked the same way whoever wrote it.
- **Sync check.** After each transcription run, downloaded subtitles are compared with the audio. Set it to fix what it finds, to report only, or off.
- **Re-time.** From the Subtitle sync page, one subtitle or everything the check reported. PlexMind listens to the whole video and moves each stretch of the subtitle to where it is spoken: a plain shift, another frame rate, or another edit. A subtitle in a language the video has no audio for is lined up with one the audio confirmed. It leaves a subtitle alone when it cannot be sure, and says why.
- Before a subtitle is re-timed or replaced, its original is copied to quarantine.

### Library care

- A weekly audit of the library, with duplicate and image-subtitle cleanup you can turn on.
- Nothing is deleted. What is removed or replaced is moved to quarantine.

### Dashboard

- One screen: health tiles and a **Tasks** table with every job's schedule, last run and state, and buttons to start it, stop it or open its log.
- Every schedule can be changed there: the hours for transcription and translation, the monthly recommendations, the weekly maintenance.
- One GPU job at a time. Translation makes way for transcription, and every job holds while the GPU, CPU or disks run hot or memory is short (**Throttle**).
- Problems are shown, not hidden: alerts on the dashboard, and files that failed are held back and listed with the reason and when they are tried again.

### Cloud AI (optional)

- **Settings > Cloud AI** takes a provider's API address, key and model. Any provider with an OpenAI-compatible API works.
- The card lists every job with its switch: Local or Cloud for Recommendations and Subtitle translation. A job on Cloud needs no GPU. Transcription is listed as Local only: it needs the audio and Whisper's timing, so it always runs on your server, as does the Model Trial.
- The card says what each job sends to the provider. The key stays on your server and is never shown again. [More on Cloud AI →](docs/CONFIGURATION.md#cloud-ai)

### Agent (optional)

- The Subtitle translation switch has a third side, **Agent**. Each subtitle file is handed whole to Google's Antigravity CLI, which translates it on your own Antigravity plan. No API key.
- In our tests it read more naturally than the local model, with slang and idioms that the local model got wrong, and took about as long: two and a half to four minutes for a half-hour episode. Names of people and places stay as the source writes them.
- It runs in a small companion container that you sign in to yourself, once. PlexMind never sees the sign-in, and the companion gets no Docker socket, none of your media and none of PlexMind's other data.
- It keeps to your allowance: one file at a time, no paid credits, and no work while less than the share you set (25% unless you change it) is left. A half-hour episode in one language took 2 to 3% of the plan's 5-hour allowance in our tests, so it suits new episodes, not a backlog.
- When the allowance is short, the CLI is signed out or the companion is off, the translation run stops and says why. Nothing is marked failed, and nothing moves to another model on its own.
- **Redo older translations** (off unless you choose it): once a run has translated what is new, the agent makes the local model's earlier translations again, for what people watch next or for the whole library. Each translation it replaces is kept in the data folder, subtitles people made are left alone, and the redo pauses well before the allowance would run short for new episodes.
- Set up: start the companion (`docker compose --profile agent up -d agent`, or the `docker run` line in the docs), run `docker exec -it plexmind-agent agy login --no-browser`, then pick Agent under **Settings > Cloud AI**. Google's terms for Antigravity apply to your use of it. [More on the agent →](docs/CONFIGURATION.md#agent)

### Speech router (optional)

- Whisper is one model for every language. The speech router is a container that takes its place and picks the model by the language of each video's audio: **Cohere Transcribe 2** for English, **Qwen3-ASR** for Chinese, Whisper for everything else. Nothing to choose per file: PlexMind already knows the language before it transcribes.
- Why: against subtitles people made, Cohere's English differed in 11.6% of the words where Whisper turbo's differed in 15.4% (12 titles), and Qwen's Chinese had 12.3% of its characters wrong where Whisper's had 22.9% (5 episodes). Cohere is also several times faster.
- It is a first version, off unless you switch it on, and not in a release yet: you build the image yourself (about 9 GB) and download the three models (about 10 GB). All of it runs on your own GPU; a 12 GB card holds the Chinese model.
- Set up: download the models, `docker build -f Dockerfile.asr -t plexmind-asr .`, create the container, then set `ASR_ROUTER=1` for PlexMind. `ASR_ROUTER=0` goes back to Whisper alone. [More on the speech router →](docs/CONFIGURATION.md#speech-router)

## How accurate the transcripts are

We compared PlexMind's English transcripts with the subtitles people made for the same videos: 33 videos from 32 shows and one film, 22 hours, 162,000 spoken words (version 1.0.7, December 2026).

| Of the words in the human subtitle | Share |
|---|---|
| PlexMind wrote the same word | 90.4% |
| PlexMind wrote another word | 4.5% |
| PlexMind wrote nothing | 5.1% |

PlexMind also wrote words the human subtitle does not have: 7.6% on the same count. All three kinds of difference together, for the median video: **14.5%** of words.

The same kind of count between people, from published measurements:

| Compared | Words that differ |
|---|---|
| Two careful professional transcripts of the same phone calls | 4.1 to 4.5% |
| A professional transcription service, calls between strangers | 5.1 to 5.9% |
| The same, calls between friends and family | 6.8 to 11.3% |
| Quick professional transcription | 9.6% |
| Crowd workers | 17 to 23% |
| Broadcast TV subtitles and a word-for-word transcript of the programme | about 33% (26% is words left out) |
| **PlexMind and the human subtitle (our test, median video)** | **14.5%** |

How we read it:

- A subtitle is not a word-for-word record. People shorten speech and drop fillers, which is why broadcast subtitles are a third away from what was said. PlexMind writes what it hears, so most of its "extra" words are speech the subtitler left out.
- The part that cannot be explained that way is where PlexMind wrote another word: 4.5%, about what two careful transcribers disagree on.
- Our estimate of PlexMind's real mistakes is 5 to 10% of words: about a quick professional transcript, behind a careful one. It is an estimate, because nobody has written these shows down word for word.
- It does worse where people talk over each other or over music. In a wider sample of 45 transcripts already in the library, reality shows came to 21.7% and everything else to 15.2%.

The published figures are for English telephone calls and British broadcast TV, not for the films and shows we measured, so take the comparison as a guide. They come from [Stolcke and Droppo, 2017](https://arxiv.org/abs/1708.08615) (transcribers), [Novotney and Callison-Burch, 2010](https://www.cis.upenn.edu/~ccb/publications/automatic-speech-recognition-with-non-expert-transcription.pdf) (crowd workers) and [Bell et al., 2015](https://www.cstr.ed.ac.uk/downloads/publications/2015/bell15_mgb_challenge.pdf) (broadcast subtitles).

## Needs

- Plex Media Server
- An NVIDIA GPU with 8 GB or more (12 GB for the default model, and for the speech router's Chinese model). A job switched to a cloud AI or the agent does not use it; transcription and re-time always do.
- Docker, or Unraid

## Docs

[Models](docs/MODELS.md) · [Configuration](docs/CONFIGURATION.md) · [Architecture](docs/ARCHITECTURE.md) · [API & command line](docs/API.md) · [Upgrading](docs/UPGRADING.md) · [Security](SECURITY.md) · [Changelog](CHANGELOG.md)

Keep port 8000 on your LAN. PlexMind writes to your media folders and starts its own containers, so don't forward it to the internet.

Made by [@FineChAInesium](https://github.com/FineChAInesium). MIT licensed.
