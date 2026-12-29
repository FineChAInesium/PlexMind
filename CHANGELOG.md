# Changelog

## v1.0.31 - 2026-12-29

- **A recommendation list no longer gets filler that matches nothing you watched.** When the model picks more of one kind than its share, the extra picks are set aside and the list is filled up from the other candidates. With little watch history that fill-up could take a title that resembles nothing you watched, before a second title of a kind you do watch. Such a title now comes last. Found by making lists with the real model after 1.0.30: 8 of 135 picks were filler of this kind, now 1, and that one the model chose itself.

## v1.0.30 - 2026-12-29

- **Recommendations no longer fill up with one franchise.** One watched film of a big series used to bring half a list of its siblings: they score far above any other match, and the only limit was three picks for each watched title.
  - Titles that resemble each other, or that follow from watched titles which do, now share the places their corner of your taste has earned. Two of ten watched films earn about two of nine picks, one of thirty earns one, and a taste that really is mostly one series still gets a list that is mostly that series.
  - The share holds whatever the model picks, and a short list is filled up evenly, never from one corner alone.
  - Of a film series only the next film you have not watched is suggested, not parts two, three and four side by side.
  - The recommendations log says how alike a list's picks are (`at most N alike`).
- **The Maintenance page shows its report again.** It answered HTTP 503: the jobs wrote reports and audits that only they could read. Reports are now written readable, the ones left from before open up with the next report, and the page gives the server's reason when something is wrong.
- **The translation job counts what is left to make.** Its LIBRARY line counted every translation without a file beside the video, also when the video carries that language inside, Plex lists it, or its transcript waits to be made again. On one library that read 2,211 and an ETA of 11 days where 2 were work. The line now gives what is left and names the others beside it, the ETA is for what is left, and the audit's list of missing translations leaves out the same ones.

## v1.0.29 - 2026-12-28

- **A film or show in another language now gets subtitles you can read.** Transcription writes speech down in the language spoken, so a Japanese episode got `Title.ja.srt` and nothing else. The translation job now makes subtitles from that transcript. [More](docs/CONFIGURATION.md#videos-in-another-language)
  - **One in the language you choose for such videos**, English by default: **Translate → Videos in another language**, or `FOREIGN_INTO`. **Off** leaves these videos as transcribed.
  - **One in each translation language**, made straight from the transcript and not from the English one.
  - It covers every language transcription writes down, Cantonese included: Chinese for a Cantonese video is still the written-Chinese step, and its English and other languages now come from the Cantonese transcript.
  - A video that already has a subtitle in a language, beside it, inside the file or listed by Plex, gets none in that language. Only transcripts transcription made count: it notes each one as it makes it, and a subtitle people made in another language is never taken for one.
  - An older English "transcript" of such a video, made before PlexMind knew the language, gives way when its transcript is made again (`redo-transcripts`): the translation of the new transcript takes its place once it is ready, and the old file is kept.
  - Transcripts made before this release are not noted. `foreign_transcript.py note FILE` picks one up, and `gives-way FILE` marks an old English file of the same speech to be replaced.
  - Lines that come back are checked for the letters the language is written in, so a line left in Japanese is not published as English.

## v1.0.28 - 2026-12-27

- **Re-time all reported no longer listens again to videos the job has already dealt with.** The sync check's verdict for a subtitle stays on record until the check looks at that file again. So a subtitle the re-time job had refused, left alone, found in step or just re-timed was still "reported", and the button queued its whole video for another pass of the speech model that would end the same way.
  - Such a video is now left out until the video or a subtitle beside it changes: another download, a new translation, a file added or removed. The dashboard and the command line say how many were left out.
  - **Re-time** on a single row still queues that video, whatever happened before. `subtitle_retime.py queue --reported --again` queues everything the check reported, as before (API: `"again": true`).
  - A video whose last try ended in an error is not left out, and stays in the queue as before.
  - Results written before this release hold no record of what sat beside the video. For those, the job goes by when the files were last written.
  - On one library, after a run over 462 videos, the button would have queued 414 videos again. With this it queues 5: the ones with a reported subtitle the job has no result for.

## v1.0.27 - 2026-12-27

- **Cantonese audio gets a Chinese subtitle written the way Chinese subtitles are.** Until now Cantonese was asked of the speech model as Chinese and what came back was filed as the Chinese subtitle: Cantonese as it is spoken, with words of its own (`嘅`, `唔`, `喺`). With the speech router it is now a language of its own, in two steps. [More](docs/CONFIGURATION.md#cantonese)
  - **Transcription** asks Qwen for Cantonese and saves the transcript as `Title.yue.srt`.
  - **Translation** rewrites that transcript as standard written Chinese, `Title.zh.srt`: one line for each line, with the same timing, in the characters you chose (Traditional by default). The local model, a cloud AI or the agent does it, whichever translation is set to, while `zh` is one of the translation languages. Chinese for that video comes from the Cantonese transcript, not from an English subtitle of it.
  - **Which Chinese it is.** A track tagged `yue` is Cantonese, and so is a Chinese or untagged track whose title says so (`Cantonese`, `粵語`, `廣東話`); a title that says Mandarin (`國語`, `普通話`) settles it the other way. For any other Chinese track, Qwen names the language of five 30-second samples, and it is Cantonese when more than half of the answers say so. The answer is kept, so a video is listened to once.
  - Without the router, with a router image built before this release, with Cantonese routed to Whisper, or with `CANTONESE_AUDIO=0`, Cantonese is transcribed as Chinese as before.
  - A video that already has a Chinese or a Cantonese subtitle beside it counts as transcribed: transcripts already made are not made again. A video with an English subtitle inside gets no transcript, as before.
  - In Plex such a video has two subtitles: the Cantonese transcript and the written Chinese one.
  - Tried on one recording, a Cantonese Wikipedia article read aloud for 11.6 minutes ([Zh-yue-盲文.ogg](https://commons.wikimedia.org/wiki/File:Zh-yue-%E7%9B%B2%E6%96%87.ogg), Wikimedia Commons, CC BY-SA 4.0), made into a video with untagged audio and run from audio to subtitle through the router on a 12 GB card:
    - Whisper, asked first as for any untagged audio, called it Chinese. Qwen then named Cantonese in 5 of 5 samples, about 2 seconds each.
    - The transcript took under a minute: 252 lines, none on screen for more than 7 seconds, one longer than 22 characters. Told Cantonese, Qwen still wrote most of it in Simplified characters and the rest in Traditional; the character step put it in Traditional, bar 2 of 2,208 characters.
    - The agent rewrote it in 114 seconds: 252 of 252 lines accepted, the timing unchanged on every one, 90 reworded, and none of the 82 Cantonese-only characters left. It also changed words Qwen looks to have misheard (`次六音` to `此錄音`, `特字` to `凸字`, the raised dots of braille, which the article is about): the rewrite is told it may do that, so it can change a word that was heard right.
    - The other way round, 32 videos of one library whose audio is tagged or was heard as Chinese were asked the same question. None came out Cantonese: 31 came out Mandarin, and for one the model named neither in any sample, so it stays Chinese.
    - Not tried: Cantonese film dialogue, and how Plex labels a `.yue.srt` file.
- The router's `/detect-language` takes `hint`. With `hint=zh` the model Chinese is routed to names the language, and the answer says which model it was (`engine`). Without a hint Whisper names it, as before. `/health` lists the models that can be asked this way (`names_language`), and PlexMind tells Cantonese apart only when it is there. If you use the router, build its image again: `docker compose --profile asr build asr`, then `docker compose --profile asr create asr`.
- **Subtitle re-time no longer says Whisper.** With the speech router, the model that listens is whichever the audio's language is routed to (Cohere for English, by default). The job's description and the dashboard's re-time texts now say "the speech model". The log lines of the re-time and transcription jobs changed with it, in case a script of yours reads them: `Speech service: started container …`, `Speech service: stopped container …`, `Waiting for the speech service at …`, `Speech service online`.

## v1.0.26 - 2026-12-27

- **Chinese and Japanese lines stay as the speech model cut them.** After the speech model answers, PlexMind rebuilds the lines one sentence each. That step knew a sentence end only as a full stop followed by a capital from A to Z, so in Chinese and Japanese it found none: it joined the lines of a whole stretch of speech with spaces, and the readability step then cut the result by length. In 16 Chinese transcripts of one library, made through the speech router, 1,215 of 8,046 lines were longer than the 22 characters the router cuts Chinese at (up to 83), 375 stayed up for more than 7 seconds, and 2,180 had a space between two characters.
  - Lines in a script written without spaces (Chinese, Japanese, Thai, Lao, Khmer, Burmese) now stay as they came. A line is told by its letters, so English lines inside such a transcript are still rebuilt. On a Japanese test episode, 87% of the lines of the subtitle people made for it now have a line starting within half a second, where 68% had one, and no line stays up for more than 7 seconds, where 19 did.
  - In scripts that do have spaces, a sentence now begins with a capital of any alphabet, or with any letter where the script has none (Korean, Arabic, Hindi). Before, a stretch of Russian, Greek, Korean or Arabic speech was taken for one sentence, and a German sentence that began with Ä, Ö or Ü was joined to the one before it. This part is tested on made-up lines only, not on a video.
  - Transcripts already made are not changed. `maintenance.sh redo-transcripts <day>` queues PlexMind's own transcripts written before that day to be made again.
- **A mark written hundreds of times is left out.** A speech model can fall into a loop: in the Japanese test episode Cohere wrote two characters of a sentence and then a pair of brackets 250 times, shown for a third of a second. A run of ten or more marks is now taken out of its line, by the router and by PlexMind's own clean-up, and a line with no letter or digit left is dropped. Six dots or `?!?!` are left alone.
- **The speech router sends twelve more languages to Cohere.** Arabic, Dutch, French, German, Greek, Italian, Japanese, Korean, Polish, Portuguese, Spanish and Vietnamese now go to Cohere Transcribe 2 by default, as English does. Chinese stays with Qwen, and a request that names Cantonese (`yue`) goes to Qwen too. Every other language stays with Whisper.
  - Japanese was measured on one episode: Cohere had a line starting within half a second of 87% of the lines of the subtitle people made for it and none for 8 of the 246, Whisper with its voice filter 52% and 34, and Cohere took 27 seconds for the 24 minutes. The other eleven and Cantonese go by the error rates the models' makers published, not by a test of ours: [the table](docs/ACCURACY.md#with-the-speech-router).
  - Cohere writes the words of songs (49 lines in that episode where the human subtitle has none), and it takes no prompt and has no voice filter.
  - An `ASR_ROUTES` you set yourself stays as it is, since a setting takes the place of the whole table. Begin it with `default` to change single languages: `ASR_ROUTES=default,ja=whisper` sends Japanese back to Whisper. `ASR_ROUTES=en=cohere,zh=qwen` is the table as it was.
  - The dashboard lists the languages by model, and the speech tile gives a count where a model has more than three.
- **Whisper stuck on one line is asked again.** Whisper can hear music where an episode begins, write a stock line for it ("Thank you for watching", in the language it was asked for), and then write that line for every stretch after it, because each stretch is given the text before it. A 24-minute Japanese episode came back as one line 19 times, and nothing was left of it after the clean-up. When an answer holds the same line three or more times in a row over two minutes or longer, PlexMind now asks once more with Whisper's voice filter, which keeps the stretches without a voice away from the model, and uses the second answer when it is less stuck. That episode came back with 196 lines.
  - Only a stuck answer is asked for twice; every other transcript is made as before. The plain Whisper service has the same fault and gets the same second ask. Cohere and Qwen have no such filter and are not asked again. `WHISPER_STUCK_RETRY=0` switches the second ask off.
  - The voice filter leaves out what it does not take for a voice, and that includes some speech. In that episode it left out both songs, the talk before the opening song and lines spoken under loud music: 34 of the 246 lines of the subtitle people made for it got no line.
  - The speech router now passes `vad_filter` on to Whisper; it used to take it and drop it.
- The new routes, the marks and `vad_filter` are in the router. Its image is not published: if you use the router, build it again with `docker compose --profile asr build asr`, then `docker compose --profile asr create asr`.

## v1.0.25 - 2026-12-26

- **Transcription now runs at the same time as a translation that needs no GPU.** A translation sent to the agent or a cloud API leaves the GPU free, yet transcription and translation kept each other out: the nightly transcription paused a running translation, and a translation could not start while transcription ran. The two now share the library. Transcription starts beside such a translation without pausing it, and such a translation starts while transcription has the GPU busy.
  - One job works on a video at a time. The job that finds a video taken writes a `BUSY` line to its log and takes the video on a later run; nothing is marked failed. This covers every place where one job could have changed a file under the other: a transcript replaced or moved away while it was being translated, a translation written while an older transcript was being made again, a subtitle re-timed by the sync check, and the check of a new translation's line order.
  - A translation that runs for hours looks at the library again every hour (`QUEUE_REFRESH_MINUTES`). It used to find new work when it was started again after the nightly transcription; now an episode transcribed meanwhile, or a new one with a subtitle of its own, is taken up by the run that is under way, in its order.
  - A translation on the local model still takes turns with transcription, since both need the GPU. Watermark, maintenance and re-time still have the library to themselves.
  - `SIDE_BY_SIDE_JOBS=0` goes back to one job at a time. See [Transcription beside translation](docs/CONFIGURATION.md#transcription-beside-translation).

## v1.0.24 - 2026-12-26

- **A film in two languages no longer loses its lines halfway.** With the speech router, a Chinese film with English dialogue could get lines for its first part only, and the whole transcript was then thrown away. Qwen times a word without the marks inside it, so a word with a hyphen was not found in the text; after one long enough, no later word was found either. Words are now matched by their letters, and the place in the text is found again when a word is missed. The router's log says so when many timed words find no place.
  - Tidying a transcript can no longer leave a line that ends where it starts, or write a time's seconds as 60.
  - A transcript that shows more than 1,000 characters within ten seconds is refused (`MAX_TEXT_AT_ONCE`): its words have lost their times.
  - The router's image is not published. If you use the router, build it again: `docker compose --profile asr build asr`, then `docker compose --profile asr create asr`.

## v1.0.23 - 2026-12-26

- **Older transcripts can be made again with the speech model in use now.** A transcript stays as it was made, so every transcript from before the speech router keeps Whisper's mistakes and its timing. On 31 videos of one library, set against the subtitles people made for them, the new models' transcripts differed in 10.1% of the words where the old ones differed in 16.3% (median video), and 5% of their lines started more than half a second off where 46% did. `maintenance.sh redo-transcripts 2026-12-25` queues PlexMind's own transcripts last written before that day (UTC: the day the better model was switched on). Each transcription run then makes some of them again: after the videos that have no subtitle, while the run has time left, up to `TRANSCRIPT_REDO_PER_RUN` (150).
  - Only a transcript of PlexMind's own is queued, judged as for "a subtitle people made comes first". A subtitle that took a queued transcript's place since is not written over.
  - The worst come first: a transcript that is not in the letters of its language, one with minutes of nothing in it, lines that repeat, short lines held for many seconds. Then the oldest.
  - Nothing is lost. The old transcript is copied to `DATA_DIR/quarantine/transcript-redo` first, and it stays in the library until the new one is whole. A video whose new transcript does not come out keeps the old one, is tried once more on a later run, and is then left as it is. A new transcript with less than half the old one's text is not taken.
  - A video whose audio turns out to be in another language gets its new transcript under that language's name. A subtitle that already has that name is not lost either: one of PlexMind's own is replaced and its copy kept, one that people made goes back in its place. An old transcript that was filed under the wrong language leaves the library then (its copy is kept).
  - Translations stay where they are. Those the local model made from the old transcript are noted, so the agent's redo makes them again from the new one; `TRANSCRIPT_REDO_TRANSLATIONS=all` notes those the agent or a cloud model made too. While a transcript waits on the queue, translation leaves it alone: a translation made that day would be of the old text.
  - `redo-transcripts-list DAY` only names them, `redo-transcripts-status` counts, `redo-transcripts-stop` takes the rest off the queue, and `redo-transcripts-restore` puts the old transcripts back. See [the settings](docs/CONFIGURATION.md#settings-explained).
- **A transcript in Chinese, Japanese, Korean or Arabic letters is no longer taken for people's work.** Those letters have no capitals, so every line of such a transcript counted as a line in capitals, which is one of the marks of a subtitler. The transcript then stayed beside a video that carries a subtitle of its own, also when it had come out in the wrong language under an English name. What was judged before is looked at once more on the next run.

## v1.0.22 - 2026-12-26

- **With the speech router, the speech models are no longer swapped for every video.** A video whose audio track has no language tag needs two models: Whisper to name the language, then the model for that language. Qwen takes a 12 GB card alone, so each untagged Chinese video cost two swaps (seen on one run: 30 swaps for 15 episodes, six to seven minutes of an hour). Transcription now takes waiting videos 25 at a time: it checks the language of every untagged track first, then transcribes the batch one model at a time, Qwen last.
  - It is a batch and not the whole library, so a long backlog in one language cannot hold the others back, and a run that is cut short has not spent its time listening to videos it never reaches.
  - A video whose language an earlier run heard is not listened to again.
  - `LISTEN_FIRST_BATCH` sets the batch size; `1` takes one video at a time. Without the router that is the default, and nothing changes.
- **A language check that gets no answer is no longer taken for English.** When the speech service answered a sample of untagged audio with an error (the router does while a model cannot start), the error counted as a sample in which English was heard, so a film in another language could get an English transcript. Only real answers count now. A video with fewer than half of its samples answered is left as it is, without a failure marker, for a later run; after two such videos in a row the check is not tried again in that run; the run ends "completed with errors" and says how many videos it left.
- **A subtitle people made comes before PlexMind's own transcript.** PlexMind does not transcribe a video that has an English subtitle inside it, but a transcript made earlier could still sit beside such a video: made before that rule, or before the video was replaced by a file that carries subtitles. Plex then listed two English subtitles, and translations were made from the machine's. Each transcription run now moves such a transcript to `DATA_DIR/quarantine/human-first`, so the subtitle inside the video is the one that shows and the one translations are made from.
  - Only a transcript of PlexMind's own moves: it carries the watermark and reads like a speech model wrote it. The watermark job stamps every subtitle in the library, so a subtitle people made can carry the watermark too; a file with italics, speaker dashes, sounds in brackets, music notes or speaker names on 1% of its lines or more is taken for people's work and stays.
  - It moves only for a full text track in the same language inside the video: at least 20 lines and 40% of the transcript's. Forced, commentary, signs-and-songs and picture (PGS) tracks do not count.
  - Translations stay where they are. Those the local model made from the transcript are noted, so the agent's redo makes them again from the subtitle people made.
  - Nothing is deleted. `maintenance.sh human-first-list` names what would move without moving it; `human-first-restore` puts the transcripts back, and they are left alone from then on. `HUMAN_SUBTITLE_FIRST=0` switches the rule off. See [the setting](docs/CONFIGURATION.md#settings-explained).
- **Speech router: Whisper can start beside Cohere again.** After a request Cohere's process kept working memory it no longer used: it held 7.5 GB of the card, where it now holds 4.3. With Whisper's 4 GB that filled a 12 GB card to within 1 GB, so Whisper could start beside it only while nothing else used the card; one Plex hardware transcode was enough, and Whisper, asked to name a language, could not start. The router only said so in its answer, not in its log.
  - A model gives its spare working memory back after every request.
  - Before a model is started beside another, the router asks the card how much memory is free, and stops the other model when it is not enough.
  - A model that cannot start beside another gets the card to itself and one more try. A request that runs out of GPU memory beside another model is run once more alone.
  - The router's log now says why a model did not start, and how much working memory a model kept after a request.

## v1.0.21 - 2026-12-25

- **A foreign-language video whose audio track has no language tag is no longer transcribed again every night.** Nothing in such a file says what is spoken, so a transcript in the language PlexMind heard never counted as done: the video came back on every run and was transcribed over the subtitle already there (seen on one library: the same 15 Chinese episodes each night, about an hour of GPU time). PlexMind now remembers what it heard (`data/audio_languages.tsv`, one line per video), and a subtitle in that language settles the video.
  - The first run after the update listens to each such video once more (five short samples), finds the subtitle beside it, leaves it alone and remembers. Later runs send nothing.
  - A subtitle somebody else made in that language is kept the same way; it used to be replaced by a new transcript.
  - A different file under the same name is listened to again.
- **The confidence score of a Chinese transcript compares like with like.** The check listens to 30 seconds again and compares the words with the subtitle. Since 1.0.19 a Chinese transcript may be put into Traditional characters while the speech model writes Simplified ones, so the same words counted as different words: on fifteen good transcripts a word-for-word match could score 32 out of 100 at best for the middle one, and most ended on the neutral 50 the check gives when it finds nothing to compare. Both sides are now read in one set of characters first.

## v1.0.20 - 2026-12-25

- **Speech router (optional, off unless you switch it on).** A new container that takes the Whisper service's place and picks the speech model by the language of the audio: English goes to Cohere Transcribe 2, Chinese to Qwen3-ASR 1.7B with its aligner, and everything else (other languages, speech translated into English, naming the language of an untagged track) stays on Whisper. PlexMind already sends the language with each request, so the model is chosen per file with nothing to set.
  - Why these two: against subtitles people made, Cohere's English differed in 11.6% of the words where Whisper turbo's differed in 15.4% (12 titles), and Qwen's Chinese had 12.3% of its characters wrong where Whisper turbo's had 22.9% (5 episodes).
  - It answers the way the Whisper service does, so transcription, the sync check and re-time use it unchanged. Requests left with Whisper run on the same engine, model and settings as the Whisper service's defaults.
  - `ASR_ROUTER=1` on PlexMind switches it on; `ASR_ROUTER=0` goes back. The Whisper container is never changed.
  - The router loads a model when it is first needed, unloads it after ten idle minutes, and keeps the models inside the GPU's memory: Cohere and Whisper share a 12 GB card, Qwen takes it alone.
  - It cuts subtitle lines from the words and times the two new models return, puts right a word the aligner stretched over a silence, and listens a second time to a long stretch where a voice detector hears speech and no line came back.
  - A lone character the aligner timed in the middle of a pause no longer flashes up as a line of its own: where it stands alone and the voice detector hears nobody at that moment, it goes back to the sentence it opens or closes, and a lone sound ("mm", "ah") nobody is heard making is left out.
  - The dashboard shows it. With the router on, the speech tile reads **Speech router** and names the model each language goes to, and **Transcribe > Transcription Settings** lists them. With it off, the dashboard is as it was.
  - Chinese it transcribes is put into the characters you chose (Traditional or Simplified), as after Whisper.
  - It downloads nothing, runs as an ordinary user with no capabilities, and gets no Docker socket, no media and none of PlexMind's data. The models are yours to download (about 10 GB), and you build the image yourself from `Dockerfile.asr` (about 9 GB): none is published.
  - It is a first version, tested on one server. Set-up, limits and settings: "Speech router" in `docs/CONFIGURATION.md`.
- Nothing changes for an install that leaves the router off: the same one container, and Whisper as before.
- The README is shorter, and says how PlexMind sits beside Bazarr. The full accuracy figures moved to `docs/ACCURACY.md`.

## v1.0.19 - 2026-12-25

- Chinese subtitles in Traditional or Simplified characters, as you choose: **Translate > Translation Settings > Chinese characters**. The switch is shown while `zh` is one of the translation languages; `CHINESE_SCRIPT` sets the same thing for the server. Traditional is the default, as before.
  - Translations into `zh` ask the model for the chosen characters, and the finished file is then put into them throughout. A model asked for one kind still writes some of the other.
  - Chinese speech PlexMind transcribes is converted too. Speech models write Simplified characters whatever they are asked, so a transcribed Chinese video used to get a Simplified subtitle next to Traditional translations.
  - Subtitles already in the library are not touched, and neither are timing, tags or lines in other languages. See "Chinese: Traditional or Simplified" in `docs/CONFIGURATION.md`.
  - The conversion uses the dictionaries of `opencc-python-reimplemented` (pure Python, Apache 2.0), a new dependency of the image. A dictionary cannot always tell which Traditional character a Simplified one stands for: on subtitles people wrote, about 1 converted line in 100 has a character a person would have written differently, half of them a matter of spelling.

## v1.0.18 - 2026-12-24

- The redo of the local model's translations no longer passes over a translation just because its English file was replaced afterwards. PlexMind now notes each translation it publishes with the file's size and time, so one the local model made is still known as its own when the source changes, as long as nothing else has written the file.
- For translations made before that record existed, `translation_redo.py again FILE...` says a file is PlexMind's own; the next redo that covers it replaces it, keeping a copy as always. See "Redoing older translations" in `docs/CONFIGURATION.md`.

## v1.0.17 - 2026-12-24

- The agent can make the local model's earlier translations again. **Settings > Cloud AI > Agent > Redo translations the local model made**: off (as before), for what people watch next, or for the whole library, most wanted first.
  - It runs at the end of a translation run, after everything new, and only while translation is set to Agent.
  - Only translations PlexMind made are replaced: ones that have their source's cues with the same start times. Subtitles people made, flagged files and translations whose source was replaced since are left alone.
  - The translation that was there is copied to `data/quarantine/translation-redo/` first. Nothing is deleted.
  - New episodes come first: the redo pauses while less than the share kept free plus 20 points (`AGENT_REDO_MARGIN_PCT`) of the allowance is left.
  - A redo that fails leaves the old translation in place and puts no marker in the library.
- `data/translation_made.jsonl` notes what made each new translation (local, cloud or agent, and the model), so a translation the agent or a cloud model made is never made again.
- API: `agent_redo` (`off`, `next_up` or `all`) in `POST /api/llm/cloud`, and `agent.redo` in what `GET /api/llm/cloud` returns.

## v1.0.16 - 2026-12-24

- Settings > Cloud AI is laid out so the three places a job can run are told apart:
  - The job list comes first and now names every job. Transcription is there as **Local only**, with the reason: it needs the audio and Whisper's timing of every line, which neither a cloud LLM nor the agent has.
  - **Cloud** has its own box: a provider's API, paid per use with your own key. The address, key, model and the test button are inside it.
  - **Agent** has its own box after it: Google's Antigravity on your own plan, no API key, subtitle translation only.
  - Each box says which jobs are set to it, and is outlined while one is.
- Nothing changes in what runs where, in the settings that are saved or in the API.

## v1.0.15 - 2026-12-24

- Subtitle translation can be handed to an agent: Google's Antigravity CLI, on your own Antigravity plan. The Subtitle translation switch under Settings > Cloud AI gets a third side, **Agent**, once the optional companion container is running and signed in.
  - A whole subtitle file is one task. PlexMind writes the cues and the instructions into `data/agent/tasks/`; the companion (`Dockerfile.agent`, image tag `agent`) runs the unmodified CLI in headless mode on that folder with a fixed command; PlexMind then checks every line the way it checks its own model's. A line that fails keeps its source text, and the limit on those (`TRANSLATION_MAX_FALLBACK_PCT`) still applies.
  - The sign-in is yours and stays in the companion: you run `agy login` in it once. PlexMind's container does not mount the companion's home, never reads or forwards the sign-in, and never starts the CLI itself. The companion gets no Docker socket, no media and none of PlexMind's other data; the CLI's settings deny shell commands and its own home folder.
  - It keeps to your allowance: one task at a time with a pause after each, no paid credits, and no task while less than the share you set (25% unless changed) of the 5-hour or weekly allowance is left. When the allowance is short, the CLI is signed out or the companion is not running, the translation run stops and says why; no file is marked failed, and nothing falls back to llama.cpp on its own.
  - The card shows the CLI's version, whether it is signed in, what it is doing and the allowance left, and lets you pick one of the models the CLI lists.
  - Tested on one 424-line episode. To Mexican Spanish on the CLI's default model: just under four minutes, every line passed PlexMind's checks, about 2.6% of the plan's 5-hour allowance and 0.65% of the weekly one. To Chinese on Gemini Neon (Medium), end to end through PlexMind: 143 seconds, every line accepted, about 2% of the 5-hour allowance. Both read more naturally than the local model's files for the same episode, which had idioms wrong. That makes it a fit for new episodes, not for a backlog.
  - Names of people and places stay as the source writes them, in every language: a Chinese subtitle from the agent has "Ava" where the local model writes the name in Chinese characters.
  - Checked with the real CLI: asked to run a shell command and to read and write its own home folder, it did none of them, and wrote only the file it was allowed to.
  - Not checked with the real CLI: running out of allowance in the middle of a run and the hold under the reserve (both were run against a stand-in CLI in the tests).
  - Like Cloud, an Agent run takes no GPU lock and does not start llama.cpp. Recommendations cannot go to the agent.
  - Google's terms for Antigravity apply to your use of it; `docs/CONFIGURATION.md` (Agent) says what PlexMind does to keep within them and links to them.
  - The companion image is published as `ghcr.io/finechainesium/plexmind:agent` (and `agent-1.0.15`). PlexMind's own image is unchanged in what it contains and needs: without a companion, nothing about translation or the Settings page changes.
- README: the agent has its own section under **What it does**, and the opening list and the Translate entry say where translation can run. The install steps are unchanged; the page now says so, and what the GPU is still needed for.

## v1.0.14 - 2026-12-24

- Cloud AI is now set on the dashboard, with a Local/Cloud switch per job. Settings has a Cloud AI card: the provider's API address, its key and the model, and one switch each for Recommendations and Subtitle translation. Any provider with an OpenAI-compatible chat API works. Everything stays on this server until a job is switched to Cloud.
  - Subtitle translation can be sent to the cloud API, which it could not before. A translation run on Cloud takes no GPU lock and does not start llama.cpp, so a recommendation batch on llama.cpp runs beside it and the monthly batch no longer pauses it. It still takes the media lock, so it does not run beside transcription or maintenance.
  - What a job on Cloud sends: recommendations send what `LLM_API_KEY` already sent (watched titles, likes, dislikes and notes, and the library titles to choose from; no account names); translation sends the subtitle lines and what Plex says about the film or episode (title, plot summary, genres, character names). Transcription (Whisper) and the Model Trial always run on this server.
  - The key is kept in `data/llm_cloud.json`, readable by PlexMind only, and is never sent back to the browser: the page shows whether one is set and its last four characters. A key is tied to the address it was entered for. Changing the address to another host asks for that host's key, so a saved key cannot be collected by pointing PlexMind somewhere else; the key in `LLM_API_KEY` is likewise only used with the server's own `LLM_API_URL`.
  - `LLM_API_KEY`, `LLM_API_URL` and `LLM_MODEL` keep working and mean what they did: with only those set, recommendations go to the cloud API and translation stays local. A value saved on the dashboard wins over them.
  - A change applies without a restart: recommendations at the next request or batch, translation at its next run. A job that is running finishes where it started.
  - The Test button asks the provider whether the address, key and model work, before anything is saved.
  - Translation on Cloud leaves out what only llama.cpp understands, waits out a rate limit, asks again without sampling settings for a model that refuses them, and stops the run, without marking files failed, when the provider turns the account away (a rejected key, no credit, a lasting rate limit). The key is passed to `curl` in a file, never on a command line.
  - Not checked: a complete translation or recommendation through a real provider. The requests were run against a stand-in provider in the tests, and no real key was used.
- README: a **What it does** section lists what PlexMind does by area (recommendations, subtitles, library care, the dashboard, Cloud AI), with the subtitle sync check and re-time, the Tasks table and Cloud AI, which it did not mention.

## v1.0.13 - 2026-12-24

- A task that finished is no longer shown as "interrupted". The job controller noticed that a script had ended only when something asked for its state, and the dashboard asks only while its tab is in view. A library audit that ended with nobody watching stayed listed as running, and was labelled "interrupted" if the container was stopped or updated before the dashboard was next opened. The controller now records each job's result the moment it ends.
  - The "Last run" time is the time the job ended. It used to be the time of the next request after that: up to 15 minutes late for transcription and translation, and any length of time for the other tasks.
  - Stopping the container marks only the jobs it actually cuts short as interrupted.

## v1.0.12 - 2026-12-24

- A transcription or translation run no longer ends "completed with errors" because of a file that failed on an earlier run and is being held back. One video that cannot be transcribed (no audio track, say) made every daily run show an error for as long as it stayed in the library. Only a failure of the run itself does that now.
  - The files held back stay in view: the dashboard shows their number beside the run's result ("completed · 2 held back"), and the log names each one, with why it failed and when it is tried again (transcription: 30 days after its last failure, `TRANSCRIBE_FAILED_RETRY_DAYS`; translation: 24 hours, `FAILED_RETRY_HOURS`).
  - Translation counts them before it starts, as transcription does. It used to end "completed" when nothing else was left to translate and "completed with errors" when something was.
  - A video with a failure marker that has a subtitle by now is no longer counted as held back.

## v1.0.11 - 2026-12-23

- Recommendations can use a cloud AI instead of the local llama.cpp server: set `LLM_API_KEY`, and optionally `LLM_API_URL` and `LLM_MODEL`, to any provider with an OpenAI-compatible chat API (OpenRouter by default). Contributed by @d4z3x (#5). Subtitle translation, subtitle review and the Model Trial keep using llama.cpp.
  - The cloud model is set with `LLM_MODEL` only. The model chosen on the dashboard stays the llama.cpp model, which translation reads from the same saved choice, and the dashboard's model list stays the local one.
  - With a cloud AI the recommendation batch and a dashboard request for one user's picks use no GPU: they do not wait for an idle GPU or for a transcription or translation to finish, do not start llama.cpp, and do not hold the media jobs back. The monthly batch does not pause a running translation either. A server with no GPU reading, which stops a llama.cpp batch, can run them.
  - The dashboard's LLM tile says "LLM (cloud)" with the provider's host, and shows the reason when the provider rejects the key, does not list the model or cannot be reached. Settings says which model recommendations use and that the list there is the llama.cpp model for translation. On OpenRouter the key is checked at its own address, because OpenRouter's model list answers with or without a key.
  - Requests carry a temperature but no `top_p`, which some providers refuse together. A model that refuses a temperature (HTTP 400) is asked again without one, and from then on without one.
  - Checked without a key: the settings and the request were run against OpenRouter, OpenAI and Groq with a made-up key, and each rejection was reported as a rejected key. Not checked: a completed recommendation with a real key.
  - Each recommendation request sends the provider what llama.cpp would get: titles that user watched, their likes, dislikes and notes on earlier picks, and the unwatched library titles to choose from, with genres and ratings. No account names are sent.
- Dashboard: after an upgrade a browser could show the new page with the stylesheet it had kept from the version before, until a hard refresh. With 1.0.10 that hid the Schedule and Last run columns of the Tasks table. The page and its files now tell the browser to check with the server before reusing its copy; an unchanged file is still not sent again.
- Public demo page: it loaded without its stylesheet and icon, because the page asks for them at an address that only exists on a PlexMind server. The demo is now published with both.

## v1.0.10 - 2026-12-23

- Subtitle re-time: a subtitle in a language the video has no audio for, timed on its own, is no longer just reported. It is lined up with a subtitle of the same video that the speech has confirmed (one found in step, or one re-timed in the same run), by timing alone. Translators break their lines at the same pauses, so most lines of two subtitles of one video start and end together, whatever the languages. The offsets that put the most line starts and ends on the other subtitle's are found for the whole file, each stretch of lines then takes the one it follows, and the frame rate (25, 24 or 23.976) that explains the file best is used. No words are compared and nothing more is asked of Whisper.
  - The same care as before: the original goes to `quarantine/retime-backups` first; nothing is written when every line is within a second of where it belongs; lines for a part the video lacks (a recap, a credits card) are left out; the watermark line stays; the subtitle it is lined up with is not changed by this.
  - Left alone, with the reason shown, when no offset stands out clearly (a subtitle for another episode, or one with line breaks all of its own), when under 40% of its lines start with a line of the other subtitle, when under 60% of its lines follow it, when either file has fewer than 40 lines, or when the speech confirmed no subtitle of the video.
  - A line between two stretches that has no room where its own stretch puts it is tried with the other stretch before it is left out, and the line a stretch ends on always moves with that stretch. Both apply to re-timing from the audio as well.
  - Checked on the sixteen downloads the first run on the server had left. Eleven were out of step and came into step with the English subtitle: five were 4 to 46 s late, two were cut for another edit (three stretches each), four were made at 25 frames a second for 23.976 video and in several stretches besides. Four were in step already and are left as they are. One (Spanish, with captions for the deaf) shares too few line breaks with the English and is still left. Words that occur once in a download and once in the English subtitle went from a typical 3 to 46 s apart to 0.1 to 0.6 s; in the four downloads that carry English lines too, 77 to 97% of 517 to 813 such words are within a second and 96 to 100% within two. The lines left out of four files (15 to 32 each) are a recap and release credits; the English lines among them occur nowhere in the English subtitles.
  - Checked on subtitle tracks inside the videos, which are in step: 18 tracks in 13 languages, each put out of step in six known ways (late, early, three stretches, 25 frames a second with a break, 24 frames a second, a recap added). All 108 came back to a typical 0.08 s from where they were; the only lines over a second out sat at a break made in the middle of dialogue, at most 2.1% of a file. Left as they were, all 18 were found in step. Each of 119 pairings of a subtitle with another video's English subtitle was left alone.
  - Checked on the server with the job itself, on a copy of the eight videos (the library was only read; Whisper was not run because translation had the GPU, and the English subtitles, in step since the first run, stood in for what it hears): eleven files re-timed, byte for byte as worked out beforehand, each backup equal to its original, owner and mode kept; a second run changed nothing; all 31 library files unchanged.
- Dashboard layout: less on each page, after the layout of Radarr and Sonarr. Nothing was removed; some things moved.
  - The menu is grouped into Jobs and System, and a green dot marks a job that is running.
  - **Dashboard** fits one screen: the four health tiles, then a **Tasks** table with every job's schedule, last run and state, and buttons to start it, stop it or open its log. It replaces the Quick Actions and scheduler cards. On a phone the table keeps to the task, its state and the buttons.
  - The model moved to **Settings**, since it is rarely changed: the model in use, with the Model Trial and the Model Advisor's suggested models folded under it. This was the Model Advisor card on the Dashboard page.
  - **Subtitle sync** is a new page: the sync check and the re-time results, each on its own tab. This was most of the Maintenance page. The out-of-sync list can be filtered by verdict and by file name and shows 12 rows a page; every row can be reached, where only the first 50 were shown.
  - **Maintenance** is three task rows, each with its schedule and last run, and the latest report. A schedule opens for editing from its pencil.
  - **Recommendations** has the next run, its schedule and Generate All at the top. The users table can be filtered and shows 10 users a page; recent recommendations show one row until **Show all**.
  - Transcribe and Translate show their totals in a strip at the top instead of under the settings.
  - Fixed: the schedule cards showed "Loading schedule…" for up to 30 seconds after the page opened.
  - The demo page fills its Plex and Whisper tiles and the suggested models, which stayed on "checking".

## v1.0.9 - 2026-12-23

- Release build: two control-server tests waited on a job by looking it up after `/start` had answered, and failed when the job had already exited and been collected by then. They now wait only when the job is still there. The v1.0.8 build stopped on these tests, so no v1.0.8 image was published; v1.0.9 is the first image with subtitle re-time (below).

## v1.0.8 - 2026-12-23 (tagged, image not published)

- Subtitle re-time: a subtitle that is out of step with its video is put back in step from the audio alone, with no other subtitle as a reference. Whisper listens to the whole video with word timestamps, phrases that occur once in the subtitle and once in the speech are matched, and each stretch of the subtitle moves as a block to where it is spoken. That covers a plain shift, another frame rate, and another edit (a longer intro, a different break after each act); every line keeps its timing relative to its neighbours, so Whisper's unevenness on single lines never reaches the file.
  - Started from the Maintenance page: **Re-time** on a row of the sync check's list, or **Re-time all reported**. It runs as its own job (`retime`), with the GPU and library locks, the throttle limits and Stop like the others, and takes three to four seconds of GPU time per minute of video (238 minutes in 14 minutes on the server).
  - The original is copied to `quarantine/retime-backups` before a file is rewritten, and owner and mode are kept.
  - Nothing is written when the subtitle is within a second of the speech (or all but a few lines are, none over 2.5 s), when fewer than 40 phrases match (another episode or language), when under 60% of its lines are near anything said in the video, when more than a fifth of its lines have no place in the video, when its own line timing is uneven (a machine transcript: transcribing again serves better), or when the Whisper service returns no word timestamps. The reason is shown.
  - Lines for a part the video lacks (a recap) are left out; PlexMind's watermark line stays where it is.
  - A subtitle in another language whose lines start when a measured subtitle's do (a translation of it) is moved the same way, in the same write. One timed on its own, in a language the video has no audio for, is reported and left alone.
  - Checked on saved transcripts of six episodes: subtitles put 46 s late, 12 s early, on another edit, with a recap the video lacks, and at 25 or 24 against 23.976 frames a second all came back to a typical 0.1 s from the original, none over 1 s out; three real downloads 4 to 26 s out came back to 0.03 to 0.17 s; subtitles in step were left alone, and each subtitle against another episode's speech was refused.
  - Checked on the server with the job itself, on a copy of the eight videos the sync check had kept changing (the library was only read): six English subtitles 4 to 51 s out came back to a typical 0.03 to 0.18 s from the subtitle track inside the video, at most 1.6% of lines over 1 s out; two were in step and left alone; five translations of them moved with them; sixteen downloads in languages the videos have no audio for were reported and left. A second run changed nothing.
  - Command line: `subtitle_retime.py video PATH` reports what it would do for one video (`--apply` writes it); `queue PATH...`, `queue --reported` and `retime.sh` run the same job as the dashboard.
- The sync check itself is unchanged; the re-time job does not need it to be in `fix` mode.

## v1.0.7 - 2026-12-09

- The made-up-line cleanup also drops English transcript lines with Greek letters or a broken character (�) in them, and captioning credits Whisper copies from its training data ("Transcription by CastingWords", "Subtitles by SDI Media Group", opensubtitles.org) however short they are. In the library, 286 more garbled lines and 58 credits go at the next library pass.
- `scripts/subtitle_review.py` checks an English Whisper transcript with the LLM against the show's cast from Plex. It fixes misheard cast names ("Kristen" for Kristin, "Joellen" for Jo-Ellen), non-words spelled almost like a real word ("bobshells" for bombshells, checked against English subtitles people wrote in the library), and drops lines in another script. Other mishearings and made-up lines go in the report as suggestions only, because in a 30-episode trial about half were wrong. The prompt carries counter-examples from that trial: nicknames, other people's names, real words swapped for others, sound captions. Report-only unless run with `--apply`.
- The old watermark, "Brought to you by Fine ChAInesium", counts as PlexMind's everywhere: transcription, translation, sync and the watermark script recognise it, translated forms ("Traído por Fine ChAInesium", "由 Fine ChAInesium 呈獻") included, so it is never translated or stacked under a second watermark. Most copies showed the tag as text, because a BEL character stood where the `\a` of `{\an8}` was. `subtitle_tidy.py library --watermark-only` replaces its line with the current `WATERMARK_TEXT` and changes nothing else (a duplicate next to a current watermark is removed); the full library pass does the same and also tidies these files. 13,382 files on the server have it.
- `WHISPER_CAST_PROMPT=1` starts Whisper's prompt with the show's title and cast, so it spells their names. Off by default while it is tested.

## v1.0.6 - 2026-12-08

From checking v1.0.5's output on the server.

- A translated line spread over three or four short rows is joined into two. 796 lines were.
- The library pass repairs older PlexMind translations whose cues ran together or held later cues inline, which put cue numbers and timings on screen. 164 files had them; none are left.
- The library pass also covers PlexMind translations of downloaded English subtitles, and running it again changes nothing.

## v1.0.5 - 2026-12-08

From a quality audit of the library's subtitles. The translations read well; the problems were in timing and layout.

- Whisper transcripts:
  - A short line Whisper stretched over silence or music ("Oh!" for 14 seconds, "Thank you." for 30) is cut to the time it takes to read. 9,779 English lines lasted over 12 seconds.
  - Filler Whisper makes up over music ("Thank you.", "Bye.", "Thanks for watching!") is dropped when it lasts 8 seconds or more.
  - English lines with another script mixed in ("if your同 forts Paper") are dropped: Whisper misheard music or crosstalk. 470 files had some.
  - A fast line too long for one row is now broken in two. It used to stay one line of up to 84 characters.
- Translations are wrapped onto two lines: 16 characters a line for Chinese, 42 for other languages. They were never wrapped, and 15% of Chinese lines were too long. Timing is unchanged.
- The Mexican Spanish translation avoids "coger", which is vulgar in Mexico.
- `subtitle_tidy.py library --apply` applies the same fixes to PlexMind's existing subtitles. It copies every file it changes to `quarantine/tidy-backups-<time>/` first.

## v1.0.4 - 2026-12-08

Fixes from an audit of the whole suite for problems like the Whisper outage: things that stop working without saying so.

- Scheduled jobs:
  - A recommendation batch killed mid-run (a container restart) left a marker that deferred every scheduled transcription and translation for good. A marker is now ignored and removed when no batch holds the GPU lock.
  - With llama.cpp on demand and stopped, the GPU often cannot be read; that no longer blocks scheduled jobs. Otherwise a job that cannot start says why on the dashboard.
  - A scheduled run that fails is started again, up to 3 times in its window, instead of the window counting as used at launch. Stopping a job by hand still ends it for that window.
  - Weekly maintenance runs on its own: the library audit by default (Monday 04:00); duplicate and image-subtitle cleanup can be turned on.
  - The Schedule cards on the dashboard now change the real schedule (hours, max runtime, maintenance day and hour). They used to build a cron line in the browser that changed nothing. Start uses the saved max runtime.
  - A job held by the resource guard gives up after `THROTTLE_MAX_HOLD_MINUTES` (120) instead of waiting forever.
  - Problems show on the dashboard as alerts.
- Transcription:
  - A video counts as transcribed only with an English subtitle, not with a subtitle in any language.
  - After 3 Whisper failures in a row the run stops, instead of marking every remaining video failed.
  - The run keeps time for the subtitle sync check at the end, so a max runtime no longer skips it.
- Translation:
  - The saved languages apply to every run, including one already running, and Start refuses unsaved edits instead of using them once.
  - If llama.cpp itself stops answering, the run stops without marking the file failed.
  - A translation counts as existing only for that exact language.
  - One line of an odd length no longer rejects a whole batch: only that line is redone (929 batches were rejected in 3 days).
  - Old failure diagnostics are deleted after 14 days.
- Recommendations:
  - Picks count as shown only once they reached Plex. Generating alone, or a failed sync, hid them for weeks.
  - Generate & send says when nothing or only part reached Plex.
  - Removing your Watchlist picks now removes them; it used to only forget them.
  - Your ratings in Plex count for you (the webhook used your plex.tv id, not "admin"). A later rating replaces an earlier one, and feedback can be removed.
  - Picks refresh after 14 days without being watched (was 25), and a failed check no longer counts as "keep".
  - Without a TMDB key, genres come from Plex and the dashboard says ratings are missing.
  - Dashboard requests that need the model wait while a transcription, translation or batch holds the GPU.
- Plex sign-in:
  - The health check uses PlexMind's token, so a revoked token shows as a problem instead of healthy.
  - The owner can still sign in after the token was revoked, and that sign-in replaces it. **Reconnect Plex** picks the server again.
  - First-time setup only works from your home network.
  - setup.sh comments out an old `PLEX_TOKEN`/`PLEX_URL` in `.env`, which would override the sign-in, and compose maps `host.docker.internal` on Linux.
- Setup and models:
  - setup.sh explains and stops on a server without an NVIDIA GPU, or starts PlexMind alone if you continue. Its model choice matches the dashboard's Model Advisor.
  - The Model Trial measures only the tried model's memory, not what other programs held.
  - The dashboard marks models that failed their trial and warns if the one in use did.
- The Unraid template no longer sets `TZ` to New York; Unraid passes the server's timezone.

## v1.0.3 - 2026-12-08

- Subtitle sync check, after its first runs on a real library:
  - Re-transcription after a replacement stopped after the first video (the list was read on the same input the per-video step reads), which left videos without an English subtitle. It now reads the whole list first.
  - It only changes a subtitle when the audio it was checked against is the one Plex plays by default. An English subtitle on a video whose default audio is Japanese, Swedish or German (anime with an English dub, for example) is timed for that audio and only looked wrong against the dub: it is now reported, not shifted or replaced.
  - Text that does not match the speech no longer leads to a replacement when the video has audio in several languages.
  - A subtitle in sync in most places but not one (another cold open or recap) is reported as "off in one part"; one off by under 2.5 s is reported as "slightly off". Neither is changed. A stretch needs a real frame-rate drift.
  - The first three nightly runs on the author's server replaced or retimed 248 files under the old rules; all were restored.
- Whisper transcripts: lines are rebuilt one sentence each, instead of Whisper's cut every few seconds, so two people talking are no longer merged into one line and sentences are not split across lines.
- Lines spoken in another language inside an English audio track (Carla's Spanish in Scrubs) are translated into English by Whisper from that stretch of audio, keeping the timing. Set `TRANSLATE_FOREIGN_LINES=0` to keep them as spoken.
- Translation languages can be saved on the Translate page. Before, the box only applied to a run started by hand and reset to `TARGET_LANGUAGES` on every page load, so removing a language never stuck; the saved choice now applies to every run, scheduled ones too, and to the Model Trial.
## v1.0.2 - 2026-12-04

- Subtitle sync check. Downloaded subtitles can be timed for another release of a video (Scrubs: a German WEB release with English subtitles from another edit). At the end of each transcription run, while Whisper is up, PlexMind listens to three short parts of each downloaded subtitle's video, in the subtitle's language, and compares what is said with the subtitle:
  - in sync: nothing to do
  - the same offset throughout (another intro): the subtitle is shifted
  - an offset that grows evenly (25 vs 23.976 fps): the subtitle is rescaled
  - offsets that disagree, or text that does not match the speech (another cut): the subtitle is replaced with a Whisper transcript in the same run
  PlexMind's own translations of that video are shifted or rescaled with it, or removed so translation redoes them from the new source. Subtitles with no audio in their language are compared with the cue timing of a verified subtitle for the same video. Originals always go to quarantine. Free checks (a subtitle running past the end of the video, covering under half of it, or a non-English default audio track) put the most suspicious files first. Each file is checked once, and again only if it changes; up to `SUBTITLE_SYNC_MAX_PER_RUN` (200) per run.
- The Maintenance page shows the results, lists videos whose default audio is not English, and sets what happens to an out-of-sync subtitle: fix automatically (default), only report, or don't check (`SUBTITLE_SYNC`).
- Transcription waits until llama.cpp reports its model unloaded before starting Whisper.
## v1.0.1 - 2026-12-04

- Transcription had failed every day since an Unraid update recreated the Whisper container on Docker's default network, where PlexMind cannot find it by name. The Docker broker now puts Whisper and llama.cpp back on PlexMind's own networks each time it starts them.
- Transcription unloads the llama.cpp model before starting Whisper. llama.cpp keeps its model loaded after translation, and a 12B model and Whisper turbo do not fit on a 12 GB GPU together, so Whisper crashed with "CUDA out of memory". The model loads again on the next recommendation or translation request. Without llama.cpp's router mode, an on-demand llama.cpp is stopped instead.

## v1.0.0 - 2026-11-10

- A short README; reference material moved to `docs/` (models, configuration, architecture, API and command line, upgrading). SECURITY.md describes Sign in with Plex and the generated keys.
- Sign in with Plex always shows an "Open Plex sign-in" link, so a blocked pop-up no longer leaves you with nothing to click.
- The Unraid template uses the `:latest` image, so Unraid offers updates after each release. Existing installs: set Repository to `ghcr.io/finechainesium/plexmind:latest` once.

## v0.9.15 - 2026-11-10

- Simpler install, on the way to 1.0:
  - Sign in with Plex: the dashboard and `setup.sh` use Plex's own sign-in link, so there is no token to find and paste. On first run it connects PlexMind to the server the account owns (asking which, if there are several); after that it is the dashboard login, for the server owner only. An API key still works for scripts.
  - The API key and webhook secret are generated on first start and kept in `data/secrets.json`; setting them yourself still works and wins.
  - `setup.sh` finds your Movies and TV folders from your Plex libraries (translating paths when Plex runs in Docker), picks a model for your GPU and downloads it with a checksum check, and writes a `.env` of about ten lines instead of a hundred. `setup.sh --model DIR` only fetches the model, for Unraid.
  - `.env.example` has the 7 settings people change; the full list moved to `docs/CONFIGURATION.md`. The Unraid template drops the Plex token, URL, keys and other settings that have defaults.
  - The Docker broker's allowed containers now follow `WHISPER_CONTAINER_NAME` and `LLAMA_CPP_CONTAINER_NAME`.
- Model Trial: the Model Advisor card can try any model in the models folder on this GPU before you switch. It runs the subtitle batches translation really sends (same prompts and checks) in up to two of your languages, plus a recommendation request, next to the model in use, and shows GPU memory, speed, unusable batches, rejected lines, word-for-word idioms, Simplified characters in Traditional Chinese, and invented or malformed picks. Translation pauses during a trial and resumes after. A model that fails (too much memory, too slow, or broken replies) cannot be selected.
## v0.9.14 - 2026-11-10

- Recommendations no longer stay stuck when someone ignores them. A set nobody watched from was kept forever, so 23 of 25 users were skipped in a recent run, some with picks from April; now a set older than `REC_REFRESH_DAYS` (25) is replaced either way.

- Dashboard fixes from an audit of every control:
  - Per-user Generate now also sends the recommendations to Plex, and says so.
  - Start uses the max runtime shown under Schedule (0 runs until done) instead of a hidden 60-minute limit.
  - Starting a job that is already running attaches to it instead of showing an error, and the scheduler no longer logs that as a failed launch.
  - Dates labelled UTC are shown in UTC.
  - The Plex card checks Plex itself; the header says Offline rather than Demo Mode; a Plex error no longer marks the API offline.
  - Maintenance cards say quarantine instead of delete, and the latest audit report is shown on the Maintenance page.
  - Settings: the API key is marked required, Test Connection checks the key, and saving handles errors.
  - Clearer wording for schedules, target languages, Whisper standby, the GPU card, Generate All waits and the Model Advisor (GiB, Refresh with a time, fixed list explained); shared Plex users are labelled Shared.
## v0.9.13 - 2026-11-09

- New logo: a P with a brain inside.
- Choose the model from the dashboard's Model Advisor card. It lists every GGUF in `LLAMA_CPP_MODELS_DIR`, remembers the last one used, and applies to recommendations at once and to translation at its next file. Compose now runs llama.cpp in router mode; `LLAMA_CPP_MODELS_DIR` replaces `LLAMA_CPP_MODEL_PATH`, and a model's name is its file name without `.gguf`.

- Default model is now Gemma 4 12B (`gemma-4-12b-it-Q5_K_M`), for translation and recommendations. PlexMind stays model-agnostic: any GGUF llama.cpp can load works. Installs relying on the Compose default must download the new file (see the README) or set `LLAMA_CPP_MODEL_ALIAS` to keep Qwen 3.5 9B.

## v0.9.12 - 2026-11-09

- Only call a recommendation a hidden gem if it really is little known: few TMDB votes for its type, low current popularity, not part of a film series, not a long-running show, and not trending.

## v0.9.11 - 2026-11-09

- Translate what people are watching first: the next episodes after each active viewer, then shows being watched, recently added titles, anything watched before, and the rest. Videos using an embedded or Plex subtitle share the same queue.
- Give the translation model the title, genres, synopsis and character names from Plex, plus the last few finished lines, and end batches at sentence breaks.
- Tell the model to translate slang and innuendo by meaning and to keep each line's words in its own line. A batch containing junk or a line far too long or short for its English is redone one line at a time.

## v0.9.10 - 2026-11-09

- Recommendations now score each candidate against the individual watched titles it most resembles, instead of one averaged taste profile. Candidates also come from TMDB's similar and recommended lists, watched titles count by how much of them was watched, rewatches, star ratings and thumbs up or down, the top picks keep some variety, and each reason names the titles a pick actually matched.

## v0.9.9 - 2026-11-08

- Add a Throttle page to the dashboard: switch each sensor on or off, set its limit and see its current reading. Saved limits replace the `THROTTLE_*` settings and reach running jobs, including one already held.

## v0.9.8 - 2026-11-08

- Translate videos that have no English `.srt` file from an English text subtitle inside the video or held by Plex. The source stays in PlexMind's data folder, so Plex does not list a second English subtitle. Picture subtitles (PGS, VobSub) cannot be used.

## v0.9.7 - 2026-11-08

- Hold transcription, translation, maintenance and recommendation jobs while the server is too hot or short of memory, with a separate limit for each of GPU, CPU, NVMe, hard drive temperature and RAM (`THROTTLE_*`; blank turns a sensor off, and all are off by default). Jobs resume once every enabled sensor has cooled by `THROTTLE_RESUME_MARGIN`.

## v0.9.6 - 2026-11-07

- Skip transcribing or translating a video that already has a full subtitle in that language anywhere Plex can show it: a track embedded in the file, or any subtitle Plex lists for it, including ones Plex downloaded itself. Before, only `.srt` files beside the video counted. Forced tracks never count, and languages match on their base (any Spanish covers `es-MX`, any Chinese `zh`). Answers are cached per file for `SUBTITLE_INVENTORY_TTL_HOURS` (24). On the author's library this skips about half of the queued translations.

## v0.9.5 - 2026-11-07

- Upgrade the base image's Alpine packages at build time: zlib 1.3.2 (CVE-2026-4738, critical) failed the v0.9.4 release scan.
- Watermark: put the cue after a UTF-8 byte-order mark, and leave UTF-16 and other non-UTF-8 subtitles untouched (logged as skipped) instead of corrupting them.
- Dedup: never weigh a job's in-progress `Title.ai.srt`, `.ai-<lang>.srt` or `translate_tmp` file (a crashed transcription's partial could get a user's untagged `Title.srt` quarantined); count UTF-16 cues; read `Title.hi.srt` as Hindi.
- PGS cleanup: PlexMind's own Whisper/LLM subtitles no longer replace authored image subtitles unless `PGS_CLEANUP_ALLOW_GENERATED=1`, and a regular or SDH replacement needs at least 20 cues.
- Job control: the control server sees a job started with `docker exec` and no longer deletes its PID file; `stop-job.sh` signals only a process running the job's script, never whatever now owns a stale PID.
- Ordering fixer: treat whitespace-only lines as cue separators and keep position tags after the end time.
- `repair_srt_timestamps.py`: skip non-UTF-8 files instead of mangling them, require the real media lock, keep file ownership, and continue past unreadable files.
- Audit and dashboard: count subtitles the way transcription does, read translation targets from `TARGET_LANGUAGES`, and label the quarantine count as videos.
- A translation run still going when its next window opens now counts for that window, instead of deferring on its own GPU load all night.

## v0.9.4 - 2026-11-07

- Tagged but not published: the release image vulnerability scan failed on zlib in the base image. Its changes ship in v0.9.5.

## v0.9.3 - 2026-11-03

- Never recommend a title Plex marks as watched for the user (any view of a movie, any watched episode of a show). Watched titles were only taken from the last `HISTORY_LIMIT` history entries, where every episode is one entry, so a title watched long ago was recommended again.

## v0.9.2 - 2026-11-03

- Remove an old watchlist pick that has left the library (watched and deleted, say) by finding it on the watchlist itself; before, it could not be resolved and stayed on the watchlist for good. New picks are tracked by their Plex GUID, which still identifies them after they leave the library.

## v0.9.1 - 2026-11-03

- Pause a running translation for the transcription window and the monthly recommendation batch instead of letting its backlog block both; it resumes from its checkpoint afterwards. A stop from the dashboard is not resumed.
- Stop an idle on-demand llama.cpp before transcription so Whisper gets the GPU memory.
- Retry a skipped or failed monthly recommendation batch hourly (`MONTHLY_RETRY_HOURS`, `MONTHLY_RETRY_LIMIT`) instead of waiting a month.
- Transcribe the English audio track when a file has one, even when it is not the first track. Files with a Japanese track first and an English dub (Cyberpunk: Edgerunners) were transcribed from the Japanese track: the ffmpeg track specifier the script relied on does not parse on ffmpeg 8. The profiler, extraction and confidence check now all use the same track.
- Trust an English audio tag instead of profiling, and decide a file's language by a majority of the profiler's samples rather than the first non-English one; a sample Whisper could not answer no longer counts as English.
- Retry a permanently failed transcription after `TRANSCRIBE_FAILED_RETRY_DAYS` (default 30).
- Keep the first cue's timing when collapsing a repeated-line hallucination instead of stretching one cue over the whole run.
- Accept an audio chunk with no speech in a long video instead of failing the file; stop, without marking the video failed, when Whisper itself is down; check ffmpeg's exit status before transcribing extracted audio.
- Count only a full subtitle as "already subtitled": a forced-only track, an unfinished `.ai.srt` or a sibling video's file no longer skip a video, and an untagged `Title.srt` now does.
- Remove a stale recommendation sentinel instead of waiting on it forever.
- Recommendations: match LLM titles that carry a year or type suffix and top up a short reply from the best candidates; repair a cut-off reply at the last complete pick; never recommend titles marked watched or disliked; apply `SUPPRESSION_DAYS` when reading shown titles; keep TV candidates in the prompt for movie-heavy users; report a batch where every user failed as failed; refuse an unknown user ID instead of using the admin's history; keep a friend's new playlists when deleting old ones fails.

## v0.9.0 - 2026-11-01

- Run PlexMind as one container: the dashboard/API, recommendation worker, scripts controller and Docker broker now share one `plexmind` image, started and restarted by `supervisor.py`. The `plexmind-scripts` and `plexmind-docker-broker` images are no longer published.
- The scripts controller and Docker broker listen on 127.0.0.1 only; the API and recommendation worker still run as uid 1000.
- `PLEXMIND_CONTROL_TOKEN` and `PLEXMIND_BROKER_TOKEN` are generated at each start when blank; `SCRIPTS_API_URL` and `DOCKER_BROKER_URL` are set internally.
- The Unraid template is now the whole PlexMind: it mounts media and the Docker socket and sets `--stop-timeout=40`. Keep port 8000 off the internet (see SECURITY.md).

## v0.8.23 - 2026-10-29

- Size each translation request's token budget to its cues instead of a flat 256 tokens per batched cue (768 per single cue), growing it on each retry. A reply that loops on sung lyrics now stops within seconds instead of running for about 40 s.
- Retry a single-cue reply cut off at the token limit instead of publishing it; the last attempt gets all of `LLAMA_CPP_MAX_TOKENS`, so no cue has less room than before.

## v0.8.22 - 2026-10-29

- Rebase the API, scripts and broker images on `python:3.13.18-alpine`; the August base image failed the release vulnerability scan.
- Translate up to `TRANSLATION_BATCH_CUES` (default 8) cues per llama.cpp request, falling back to per-cue requests for any cue the batch does not deliver.
- Keep a cue in the source language instead of failing the whole file when it cannot be translated; fail only past `TRANSLATION_MAX_FALLBACK_PCT`. Skip the watermark cue and restate the target language for zh.
- Retry llama.cpp "peg-native" output errors with a new seed instead of stopping the file.
- Start llama.cpp on demand and stop it after `LLAMA_IDLE_STOP_MINUTES` idle; `/health` reports it as standby; default `--parallel 1`.
- Quarantine instead of deleting for PGS cleanup, leftover partial transcripts and encoding repair; stop forced/SDH SRTs counting as full replacements.
- Fix watermarking and encoding detection under BusyBox, the transient-failure retry counter, and the SRT ordering fixer.
- Redact secrets from access logs and TMDB/OMDb/TVDB errors; compare tokens as bytes.
- Sample GPU load several times so batch runs do not back off on their own llama.cpp load; a held script lock no longer uses up the day's window.
- Stop the whole job process group on stop, and stop Whisper before the cleanup report.
- Bind llama.cpp and Whisper host ports to 127.0.0.1 by default (`LLAMA_CPP_BIND_ADDRESS`, `WHISPER_BIND_ADDRESS`); give Whisper its own tmp volume; add `no-new-privileges` to the scripts and broker services.
- Fix watchlist ownership races, friend-account collection removal, session revocation, blocking Plex calls on the event loop, and permanent OMDb error caching.

## v0.8.21 - 2026-10-29

- Tagged but not published: the release image vulnerability scan failed on the old base image. Its changes ship in v0.8.22.

## v0.8.20 - 2026-08-15

- Route scheduled media work through the authenticated worker instead of the API-local runner.
- Add narrow broker-backed NVIDIA utilization telemetry and fail closed when telemetry is unavailable.
- Move recommendation batches to a durable singleton queue worker and remove implicit duplicate Plex sync.
- Persist worker idempotency and validate worker process identity across restarts.
- Repair API/worker response parity, state ownership checks, stable Plex identities, and transactional playlist rollback.
- Pin build/runtime images and GitHub Actions; publish API, scripts worker, and broker as one release set.
- Add post-remediation blast-radius integration regression coverage.

## v0.8.19 - 2026-08-15

- Closed the dashboard API-key disclosure and introduced short-lived authenticated sessions.
- Added authenticated/idempotent worker control and an allowlisted Docker lifecycle broker.
- Moved media writes out of the API container and made worker/GPU locking cross-container.
- Persisted scheduler receipts, recommendation jobs, and verified local process identity.
- Removed implicit PGS deletion and exposed per-file partial failures.
- Made Plex replacement transactional and LLM recommendations candidate-allowlisted.
- Added collision-safe media resolution, atomic state writes, HTTPS metadata traffic,
  pinned direct dependencies/images, release verification, SBOM, and provenance.
- Corrected browser-only schedule wording, endpoint fallback, Whisper artifact/state/model truth.

## v0.9.1 - 2026-11-03

- Complete the production-hardening audit and deploy the API, recommendation worker, scripts worker, and authenticated Docker broker with end-to-end health verification.
- Discover translation targets from the worker's configured language list instead of hard-coding Chinese and Mexican Spanish in the dashboard.
- Read the displayed llama.cpp model, translation window, timezone, and zero-valued cron fields from runtime scheduler configuration instead of stale UI assumptions.
- Make storage reporting tolerate media-filesystem latency, validate returned capacity data, and retain the last successful reading across transient failures.
- Parse shared statistics as a strict numeric data format, preserve safe subtitle modes, and support configured media ownership.
- Make PGS cleanup and its audit language-aware so an unrelated text subtitle cannot authorize deletion.
- Serialize and validate worker controls, expose broker-backed health, and rate-limit bounded browser sessions.
- Lock standalone subtitle mutation tools, use atomic timestamp/order repairs, and archive originals safely.
- Add read-only setup preflight, wire documented settings, and expand regression coverage across the hardened suite.
- Keep PGS cleanup logs separate from the numeric deletion count so standalone and full-maintenance results remain accurate.
- Align packaging regression coverage with the HttpOnly-session security contract that forbids persisting raw API keys in browser storage.
- Accept short invariant translations while rejecting substantial unchanged dialogue, and record cue-level rejection diagnostics without duplicate log lines.
- Validate library SRT files with a strict timestamp parser, distinguish structural audits from generated-output quality policy, and add an atomic timestamp repair utility with original-file archives.
- Preserve intentional job stops as interrupted runs and use durable absolute paths for recommendation-worker state.
- Keep the PlexMind API card online during jobs by separating `/health/live` reachability from slower dependency health.
- Populate the Whisper model dropdown from models actually present in the mounted local cache, and disable transcription when the configured model is unavailable.
- Remove unwired language-detection and re-translate toggles, and clarify the destructive duplicate-subtitle action label.
- Separate host media bind paths from fixed in-container scan roots and fail closed on missing, unreadable, identical, or unexpectedly empty roots.
- Add Movies and TV mappings to the Unraid template and expose media inventory through scripts health.
- Wait for cold llama.cpp startup, preserve failed job results, and stop only sidecars started by the current job.
- Use one canonical llama.cpp base URL, keep the shared recommendation service externally managed by default, and remove brittle Docker bridge rewriting.
- Consolidate application and scripts-sidecar builds on the root `scripts/` tree and add packaging, path, sidecar, readiness, and Plex-section regression tests.
- Discover Plex video sections by media type instead of assuming the titles `Movies` and `TV Shows`.
- Repair 16 affected live subtitle files to media ownership and mode `0644`; verify a new 1,661-cue transcription finalizes as UID/GID `99:100` with no root-owned mode-`0600` SRT files remaining.
- Verify all shell and Python regressions plus a full 8,003-video/17,522-SRT library audit with zero invalid SRTs, zero language-safe PGS cleanup candidates, and zero sampled encoding issues.

## v0.8.18 - 2026-06-07

- Replace uncompressed Whisper WAV uploads with compressed 16 kHz mono MP3 extraction and segmented uploads above 50 MB to avoid large-audio ASR crashes.
- Add a 12 GB Whisper sidecar memory limit and expose transcription upload controls in Compose and `.env.example`.
- Move bundled PlexMind sidecar host ports away from common conflicts: llama.cpp defaults to `11435`, Whisper defaults to `9001`, while internal container ports remain unchanged.
- Finish llama.cpp drift cleanup in setup, Unraid template, security docs, scheduler GPU fallback defaults, and app fallback URLs.
- Rebuild and recreate the live PlexMind containers with the updated images, port map, and live `.env` values.
- Add subtitle readability formatting for future transcription output: two-line visual reflow, conservative oversized-cue splitting, and high-CPS protection.

## v0.8.17 - 2026-04-17

- Move transcription and translation launch windows into the PlexMind scheduler so subtitle scripts run once per configured daily window.
- Add script lifetime stats to the dashboard from persisted transcription and translation counters.
- Improve Plex user discovery with a persistent cache, local account fallback, and optional admin username override.
- Align bundled Ollama and Whisper sidecar container defaults, persistent cache paths, health probing, and UTC scheduling defaults.

## v0.8.16 - 2026-04-14

- Add a current-session recommendation batch log alongside transcription, translation, and maintenance logs.
- Expose recommendation log status and log endpoints for the dashboard Logs page.
- Include Recommendations in the Logs job picker and record manual or scheduled recommendation batch progress to `/app/data/recommendations.log`.

## v0.8.15 - 2026-04-14

- Rewrite the README with clearer product positioning, setup flow, architecture, API, security, and dashboard documentation.
- Document local AI dependencies including Ollama models, Whisper ASR webservice, Whisper model/device settings, and the Compose Whisper profile.

## v0.8.14 - 2026-04-14

- Limit dashboard script progress logs to the latest session for each selected job instead of showing retained historical log output.
- Keep full retained log files on disk while marking API log responses as current-session views.

## v0.8.13 - 2026-04-14

- Sync the transcription language fix into the API image scripts directory so GUI-launched transcription uses the same logic packaged for sidecar scripts.

## v0.8.12 - 2026-04-14

- Use primary audio stream language metadata before falling back to Whisper profiling so Japanese audio is not forced through English transcription.
- Infer profiler language from Whisper JSON text when the API omits an explicit language field.
- Score transcription confidence with the detected language instead of always forcing English.

## v0.8.11 - 2026-04-14

- Serve the existing PlexMind icon at `/favicon.ico` so browser favicon requests no longer return 404.

## v0.8.10 - 2026-04-13

- Replace the Logs grid with a job dropdown so only the selected script log is loaded.
- Default the Logs page to a running job or the most recently updated log session.
- Cap dashboard and API log reads at 500 lines to avoid large log payloads.

## v0.8.9 - 2026-04-13

- Start the Whisper sidecar container before transcription and stop it when transcription exits or is terminated.
- Start the Ollama sidecar container before translation and stop it when translation exits or is terminated.
- Add Docker socket access for PlexMind-managed scripts so sidecar lifecycle control works from containerized runs.

## v0.8.8 - 2026-04-13

- Use the PlexMind logo asset in the dashboard sidebar brand mark.

## v0.8.7 - 2026-04-13

- Add the PlexMind Unraid icon asset used by the template.
- Add Unraid Docker labels for WebUI and icon discovery so existing containers can show the WebUI dropdown entry after recreation.

## v0.8.6 - 2026-04-13

- Replace the redundant Jobs sidebar page with a Logs page that tails PlexMind-managed script logs from transcription, translation, and maintenance jobs.
- Keep old `#/jobs` links routed to the new Logs page.

## v0.8.5 - 2026-04-13

- Fix the Unraid Docker template WebUI target so the Docker tab opens the PlexMind dashboard at `/` instead of the API docs path.
- Update the PlexMind template release metadata to the `v0.8.5` release line.

## v0.8.4 - 2026-04-13

- Add hash-routed dashboard pages so sidebar pages reload back to their current page instead of resetting to Dashboard.
- Add a Jobs sidebar page backed by `/api/scripts/jobs` for PlexMind-controlled script job status.
- Add job catalog metadata in the local PlexMind runner for titles, groups, descriptions, page targets, destructive flags, log presence, and running state.

## v0.8.3 - 2026-04-13

- Route generated Unraid schedule helper commands through the PlexMind `/api/scripts/{job}/start` API so scheduled script runs share PlexMind status, logs, limits, and stop controls.
- Fix transcription confidence parsing so timestamped log output from `score_confidence` cannot be captured as the numeric score.
- Align script headers and runtime log banners on the `v0.8.3` PlexMind release line.

## v0.8.2 - 2026-04-13

- Protect the one-time playlist migration endpoint with the configured PlexMind API key.
- Render dashboard toast messages as text content to avoid HTML injection from dynamic error strings.
- Serialize JSON persistence updates with a shared lock and atomic temp-file replacement.
- Raise the GUI script-start rate-limit default from `5/hour` to configurable `SCRIPT_START_RATE_LIMIT`, default `60/hour`, to avoid normal Unraid retries hitting HTTP 429.
- Fall back to the Docker bridge gateway for Whisper when legacy bridge DNS cannot resolve `whisper` or `whisper-asr-webservice`.

## v0.8.1 - 2026-04-13

- Align the dashboard, FastAPI metadata, package metadata, and script runtime banners on the `v0.8.1` release line.
- Replace the old standalone script `2.0` labels with PlexMind release-line versions so script logs and docs no longer imply a separate production-ready major version.

## v0.8.0 - 2026-04-12

- Add a live Whisper ASR health probe to `/health` using the configured `WHISPER_API_URL`.
- Replace the static Whisper dashboard placeholder with real Ready/Offline/Not checked state.
- Show an explicit pending-restart state when the dashboard is newer than the running API process.

## v0.7.1 - 2026-04-12

- Make script job log polling resilient to transient API/proxy disconnects by backing off and resuming instead of appending repeated `Failed to fetch` lines every 3 seconds.
- Keep already-running transcribe/translate jobs attached to the existing log poller without raw 409 JSON or duplicate polling intervals.
- Fix maintenance already-running handling so maintenance jobs show a toast instead of referencing the transcribe/translate log element.

## v0.7.0 - 2026-04-12

- Run transcription, translation, and maintenance jobs directly from the PlexMind API container by default, with the optional scripts sidecar still supported via `PLEXMIND_SCRIPT_MODE=sidecar`.
- Package `/app/scripts` plus `curl`, `jq`, and `ffmpeg` into the API image, and mount Movies/TV paths into the API service for GUI-launched script jobs.
- Fix recommendation generation in the dashboard so long runs do not trip a 60-second timeout and incorrectly flip the UI into demo mode.
- Persist generated recommendation history and load the Recent Recommendations section from real generated results instead of mock/demo data.
- Add maintenance job execution through the GUI with confirmation prompts for destructive dedupe, PGS cleanup, and all-maintenance runs.
- Update the live container to `mode=local` script execution with `/app/scripts`, `/media/movies`, `/media/tv`, `curl`, `jq`, and `ffmpeg` available.
- Harden the default browser surface by disabling wildcard CORS unless `CORS_ORIGINS` is explicitly configured.
- Fall back from run-all SSE to job-status polling when the browser/proxy drops the job stream.
- Treat already-running transcribe/translate jobs as attach-to-log states in the dashboard instead of showing raw 409 JSON.
- Stop duplicating script log lines on future local/sidecar script starts by letting scripts write `LOG_FILE` once and sending stderr to the log.
