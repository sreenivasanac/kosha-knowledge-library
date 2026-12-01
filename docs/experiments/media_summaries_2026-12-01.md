# Media summaries: photos and videos (1 Dec 2026)

Question: can one cheap model call say what a photo or video is about, well
enough for search and tagging, without copying out all its text?

Run on the live library with `kosha/media_text.py` as it is now, nothing saved.
Total spent: $0.05.

## Photos (36, random; a third from posts with under 120 characters of text)

- Model: `openai/gpt-6-luna`, picture scaled to 1,024 px, the post's text as context.
- All 36 answered in the expected form. Each gave the idea of the picture (which
  diagram, which tool, what the chart shows) with a title and key terms, not a text dump.
- Cost: $0.00017 a photo on average (2.5–3.5 s each).

## Videos (32: 21 English, 5 Tamil, 4 other languages, 2 over ten minutes)

| Route | When | Cost per clip |
| --- | --- | --- |
| Transcript of the first 10 minutes + two frames (15 % and 60 %) + post text → `gpt-6-luna` | English speech | $0.0002–0.0023 (Whisper $0.0002 a minute + one summary call) |
| Two frames + post text → `gpt-6-luna` | nothing spoken | about $0.0002 |
| Whole clip → `gemini/gemini-3.1-flash-lite` (0.5 frames a second, low detail) | tested on every clip without an English transcript | $0.0006–0.0026 |

Findings:

- 19 of 32 clips had no speech (music, screen recordings, silence). On those,
  two frames and the whole-clip model gave the same summary; frames cost about a third.
- Whisper large-v3-turbo was unusable on the Tamil clips (one came back as
  repeated nonsense in another script, one as a single wrong English line),
  and the speech filter found "no speech" in a street interview. The video model
  understood all of them.
- One whole-clip call did not return JSON; the frames route is the fallback.
- A 45-minute interview cost $0.0022 with only its first ten minutes transcribed,
  and the summary still named the speaker and the argument.

Decision: English speech → transcript and frames; nothing spoken → frames;
speech that is not English, or a post in another language with no transcript →
the video model, up to ten minutes and 15 MB, falling back to frames.

## Backfill (1 December 2026)

Run over the whole library: 4,074 pictures, 2,448 videos up to ten minutes
(787 with a transcript and a summary, 1,661 with nothing spoken and a summary
only, 158 of those from the video model). Eight videos could not be downloaded
(503, 403, 404). Cost: $1.79 for summaries, $0.50 for transcription.

One finding changed the code. Whisper large-v3-turbo on DeepInfra returned an
empty transcript when the post's text was sent as its `prompt`, so spoken
videos were stored as "no speech" and the minutes were still charged. The
transcriber now gets no prompt. Do not add one back without testing it on
clips that are known to have speech.

Not covered: 279 videos over ten minutes (made on demand), 139 LinkedIn videos
and 42 X pictures with no file or address to fetch, and LinkedIn documents.
