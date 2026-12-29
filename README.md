# Simple Inbox

Save a public video link and reopen it to see the original source, extracted
description and transcript. This is Outcome 1 of the
[project charter](Simple-Inbox-Project-Charter.md); it does not include uploads,
on-screen text extraction, or an MCP server.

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

Which videos work depends on yt-dlp and the source site's current restrictions.
Some platforms (notably YouTube) may require a supported JavaScript runtime and
extra yt-dlp components; see the
[yt-dlp setup guide](https://github.com/yt-dlp/yt-dlp/wiki/EJS). Private and
sign-in-only links are not supported.

The local server has no authentication and uses a single worker. Keep it bound
to localhost and submit only trusted public links; do not expose it directly
to the internet. The initial video host and every subtitle redirect destination
are checked for public addresses. yt-dlp handles its own video metadata and
audio redirects, so this is not a sandbox for untrusted URLs.

| Environment variable | Default | Purpose |
| --- | --- | --- |
| `DATABASE_PATH` | `data/simple_inbox.db` | SQLite file for the inbox |
| `GROQ_API_KEY` | Unset | [Groq API key](https://console.groq.com/keys) for optional transcription when no usable subtitle text is available |
| `GROQ_WHISPER_MODEL` | `whisper-large-v3-turbo` | Model sent to Groq's audio transcription endpoint |

The fallback downloads a supported audio file (or an MP4 if no audio-only track
is available) and sends it to Groq, subject to the 25 MB free-plan upload limit.
If the fallback is off and a video has no readable subtitle track, the item
keeps its extracted description and is marked failed with a reason.

## Tests

```sh
python -m pytest -v
```

The tests use an isolated SQLite file and mock external services.
