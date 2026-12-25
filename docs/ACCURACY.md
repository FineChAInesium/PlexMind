# How accurate the transcripts are

We compared PlexMind's English transcripts with the subtitles people made for the same videos: 33 videos from 32 shows and one film, 22 hours, 162,000 spoken words (version 1.0.7, December 2026, Whisper turbo).

| Of the words in the human subtitle | Share |
|---|---|
| PlexMind wrote the same word | 90.4% |
| PlexMind wrote another word | 4.5% |
| PlexMind wrote nothing | 5.1% |

PlexMind also wrote words the human subtitle does not have: 7.6% on the same count. All three kinds of difference together, for the median video: **14.5%** of words.

## The same count between people

From published measurements:

| Compared | Words that differ |
|---|---|
| Two careful professional transcripts of the same phone calls | 4.1 to 4.5% |
| A professional transcription service, calls between strangers | 5.1 to 5.9% |
| The same, calls between friends and family | 6.8 to 11.3% |
| Quick professional transcription | 9.6% |
| Crowd workers | 17 to 23% |
| Broadcast TV subtitles and a word-for-word transcript of the programme | about 33% (26% is words left out) |
| **PlexMind and the human subtitle (our test, median video)** | **14.5%** |

## How we read it

- A subtitle is not a word-for-word record. People shorten speech and drop fillers, which is why broadcast subtitles are a third away from what was said. PlexMind writes what it hears, so most of its "extra" words are speech the subtitler left out.
- The part that cannot be explained that way is where PlexMind wrote another word: 4.5%, about what two careful transcribers disagree on.
- Our estimate of PlexMind's real mistakes is 5 to 10% of words: about a quick professional transcript, behind a careful one. It is an estimate, because nobody has written these shows down word for word.
- It does worse where people talk over each other or over music. In a wider sample of 45 transcripts already in the library, reality shows came to 21.7% and everything else to 15.2%.

## Sources

The published figures are for English telephone calls and British broadcast TV, not for the films and shows we measured, so take the comparison as a guide. They come from [Stolcke and Droppo, 2017](https://arxiv.org/abs/1708.08615) (transcribers), [Novotney and Callison-Burch, 2010](https://www.cis.upenn.edu/~ccb/publications/automatic-speech-recognition-with-non-expert-transcription.pdf) (crowd workers) and [Bell et al., 2015](https://www.cstr.ed.ac.uk/downloads/publications/2015/bell15_mgb_challenge.pdf) (broadcast subtitles).

## With the speech router

These figures are for Whisper, which PlexMind uses unless the optional speech router is switched on. What the router's two other models measured against Whisper, for English and for Chinese, is under [Speech router](CONFIGURATION.md#speech-router).
