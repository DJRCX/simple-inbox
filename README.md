# Simple Inbox

Save a public video link or upload a screenshot and reopen it to see the
original source and extracted text. PDF uploads, video frame text extraction,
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

Choose **Upload image** to save a PNG, JPG, or WebP up to 10 MB. The image is
stored locally and sent to Groq for a short description and text extraction.
Set `GROQ_API_KEY` before starting the app to enable extraction. Failed
extractions remain in the inbox and can be retried or deleted. Deleting an
image item also removes the local file.

The local server has no authentication and uses a single worker. Keep it bound
to localhost and submit only trusted public links; do not expose it directly
to the internet. The initial video host and every subtitle redirect destination
are checked for public addresses. yt-dlp handles its own video metadata and
audio redirects, so this is not a sandbox for untrusted URLs.

| Environment variable | Default | Purpose |
| --- | --- | --- |
| `DATABASE_PATH` | `data/simple_inbox.db` | SQLite file for the inbox |
| `UPLOAD_DIR` | `data/uploads` | Local directory for original uploaded images |
| `GROQ_API_KEY` | Unset | [Groq API key](https://console.groq.com/keys) for image extraction and optional video transcription |
| `GROQ_WHISPER_MODEL` | `whisper-large-v3-turbo` | Model sent to Groq's audio transcription endpoint |
| `GROQ_VISION_MODEL` | `meta-llama/llama-4-scout-17b-16e-instruct` | Model sent to Groq's image extraction endpoint |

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
