# Simple Inbox

Save a public video link or upload a screenshot or PDF and reopen it to see the
original source and extracted text. Connect an AI client to search, read,
or delete saved items through MCP.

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
| `GROQ_TEXT_MODEL` | `openai/gpt-oss-20b` | Model used to summarize PDF text |

The fallback downloads a supported audio file (or an MP4 if no audio-only track
is available) and sends it to Groq, subject to the 25 MB free-plan upload limit.
If the fallback is off and a video has no readable subtitle track, the item
keeps its extracted description and is marked failed with a reason.

## Optional Supabase mode

The default is SQLite and local uploads with no account required. Setting
`SUPABASE_URL` switches the entire app to Supabase Auth, Postgres, and private
Storage. It does not move your existing SQLite items or local files.

1. Create a Supabase project and run
   [`supabase/migrations/001_initial.sql`](supabase/migrations/001_initial.sql)
   in the project's SQL Editor (or apply it through the Supabase CLI). This sets
   up the items table, search indexes, row-level access rules, and private
   `simple-inbox` bucket.
2. Enable email/password sign-in in Supabase Auth, and configure the Site URL
   and allowed redirect URLs for your Simple Inbox origin (for local testing,
   `http://127.0.0.1:8000`). If email confirmation is enabled, users confirm via
   email before signing in.
3. Set the following variables and restart Uvicorn. Open Simple Inbox to sign up
   or sign in; each account has a separate inbox.

| Environment variable | Purpose |
| --- | --- |
| `SUPABASE_URL` | HTTPS project URL, such as `https://your-project.supabase.co`. HTTP is allowed only for localhost, `127.0.0.1`, and `::1`. |
| `SUPABASE_PUBLISHABLE_KEY` | Public project key (`sb_publishable_...`); falls back to `SUPABASE_ANON_KEY` (legacy `anon` key) if unset or blank |
| `SUPABASE_SECRET_KEY` | Server-only project key (`sb_secret_...`); falls back to `SUPABASE_SERVICE_ROLE_KEY` (legacy `service_role` key) if unset or blank. Never share it with clients or commit it. |
| `SUPABASE_STORAGE_BUCKET` | Optional bucket ID; defaults to `simple-inbox`. If choosing a different ID, replace the bucket ID in the migration before applying it. Ensure the configured bucket is private. |

The Supabase-backed app marks all processing items as failed at startup so they
can be retried, just as in local mode. Run one app instance with one worker to
avoid interrupting work in another instance. Supabase sign-in does not sandbox
media extraction: still submit only trusted public links.

## Connect an AI client

In Supabase mode, apply [`002_api_tokens.sql`](supabase/migrations/002_api_tokens.sql)
before using **Connect AI**. Existing Supabase installations only need the new
migration; local SQLite creates the token table on startup.

Open **Connect AI**, create a named API token, and copy the configuration for
Claude Code, VS Code / GitHub Copilot, Antigravity, or Grok Build. The token is
shown only when created. Keep it private: it grants access to search,
read, and permanently delete items in your inbox. You can revoke it from the
same dialog without affecting other tokens or your signed-in session.

The MCP endpoint is `POST /mcp` (Streamable HTTP) with
`Authorization: Bearer <token>`. Supabase mode also accepts a Supabase user
access token, and SQLite mode allows local clients to omit the header.
Keep unauthenticated SQLite instances bound to localhost.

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

## Mobile & Android (Capacitor)

The Android app uses your existing Simple Inbox backend. Set
`ALLOWED_ORIGINS=https://localhost` on the server and restart it; that is the
bundled Android WebView's origin. If you customize the WebView origin, add its
exact origin to the comma-separated allowlist. CORS is not authentication:
use [Supabase mode](#optional-supabase-mode) and HTTPS when hosting publicly.

In the app, tap **Server URL** and enter the backend's HTTPS base URL (for
example, `https://inbox.example.com`, without `/api`). On Android, choose
**Share → Simple Inbox** to save a supported video link, PNG, JPG, WebP, or PDF
(files up to 10 MB). If you aren't signed in, keep the app open and sign in to
save the pending share. The web app still uses its own server by default.

Build the debug APK with Node.js 22, npm, JDK 21, and Android SDK Platform 35
(set `JAVA_HOME` and `ANDROID_HOME` accordingly):

```sh
cd mobile
npm ci
npm run sync
npx cap sync android
cd android
./gradlew assembleDebug
```

The APK is at `mobile/android/app/build/outputs/apk/debug/app-debug.apk`.
Repeat the two sync commands after changing web assets.

## Tests

```sh
python -m pytest -v
node --test tests/ai_markdown_test.cjs tests/mobile_bridge_test.cjs
```

The tests use an isolated SQLite file and mock external services, including Supabase.
