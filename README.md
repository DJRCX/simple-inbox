# Simple Inbox

Save a public video link or upload a screenshot or PDF and reopen it to see the
original source and extracted text. Video frame text extraction
and the MCP server are not yet included in this
[project charter](Simple-Inbox-Project-Charter.md) release.

## Run locally

Requires Python 3.10 or newer:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
set -a; source .env; set +a
uvicorn app.main:app
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). Paste a public video URL
with captions and choose **Save link**, then click the saved item's title to
open it. Processing happens in the background. If the video cannot be read,
the item stays in the inbox with an explanation and a **Retry** option.

Choose **Upload image or PDF** to save a PNG, JPG, WebP, or PDF up to 10 MB.
Images are sent to Groq for a short description and text extraction, which
requires `GROQ_API_KEY`. PDF text is extracted locally with page references;
when a key is configured, up to the first 8,000 characters are sent to Groq
for a short summary. If Groq is not configured or is unavailable, the summary
uses an excerpt instead. PDFs need selectable text; scanned PDFs are not
OCRed. Failed extractions remain in the inbox and can be retried or deleted.
Deleting an upload also removes the local file.

The local server has no authentication and uses a single worker. Keep it bound
to localhost and submit only trusted public links; do not expose it directly
to the internet. The initial video host and every subtitle redirect destination
are checked for public addresses. yt-dlp handles its own video metadata and
audio redirects, so this is not a sandbox for untrusted URLs.

| Environment variable | Default | Purpose |
| --- | --- | --- |
| `DATABASE_PATH` | `data/simple_inbox.db` | SQLite file for the inbox |
| `UPLOAD_DIR` | `data/uploads` | Local directory for original uploaded images and PDFs |
| `GROQ_API_KEY` | Unset | [Groq API key](https://console.groq.com/keys) for image extraction, optional PDF summaries, and optional video transcription |
| `GROQ_WHISPER_MODEL` | `whisper-large-v3-turbo` | Model sent to Groq's audio transcription endpoint |
| `GROQ_VISION_MODEL` | `qwen/qwen3.8-27b` | Model sent to Groq's image extraction endpoint |
| `GROQ_TEXT_MODEL` | `llama-3.1-8b-instant` | Model used to summarize PDF text |

The fallback downloads a supported audio file (or an MP4 if no audio-only track
is available) and sends it to Groq, subject to the 25 MB free-plan upload limit.
If the fallback is off and a video has no readable subtitle track, the item
keeps its extracted description and is marked failed with a reason.

## Supported platforms

| Platform | Public video links |
| --- | --- |
| YouTube | Individual videos. Some require a JavaScript runtime and extra components; see the [yt-dlp setup guide](https://github.com/yt-dlp/yt-dlp/wiki/EJS). |
| Facebook | Individual videos and reels when Facebook serves the media without sign-in. Some reels do not provide usable audio. |
| Instagram | Reels and single-video posts, not carousels. |
| X / Twitter | Video posts. For posts with multiple videos, use a specific video URL, such as one ending in `/video/1`. |
| TikTok | Individual videos when TikTok allows access from the server. |
| Threads | Public links on `threads.com` and `threads.net` are not supported. |

Use a link to one video rather than to a playlist or carousel. Social media
posts rarely expose public captions, so set `GROQ_API_KEY` for transcripts when
captions are missing and downloadable audio is available. Private and sign-in-only
links are not supported, and platforms may rate-limit or block requests from
the server's IP even for public posts.

## Tests

```sh
python -m pytest -v
```

The tests use an isolated SQLite file and mock external services.
