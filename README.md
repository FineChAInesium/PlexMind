# PlexMind

**Your Plex server, with a brain. On your own GPU.**

Self-hosted AI subtitles, subtitle translation and recommendations for Plex.

[![Live demo](https://img.shields.io/badge/demo-try_it-blue?style=for-the-badge)](https://finechainesium.github.io/PlexMind/)
[![Unraid](https://img.shields.io/badge/Unraid-template-orange?style=for-the-badge)](templates/PlexMind.xml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green?style=for-the-badge)](LICENSE)

- 🎯 **Picks people actually want.** Movies and shows for each user, matched to everything they watch and delivered straight into Plex.
- 🎙️ **Subtitles for everything.** Whisper writes subtitles for videos that have none.
- 🌍 **In your languages.** A local model translates them, checked line by line.
- ⏱️ **In step with the picture.** A subtitle that runs early or late is put back in step by listening to the audio.
- 🧹 **A tidy library.** Duplicate and replaced subtitles are quarantined, never deleted.

No cloud, no subscription, nothing leaves your server. Three [optional extras](#optional-extras) stay off until you switch them on.

**Already use Bazarr?** Keep it. Bazarr downloads the subtitles that exist. PlexMind writes the ones that don't, translates them, and re-times the downloaded ones that are out of step.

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

`setup.sh` signs you in with Plex, finds your libraries, downloads a model sized for your GPU and starts everything. Then open `http://<server>:8000`.

No tokens to copy, no API keys to make. Everything else is set from the dashboard.

## What it does

### Recommendations

- Picks for every Plex user from their whole watch history, each with a one-line reason.
- They arrive in Plex: the owner's Watchlist, and `PlexMind Movies` and `PlexMind TV Pilots` playlists for everyone else.
- Ratings given in Plex count, and picks nobody watched are replaced after 14 days.
- A list keeps the mix of what was watched: one franchise does not fill it.

### Subtitles

- **Transcribe.** An English subtitle for a video that has none. What Whisper makes up over music or silence is dropped.
- **Translate.** Into the languages you pick. Chinese in Traditional or Simplified characters. A video that already has the language is skipped.
- **Videos in another language.** Transcribed in the language spoken, then given a subtitle in the language you choose (English by default) and in each translation language. [How →](docs/CONFIGURATION.md#videos-in-another-language)
- **Cantonese.** With the speech router, Cantonese speech is written down as Cantonese and then put into written Chinese. [How →](docs/CONFIGURATION.md#cantonese)
- **Sync check and re-time.** Downloaded subtitles are compared with the audio and moved to where their lines are spoken: a shift, another frame rate, or another edit. A subtitle PlexMind cannot be sure of is left alone.
- The original is copied to quarantine before a subtitle is replaced. Nothing is deleted.

### Dashboard

- Health tiles and a **Tasks** table: every job's schedule, last run and state, with buttons to start it, stop it or open its log.
- One GPU job at a time, and jobs hold while the server runs hot or short of memory (**Throttle**).
- Transcription and a translation on the agent or a cloud API run at the same time. [How →](docs/CONFIGURATION.md#transcription-beside-translation)
- Files that failed are listed with the reason and when they are tried again.
- A weekly library audit, with clean-up of duplicate and image subtitles you can turn on.

### Models

Any GGUF that llama.cpp can run. The default is **Gemma 4 12B**. **Model Trial** tries another model on real work on your GPU, and won't let you switch to one that doesn't fit or breaks. [More on models →](docs/MODELS.md)

## Optional extras

All off until you switch them on. None of them changes the install above.

- **Cloud AI.** Recommendations and translation can each go to any OpenAI-compatible API instead of your GPU. [Set up →](docs/CONFIGURATION.md#cloud-ai)
- **Agent.** Subtitle files are translated whole by Google's Antigravity CLI on your own Antigravity plan, in a small companion container. It read more naturally than the local model in our tests. [Set up →](docs/CONFIGURATION.md#agent)
- **Speech router.** A second container that picks the speech model by the language of the audio: Cohere Transcribe 2 for English and twelve more languages, Qwen3-ASR for Chinese, Whisper for the rest. Fewer wrong words than Whisper alone in our tests. You build its image and download its models. [Set up →](docs/CONFIGURATION.md#speech-router)

## How accurate the transcripts are

Against the subtitles people made for the same 33 videos (22 hours), PlexMind's English transcripts differ in **14.5%** of the words for the median video. Most of that is speech the subtitler shortened or left out. Our estimate of real mistakes is 5 to 10% of words.

| Compared | Words that differ |
|---|---|
| Two careful professional transcripts | 4.1 to 4.5% |
| Quick professional transcription | 9.6% |
| **PlexMind and the human subtitle** | **14.5%** |
| Crowd workers | 17 to 23% |
| Broadcast TV subtitles and what was said | about 33% |

[How we measured, and the sources →](docs/ACCURACY.md)

## Needs

- Plex Media Server
- An NVIDIA GPU with 8 GB or more (12 GB for the default model)
- Docker, or Unraid

## Docs

[Models](docs/MODELS.md) · [Configuration](docs/CONFIGURATION.md) · [Accuracy](docs/ACCURACY.md) · [Architecture](docs/ARCHITECTURE.md) · [API & command line](docs/API.md) · [Upgrading](docs/UPGRADING.md) · [Security](SECURITY.md) · [Changelog](CHANGELOG.md)

Keep port 8000 on your LAN. PlexMind writes to your media folders and starts its own containers, so don't forward it to the internet.

Made by [@FineChAInesium](https://github.com/FineChAInesium). MIT licensed.
