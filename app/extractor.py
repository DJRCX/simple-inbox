import html
import ipaddress
import json
import os
import re
import socket
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urljoin, urlsplit

import httpx
from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError


MAX_SUBTITLE_BYTES = 10 * 1024 * 1024
MAX_SUBTITLE_REDIRECTS = 5
MAX_SUBTITLE_SEGMENTS = 1000
MAX_AUDIO_BYTES = 25_000_000
AUDIO_TYPES = {"m4a": "audio/mp4", "mp3": "audio/mpeg", "webm": "audio/webm"}
CUE_TIME = r"(?:\d+:)?\d{2}:\d{2}[.,]\d{3}"
TIMING = re.compile(rf"^({CUE_TIME})\s+-->\s+({CUE_TIME})(?:\s|$)")
INLINE_TIMING = re.compile(rf"<{CUE_TIME}>")
CUE_MARKUP = re.compile(
    r"</?(?:b|i|u|c(?:\.[^\s<>]+)*|v|lang|ruby|rt|font)(?:\s+[^<>]*)?>"
    r"|<(?:\d+:)?\d{2}:\d{2}\.\d{3}>", re.IGNORECASE
)


@dataclass
class Extraction:
    title: str | None = None
    caption: str | None = None
    transcript: str | None = None
    transcript_source: str | None = None


class ExtractionError(Exception):
    def __init__(self, reason, *, title=None, caption=None):
        super().__init__(reason)
        self.title = title
        self.caption = caption


class QuietLogger:
    def debug(self, message):
        pass

    warning = error = debug


def validate_url(url):
    error = "Enter a valid public video URL beginning with http:// or https://."
    url = url.strip()
    if not url or "\\" in url or any(char.isspace() or ord(char) < 32 for char in url):
        raise ValueError(error)
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise ValueError(error) from None
    if (
        parsed.scheme not in {"http", "https"} or not parsed.hostname
        or parsed.username is not None or port == 0
    ):
        raise ValueError(error)
    return url


def require_public_host(url):
    parsed = urlsplit(validate_url(url))
    try:
        addresses = socket.getaddrinfo(
            parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80),
            type=socket.SOCK_STREAM,
        )
    except OSError:
        raise ExtractionError("The video site's hostname could not be resolved.") from None
    if not addresses or any(
        not ipaddress.ip_address(address[4][0]).is_global
        or ipaddress.ip_address(address[4][0]).is_multicast
        for address in addresses
    ):
        raise ExtractionError("Only public video links are supported.")


def milliseconds(timestamp):
    clock, fraction = timestamp.replace(",", ".").split(".")
    seconds = 0
    for part in clock.split(":"):
        seconds = seconds * 60 + int(part)
    return seconds * 1000 + int(fraction)


def subtitle_cues(content, extension):
    if extension == "json3":
        events = json.loads(content).get("events", [])
        for event in events:
            start = event.get("tStartMs")
            duration = event.get("dDurationMs")
            end = start + duration if start is not None and duration is not None else None
            text = "".join(segment.get("utf8", "") for segment in event.get("segs", []))
            yield [text], start, end, bool(event.get("aAppend"))
        return
    content = content.replace("\r\n", "\n").replace("\r", "\n")
    for block in re.split(r"\n[ \t]*\n", content):
        lines = block.splitlines()
        if lines and lines[0].startswith(("NOTE", "STYLE", "REGION")):
            continue
        for index, line in enumerate(lines):
            timing = TIMING.match(line.strip())
            if timing:
                start, end = map(milliseconds, timing.groups())
                text = lines[index + 1:]
                yield text, start, end, any(INLINE_TIMING.search(line) for line in text)
                break


def parse_subtitles(content, extension):
    transcript = []
    previous_cue = []
    previous_end = None
    previous_rolling = False
    for cue, start, end, rolling in subtitle_cues(content, extension):
        lines = []
        for line in "\n".join(cue).splitlines():
            clean = " ".join(html.unescape(CUE_MARKUP.sub("", line)).split())
            if clean:
                lines.append(clean)
        if not lines:
            continue
        shared_time = start is not None and previous_end is not None and (
            start < previous_end or (start == previous_end and (rolling or previous_rolling))
        )
        overlap = min(len(previous_cue), len(lines)) if shared_time else 0
        while overlap and previous_cue[-overlap:] != lines[:overlap]:
            overlap -= 1
        new_lines = lines[overlap:]
        untimed_growth = extension == "json3" and start is None and previous_end is None
        if (shared_time or untimed_growth) and not overlap and previous_cue and new_lines[0].startswith(previous_cue[-1] + " "):
            new_lines[0] = new_lines[0][len(previous_cue[-1]):].lstrip()
        transcript.extend(new_lines)
        previous_cue = lines
        previous_end = end
        previous_rolling = rolling
    return "\n".join(transcript)


def is_hls_track(track):
    return (
        track.get("ext") == "m3u8"
        or (track.get("protocol") or "").startswith("m3u8")
        or urlsplit(track.get("url") or "").path.lower().endswith(".m3u8")
    )


def subtitle_tracks(info):
    tracks = [
        ("subtitles", info.get("subtitles") or {}),
        ("auto_captions", info.get("automatic_captions") or {}),
    ]
    for english in (True, False):
        for source, languages in tracks:
            matches = []
            for language, formats in languages.items():
                is_english = language.lower().replace("_", "-").split("-")[0] == "en"
                if is_english != english or language == "live_chat":
                    continue
                for extension in ("vtt", "srt", "json3", "m3u8"):
                    matches.extend(
                        track for track in formats
                        if track.get("ext") == extension and (track.get("url") or track.get("data"))
                    )
            for track in sorted(matches, key=is_hls_track):
                yield source, track


def fetch_subtitle(client, url, headers=None, *, byte_limit=MAX_SUBTITLE_BYTES):
    require_public_host(url)
    request = client.build_request("GET", url, headers=headers)
    for hop in range(MAX_SUBTITLE_REDIRECTS + 1):
        response = client.send(request, stream=True, follow_redirects=False)
        try:
            next_request = response.next_request
            if next_request is not None:
                if hop == MAX_SUBTITLE_REDIRECTS:
                    raise ValueError("Subtitle URL redirected too many times.")
                require_public_host(str(next_request.url))
                request = next_request
                continue
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_bytes():
                data.extend(chunk)
                if len(data) > byte_limit:
                    raise ValueError("Subtitle file is too large.")
            return bytes(data), response.url
        finally:
            response.close()


def read_hls_subtitles(client, playlist, playlist_url, headers, track_url, byte_limit):
    paths = [line for line in map(str.strip, playlist.splitlines())
             if line and not line.startswith("#")]
    if not paths or len(paths) > MAX_SUBTITLE_SEGMENTS:
        raise ValueError("Invalid subtitle playlist segment count.")
    segments = []
    for path in paths:
        url = urljoin(str(playlist_url), path)
        target = urlsplit(url)
        same_origin = (target.scheme, target.netloc) == (track_url.scheme, track_url.netloc)
        segment_headers = headers if same_origin else None
        data, _ = fetch_subtitle(client, url, segment_headers, byte_limit=byte_limit)
        byte_limit -= len(data)
        segment = data.decode("utf-8-sig")
        if not segment.lstrip().startswith("WEBVTT"):
            raise ValueError("Subtitle playlist segment is not WebVTT.")
        segments.append(segment)
    return "\n\n".join(segments)


def read_subtitle(track):
    content = track.get("data")
    if content and not content.lstrip().startswith("#EXTM3U"):
        return content
    url = track.get("url")
    if not url:
        raise ValueError("Subtitle playlist has no base URL.")
    headers = track.get("http_headers")
    with httpx.Client(timeout=15) as client:
        if content:
            data = content.encode("utf-8")
            final_url = httpx.URL(url)
        else:
            data, final_url = fetch_subtitle(client, url, headers)
            content = data.decode("utf-8-sig")
        if content.lstrip().startswith("#EXTM3U"):
            return read_hls_subtitles(
                client, content, final_url, headers, urlsplit(url), MAX_SUBTITLE_BYTES - len(data),
            )
        return content


def downloader_options():
    return {
        "logger": QuietLogger(), "noplaylist": True, "socket_timeout": 15,
        "retries": 1, "extractor_retries": 1, "fragment_retries": 1,
        "cachedir": False, "enable_file_urls": False,
        "js_runtimes": {"deno": {}, "node": {}},
    }


def whisper_format_selector():
    audio_extensions = "|".join((*AUDIO_TYPES, "mp4"))

    def candidates(best, worst, extension):
        return (
            f"{best}{extension}[filesize<={MAX_AUDIO_BYTES}]",
            f"{best}{extension}[filesize<=?{MAX_AUDIO_BYTES}][filesize_approx<={MAX_AUDIO_BYTES}]",
            f"{worst}{extension}[filesize<=?{MAX_AUDIO_BYTES}][filesize_approx<=?{MAX_AUDIO_BYTES}]",
        )

    return "/".join((
        *candidates("bestaudio", "worstaudio", f"[ext~='^({audio_extensions})$'][acodec!=?none]"),
        *candidates("best", "worst", "[ext=mp4][acodec!=none]"),
        *candidates("best", "worst", "[ext=mp4][acodec!=?none]"),
    ))


def transcribe_audio(url, key):
    with TemporaryDirectory() as directory:
        options = {
            **downloader_options(),
            "format": whisper_format_selector(),
            "outtmpl": str(Path(directory) / "audio.%(ext)s"),
            "max_filesize": MAX_AUDIO_BYTES,
        }
        try:
            with YoutubeDL(options) as downloader:
                downloader.extract_info(url, download=True)
        except DownloadError:
            raise ExtractionError("The video's audio could not be downloaded for transcription.") from None
        files = [path for path in Path(directory).glob("audio.*")
                 if path.suffix[1:] in {*AUDIO_TYPES, "mp4"}]
        if not files or files[0].stat().st_size > MAX_AUDIO_BYTES:
            raise ExtractionError("No supported audio file within the 25 MB transcription limit was available.")
        path = files[0]
        try:
            with path.open("rb") as audio:
                response = httpx.post(
                    "https://api.groq.com/openai/v1/audio/transcriptions",
                    headers={"Authorization": f"Bearer {key}"},
                    files={"file": (path.name, audio, AUDIO_TYPES.get(path.suffix[1:], "video/mp4"))},
                    data={"model": os.environ.get("GROQ_WHISPER_MODEL", "whisper-large-v3-turbo")},
                    timeout=120,
                )
                response.raise_for_status()
                transcript = response.json()["text"].strip()
        except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError):
            raise ExtractionError("Groq audio transcription failed. Check your Groq configuration and retry.") from None
        if not transcript:
            raise ExtractionError("Audio transcription returned no text.")
        return transcript


def video_error(error):
    message = str(error).lower()
    if "unsupported url" in message:
        return "This video link is not supported."
    if any(term in message for term in ("ip address is blocked", "blocked from accessing", "rate-limit", "too many requests")):
        return "The site blocked access from this server. Try again later."
    if any(term in message for term in ("private", "sign in", "log in", "login", "registered users")):
        return "The video is private or the site requires sign-in."
    if "no video" in message:
        return "No video was found at this link."
    if any(term in message for term in ("authentication", "cookies")):
        return "The video is private or the site requires sign-in."
    if any(term in message for term in ("unavailable", "not available", "404", "removed")):
        return "The video could not be found or is no longer available."
    return "Could not access the video. Check that the link works publicly and retry."


def extract_video(url):
    require_public_host(url)
    with YoutubeDL({**downloader_options(), "skip_download": True}) as downloader:
        try:
            info = downloader.extract_info(url, download=False)
        except DownloadError as exc:
            raise ExtractionError(video_error(exc)) from None
        if not info or info.get("_type") in {"playlist", "multi_video"}:
            raise ExtractionError("Enter a link to a single public video.")
        title, caption = info.get("title"), info.get("description")
        track_failed = False
        for source, track in subtitle_tracks(info):
            try:
                transcript = parse_subtitles(read_subtitle(track), track["ext"])
            except (OSError, ValueError, TypeError, AttributeError, ExtractionError, httpx.HTTPError):
                track_failed = True
                continue
            if transcript:
                return Extraction(title, caption, transcript, source)
    key = os.environ.get("GROQ_API_KEY")
    if key:
        try:
            return Extraction(title, caption, transcribe_audio(url, key), "whisper")
        except ExtractionError as exc:
            raise ExtractionError(str(exc), title=title, caption=caption) from None
    reason = (
        "Available subtitles could not be read. Retry or set GROQ_API_KEY to enable audio transcription."
        if track_failed else
        "No captions or transcript were available. Set GROQ_API_KEY to enable audio transcription."
    )
    raise ExtractionError(reason, title=title, caption=caption)
