"""Shared Gradio app for the MAI-Transcribe recipe (MAI-Transcribe-2.5 preview and MAI-Transcribe-2 GA)."""

from __future__ import annotations

import asyncio
import atexit
import base64
import json
import math
import os
import re
import secrets
import shlex
import socket
import tempfile
import threading
import wave
from collections.abc import AsyncIterator, Generator
from pathlib import Path
from urllib.parse import urlsplit

import av
import gradio as gr
import numpy as np
import requests
import soundfile as sf
from fastrtc import AdditionalOutputs, AsyncStreamHandler, CloseStream, WebRTC
from gradio.utils import get_upload_folder as gradio_upload_folder
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import WebSocketException

PREVIEW_MODEL = "MAI-Transcribe-2.5"
GA_MODEL = "MAI-Transcribe-2"
# File transcription models with their Foundry lifecycle labels; the first is the default.
FILE_MODELS = {PREVIEW_MODEL: "Preview", GA_MODEL: "GA"}
STREAMING_MODEL = "MAI-Transcribe-2-Streaming"


def _unbroken(name: str) -> str:
    """Join hyphens with U+2060 so a narrow title never wraps inside a model name."""
    return name.replace("-", "\u2060-\u2060")


API_VERSION = "2025-10-15"
# Fast transcription accepts files under 500 MB and under 5 hours, so the app checks both before sending.
MAX_UPLOAD_BYTES = 500_000_000
MAX_AUDIO_SECONDS = 5 * 60 * 60
ALLOWED_EXTENSIONS = {".wav", ".mp3", ".flac"}
STREAM_SAMPLE_RATE = 24000
STREAM_FRAME_SAMPLES = STREAM_SAMPLE_RATE // 50
STREAM_FRAME_BYTES = STREAM_FRAME_SAMPLES * 2
# FastRTC counts live connections across all browser sessions on the server.
LIVE_SESSION_LIMIT = 8
LIVE_CONNECTION_FAILED = (
    "Couldn't open the live connection. The browser and this app couldn't reach each other over WebRTC."
)
LIVE_TIME_LIMIT_SECONDS = 2 * 60 * 60
# MIC_TRANSPORT=gradio sends microphone chunks over Gradio's HTTP queue instead of WebRTC.
MIC_TRANSPORTS = ("fastrtc", "gradio")
GRADIO_CHUNK_SECONDS = 0.5
GRADIO_PENDING_CHUNKS = 120
# Stop waits for the browser's last chunk: a quiet period, up to a limit.
GRADIO_STOP_QUIET_SECONDS = 0.6
GRADIO_STOP_WAIT_SECONDS = 1.5
MAX_RECORDING_BYTES = STREAM_SAMPLE_RATE * 2 * LIVE_TIME_LIMIT_SECONDS
# A streaming session lasts at most 1 hour; start the next one with a margin.
SERVICE_SESSION_SECONDS = 55 * 60
SERVICE_SESSION_BYTES = STREAM_SAMPLE_RATE * 2 * SERVICE_SESSION_SECONDS
# Audio captured while a new session connects is sent when it is ready.
PENDING_AUDIO_BYTES = STREAM_SAMPLE_RATE * 2 * 30
# Speech reconnects keep trying while the microphone records; the last delay repeats.
RECONNECT_DELAYS_SECONDS = (1, 2, 4, 8, 15)
LIVE_RECONNECT_WAIT_SECONDS = 30
LIVE_FINAL_TIMEOUT_SECONDS = 30
SPEECH_WAITING_STATUS = (
    "Speech connection lost. Retrying; captions are paused. Microphone audio that reaches the app is still saved."
)
SPEECH_RESUMED_STATUS = "Speech reconnected. The transcript may miss words from the interruption."
GAP_COMPLETED_STATUS = (
    "Microphone transcription completed. Speech was interrupted, so the transcript may "
    "miss words; the recording has all audio the app received."
)
SPEECH_DNS_ERROR = (
    "Couldn't find the Speech endpoint: the app server's DNS lookup failed, so nothing "
    "was sent. Check the endpoint in Settings and the server's network, then retry."
)
UNEXPECTED_SPEECH_RESPONSE = "Speech returned an unexpected response; expected combinedPhrases text."
LIVE_NO_TRANSCRIPT_SECONDS = 10
DATA_DIR = Path(__file__).resolve().parent
# MAI-Transcribe-2 language codes from the Learn "Language support" table.
LANGUAGES = {
    "af": "Afrikaans",
    "ar": "Arabic",
    "as": "Assamese",
    "az": "Azerbaijani",
    "bg": "Bulgarian",
    "bn": "Bengali",
    "bs": "Bosnian",
    "ca": "Catalan",
    "cs": "Czech",
    "da": "Danish",
    "de": "German",
    "el": "Greek",
    "en": "English",
    "es": "Spanish",
    "et": "Estonian",
    "fa": "Persian",
    "fi": "Finnish",
    "fil": "Filipino",
    "fr": "French",
    "gl": "Galician",
    "gu": "Gujarati",
    "he": "Hebrew",
    "hi": "Hindi",
    "hu": "Hungarian",
    "hy": "Armenian",
    "id": "Indonesian",
    "is": "Icelandic",
    "it": "Italian",
    "ja": "Japanese",
    "kk": "Kazakh",
    "kn": "Kannada",
    "ko": "Korean",
    "lt": "Lithuanian",
    "lv": "Latvian",
    "mk": "Macedonian",
    "ml": "Malayalam",
    "mr": "Marathi",
    "ms": "Malay",
    "nb": "Norwegian Bokmål",
    "ne": "Nepali",
    "nl": "Dutch",
    "or": "Odia",
    "pa": "Punjabi, Gurmukhi script",
    "pl": "Polish",
    "pt": "Portuguese",
    "ro": "Romanian",
    "ru": "Russian",
    "sk": "Slovak",
    "sl": "Slovenian",
    "sv": "Swedish",
    "sw": "Swahili",
    "ta": "Tamil",
    "te": "Telugu",
    "th": "Thai",
    "tr": "Turkish",
    "uk": "Ukrainian",
    "ur": "Urdu",
    "vi": "Vietnamese",
    "yue": "Cantonese",
    "zh": "Chinese, simplified",
}
# Languages MAI-Transcribe-2.5 adds; MAI-Transcribe-2 and live streaming don't accept them.
PREVIEW_LANGUAGES = {
    "cy": "Welsh",
    "hr": "Croatian",
    "jv": "Javanese",
    "my": "Burmese",
    "sr": "Serbian",
}
STYLES = ("Verbatim", "Clean")
TIMESTAMPS = ("None", "Segment", "Word")
# Keyword-biasing limits from the Learn "Use a MAI-Transcribe model" table.
MAX_PHRASES = {PREVIEW_MODEL: 10_000, GA_MODEL: 200}
MAX_PHRASE_LENGTH = 100


def validate_file_model(value: str) -> str:
    model = (value or "").strip() or PREVIEW_MODEL
    if model not in FILE_MODELS:
        raise ValueError(f"Choose {PREVIEW_MODEL} or {GA_MODEL} for file transcription.")
    return model


def validate_language(value: str, model: str = GA_MODEL) -> str:
    language = (value or "").strip()
    if language in PREVIEW_LANGUAGES and model != PREVIEW_MODEL:
        raise ValueError(
            f"{PREVIEW_LANGUAGES[language]} ({language}) needs {PREVIEW_MODEL} file transcription. "
            "Choose another language or Auto-detect."
        )
    if language and language not in LANGUAGES and language not in PREVIEW_LANGUAGES:
        raise ValueError("Choose a supported language, or leave Language on Auto-detect.")
    return language


def split_phrases(value: str) -> list[str]:
    phrases: list[str] = []
    for item in re.split(r"[\n,]", value or ""):
        phrase = " ".join(item.split())
        if phrase and phrase not in phrases:
            phrases.append(phrase)
    return phrases


def parse_phrases(value: str, model: str = PREVIEW_MODEL) -> list[str]:
    limit = MAX_PHRASES[model]
    phrases = split_phrases(value)
    if len(phrases) > limit or any(len(p) > MAX_PHRASE_LENGTH for p in phrases):
        raise ValueError(
            f"{model} accepts up to {limit:,} key phrases of up to {MAX_PHRASE_LENGTH} characters each."
        )
    return phrases


def phrase_placeholder(model: str) -> str:
    return f"Up to {MAX_PHRASES[model]:,} phrases, separated by commas or newlines"


def phrase_max_length(model: str) -> int:
    # Room for every phrase at full length plus one separator each.
    return MAX_PHRASES[model] * (MAX_PHRASE_LENGTH + 1)


def update_phrase_limit(model: str, value: str):
    model = validate_file_model(model)
    count = len(split_phrases(value))
    if count > MAX_PHRASES[model]:
        gr.Warning(
            f"{model} accepts up to {MAX_PHRASES[model]:,} key phrases. "
            f"Remove {count - MAX_PHRASES[model]:,} before you transcribe."
        )
    return gr.update(placeholder=phrase_placeholder(model), max_length=phrase_max_length(model))


def language_note(language: str, model: str) -> str:
    # The note stays under Language until the choice is resolved, unlike a toast.
    name = PREVIEW_LANGUAGES.get((language or "").strip())
    if not name:
        return ""
    if model == PREVIEW_MODEL:
        return (
            f'<p class="language-note" data-state="info"><span>{name} works only for file transcription '
            f"with {PREVIEW_MODEL}. Live captions don't support it.</span></p>"
        )
    return (
        f'<p class="language-note" data-state="conflict"><span><strong>{GA_MODEL} doesn\'t support '
        f"{name}.</strong> Switch Model to {PREVIEW_MODEL} to transcribe files in {name}. "
        "Live captions don't support it either.</span></p>"
    )


def file_definition(
    style: str,
    *,
    model: str = PREVIEW_MODEL,
    language: str = "",
    diarization: bool = False,
    timestamps: str = "None",
    phrases: str = "",
) -> dict[str, object]:
    model = validate_file_model(model)
    if style not in STYLES:
        raise ValueError("Choose Verbatim or Clean.")
    if timestamps not in TIMESTAMPS:
        raise ValueError("Choose None, Segment, or Word timestamps.")
    model_options: dict[str, str] = {"transcribeStyle": style.lower()}
    if timestamps != "None":
        model_options["timestamps"] = timestamps.lower()
    definition: dict[str, object] = {"enhancedMode": {"enabled": True, "model": model, "modelOptions": model_options}}
    if language := validate_language(language, model):
        definition["locales"] = [language]
    if diarization:
        definition["diarization"] = {"enabled": True}
    if phrase_list := parse_phrases(phrases, model):
        definition["phraseList"] = {"phrases": phrase_list}
    return definition


def _clock(milliseconds: object) -> str:
    if (
        isinstance(milliseconds, bool)
        or not isinstance(milliseconds, (int, float))
        or not math.isfinite(milliseconds)
        or milliseconds < 0
    ):
        return ""
    tenths = int(milliseconds) // 100
    hours, rest = divmod(tenths, 36000)
    minutes, rest = divmod(rest, 600)
    seconds = f"{rest // 10:02d}.{rest % 10}"
    return f"{hours}:{minutes:02d}:{seconds}" if hours else f"{minutes:02d}:{seconds}"


def format_phrases(phrases: object, *, diarization: bool, timestamps: str) -> str:
    if not isinstance(phrases, list):
        return ""
    lines = []
    for phrase in phrases:
        if not isinstance(phrase, dict) or not isinstance(phrase.get("text"), str):
            continue
        offset = _clock(phrase.get("offsetMilliseconds")) if timestamps != "None" else ""
        prefix = f"[{offset}] " if offset else ""
        if diarization and phrase.get("speaker") is not None:
            prefix += f"Speaker {phrase['speaker']}: "
        lines.append(prefix + phrase["text"].strip())
        words = phrase.get("words")
        if timestamps == "Word" and isinstance(words, list):
            timed = [
                f"{word['text']} {offset}"
                for word in words
                if isinstance(word, dict)
                and isinstance(word.get("text"), str)
                and (offset := _clock(word.get("offsetMilliseconds")))
            ]
            if timed:
                lines.append("    " + " · ".join(timed))
    return "\n".join(lines).strip()


def validate_endpoint(value: str) -> str:
    """Return the resource base URL from a resource or Foundry project endpoint."""
    if not (value or "").strip():
        raise ValueError("Add the endpoint in Settings.")
    parsed = urlsplit((value or "").strip())
    hostname = parsed.hostname or ""
    # Speech calls use the resource root, so a pasted project endpoint
    # (https://<resource>.services.ai.azure.com/api/projects/<project>) resolves to it.
    project_path = hostname.endswith(".services.ai.azure.com") and re.fullmatch(
        r"/api/projects/[A-Za-z0-9][A-Za-z0-9_.-]*/?", parsed.path
    )
    if (
        parsed.scheme != "https"
        or not re.fullmatch(
            r"[a-z0-9][a-z0-9-]*\.(cognitiveservices\.azure\.com|services\.ai\.azure\.com)",
            hostname,
        )
        or parsed.netloc.lower() != hostname
        or (parsed.path not in ("", "/") and not project_path)
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "Check the endpoint in Settings. Use https://<resource>.services.ai.azure.com "
            "or a Foundry project endpoint."
        )
    return f"https://{hostname}"


def _file_path(value: object) -> Path:
    if isinstance(value, dict):
        if isinstance(value.get("path"), str):
            return Path(value["path"])
        files = value.get("files")
        if isinstance(files, list) and len(files) == 1:
            return _file_path(files[0])
    if isinstance(value, (list, tuple)) and len(value) == 1:
        return _file_path(value[0])
    if isinstance(value, (str, os.PathLike)):
        return Path(value)
    raise ValueError("Add one audio file or record one clip before transcribing.")


def validate_audio(value: object) -> Path:
    audio_path = _file_path(value).resolve(strict=True)
    permitted_roots = [Path(tempfile.gettempdir()).resolve()]
    if not any(audio_path == root or root in audio_path.parents for root in permitted_roots):
        raise ValueError("The audio file must be recorded or uploaded in this app.")
    if audio_path.suffix.lower() not in ALLOWED_EXTENSIONS:
        raise ValueError("Use a WAV, MP3, or FLAC audio file.")
    if not audio_path.is_file():
        raise ValueError("The selected audio file is not available.")
    size = audio_path.stat().st_size
    if size >= MAX_UPLOAD_BYTES:
        raise ValueError(f"Audio files must be under {MAX_UPLOAD_BYTES // 1_000_000} MB.")
    if size == 0:
        raise ValueError("The selected audio file is empty.")
    try:
        duration = sf.info(str(audio_path)).duration
    except RuntimeError:
        # The service reports files that soundfile can't decode.
        duration = 0.0
    if duration >= MAX_AUDIO_SECONDS:
        raise ValueError(f"Audio files must be under {MAX_AUDIO_SECONDS // 3600} hours.")
    return audio_path


def _api_key(api_key: str) -> str:
    key = (api_key or "").strip()
    if not key:
        raise ValueError("Add the API key in Settings.")
    return key


def _is_name_resolution_error(error: BaseException) -> bool:
    # requests wraps socket.gaierror in urllib3 errors; follow the exception chain.
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        if isinstance(current, socket.gaierror):
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return False


def transcribe_file(
    audio_value: object,
    endpoint: str,
    api_key: str,
    style: str,
    *,
    model: str = PREVIEW_MODEL,
    language: str = "",
    diarization: bool = False,
    timestamps: str = "None",
    phrases: str = "",
) -> str:
    audio_path = validate_audio(audio_value)
    safe_endpoint = validate_endpoint(endpoint)
    definition = file_definition(
        style,
        model=model,
        language=language,
        diarization=diarization,
        timestamps=timestamps,
        phrases=phrases,
    )
    headers = {"Ocp-Apim-Subscription-Key": _api_key(api_key)}
    content_type = {
        ".wav": "audio/wav",
        ".mp3": "audio/mpeg",
        ".flac": "audio/flac",
    }[audio_path.suffix.lower()]
    try:
        with audio_path.open("rb") as audio:
            response = requests.post(
                f"{safe_endpoint}/speechtotext/transcriptions:transcribe",
                params={"api-version": API_VERSION},
                headers=headers,
                files={"audio": (audio_path.name, audio, content_type)},
                data={"definition": json.dumps(definition)},
                timeout=(10, 180),
                allow_redirects=False,
            )
        if 300 <= response.status_code < 400:
            raise RuntimeError("Speech returned an unexpected redirect. Check the resource endpoint.")
        response.raise_for_status()
        # requests reports invalid JSON as a RequestException, which reads as a network failure.
        try:
            payload = response.json()
        except requests.JSONDecodeError:
            raise ValueError(UNEXPECTED_SPEECH_RESPONSE) from None
    except requests.ConnectionError as error:
        if _is_name_resolution_error(error):
            raise RuntimeError(SPEECH_DNS_ERROR) from None
        raise

    text = ""
    if diarization or timestamps != "None":
        text = format_phrases(
            payload.get("phrases") if isinstance(payload, dict) else None,
            diarization=diarization,
            timestamps=timestamps,
        )
    if not text:
        combined = payload.get("combinedPhrases") if isinstance(payload, dict) else None
        if not isinstance(combined, list) or not all(
            isinstance(phrase, dict) and isinstance(phrase.get("text"), str) for phrase in combined
        ):
            raise ValueError(UNEXPECTED_SPEECH_RESPONSE)
        text = "\n".join(phrase["text"] for phrase in combined).strip()
    if not text:
        raise ValueError("Speech returned no recognized words. Try a recording with audible speech.")
    return text


def _realtime_url(endpoint: str) -> str:
    safe_endpoint = validate_endpoint(endpoint)
    resource = safe_endpoint.removeprefix("https://").split(".", maxsplit=1)[0]
    return f"wss://{resource}.services.ai.azure.com/mai/v1/realtime?intent=transcription"


def _realtime_headers(api_key: str) -> dict[str, str]:
    return {"api-key": _api_key(api_key)}


_LIVE_HANDLERS: dict[str, MaiRealtimeStreamHandler] = {}
_LIVE_HANDLERS_LOCK = threading.Lock()
_RECORDING_FILES: set[Path] = set()
_SESSION_RECORDINGS: dict[str, Path] = {}
_RECORDINGS_LOCK = threading.Lock()


def _new_recording_path(suffix: str = ".wav") -> Path:
    # Gradio serves files in its upload folder by exact path only, and its
    # cache cleanup leaves files it did not create; the name is unguessable.
    directory = Path(gradio_upload_folder()) / "mai-recordings"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = (directory / f"{secrets.token_urlsafe(32)}{suffix}").resolve()
    with _RECORDINGS_LOCK:
        _RECORDING_FILES.add(path)
    return path


def _delete_recording(value: object) -> None:
    if not value:
        return
    path = Path(str(value)).resolve()
    with _RECORDINGS_LOCK:
        if path not in _RECORDING_FILES:
            return
        _RECORDING_FILES.discard(path)
    path.unlink(missing_ok=True)


def keep_session_recording(session_hash: object, value: object) -> None:
    """Make a recording the browser session's only one, deleting any older one."""
    if not isinstance(session_hash, str) or not session_hash:
        return
    path = Path(str(value)).resolve() if value else None
    with _RECORDINGS_LOCK:
        previous = _SESSION_RECORDINGS.pop(session_hash, None)
        if path is not None and path in _RECORDING_FILES:
            _SESSION_RECORDINGS[session_hash] = path
    if previous is not None and previous != path:
        _delete_recording(previous)


def discard_session_recording(session_hash: object) -> None:
    keep_session_recording(session_hash, None)


@atexit.register
def _delete_all_recordings() -> None:
    with _RECORDINGS_LOCK:
        paths = list(_RECORDING_FILES)
    for path in paths:
        _delete_recording(path)


def _webrtc_id(value: object) -> str:
    if isinstance(value, str):
        identifier = value
    elif isinstance(value, dict):
        identifier = value.get("webrtc_id", "")
    else:
        identifier = getattr(value, "webrtc_id", "")
    if not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", identifier):
        return ""
    return identifier


class _LiveServiceSession:
    """One MAI streaming WebSocket session; a recording may span several."""

    def __init__(self, websocket: ClientConnection) -> None:
        self.websocket = websocket
        self.started_at = asyncio.get_running_loop().time()
        self.receiver: asyncio.Task[None] | None = None
        self.stable = ""
        self.interim = ""
        self.final: str | None = None
        self.error = ""
        self.done = asyncio.Event()
        self.sent_bytes = 0
        self.commit_sent = False

    @property
    def text(self) -> str:
        return self.final if self.final is not None else self.stable + self.interim


class MaiRealtimeStreamHandler(AsyncStreamHandler):
    def __init__(self) -> None:
        super().__init__(
            expected_layout="mono",
            output_sample_rate=STREAM_SAMPLE_RATE,
            input_sample_rate=STREAM_SAMPLE_RATE,
        )
        self._input_resampler: av.AudioResampler | None = None
        self._updates: asyncio.Queue[tuple[str, str]] = asyncio.Queue(maxsize=8)
        self._ready = asyncio.Event()
        self._transcript_received = asyncio.Event()
        self._finish_lock = asyncio.Lock()
        self._notice_task: asyncio.Task[None] | None = None
        self._startup_task: asyncio.Task[None] | None = None
        self._transition: asyncio.Task[None] | None = None
        self._rotation_task: asyncio.Task[None] | None = None
        self._settings: tuple[str, str, str] | None = None
        self._session: _LiveServiceSession | None = None
        # Service sessions in transcript order; each one starts a new paragraph.
        self._parts: list[_LiveServiceSession] = []
        self._pending = bytearray()
        self._pending_dropped = False
        # Set when some captured speech was never transcribed. The recording keeps it.
        self._has_gap = False
        self._speech_waiting = False
        self._webrtc_id = ""
        self._startup_error = ""
        self._receive_error = ""
        self._finish_error = ""
        self._finishing = False
        self._finalized = False
        self._recording: wave.Wave_write | None = None
        self._recording_path: Path | None = None
        self._recorded_bytes = 0

    def copy(self) -> MaiRealtimeStreamHandler:
        return MaiRealtimeStreamHandler()

    def set_args(self, args: list[object]) -> None:
        if self._ready.is_set() or not args:
            return
        self.latest_args = list(args)
        self.args_set.set()

    def resample(self, frame: av.AudioFrame) -> Generator[av.AudioFrame, None, None]:
        if self._input_resampler is None:
            self._input_resampler = av.AudioResampler(
                format="s16",
                layout="mono",
                rate=STREAM_SAMPLE_RATE,
                frame_size=STREAM_FRAME_SAMPLES,
            )
        yield from self._input_resampler.resample(frame)

    def _transcript(self) -> str:
        texts = [part.text for part in self._parts]
        texts = [text for text in texts if text.strip()]
        if len(texts) == 1:
            return texts[0]
        return "\n\n".join(text.strip() for text in texts)

    async def start_up(self) -> None:
        self._startup_task = asyncio.current_task()
        try:
            await asyncio.wait_for(self.wait_for_args(), timeout=15)
            values = list(self.latest_args)
            self.latest_args = []
            if len(values) < 4:
                raise ValueError("Enter the Speech endpoint and streaming settings.")
            self._webrtc_id = _webrtc_id(values[0])
            if not self._webrtc_id:
                raise ValueError("The microphone session could not be identified.")
            with _LIVE_HANDLERS_LOCK:
                _LIVE_HANDLERS[self._webrtc_id] = self

            endpoint, deployment_name, api_key = values[1:4]
            language = str(values[4] or "") if len(values) > 4 else ""
            safe_endpoint = validate_endpoint(str(endpoint or ""))
            deployment = _streaming_deployment(str(deployment_name or ""))
            self._settings = (
                _realtime_url(safe_endpoint),
                str(api_key or ""),
                _session_update(deployment, language),
            )
            self._session = await self._open_session()
            self._schedule_rotation(self._session)
            self._notice_task = asyncio.create_task(self._notice_missing_transcript())
            self._publish_update("", "Connected to Speech. Waiting for transcription.")
        except (TypeError, ValueError, RuntimeError) as error:
            self._startup_error = str(error)
        except (WebSocketException, OSError, TimeoutError):
            self._startup_error = "Couldn't connect. Check the endpoint, deployment, and key in Settings."
        except Exception:
            # Any other failure must still end the "Connecting..." state.
            self._startup_error = "Couldn't start live transcription. Try again."
        finally:
            self.latest_args = []
            self._ready.set()
            if self._startup_error:
                self._publish_update("", self._startup_error)
                await self._close()

    async def _open_session(self) -> _LiveServiceSession:
        if self._settings is None:
            raise RuntimeError("The MAI streaming session is not configured.")
        url, api_key, configuration = self._settings
        headers = _realtime_headers(api_key)
        websocket = await connect(
            url,
            additional_headers=headers,
            open_timeout=10,
            close_timeout=5,
            max_size=1024 * 1024,
        )
        try:
            created = await _next_realtime_event(websocket)
            if created["type"] != "session.created":
                raise RuntimeError("The MAI streaming service did not create a session.")
            await websocket.send(configuration)
            updated = await _next_realtime_event(websocket)
            if updated["type"] != "session.updated":
                raise RuntimeError("The MAI streaming service rejected the session setup.")
        except BaseException:
            await _close_websocket(websocket)
            raise
        session = _LiveServiceSession(websocket)
        self._parts.append(session)
        session.receiver = asyncio.create_task(self._receive_events(session))
        return session

    def _publish_update(self, text: str, status: str) -> None:
        if self._updates.full():
            try:
                self._updates.get_nowait()
            except asyncio.QueueEmpty:
                pass
        self._updates.put_nowait((text, status))

    async def _notice_missing_transcript(self) -> None:
        try:
            await asyncio.wait_for(self._transcript_received.wait(), timeout=LIVE_NO_TRANSCRIPT_SECONDS)
        except TimeoutError:
            if not (self._startup_error or self._receive_error or self._finalized or self._session is None):
                self._publish_update(
                    self._transcript(),
                    "No transcript yet. Check the microphone in Options and the streaming deployment in Settings.",
                )

    async def _receive_events(self, session: _LiveServiceSession) -> None:
        try:
            while True:
                event = await _next_realtime_event(session.websocket, timeout=None)
                event_type = event["type"]
                if event_type == "conversation.item.input_audio_transcription.delta":
                    delta = event.get("delta")
                    if isinstance(delta, str):
                        session.stable += delta
                        session.interim = ""
                        if session.stable.strip():
                            self._transcript_received.set()
                        self._publish_update(self._transcript(), self._caption_status())
                elif event_type == "conversation.item.input_audio_transcription.intermediate":
                    text = event.get("intermediate")
                    if isinstance(text, str):
                        session.interim = text
                        if text.strip():
                            self._transcript_received.set()
                        self._publish_update(self._transcript(), self._caption_status())
                elif event_type == "conversation.item.input_audio_transcription.completed":
                    text = event.get("transcript")
                    if not isinstance(text, str):
                        raise RuntimeError("The MAI streaming service returned no final transcript.")
                    session.final = text
                    session.stable = text
                    session.interim = ""
                    if text.strip():
                        self._transcript_received.set()
                    session.done.set()
                    if self._finishing and session is self._session:
                        self._publish_update(self._transcript(), "Microphone transcription completed.")
                    return
        except asyncio.CancelledError:
            raise
        except (
            TypeError,
            ValueError,
            RuntimeError,
            WebSocketException,
            OSError,
            TimeoutError,
        ) as error:
            session.error = (
                str(error) if isinstance(error, RuntimeError) else "The MAI streaming connection ended unexpectedly."
            )
            session.done.set()
            if session is self._session and not (session.commit_sent or self._finishing or self._finalized):
                self._begin_transition(interrupted=True)

    async def receive(self, frame: tuple[int, np.ndarray]) -> None:
        await self._ready.wait()
        if self._startup_error or self._receive_error or self._finalized:
            return
        sample_rate, samples = frame
        if sample_rate != STREAM_SAMPLE_RATE:
            self._receive_error = "Microphone audio could not be converted to 24 kHz."
            self._publish_update(self._transcript(), self._receive_error)
            return
        pcm = np.ascontiguousarray(samples, dtype="<i2").reshape(-1).tobytes()
        try:
            self._record(pcm)
        except (OSError, RuntimeError) as error:
            self._receive_error = (
                str(error) if isinstance(error, RuntimeError) else "Could not save microphone audio on the server."
            )
            self._publish_update(self._transcript(), self._receive_error)
            return
        await self._stream_pcm(pcm)

    def _record(self, pcm: bytes) -> None:
        if self._recorded_bytes + len(pcm) > MAX_RECORDING_BYTES:
            raise RuntimeError(
                f"The recording reached its {LIVE_TIME_LIMIT_SECONDS // 3600}-hour limit. "
                "Your transcript and audio are kept."
            )
        if self._recording is None:
            self._recording_path = _new_recording_path()
            self._recording = wave.open(str(self._recording_path), "wb")
            self._recording.setnchannels(1)
            self._recording.setsampwidth(2)
            self._recording.setframerate(STREAM_SAMPLE_RATE)
        self._recording.writeframesraw(pcm)
        self._recorded_bytes += len(pcm)

    async def _stream_pcm(self, pcm: bytes) -> None:
        session = self._session
        if session is None:
            self._buffer_pending(pcm)
            return
        try:
            await self._send_to_session(session, pcm)
        except (WebSocketException, OSError):
            if session is self._session:
                self._buffer_pending(pcm)
                self._begin_transition(interrupted=True)
            return
        if session is self._session and session.sent_bytes >= SERVICE_SESSION_BYTES:
            self._begin_transition(interrupted=False)

    @staticmethod
    async def _send_to_session(session: _LiveServiceSession, pcm: bytes) -> None:
        for offset in range(0, len(pcm), STREAM_FRAME_BYTES):
            chunk = pcm[offset : offset + STREAM_FRAME_BYTES]
            await session.websocket.send(
                json.dumps(
                    {
                        "type": "input_audio_buffer.append",
                        "audio": base64.b64encode(chunk).decode("ascii"),
                    }
                )
            )
            session.sent_bytes += len(chunk)

    def _buffer_pending(self, pcm: bytes) -> None:
        self._pending.extend(pcm)
        overflow = len(self._pending) - PENDING_AUDIO_BYTES
        if overflow > 0:
            del self._pending[: overflow + overflow % 2]
            self._pending_dropped = True

    def _mark_gap(self) -> None:
        self._has_gap = True

    def _caption_status(self) -> str:
        # Captions must not overwrite the waiting or resumed state with a generic message.
        if self._speech_waiting:
            return SPEECH_WAITING_STATUS
        if self._has_gap:
            return SPEECH_RESUMED_STATUS
        return "Live transcript updates are arriving."

    def _publish_waiting(self) -> None:
        self._speech_waiting = True
        self._publish_update(self._transcript(), SPEECH_WAITING_STATUS)

    def _schedule_rotation(self, session: _LiveServiceSession) -> None:
        if self._rotation_task is not None and not self._rotation_task.done():
            self._rotation_task.cancel()

        async def rotate_when_due() -> None:
            elapsed = asyncio.get_running_loop().time() - session.started_at
            await asyncio.sleep(max(0, SERVICE_SESSION_SECONDS - elapsed))
            if self._session is session and not (self._finishing or self._finalized):
                self._begin_transition(interrupted=False)

        self._rotation_task = asyncio.create_task(rotate_when_due())

    def _begin_transition(self, *, interrupted: bool) -> None:
        if self._transition is not None and not self._transition.done():
            return
        if self._rotation_task is not None and self._rotation_task is not asyncio.current_task():
            self._rotation_task.cancel()
        previous, self._session = self._session, None
        self._transition = asyncio.create_task(self._replace_session(previous, interrupted=interrupted))

    async def _replace_session(
        self,
        previous: _LiveServiceSession | None,
        *,
        interrupted: bool,
    ) -> None:
        if previous is not None:
            if not interrupted:
                self._publish_update(
                    self._transcript(),
                    "Starting a new streaming session to continue past the 1-hour service limit.",
                )
                try:
                    previous.commit_sent = True
                    await previous.websocket.send(json.dumps({"type": "input_audio_buffer.commit"}))
                    await asyncio.wait_for(previous.done.wait(), timeout=LIVE_FINAL_TIMEOUT_SECONDS)
                    interrupted = bool(previous.error) or previous.final is None
                except (WebSocketException, OSError, TimeoutError):
                    interrupted = True
            await _close_session(previous)
        if interrupted:
            self._mark_gap()
            self._publish_waiting()
        delays = RECONNECT_DELAYS_SECONDS if interrupted else (0, *RECONNECT_DELAYS_SECONDS)
        attempt = 0
        # Keep retrying until the recording stops; the microphone audio is saved meanwhile.
        while not self._finalized:
            delay = delays[min(attempt, len(delays) - 1)]
            attempt += 1
            if delay:
                await asyncio.sleep(delay)
            if self._finalized:
                return
            try:
                session = await self._open_session()
            except (
                TypeError,
                ValueError,
                RuntimeError,
                WebSocketException,
                OSError,
                TimeoutError,
            ):
                if not interrupted:
                    interrupted = True
                    self._mark_gap()
                    self._publish_waiting()
                continue
            if self._pending_dropped:
                # Audio older than the buffer was recorded but not streamed.
                self._pending_dropped = False
                self._mark_gap()
                interrupted = True
            try:
                while self._pending:
                    chunk = bytes(self._pending)
                    self._pending.clear()
                    await self._send_to_session(session, chunk)
            except (WebSocketException, OSError):
                await _close_session(session)
                if not interrupted:
                    interrupted = True
                    self._publish_waiting()
                self._mark_gap()
                continue
            self._session = session
            self._schedule_rotation(session)
            self._speech_waiting = False
            self._publish_update(
                self._transcript(),
                SPEECH_RESUMED_STATUS if interrupted else "Continuing in a new streaming session.",
            )
            return

    async def emit(self) -> AdditionalOutputs | CloseStream | None:
        try:
            text, status = await asyncio.wait_for(self._updates.get(), timeout=0.1)
        except TimeoutError:
            if self._startup_error or self._receive_error:
                # FastRTC shows this text as a toast; the cause is already in the status line.
                return CloseStream("Live transcription stopped.")
            return None
        recording = not (self._startup_error or self._receive_error or self._finalized)
        return AdditionalOutputs(text, status, recording)

    async def finish_recording(self) -> str:
        async with self._finish_lock:
            if self._finalized:
                if self._finish_error:
                    raise RuntimeError(self._finish_error)
                return self._transcript()
            await self._ready.wait()
            self._finishing = True
            try:
                if self._startup_error:
                    raise RuntimeError(self._startup_error)
                if self._input_resampler is not None and not self._receive_error:
                    for frame in self._input_resampler.resample(None):
                        pcm = np.ascontiguousarray(frame.to_ndarray(), dtype="<i2").reshape(-1).tobytes()
                        self._record(pcm)
                        await self._stream_pcm(pcm)
                if self._transition is not None and not self._transition.done():
                    try:
                        await asyncio.wait_for(
                            asyncio.shield(self._transition),
                            timeout=LIVE_RECONNECT_WAIT_SECONDS,
                        )
                    except TimeoutError:
                        self._mark_gap()
                        raise RuntimeError(
                            "Stopped before Speech reconnected. The end of the transcript "
                            "may be missing; the recording has all audio the app received."
                        ) from None
                session = self._session
                if session is not None:
                    session.commit_sent = True
                    await session.websocket.send(json.dumps({"type": "input_audio_buffer.commit"}))
                    await asyncio.wait_for(session.done.wait(), timeout=LIVE_FINAL_TIMEOUT_SECONDS)
                    if session.error:
                        raise RuntimeError(session.error)
                if self._receive_error:
                    raise RuntimeError(self._receive_error)
                if session is None or session.final is None or not self._transcript():
                    raise RuntimeError("The MAI streaming service returned no final transcript.")
                return self._transcript()
            except TimeoutError as error:
                self._finish_error = (
                    "The recording did not finish. Check your microphone and streaming deployment in Settings."
                )
                raise RuntimeError(self._finish_error) from error
            except (WebSocketException, OSError) as error:
                self._finish_error = "The MAI streaming connection ended before the transcript finished."
                raise RuntimeError(self._finish_error) from error
            except (ValueError, RuntimeError) as error:
                self._finish_error = str(error)
                raise
            finally:
                self._finalized = True
                await self._close()

    async def _close(self) -> None:
        tasks = [
            task
            for task in (self._notice_task, self._transition, self._rotation_task)
            if task is not None and not task.done() and task is not asyncio.current_task()
        ]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for part in self._parts:
            if isinstance(part, _LiveServiceSession):
                await _close_session(part)
        self._session = None
        self._pending.clear()

    def _close_recording_file(self) -> None:
        if self._recording is not None:
            try:
                self._recording.close()
            except OSError:
                pass
            self._recording = None

    def take_recording(self) -> str:
        """Hand the finished WAV path to the browser session that owns it."""
        if not self._finalized:
            raise RuntimeError("Stop recording before downloading the audio.")
        self._close_recording_file()
        path, self._recording_path = self._recording_path, None
        if path is None:
            return ""
        if not self._recorded_bytes:
            _delete_recording(path)
            return ""
        return str(path)

    def discard_recording(self) -> None:
        self._close_recording_file()
        path, self._recording_path = self._recording_path, None
        if path is not None:
            _delete_recording(path)

    async def shutdown(self) -> None:
        if not self._ready.is_set():
            self._startup_error = "Microphone disconnected before the streaming session was ready."
            if self._startup_task is not None and not self._startup_task.done():
                self._startup_task.cancel()
                await asyncio.gather(self._startup_task, return_exceptions=True)
            self.latest_args = []
            self._ready.set()
        try:
            await self.finish_recording()
        except (ValueError, RuntimeError):
            pass
        if self._webrtc_id:
            loop = asyncio.get_running_loop()
            loop.call_later(60, _forget_live_handler, self._webrtc_id, self)
        else:
            self.discard_recording()


async def _close_websocket(websocket: ClientConnection) -> None:
    try:
        await websocket.close()
    except (WebSocketException, OSError):
        pass


async def _close_session(session: _LiveServiceSession) -> None:
    receiver = session.receiver
    if receiver is not None and not receiver.done() and receiver is not asyncio.current_task():
        receiver.cancel()
        await asyncio.gather(receiver, return_exceptions=True)
    await _close_websocket(session.websocket)


def _forget_live_handler(identifier: str, handler: MaiRealtimeStreamHandler) -> None:
    with _LIVE_HANDLERS_LOCK:
        if _LIVE_HANDLERS.get(identifier) is handler:
            _LIVE_HANDLERS.pop(identifier, None)
    handler.discard_recording()


async def finish_live_recording(value: object) -> tuple[str, str, str] | None:
    identifier = _webrtc_id(value)
    with _LIVE_HANDLERS_LOCK:
        handler = _LIVE_HANDLERS.pop(identifier, None)
    if handler is None:
        return None
    try:
        transcript = await handler.finish_recording()
        status = "Microphone transcription completed."
    except (ValueError, RuntimeError) as error:
        transcript = handler._transcript()
        status = str(error)
    finally:
        recording = handler.take_recording()
        _forget_live_handler(identifier, handler)
    if handler._has_gap and status == "Microphone transcription completed.":
        status = GAP_COMPLETED_STATUS
    return transcript, status, recording


def _session_hash(request: gr.Request | None) -> str:
    return getattr(request, "session_hash", None) or ""


def mic_transport(value: str | None = None) -> str:
    """Return the microphone transport: FastRTC WebRTC, or Gradio's audio stream."""
    if value is None:
        value = os.environ.get("MIC_TRANSPORT", "")
    transport = value.strip().lower() or "fastrtc"
    if transport not in MIC_TRANSPORTS:
        raise ValueError("MIC_TRANSPORT must be fastrtc or gradio.")
    return transport


def _browser_session_id(request: gr.Request | None) -> str:
    identifier = _session_hash(request)
    if not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", identifier):
        return ""
    return identifier


def _gradio_chunk_path(value: object) -> Path | None:
    """Accept only a Gradio upload: <upload folder>/<sha256>/<name>.wav."""
    path = value.get("path") if isinstance(value, dict) else None
    if not isinstance(path, str) or not path:
        return None
    resolved_path = os.path.normcase(os.path.realpath(path))
    upload_root = os.path.normcase(os.path.realpath(gradio_upload_folder()))
    if not resolved_path.startswith(os.path.join(upload_root, "")):
        return None
    candidate = Path(resolved_path)
    upload_folder = Path(upload_root)
    if (
        candidate.parent.parent != upload_folder
        or not re.fullmatch(r"[0-9a-f]{64}", candidate.parent.name)
        or candidate.suffix.lower() != ".wav"
    ):
        return None
    return candidate


def _sweep_empty_gradio_chunks(*owners: object) -> None:
    """Delete empty .wav uploads; the browser can send one at Stop that no handler consumes."""
    upload_folder = Path(gradio_upload_folder())
    if not upload_folder.is_dir():
        return
    for directory in upload_folder.iterdir():
        if not (directory.is_dir() and re.fullmatch(r"[0-9a-f]{64}", directory.name)):
            continue
        removed = False
        for path in directory.glob("*.wav"):
            try:
                if path.is_file() and path.stat().st_size == 0:
                    path.unlink(missing_ok=True)
                    removed = True
                    for owner in owners:
                        for name in ("temp_files", "upload_file_set"):
                            files = getattr(owner, name, None)
                            if isinstance(files, set):
                                files.discard(str(path))
            except OSError:
                pass
        if not removed:
            continue
        try:
            directory.rmdir()
        except OSError:
            pass


def _take_gradio_chunk(
    path: Path,
    *owners: object,
) -> tuple[int, np.ndarray] | None:
    """Decode one uploaded microphone chunk once, then delete it from Gradio's cache."""
    if not path.is_file():
        # Gradio replays the latest input when processing lags; it was already used.
        return None
    try:
        samples, sample_rate = sf.read(str(path), dtype="int16", always_2d=False)
    except (RuntimeError, ValueError, OSError) as error:
        raise ValueError("A microphone audio chunk could not be decoded.") from error
    finally:
        path.unlink(missing_ok=True)
        try:
            path.parent.rmdir()
        except OSError:
            pass
        for owner in owners:
            for name in ("temp_files", "upload_file_set"):
                files = getattr(owner, name, None)
                if isinstance(files, set):
                    files.discard(str(path))
    return int(sample_rate), np.asarray(samples)


class GradioMicrophoneSession:
    """One browser recording that arrives as Gradio audio chunks instead of WebRTC."""

    def __init__(self, settings: list[object]) -> None:
        self.identifier = f"gradio-{secrets.token_urlsafe(16)}"
        self.handler = MaiRealtimeStreamHandler()
        self.handler.set_args([self.identifier, *settings])
        self.text = ""
        self.status = "Connecting..."
        self.error = ""
        self.input_rate = 0
        self.last_chunk_at = asyncio.get_running_loop().time()
        self._chunks: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=GRADIO_PENDING_CHUNKS)
        with _LIVE_HANDLERS_LOCK:
            _LIVE_HANDLERS[self.identifier] = self.handler
        self._startup = asyncio.create_task(self.handler.start_up())
        self._pump = asyncio.create_task(self._send_chunks())

    async def _send_chunks(self) -> None:
        while (pcm := await self._chunks.get()) is not None:
            await self.handler.receive((STREAM_SAMPLE_RATE, np.frombuffer(pcm, dtype="<i2")))

    def add_audio(self, sample_rate: int, samples: np.ndarray) -> None:
        if self.error:
            return
        self.last_chunk_at = asyncio.get_running_loop().time()
        if samples.ndim == 2:
            samples = samples.astype(np.int32).mean(axis=1).astype(np.int16)
        if samples.ndim != 1 or sample_rate <= 0:
            raise ValueError("The microphone audio format is not supported.")
        if self.input_rate and self.input_rate != sample_rate:
            raise ValueError("The microphone sample rate changed during the recording.")
        self.input_rate = sample_rate
        if not samples.size:
            return
        frame = av.AudioFrame.from_ndarray(
            np.ascontiguousarray(samples, dtype="<i2").reshape(1, -1),
            format="s16",
            layout="mono",
        )
        frame.sample_rate = sample_rate
        pcm = b"".join(
            np.ascontiguousarray(output.to_ndarray(), dtype="<i2").reshape(-1).tobytes()
            for output in self.handler.resample(frame)
        )
        if not pcm:
            return
        try:
            self._chunks.put_nowait(pcm)
        except asyncio.QueueFull:
            self.handler._mark_gap()
            raise RuntimeError(
                "Speech is not keeping up with the microphone. Stop the recording; "
                "the transcript and recording may miss audio."
            ) from None

    def fail(self, message: str) -> None:
        self.error = message
        self.status = message

    def take_update(self) -> bool:
        """Move the newest handler update into text and status."""
        updated = False
        while True:
            try:
                self.text, status = self.handler._updates.get_nowait()
            except asyncio.QueueEmpty:
                return updated
            updated = True
            if not self.error:
                self.status = status

    async def finish(self) -> tuple[str, str, str] | None:
        await self._chunks.put(None)
        await asyncio.gather(self._pump, return_exceptions=True)
        result = await finish_live_recording(self.identifier)
        if result is not None and self.error:
            result = (result[0], self.error, result[2])
        return result

    async def close(self) -> None:
        self._pump.cancel()
        await asyncio.gather(self._pump, return_exceptions=True)
        await self.handler.shutdown()


_GRADIO_SESSIONS: dict[str, GradioMicrophoneSession] = {}
# Browser sessions whose recording stopped; late chunks must not start a new one.
_GRADIO_STOPPED: set[str] = set()
_GRADIO_SESSIONS_LOCK = threading.Lock()


def discard_session_recording_for_request(request: gr.Request) -> None:
    discard_session_recording(_session_hash(request))


def result_action_updates(
    text: object,
    recording: str = "",
    *,
    ready: bool = True,
    clearable: bool = False,
):
    can_copy = isinstance(text, str) and bool(text.strip())
    return (
        gr.update(visible=clearable or (ready and (can_copy or bool(recording)))),
        gr.update(visible=ready and can_copy),
        gr.update(
            visible=ready and (can_copy or bool(recording)),
            value="Download recording" if recording else "Download transcript",
        ),
    )


async def results_with_actions(
    results: AsyncIterator[tuple[object, str]],
    previous_text: str = "",
    previous_recording: str = "",
    *,
    clearable: bool = False,
) -> AsyncIterator[tuple]:
    text, recording = previous_text, previous_recording
    message = "Ready"
    async for updated_text, message in results:
        if isinstance(updated_text, str):
            text, recording = updated_text, ""
        yield (
            updated_text,
            message,
            recording,
            *result_action_updates(text, recording, ready=False, clearable=clearable),
        )
    yield (
        text,
        message,
        recording,
        *result_action_updates(text, recording, clearable=clearable),
    )


async def _next_realtime_event(websocket: ClientConnection, *, timeout: float | None = 30) -> dict[str, object]:
    try:
        async with asyncio.timeout(timeout):
            event = json.loads(await websocket.recv())
    except TimeoutError as error:
        raise RuntimeError("The MAI streaming preview did not respond in time.") from error
    if not isinstance(event, dict) or not isinstance(event.get("type"), str):
        raise TypeError("The MAI streaming preview returned an invalid event.")
    if event["type"] in (
        "error",
        "conversation.item.input_audio_transcription.failed",
    ):
        service_error = event.get("error")
        code = service_error.get("code") if isinstance(service_error, dict) else None
        parameter = service_error.get("param") if isinstance(service_error, dict) else None
        detail = ""
        if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,80}", code):
            detail = f" ({code})"
        if isinstance(parameter, str) and re.fullmatch(r"[A-Za-z0-9._\[\]-]{1,128}", parameter):
            detail += f" for {parameter}"
        raise RuntimeError(
            f"The MAI streaming preview returned an error{detail}. "
            "Check the deployment name, region, and preview access."
        )
    return event


def _streaming_deployment(deployment_name: str) -> str:
    deployment = (deployment_name or "").strip() or STREAMING_MODEL
    if len(deployment) > 128 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", deployment):
        raise ValueError("Use a deployment name of up to 128 letters, numbers, dots, hyphens, or underscores.")
    return deployment


def _session_update(deployment: str, language: str = "") -> str:
    transcription = {"model": deployment}
    if language := validate_language(language):
        transcription["language"] = language
    return json.dumps(
        {
            "type": "session.update",
            "event_id": "configure-1",
            "session": {
                "type": "transcription",
                "audio": {
                    "input": {
                        "format": {"type": "audio/pcm", "rate": STREAM_SAMPLE_RATE},
                        "transcription": transcription,
                        "turn_detection": None,
                    }
                },
            },
        }
    )


async def submit_attached_file(
    audio: object,
    style: str,
    endpoint: str,
    api_key: str,
    language: str = "",
    diarization: bool = False,
    timestamps: str = "None",
    phrases: str = "",
    model: str = PREVIEW_MODEL,
) -> AsyncIterator[tuple[str, str]]:
    yield "", "Transcribing file. Changing files does not cancel a sent request."
    try:
        text = await asyncio.to_thread(
            transcribe_file,
            audio,
            endpoint,
            api_key,
            style,
            model=model,
            language=language,
            diarization=diarization,
            timestamps=timestamps,
            phrases=phrases,
        )
    except requests.Timeout:
        yield "", "The Speech request timed out. It might still be billable; check the resource before retrying."
    except requests.HTTPError as error:
        status_code = error.response.status_code if error.response is not None else "unknown"
        yield "", (
            f"Speech returned HTTP {status_code} for {validate_file_model(model)}. "
            "Check the endpoint, credentials, region, and model access."
        )
    except requests.RequestException:
        yield "", "Could not reach the Speech endpoint. Review the request status before retrying."
    except (FileNotFoundError, PermissionError):
        yield "", "The selected audio file is no longer available. Upload or select it again."
    except (ValueError, RuntimeError) as error:
        yield "", str(error)
    else:
        yield text, "File transcription complete."


WORKSPACE_CSS = """
.gradio-container { --body-background-fill: #e2ebe6; }
.gradio-container footer { display: none !important; }
#workspace {
    max-width: 1040px; margin: clamp(24px, 8vh, 88px) auto 24px;
    padding: 0 16px; gap: 16px;
}
#transcript-card {
    background: var(--background-fill-primary);
    border: 1px solid var(--border-color-primary); border-radius: 20px;
    overflow: hidden;
}
#transcript-card > div { background: transparent; }
#result-header {
    padding: 16px 28px 0; gap: 8px; align-items: flex-start; flex-wrap: nowrap;
}
#request-status { min-width: 0 !important; border: 0; background: transparent; }
#request-status textarea {
    background: transparent; border: 0; box-shadow: none;
    font-size: 13px; line-height: 1.45; color: var(--body-text-color-subdued);
    field-sizing: content; height: auto !important; max-height: 12em;
    overflow-y: auto !important;
}
#request-status.status-size-fallback textarea { min-height: 6em; }
#result-actions {
    gap: 2px; flex: 0 0 auto; flex-wrap: nowrap;
    width: max-content; min-width: 0 !important;
}
#result-actions button {
    width: 44px; min-width: 44px; height: 44px; padding: 12px;
    font-size: 0; background: transparent; border: 0; box-shadow: none; border-radius: 8px;
}
#result-actions button:hover { background: #e2ebe6; }
#result-actions button:focus-visible { outline: 2px solid #166450; outline-offset: -2px; }
#result-actions button:active { background: #c9e4d8; }
#transcript-card:has(#live-mic button[aria-label="Stop live transcription"]:not(.hidden))
    #result-actions { display: none !important; }
#recorded-audio, #cancel-live-connect, #live-connect-failed { display: none !important; }
#result-feedback-host {
    position: absolute; width: 1px; min-width: 0 !important; height: 1px;
    overflow: hidden; clip-path: inset(50%); white-space: nowrap;
}
#request-status.needs-settings textarea,
#request-status.speech-waiting textarea { color: #8a3b12; }
#request-status textarea::selection, #transcript textarea::selection {
    background: #c9e4d8;
}
#transcript { border: 0; background: transparent; padding: 8px 28px 20px; }
#transcript textarea {
    min-height: 280px; height: clamp(280px, 42vh, 520px) !important;
    font-size: clamp(20px, 2.2vw, 25px); line-height: 1.65;
    background: transparent; border: 0; box-shadow: none; resize: none;
    overflow-y: auto !important; overscroll-behavior: contain;
    scrollbar-width: thin; scrollbar-color: #9fb5aa transparent;
}
#transcript textarea::placeholder { color: #64746b; opacity: 1; }
#transcript textarea:focus-visible { outline: 2px solid #166450; outline-offset: 3px; }
#composer-bar {
    padding: 12px 20px; gap: 12px; align-items: center;
    border-top: 1px solid var(--border-color-primary); flex-wrap: nowrap;
}
#audio-attachment { min-width: 0; background: transparent; border: 0; }
#audio-attachment textarea { background: transparent; }
#live-mic-host { min-width: 52px !important; flex-grow: 0; gap: 0; }
#live-mic-stream {
    min-width: 0 !important; border: 0; padding: 0; background: transparent;
    overflow: visible !important;
}
#live-mic-stream .audio-container, #live-mic-stream .mic-wrap {
    border: 0; padding: 0; background: transparent; gap: 0;
}
#live-mic-stream .top-panel { display: none; }
#live-mic-stream .mic-wrap {
    display: flex; flex-direction: row; align-items: center; gap: 16px; width: 100%;
    margin: 0;
}
/* While recording, the live waveform takes the attachment's place across the bar. */
#live-mic-stream .mic-wrap > div:not(.controls) { flex: 1 1 auto; min-width: 0; }
/* Gradio's countdown tracks the two-hour limit and reads like a level meter. */
#live-mic-stream .streaming-bar { display: none; }
#composer-bar:has(#live-mic-stream .stop-button) #audio-attachment { display: none; }
#live-mic-host:has(#live-mic-stream .stop-button) {
    flex: 1 1 auto !important; min-width: 0 !important; padding-left: 8px;
}
#live-mic-host:has(#live-mic-stream .stop-button) #live-mic-stream,
#live-mic-stream .audio-container, #live-mic-stream .mic-wrap { width: 100%; }
#live-mic-stream .controls {
    display: flex; flex-direction: row; flex-wrap: nowrap;
    align-items: center; gap: 8px; padding: 0; margin-left: auto;
}
#live-mic-stream .controls > button {
    display: flex; align-items: center; justify-content: center;
    flex: none; width: 52px; height: 52px; padding: 14px;
    border: 0; border-radius: 50%; background: #166450; color: white; font-size: 0;
}
#live-mic-stream .controls > button:hover { background: #104c3d; }
#live-mic-stream .controls > button:active { background: #0c4033; }
#live-mic-stream .controls > button:disabled { opacity: 0.6; cursor: not-allowed; }
#live-mic-stream .record-icon { display: none; }
#live-mic-stream .spinner-button .icon { width: 22px; height: 22px; }
#live-mic-stream .controls > button:focus-visible {
    outline: 2px solid #166450; outline-offset: 3px;
}
/* The app moves Gradio's microphone menu into Options. */
#mic-device-field {
    padding: 0; border: 0; background: transparent;
}
#mic-device-field label {
    display: flex; align-items: center; min-height: 28px;
    margin-bottom: 8px; padding-right: 40px;
    color: var(--block-title-text-color); font-size: var(--block-title-text-size);
    font-weight: var(--block-title-text-weight); line-height: var(--line-sm);
}
#mic-device-slot .mic-select {
    width: 100%; max-width: none !important; height: auto !important;
    min-width: 0; min-height: 44px;
    margin: 0; padding: var(--input-padding); line-height: var(--line-md); appearance: auto;
    border: var(--input-border-width) solid var(--input-border-color);
    border-radius: var(--input-radius); background: var(--input-background-fill);
    box-shadow: var(--input-shadow); color: var(--body-text-color);
    font-family: inherit; font-size: var(--input-text-size); text-overflow: ellipsis;
}
#mic-device-slot .mic-select:disabled { color: #64746b; cursor: not-allowed; }
#mic-device-slot:empty::before {
    content: "Shown when live recording is available.";
    color: var(--block-info-text-color); font-size: var(--block-info-text-size);
}
#mic-device-slot .mic-select:focus-visible {
    outline: 2px solid #166450; outline-offset: 2px;
}
#live-mic { min-width: 52px !important; flex-grow: 0; border: 0; background: transparent; }
#live-mic .audio-container > .block {
    padding: 0; border: 0; background: transparent; overflow: visible !important;
}
#live-mic label { display: none; }
#live-mic .input-container {
    height: 52px; justify-content: center; align-items: center;
}
#live-mic button.button {
    width: 52px; height: 52px; border-radius: 50%; background: #166450;
}
#live-mic button[aria-label="mute audio"],
#live-mic button[aria-label="unmute audio"] { display: none !important; }
#live-mic:has(button[aria-label="Stop live transcription"]:not(.hidden))
    button[aria-label="Start live transcription"] { display: none !important; }
#live-mic button.button .icon {
    width: 22px; height: 22px; fill: none !important;
    color: white !important; stroke: white !important;
}
#live-mic button:focus-visible { outline: 3px solid #166450; outline-offset: -3px; }
#file-submit {
    width: 52px; min-width: 52px; height: 52px; padding: 14px;
    border-radius: 50%; font-size: 0; background: #166450; color: white;
}
#file-submit:focus-visible { outline: 3px solid #166450; outline-offset: 3px; }
#live-mic-host.attachment-active { display: none; }
#setup-view {
    max-width: 1040px; margin: clamp(24px, 6vh, 64px) auto 24px; padding: 24px 28px;
    gap: 16px; background: var(--background-fill-primary);
    border: 1px solid var(--border-color-primary); border-radius: 20px;
}
#back-to-transcript { align-self: flex-start; width: auto; }
#setup-title h2 { margin: 0; }
:is(#settings-sidebar, #options-sidebar) {
    --block-title-text-color: var(--body-text-color);
    --block-title-text-size: 14px; --block-title-text-weight: 500;
    --block-label-text-color: var(--body-text-color);
    --block-label-text-size: 14px; --block-label-text-weight: 500;
    --input-text-size: 14px; --input-border-width: 1px;
    --input-border-color: #788b7e; --input-border-color-focus: #166450;
    --input-placeholder-color: var(--body-text-color-subdued);
    --input-radius: 8px; --input-padding: 10px 12px;
    --checkbox-background-color-selected: #166450;
    --checkbox-border-color-selected: #166450;
    --checkbox-label-background-fill: var(--background-fill-primary);
    --checkbox-label-background-fill-hover: #e2ebe6;
    --checkbox-label-background-fill-selected: #e2ebe6;
    font-family: var(--font); font-size: 14px; line-height: 1.5;
    color: var(--body-text-color);
}
.options-heading h3 {
    margin: 0; font-size: 14px; font-weight: 600; line-height: 1.6;
    color: var(--body-text-color);
}
#options-sidebar #file-only-note {
    margin-top: 8px; padding-top: 20px;
    border-top: 1px solid var(--border-color-primary) !important;
}
#file-only-note .concept-help-button { top: 12px; }
:is(#settings-sidebar, #options-sidebar) .sidebar-content {
    scrollbar-width: thin; scrollbar-color: #9fb5aa transparent;
    scrollbar-gutter: stable both-edges; overscroll-behavior: contain;
    padding: 20px 16px;
}
:is(#settings-sidebar, #options-sidebar) .sidebar-title {
    display: flex; align-items: center; min-height: 32px;
}
#options-sidebar .sidebar-title {
    padding-left: 8px;
}
:is(#settings-sidebar, #options-sidebar) .block {
    --block-border-width: 0px;
    padding: 0; border: 0; border-radius: 0; background: transparent;
    box-shadow: none; overflow: visible !important;
}
:is(#settings-sidebar, #options-sidebar) .form {
    border: 0; border-radius: 0; background: transparent; box-shadow: none;
    gap: 16px; overflow: visible;
}
:is(#settings-sidebar, #options-sidebar) [data-testid="textbox"],
#option-language .secondary-wrap {
    min-height: 44px;
}
:is(#file-style, #option-timestamps) .wrap { gap: 6px; }
:is(#file-style, #option-timestamps) label {
    display: flex; align-items: center; justify-content: center;
    flex: 1 1 auto; min-height: 44px; padding: 8px 4px; gap: 6px;
}
:is(#file-style, #option-timestamps) label > span { margin: 0; }
#batch-model .wrap { flex-direction: column; gap: 6px; }
#batch-model label {
    display: flex; align-items: center; width: 100%; min-height: 44px;
    padding: 8px 12px; gap: 10px;
}
#batch-model label > span { margin: 0; }
:is(#settings-sidebar, #options-sidebar) :is(input[type="radio"], input[type="checkbox"]) {
    border: 1px solid var(--input-border-color);
}
:is(#settings-sidebar, #options-sidebar)
    :is(input[type="radio"], input[type="checkbox"]):checked {
    border-color: #166450;
}
#option-diarization label {
    display: flex; align-items: center; min-height: 44px; padding-right: 40px;
    font-weight: 500;
}
#option-diarization .concept-help-button { top: 0; }
#open-setup {
    min-height: 44px; font-size: 14px; font-weight: 500;
    color: var(--body-text-color); background: transparent;
    border: 1px solid var(--border-color-primary); border-radius: 8px;
}
#open-setup:hover { background: #e2ebe6; }
:is(#settings-sidebar, #options-sidebar)
    :is(input, textarea, select):focus-visible {
    outline: 2px solid #166450; outline-offset: 2px;
}
/* Language: one ring around the whole field instead of the input plus Gradio's border.
   Two ids outrank the sidebar rule once Gradio prefixes both. */
#options-sidebar #option-language input:focus-visible { outline: none; }
#option-language .container > .wrap:has(input:focus-visible) {
    outline: 2px solid #166450; outline-offset: 2px;
}
#option-language:has(input[aria-invalid="true"]) .container > .wrap { border-color: #8a3b12; }
#option-language:has(input[aria-invalid="true"]) .container > .wrap:has(input:focus-visible) {
    outline-color: #8a3b12;
}
/* Gradio places the list inside the field's border; line it up with the border edge. */
#option-language ul.options { margin-left: calc(-1 * var(--input-border-width)); }
#option-language ul.options li.item:hover { background: #e2ebe6; }
#option-language ul.options li.item.active {
    background: #e2ebe6; outline: 2px solid #166450; outline-offset: -2px;
}
#option-language ul.options li.item[data-unavailable] { color: #52645b; font-style: italic; }
@media (pointer: coarse) {
    #option-language ul.options li.item { min-height: 44px; align-items: center; }
}
/* The empty note takes no space; with text it sits just under the field. */
#language-note { margin-top: -16px; }
#language-note:has(.language-note) { margin-top: -8px; }
.language-note {
    display: flex; align-items: flex-start; gap: 8px; margin: 0;
    font-size: 13px; line-height: 1.5; color: #52645b; text-wrap: pretty;
}
.language-note[data-state="conflict"] { color: #8a3b12; }
/* Gradio's .prose * would repaint the text in body colour. */
#language-note .language-note * { color: inherit; }
.language-note strong { font-weight: 600; }
.language-note::before {
    content: ""; flex: none; width: 16px; height: 16px; margin-top: 2px;
    background: currentColor;
    -webkit-mask-position: center; -webkit-mask-size: contain; -webkit-mask-repeat: no-repeat;
    mask-position: center; mask-size: contain; mask-repeat: no-repeat;
}
#audio-attachment { --input-placeholder-color: #64746b; }
#settings-sidebar #file-settings {
    padding-top: 20px; border-top: 1px solid var(--border-color-primary) !important;
}
#settings-sidebar .model-heading h3 {
    display: flex; align-items: center; gap: 8px; min-height: 28px; margin: 0;
    font-size: 14px; font-weight: 600; line-height: 1.6;
    color: var(--body-text-color);
}
.has-concept-help { position: relative; }
:is(#settings-sidebar, #options-sidebar) .has-concept-help [data-testid="block-info"],
#file-only-note h3 {
    display: flex; align-items: center; min-height: 28px;
    margin-bottom: 8px; padding-right: 44px; z-index: auto;
}
.concept-help-button {
    position: absolute; top: -8px; right: 0; width: 44px; height: 44px;
    display: grid; place-items: center; border-radius: 8px;
    color: var(--body-text-color-subdued); background: transparent; cursor: pointer; z-index: 2;
}
.concept-help-button:hover, .concept-help-button[aria-expanded="true"] {
    color: #166450; background: #e2ebe6;
}
.concept-help-button svg { width: 16px; height: 16px; }
.concept-help-button:focus-visible, .concept-help a:focus-visible, #open-setup:focus-visible {
    outline: 2px solid #166450; outline-offset: 2px;
}
.concept-help {
    position: fixed; inset: auto; margin: 0; box-sizing: border-box;
    width: min(288px, calc(100vw - 24px)); max-height: calc(100dvh - 24px);
    overflow-y: auto; padding: 16px; border: 1px solid #aebfb4;
    border-radius: 12px; background: #faf9f5; color: #233d34;
    font: 14px/1.5 var(--font); text-wrap: pretty;
}
.concept-help p { margin: 8px 0 12px; }
.concept-help a { color: #166450; text-decoration: underline; text-underline-offset: 3px; }
@media (max-width: 600px) {
    #workspace { margin-top: 40px; padding: 0 4px; }
    #result-header { padding: 12px 8px 0 16px; gap: 4px; }
    #request-status { flex: 1 1 0; }
    #result-actions { margin-left: auto; gap: 0; }
    #transcript { padding: 8px 16px 16px; }
    #transcript textarea { min-height: 280px; }
    #composer-bar { padding: 10px 12px; gap: 8px; flex-wrap: wrap; }
    #audio-attachment { flex-basis: calc(100% - 72px); }
    #composer-bar:has(#live-mic-stream) { flex-wrap: nowrap; }
    #composer-bar:has(#live-mic-stream) #audio-attachment {
        min-width: 0 !important; flex: 1 1 0;
    }
    #setup-view { margin-top: 40px; padding: 16px; border-radius: 16px; }
}
"""

# Inline SVG icons drawn with CSS masks. Gradio button icons are cached copies,
# and delete_cache removes them, which leaves broken images in a long session.
ICON_PATHS = {
    "copy": '<rect x="8" y="8" width="12" height="12" rx="2"/>'
    '<path d="M16 8V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h3"/>',
    "download": '<path d="M12 3v12m-5-5 5 5 5-5M4 16v4a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-4"/>',
    "clear": '<path d="M4 6h16M9 6V3h6v3m-9 0 1 15h10l1-15M10 10v7m4-7v7"/>',
    "submit": '<path d="M12 19V5m-6 6 6-6 6 6"/>',
    "check": '<path d="m5 12 4 4L19 6"/>',
    "microphone": '<rect x="9" y="2" width="6" height="13" rx="3"/>'
    '<path d="M5 10v2a7 7 0 0 0 14 0v-2M12 19v3m-4 0h8"/>',
    "audio-file": '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8zM14 2v6h6M8 13v4m4-6v8m4-6v4"/>',
    "stop": '<rect x="6" y="6" width="12" height="12" rx="1"/>',
    "alert": '<path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/>'
    '<path d="M12 9v4m0 4h.01"/>',
    "info": '<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7v1"/>',
}


def _icon_mask(name: str) -> str:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        'stroke="black" stroke-width="1.7" stroke-linecap="round" '
        f'stroke-linejoin="round">{ICON_PATHS[name]}</svg>'
    )
    return 'url("data:image/svg+xml;base64,' + base64.b64encode(svg.encode()).decode() + '")'


WORKSPACE_CSS += (
    "".join(
        f"#{element}::before {{ -webkit-mask-image: {_icon_mask(name)}; mask-image: {_icon_mask(name)}; }}\n"
        for element, name in (
            ("copy-transcript", "copy"),
            ("download-recording", "download"),
            ("clear-result", "clear"),
            ("file-submit", "submit"),
            ("live-mic-stream .record-button", "microphone"),
            ("live-mic-stream .stop-button", "stop"),
            ("live-settings .model-heading h3", "microphone"),
            ("file-settings .model-heading h3", "audio-file"),
            ('copy-transcript[data-copied="true"]', "check"),
            ('language-note [data-state="conflict"]', "alert"),
            ('language-note [data-state="info"]', "info"),
        )
    )
    + """
#result-actions button::before, #file-submit::before,
#live-mic-stream .record-button::before, #live-mic-stream .stop-button::before,
#settings-sidebar .model-heading h3::before {
    content: ""; display: block; flex: none; width: 20px; height: 20px;
    background: currentColor;
    -webkit-mask-position: center; -webkit-mask-size: contain;
    -webkit-mask-repeat: no-repeat;
    mask-position: center; mask-size: contain; mask-repeat: no-repeat;
}
#result-actions button { color: #233d34; }
#copy-transcript[data-copied="true"] { color: #166450; }
#file-submit::before, #live-mic-stream .controls > button::before {
    width: 22px; height: 22px;
}
/* Gradio paints its own stop square; keep the app's white icon. */
#live-mic-stream .controls > button::before {
    background: currentColor !important; border: 0 !important; border-radius: 0 !important;
}
"""
)

WORKSPACE_JS = """() => {
    // FastRTC creates one peer connection per start. Keep the latest so Stop can
    // cancel an attempt that has not connected yet.
    let livePeer = null;
    const NativePeer = window.RTCPeerConnection;
    if (NativePeer) {
        window.RTCPeerConnection = class extends NativePeer {
            constructor(...args) {
                super(...args);
                livePeer = this;
                // FastRTC only toasts a failed connection; the server never hears
                // about it, so the status would stay "Connecting...".
                this.addEventListener('connectionstatechange', () => {
                    if (this === livePeer && this.connectionState === 'failed') {
                        livePeer = null;
                        document.getElementById('live-connect-failed')?.click();
                    }
                });
            }
        };
    }
    if (!CSS.supports('field-sizing', 'content')) {
        document.getElementById('request-status')?.classList.add('status-size-fallback');
    }
    const docs = 'https://learn.microsoft.com/azure/ai-services/speech-service/';
    const streamingDoc = docs + 'mai-transcribe-2-streaming-realtime';
    const fileDoc = docs + 'mai-transcribe';
    const help = [
        ['live-endpoint', 'Streaming endpoint',
            'MAI-Transcribe-2-Streaming transcribes meeting audio live, returning partial text '
            + 'while you speak and a final transcript when you stop. It is in public preview. '
            + 'Enter the resource URL or the Foundry project endpoint. The app uses the resource root '
            + 'from either one. Copy it from Keys and Endpoint or the project overview for '
            + 'the resource hosting your streaming deployment.',
            streamingDoc + '#connection-and-authentication'],
        ['live-deployment', 'Deployment name',
            'Optional. Leave empty to use MAI-Transcribe-2-Streaming. If your deployment has '
            + 'a custom name, copy Name under Deployment info in Foundry. Azure routes by '
            + 'deployment name, not the catalog Model name.', streamingDoc + '#prerequisites'],
        ['live-key', 'Streaming API key',
            'A secret from the same resource as the streaming endpoint. '
            + 'It is used for this app session and is not saved by the app.',
            streamingDoc + '#connection-and-authentication'],
        ['batch-model', 'File transcription model',
            'MAI-Transcribe-2.5 is in public preview: 65 languages, up to 10,000 key phrases, '
            + 'and lower error rates. MAI-Transcribe-2 is generally available for production '
            + 'workloads that need a GA model. Both use the same endpoint and request format.',
            fileDoc + '#use-a-mai-transcribe-model'],
        ['batch-endpoint', 'File transcription endpoint',
            'The selected MAI-Transcribe model transcribes an attached recording after you submit it, using '
            + 'the Speech fast transcription API rather than the streaming deployment. '
            + 'Enter the resource URL or the Foundry project endpoint. No model deployment is needed. '
            + 'The app uses the resource root from either one. '
            + 'This resource can differ from the streaming resource and must support the selected model.',
            fileDoc + '#prerequisites'],
        ['batch-key', 'File transcription API key',
            'A secret from the resource matching the file transcription endpoint. '
            + 'The app does not reuse your streaming key.',
            fileDoc + '#prerequisites'],
        ['mic-device-field', 'Microphone',
            'Used for live recording.', streamingDoc],
        ['option-language', 'Language',
            'Applies to live captions and file transcription. Auto-detect is the default; choose '
            + "a language only when you're sure of it. Live recordings use the language set before "
            + 'you start. Burmese, Croatian, Javanese, Serbian, and Welsh, marked (2.5 only), work '
            + 'only with MAI-Transcribe-2.5 file transcription.',
            fileDoc + '#language-support'],
        ['file-only-note', 'File transcription options',
            'Live streaming accepts only Language. These options apply when you attach '
            + 'and submit a file.', fileDoc + '#use-a-mai-transcribe-model'],
        ['file-style', 'Transcription style',
            "File transcription only. Clean, this app's default, removes disfluencies such as "
            + '"um". Verbatim, the API default, keeps them. Live streaming has no style option.',
            fileDoc + '#use-a-mai-transcribe-model'],
        ['option-diarization', 'Speaker labels',
            'File transcription only. Adds Speaker 1, Speaker 2, and so on with start times. '
            + 'Off by default. Review recording limits in the linked reference.',
            fileDoc + '#use-a-mai-transcribe-model'],
        ['option-timestamps', 'Timestamps',
            'File transcription only. Segment shows a start time per segment; Word also lists '
            + 'each word time. None is the API default.', fileDoc + '#use-a-mai-transcribe-model'],
        ['option-phrases', 'Key phrases',
            'File transcription only. Names or terms the model is likely to hear, separated by commas or newlines. '
            + 'They are optional hints, not forced output. MAI-Transcribe-2.5 accepts up to '
            + '__MAX_PREVIEW_PHRASES__ phrases; MAI-Transcribe-2 accepts up to __MAX_GA_PHRASES__. '
            + 'Each phrase can have up to __MAX_PHRASE_LENGTH__ characters.',
            fileDoc + '#use-a-mai-transcribe-model'],
    ];
    const settingsSidebar = () => document.getElementById('live-endpoint')?.closest('.sidebar')
        || document.querySelector('.sidebar:not(.right)');
    const positionHelp = (button, popup) => {
        const anchor = button.getBoundingClientRect();
        const box = popup.getBoundingClientRect();
        const margin = 12;
        const gap = 8;
        let left = anchor.left;
        let top = anchor.bottom + gap;
        const panel = button.closest('.sidebar')?.getBoundingClientRect();
        if (panel) {
            // Open beside the sidebar so help never covers the controls it explains.
            if (panel.left - gap - margin >= box.width) {
                left = panel.left - gap - box.width;
                top = anchor.top;
            } else if (innerWidth - panel.right - gap - margin >= box.width) {
                left = panel.right + gap;
                top = anchor.top;
            } else {
                // No room beside it: use the half of the screen away from the control.
                const field = button.closest('.has-concept-help').getBoundingClientRect();
                left = panel.left + (panel.width - box.width) / 2;
                top = field.top + field.bottom < innerHeight ? innerHeight - box.height - margin : margin;
            }
        }
        popup.style.left = `${Math.max(margin, Math.min(left, innerWidth - box.width - margin))}px`;
        popup.style.top = `${Math.max(margin, Math.min(top, innerHeight - box.height - margin))}px`;
    };
    const addConceptHelp = () => {
        for (const [selector, title, explanation, url] of help) {
            const host = document.querySelector(`#${selector}`);
            if (!host || host.querySelector('.concept-help-button')) continue;
            host.classList.add('has-concept-help');
            const id = selector.split(' ')[0] + '-help';
            const popup = document.createElement('div');
            popup.id = id;
            popup.className = 'concept-help';
            popup.setAttribute('popover', 'auto');
            popup.setAttribute('role', 'dialog');
            popup.setAttribute('aria-label', title);
            const heading = document.createElement('strong');
            heading.textContent = title;
            const body = document.createElement('p');
            body.id = id + '-description';
            body.textContent = explanation;
            const link = document.createElement('a');
            link.textContent = 'Learn more';
            link.href = url;
            link.target = '_blank';
            link.rel = 'noopener noreferrer';
            link.setAttribute('aria-label', `Learn more about ${title.toLowerCase()} (opens in a new tab)`);
            popup.append(heading, body, link);
            const button = document.createElement('button');
            button.type = 'button';
            button.className = 'concept-help-button';
            button.setAttribute('aria-label', `About ${title.toLowerCase()}`);
            button.setAttribute('aria-haspopup', 'dialog');
            button.setAttribute('aria-expanded', 'false');
            button.setAttribute('aria-controls', id);
            button.setAttribute('popovertarget', id);
            button.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" '
                + 'stroke-width="1.7" aria-hidden="true"><circle cx="12" cy="12" r="9"/>'
                + '<path d="M12 11v6M12 7v1"/></svg>';
            popup.addEventListener('toggle', () => {
                const open = popup.matches(':popover-open');
                button.setAttribute('aria-expanded', String(open));
                if (open) positionHelp(button, popup);
            });
            host.append(button, popup);
            for (const control of host.querySelectorAll('input, textarea, select')) {
                control.setAttribute('aria-describedby', [
                    control.getAttribute('aria-describedby'), body.id,
                ].filter(Boolean).join(' '));
            }
        }
    };
    addConceptHelp();
    for (const sidebar of document.querySelectorAll('.sidebar')) {
        new MutationObserver(addConceptHelp).observe(sidebar, {childList: true, subtree: true});
        sidebar.addEventListener('scroll', () => {
            sidebar.querySelectorAll('.concept-help:popover-open').forEach(popup => popup.hidePopover());
        }, true);
    }
    window.addEventListener('resize', () => {
        document.querySelectorAll('.concept-help:popover-open').forEach(popup => popup.hidePopover());
    });
    // Gradio 5.50 blurs Language inside the mousedown or Enter that picks a choice,
    // dropping focus to the page. Return it like a native select. Touch keeps the
    // blur so the on-screen keyboard does not reopen.
    let languageChoice = false;
    const languageInput = () => document.querySelector('#option-language input');
    const markLanguageChoice = () => {
        languageChoice = true;
        setTimeout(() => { languageChoice = false; });
    };
    document.addEventListener('pointerdown', event => {
        if (event.pointerType !== 'touch' && event.target.closest('#option-language ul.options')) {
            markLanguageChoice();
        }
    }, true);
    document.addEventListener('keydown', event => {
        if (event.key === 'Enter' && event.target === languageInput()) markLanguageChoice();
    }, true);
    document.addEventListener('focusout', event => {
        const input = languageInput();
        if (!languageChoice || event.target !== input) return;
        languageChoice = false;
        requestAnimationFrame(() => {
            if (document.activeElement !== document.body) return;
            input.focus({preventScroll: true});
            // Focus reopens Gradio's list; Escape closes it and keeps focus.
            input.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
        });
    }, true);
    // Gradio opens the list only on focus, so a click on the already focused field
    // would do nothing. Cycle focus to reopen it; Gradio unmounts the closed list.
    document.addEventListener('click', event => {
        const input = languageInput();
        if (event.target !== input || document.activeElement !== input) return;
        if (document.querySelector('#option-language ul.options')) return;
        input.blur();
        input.focus({preventScroll: true});
    });
    // Gradio 5.50 labels Language as a listbox pointing at a missing id. Patch
    // attributes only; Gradio still owns highlighting, filtering and open/close.
    const languageListId = 'option-language-options';
    const patchLanguage = () => {
        const input = languageInput();
        if (!input) return;
        if (input.getAttribute('role') !== 'combobox') {
            input.setAttribute('role', 'combobox');
            input.setAttribute('aria-autocomplete', 'list');
            input.setAttribute('aria-controls', languageListId);
            input.spellcheck = false;
        }
        const described = (input.getAttribute('aria-describedby') || '').split(' ').filter(Boolean);
        if (!described.includes('language-note')) {
            input.setAttribute('aria-describedby', ['language-note', ...described].join(' '));
        }
        const invalid = Boolean(document.querySelector('#language-note [data-state="conflict"]'));
        if (invalid) input.setAttribute('aria-invalid', 'true');
        else input.removeAttribute('aria-invalid');
        const list = document.querySelector('#option-language ul.options');
        if (!list) {
            input.removeAttribute('aria-activedescendant');
            return;
        }
        list.id = languageListId;
        list.setAttribute('aria-label', 'Languages');
        // Edge makes the scrollable list a Tab stop; Gradio removes it on blur,
        // so Tab from Language would drop focus to the page.
        list.tabIndex = -1;
        // Gradio sizes the list to the space left in the window; cap it so it
        // doesn't cover every file option.
        const height = list.style.maxHeight;
        if (height && !height.startsWith('min(')) list.style.maxHeight = `min(360px, ${height})`;
        const gaModel = document.querySelector('#batch-model input[value="__GA_MODEL__"]')?.checked;
        for (const row of list.querySelectorAll('li.item')) {
            row.id = `option-language-option-${row.dataset.index}`;
            row.querySelector('.inner-item')?.setAttribute('aria-hidden', 'true');
            const unavailable = Boolean(gaModel && row.getAttribute('aria-label')?.endsWith(', 2.5 only)'));
            row.toggleAttribute('data-unavailable', unavailable);
            if (unavailable) row.setAttribute('aria-description', 'Not available with __GA_MODEL__');
            else row.removeAttribute('aria-description');
        }
        const active = list.querySelector('li.item.active');
        if (active) input.setAttribute('aria-activedescendant', active.id);
        else input.removeAttribute('aria-activedescendant');
    };
    patchLanguage();
    const languageBlock = document.getElementById('option-language');
    if (languageBlock) new MutationObserver(patchLanguage).observe(languageBlock, {
        childList: true, subtree: true, attributes: true, attributeFilter: ['class', 'style'],
    });
    const languageNote = document.getElementById('language-note');
    if (languageNote) {
        languageNote.setAttribute('aria-live', 'polite');
        new MutationObserver(patchLanguage).observe(languageNote, {childList: true, subtree: true});
    }
    document.getElementById('batch-model')?.addEventListener('change', patchLanguage);
    // Keep the recorder to one button; its device menu lives in Options.
    const moveMicSelect = () => {
        const slot = document.getElementById('mic-device-slot');
        const select = document.querySelector('#live-mic-stream .mic-select');
        if (!slot || !select || select.parentElement === slot) return;
        slot.replaceChildren(select);
        select.id = 'mic-device-select';
        select.setAttribute('aria-describedby', 'mic-device-field-help-description');
    };
    const labelControls = () => {
        moveMicSelect();
        // Gradio 5 assigns a different name to each choice, breaking native arrow keys.
        for (const id of ['batch-model', 'file-style', 'option-timestamps']) {
            document.querySelectorAll(`#${id} input[type="radio"]`).forEach(radio => {
                radio.name = id;
            });
        }
        patchLanguage();
        for (const [selector, label] of [
            ['.record-button', 'Start live transcription'],
            ['.stop-button', 'Stop live transcription'],
            ['.spinner-button', 'Waiting for microphone permission'],
        ]) {
            const control = document.querySelector(`#live-mic-stream ${selector}`);
            if (!control) continue;
            control.setAttribute('aria-label', label);
            control.title = label;
        }
        const mic = document.querySelector('#live-mic .input-container > button.button');
        if (mic) {
            mic.setAttribute('aria-label', 'Start live transcription');
            mic.title = 'Start live transcription';
        }
        const stop = document.querySelector('#live-mic .input-container > button[aria-label="stop stream"]');
        if (stop) {
            stop.setAttribute('aria-label', 'Stop live transcription');
            stop.title = 'Stop live transcription';
        }
        const upload = document.querySelector('#audio-attachment button[data-testid="upload-button"]');
        if (upload) {
            upload.setAttribute('aria-label', 'Attach audio file');
            upload.title = 'Attach audio file';
        }
        const submit = document.getElementById('file-submit');
        if (submit) {
            submit.setAttribute('aria-label', 'Transcribe attached audio');
            submit.title = 'Transcribe attached audio';
        }
        for (const [id, label] of [
            ['copy-transcript', 'Copy transcript'],
            ['download-recording', document.querySelector('#recorded-audio textarea, #recorded-audio input')?.value
                ? 'Download recording' : 'Download transcript'],
            ['clear-result', 'Clear transcript and audio'],
        ]) {
            const button = document.getElementById(id);
            if (button && !button.dataset.copied) {
                button.setAttribute('aria-label', label);
                button.title = label;
            }
        }
        for (const [button, label] of [
            [document.querySelectorAll('#deployment-script button.icon-button')[0], 'Download setup script'],
            [document.querySelectorAll('#deployment-script button.icon-button')[1], 'Copy setup script'],
        ]) {
            button?.setAttribute('aria-label', label);
            if (button) button.title = label;
        }
        document.querySelectorAll('.sidebar').forEach(sidebar => {
            const toggle = sidebar.querySelector('.toggle-button');
            if (!toggle) return;
            const name = sidebar.classList.contains('right') ? 'transcription options' : 'settings';
            const label = `${sidebar.classList.contains('open') ? 'Close' : 'Open'} ${name}`;
            toggle.setAttribute('aria-label', label);
            toggle.title = label;
        });
        // Visible labels repeat across the two model groups; keep accessible names unique.
        for (const [id, name] of [
            ['live-endpoint', 'MAI-Transcribe-2-Streaming endpoint'],
            ['live-deployment', 'MAI-Transcribe-2-Streaming deployment name'],
            ['live-key', 'MAI-Transcribe-2-Streaming API key'],
            ['batch-endpoint', 'File transcription endpoint'],
            ['batch-key', 'File transcription API key'],
        ]) {
            document.querySelector(`#${id} textarea, #${id} input`)?.setAttribute('aria-label', name);
        }
    };
    labelControls();
    const toolbar = document.getElementById('composer-bar');
    if (toolbar) new MutationObserver(labelControls).observe(
        toolbar, {childList: true, subtree: true}
    );
    const resultHeader = document.getElementById('result-header');
    if (resultHeader) new MutationObserver(labelControls).observe(
        resultHeader, {childList: true, subtree: true}
    );
    const scriptOutput = document.getElementById('deployment-script');
    if (scriptOutput) new MutationObserver(labelControls).observe(
        scriptOutput, {childList: true, subtree: true}
    );
    document.querySelectorAll('.sidebar').forEach(sidebar => new MutationObserver(labelControls).observe(
        sidebar, {attributes: true, attributeFilter: ['class'], subtree: true}
    ));

    // Gradio renders a non-interactive textbox as disabled, which keyboard
    // users cannot focus or scroll. Keep it read-only but focusable instead.
    const readableTranscript = () => {
        const transcript = document.querySelector('#transcript textarea');
        if (!transcript || !transcript.disabled) return;
        transcript.disabled = false;
        transcript.readOnly = true;
        transcript.setAttribute('aria-readonly', 'true');
        transcript.setAttribute('aria-label', 'Transcript');
    };
    readableTranscript();
    const transcriptHost = document.getElementById('transcript');
    if (transcriptHost) new MutationObserver(readableTranscript).observe(
        transcriptHost,
        {attributes: true, attributeFilter: ['disabled'], childList: true, subtree: true},
    );

    // Textarea value updates do not trigger MutationObserver. Follow live
    // deltas explicitly, even when the status has not changed.
    let lastTranscript = null;
    let lastTranscriptValue = '';
    let lastStatus = '';
    setInterval(() => {
        const transcript = document.querySelector('#transcript textarea');
        const text = transcript?.value || '';
        if (transcript !== lastTranscript || text !== lastTranscriptValue) {
            lastTranscript = transcript;
            lastTranscriptValue = text;
            const stop = document.querySelector(
                '#live-mic-stream .stop-button, '
                + '#live-mic .input-container > button[aria-label="Stop live transcription"]:not(.hidden)',
            );
            if (transcript && stop?.getClientRects().length) {
                requestAnimationFrame(() => { transcript.scrollTop = transcript.scrollHeight; });
            }
        }
        const statusInput = document.querySelector('#request-status textarea');
        statusInput?.setAttribute('aria-live', 'polite');
        const current = statusInput?.value || '';
        if (current === lastStatus) return;
        lastStatus = current;
        document.getElementById('request-status')?.classList.toggle(
            'speech-waiting', current.startsWith('Speech connection lost'),
        );
        if (current.startsWith('Transcribing file')) {
            // On narrow screens the options panel overlays the transcript; close
            // it after submit so the result and its actions stay reachable.
            const options = document.getElementById('options-sidebar');
            const card = document.querySelector('#transcript textarea');
            if (options?.classList.contains('open') && card) {
                const a = options.getBoundingClientRect();
                const b = card.getBoundingClientRect();
                const covers = a.left < b.right - 40 && a.right > b.left + 40;
                if (covers) options.querySelector('.toggle-button')?.click();
            }
        }
        // A finished file opens at its first line once; readers then control scrolling.
        if (current.startsWith('File transcription complete')) {
            requestAnimationFrame(() => {
                const transcript = document.querySelector('#transcript textarea');
                if (transcript) transcript.scrollTop = 0;
            });
        }
    }, 200);

    // Check required settings before a click starts WebRTC or a billable request.
    const field = id => document.querySelector(`#${id} textarea, #${id} input`);
    const valueOf = id => (field(id)?.value || '').trim();
    const missing = (model, endpointId, keyId) => {
        if (!valueOf(endpointId)) return [endpointId, `Add the ${model} endpoint in Settings.`];
        if (!valueOf(keyId)) return [keyId, `Add the ${model} API key in Settings.`];
        return null;
    };
    const openSettings = fieldId => {
        const sidebar = settingsSidebar();
        if (sidebar && !sidebar.classList.contains('open')) {
            sidebar.querySelector('.toggle-button')?.click();
        }
        setTimeout(() => field(fieldId)?.focus(), 250);
    };
    const showStatus = message => {
        const status = document.getElementById('request-status');
        const box = status?.querySelector('textarea');
        if (!box) return;
        box.value = message;
        status.classList.add('needs-settings');
        box.dispatchEvent(new Event('input', {bubbles: true}));
    };
    document.addEventListener('click', async event => {
        const copy = event.target.closest?.('#copy-transcript');
        if (copy) {
            const text = field('transcript')?.value || '';
            if (!text.trim()) return;
            try {
                await navigator.clipboard.writeText(text);
                copy.dataset.copied = 'true';
                copy.title = 'Copied';
                copy.setAttribute('aria-label', 'Transcript copied');
                const feedback = document.getElementById('result-feedback');
                if (feedback) feedback.textContent = 'Transcript copied.';
                setTimeout(() => {
                    delete copy.dataset.copied;
                    copy.title = 'Copy transcript';
                    copy.setAttribute('aria-label', 'Copy transcript');
                    if (feedback) feedback.textContent = '';
                }, 1600);
            } catch {
                showStatus('Could not copy. Select the transcript and copy it manually.');
            }
        }
        if (event.target.closest?.('#download-recording')) {
            const recording = field('recorded-audio')?.value || '';
            const text = field('transcript')?.value || '';
            if (!recording && !text.trim()) return;
            try {
                const link = document.createElement('a');
                if (recording) {
                    // The WAV stays on the server until Clear or the session ends.
                    const root = (window.gradio_config?.root || '').replace(/\\/$/, '');
                    link.href = `${root}/gradio_api/file=${encodeURI(recording)}`;
                    link.download = 'mai-recording.wav';
                    link.click();
                    return;
                }
                const url = URL.createObjectURL(new Blob([text], {
                    type: 'text/plain;charset=utf-8'
                }));
                link.href = url;
                link.download = 'mai-transcript.txt';
                link.click();
                setTimeout(() => URL.revokeObjectURL(url), 1000);
            } catch {
                showStatus('Could not download. Try again before clearing the result.');
            }
        }
    });
    document.addEventListener('input', event => {
        if (event.target.closest?.('.sidebar')) {
            document.getElementById('request-status')?.classList.remove('needs-settings');
        }
    });
    document.addEventListener('click', event => {
        if (event.target.closest?.('#open-setup')) {
            const sidebar = settingsSidebar();
            if (sidebar?.classList.contains('open')) sidebar.querySelector('.toggle-button')?.click();
            setTimeout(() => document.getElementById('back-to-transcript')?.focus(), 250);
            return;
        }
        if (event.target.closest?.('#back-to-transcript')) {
            setTimeout(() => document.querySelector('#live-mic button, #audio-attachment textarea')?.focus(), 250);
            return;
        }
        const stop = event.target.closest?.(
            '#live-mic .input-container > button[aria-label="Stop live transcription"]');
        if (stop) {
            const peer = livePeer;
            const opening = peer && peer.connectionState !== 'connected';
            // Before the first server update, FastRTC never sends the event that
            // finalizes the recording, so the status would stay "Connecting...".
            const silent = field('request-status')?.value === 'Connecting...';
            if (opening) {
                // FastRTC 0.0.34 handles Stop while connecting as a second start.
                // Report "disconnected" so FastRTC closes this attempt and shows Record.
                event.preventDefault();
                event.stopImmediatePropagation();
                livePeer = null;
                Object.defineProperty(peer, 'connectionState', {value: 'disconnected'});
                peer.dispatchEvent(new Event('connectionstatechange'));
            }
            if (opening || silent) {
                setTimeout(() => document.getElementById('cancel-live-connect')?.click());
            }
            if (opening) return;
        }
        const mic = event.target.closest?.('#live-mic .input-container > button.button');
        const submit = event.target.closest?.('#file-submit, #transcribe-demo');
        if (!mic && !submit) return;
        // The attachment is disabled while a live recording runs; never block Stop.
        if (mic && document.querySelector('#audio-attachment textarea')?.disabled) return;
        const problem = mic
            ? missing('MAI-Transcribe-2-Streaming', 'live-endpoint', 'live-key')
            : missing('file transcription', 'batch-endpoint', 'batch-key');
        if (!problem) {
            document.getElementById('request-status')?.classList.remove('needs-settings');
            return;
        }
        event.preventDefault();
        event.stopImmediatePropagation();
        showStatus(problem[1]);
        openSettings(problem[0]);
    }, true);
}""".replace("__MAX_PREVIEW_PHRASES__", f"{MAX_PHRASES[PREVIEW_MODEL]:,}").replace(
    "__MAX_GA_PHRASES__", str(MAX_PHRASES[GA_MODEL])
).replace("__MAX_PHRASE_LENGTH__", str(MAX_PHRASE_LENGTH)).replace("__GA_MODEL__", GA_MODEL)


def build_deployment_script(
    subscription: str,
    resource_group: str,
    account: str,
    capacity: float,
    action: str,
) -> str:
    subscription = (subscription or "").strip()
    resource_group = (resource_group or "").strip()
    account = (account or "").strip()
    if not re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", subscription):
        raise gr.Error("Enter the Azure subscription ID as a GUID.")
    if not re.fullmatch(r"[\w().-]{1,90}", resource_group) or resource_group.endswith("."):
        raise gr.Error(
            "Enter the resource group name using letters, numbers, underscores, hyphens, parentheses, or dots."
        )
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{1,63}", account):
        raise gr.Error("Enter the Foundry resource name, not a project name, endpoint, or resource ID.")
    if (
        isinstance(capacity, bool)
        or not isinstance(capacity, (int, float))
        or capacity % 1 != 0
        or not 1 <= capacity <= 30000
    ):
        raise gr.Error("Enter a whole number from 1 to 30000 RPM. Your available quota may be lower.")
    if action not in {"Check quota only", "Check and deploy"}:
        raise gr.Error("Choose Check quota only or Check and deploy.")
    script = (DATA_DIR / "deploy_streaming.sh").read_text(encoding="utf-8")
    for token, value in {
        "__SUBSCRIPTION__": shlex.quote(subscription),
        "__RESOURCE_GROUP__": shlex.quote(resource_group),
        "__ACCOUNT__": shlex.quote(account),
        "__CAPACITY__": str(int(capacity)),
        "__CHECK_ONLY__": "1" if action == "Check quota only" else "0",
    }.items():
        script = script.replace(token, value)
    return script


def build_app(transport: str | None = None) -> gr.Blocks:
    transport = mic_transport(transport)

    async def submit_file_result(
        audio: object,
        style: str,
        endpoint: str,
        api_key: str,
        language: str,
        diarization: bool,
        timestamps: str,
        phrases: str,
        model: str = PREVIEW_MODEL,
        request: gr.Request | None = None,
    ):
        discard_session_recording(_session_hash(request))
        args = (
            audio,
            style,
            endpoint,
            api_key,
            language,
            diarization,
            timestamps,
            phrases,
            model,
        )
        yield (
            "",
            "Transcribing file...",
            "",
            *result_action_updates("", ready=False, clearable=True),
        )
        async for result in results_with_actions(
            submit_attached_file(*args),
            clearable=True,
        ):
            yield result

    def select_attachment(audio: object):
        attached = bool(isinstance(audio, dict) and audio.get("files"))
        return (
            # Keep the recorder mounted; visible=False recreates its encoder on restore.
            gr.update(elem_classes=["attachment-active"] if attached else []),
            gr.update(visible=attached),
            gr.update(open=True) if attached else gr.skip(),
        )

    def show_setup(visible: bool):
        return gr.update(visible=not visible), gr.update(visible=visible)

    def start_microphone(request: gr.Request | None = None):
        discard_session_recording(_session_hash(request))
        return (
            "",
            "Connecting...",
            gr.update(interactive=False),
            "",
            *result_action_updates("", ready=False),
        )

    def finished_updates(result, request: gr.Request | None):
        text, message, recording = result
        if _session_hash(request):
            keep_session_recording(_session_hash(request), recording)
        return (
            text,
            message,
            gr.update(interactive=True),
            recording,
            *result_action_updates(text, recording),
        )

    async def end_unopened(session_id: str, message: str, request: gr.Request | None):
        # No live update arrived, so no state change will finalize this session.
        result = await finish_live_recording(session_id)
        if result is None:
            return (gr.skip(), message, gr.update(interactive=True), *(gr.skip(),) * 4)
        return finished_updates(result, request)

    async def cancel_microphone(session_id: str, request: gr.Request | None = None):
        return await end_unopened(
            session_id,
            "Stopped before the live connection opened.",
            request,
        )

    async def fail_microphone(session_id: str, request: gr.Request | None = None):
        return await end_unopened(session_id, LIVE_CONNECTION_FAILED, request)

    async def stop_microphone(session_id: str, request: gr.Request | None = None):
        result = await finish_live_recording(session_id)
        # A second FastRTC teardown event must not replace the saved result.
        if result is None:
            return (gr.skip(),) * 7
        return finished_updates(result, request)

    def start_gradio_microphone(request: gr.Request | None = None):
        browser = _browser_session_id(request)
        with _GRADIO_SESSIONS_LOCK:
            _GRADIO_STOPPED.discard(browser)
        _sweep_empty_gradio_chunks(microphone, demo)
        return start_microphone(request)

    async def stream_gradio_microphone(
        audio: object,
        endpoint_value: str,
        deployment_value: str,
        key_value: str,
        language_value: str,
        request: gr.Request | None = None,
    ):
        browser = _browser_session_id(request)
        path = _gradio_chunk_path(audio)
        if not browser or path is None:
            return gr.skip(), gr.skip()
        with _GRADIO_SESSIONS_LOCK:
            session = _GRADIO_SESSIONS.get(browser)
            stopped = browser in _GRADIO_STOPPED
            full = session is None and len(_GRADIO_SESSIONS) >= LIVE_SESSION_LIMIT
        if session is None and (stopped or full or not path.is_file()):
            # A late or replayed chunk after Stop must not start another recording.
            if path.is_file():
                _take_gradio_chunk(path, microphone, demo)
            if full and not stopped:
                return gr.skip(), "Too many live recordings are running. Try again later."
            return gr.skip(), gr.skip()
        if session is None:
            session = GradioMicrophoneSession([endpoint_value, deployment_value, key_value, language_value])
            with _GRADIO_SESSIONS_LOCK:
                _GRADIO_SESSIONS[browser] = session
        try:
            chunk = _take_gradio_chunk(path, microphone, demo)
            if chunk is not None:
                session.add_audio(*chunk)
        except (ValueError, RuntimeError, av.FFmpegError) as error:
            session.fail(
                str(error)
                if isinstance(error, (ValueError, RuntimeError))
                else "Microphone audio could not be converted to 24 kHz."
            )
            session.take_update()
            return gr.skip(), session.status
        if session.take_update() or session.error:
            return session.text, session.status
        return gr.skip(), gr.skip()

    async def stop_gradio_microphone(request: gr.Request | None = None):
        browser = _browser_session_id(request)
        loop = asyncio.get_running_loop()
        stopped_at = loop.time()
        # The browser can send its last chunk just after the stop event.
        while loop.time() - stopped_at < GRADIO_STOP_WAIT_SECONDS:
            with _GRADIO_SESSIONS_LOCK:
                session = _GRADIO_SESSIONS.get(browser)
            last = session.last_chunk_at if session is not None else stopped_at
            if loop.time() - max(last, stopped_at - GRADIO_STOP_QUIET_SECONDS) >= GRADIO_STOP_QUIET_SECONDS:
                break
            await asyncio.sleep(0.1)
        with _GRADIO_SESSIONS_LOCK:
            session = _GRADIO_SESSIONS.pop(browser, None)
            if browser:
                _GRADIO_STOPPED.add(browser)
        _sweep_empty_gradio_chunks(microphone, demo)
        if session is None:
            return (
                gr.skip(),
                "Stopped before any microphone audio arrived.",
                gr.update(interactive=True),
                *(gr.skip(),) * 4,
            )
        result = await session.finish()
        if result is None:
            return (
                session.text,
                session.status,
                gr.update(interactive=True),
                *(gr.skip(),) * 4,
            )
        return finished_updates(result, request)

    async def close_gradio_microphone(request: gr.Request) -> None:
        browser = _browser_session_id(request)
        with _GRADIO_SESSIONS_LOCK:
            session = _GRADIO_SESSIONS.pop(browser, None)
            _GRADIO_STOPPED.discard(browser)
        _sweep_empty_gradio_chunks(microphone, demo)
        discard_session_recording(_session_hash(request))
        if session is not None:
            await session.close()

    def clear_result(request: gr.Request | None = None):
        discard_session_recording(_session_hash(request))
        return (
            "",
            "Ready",
            "",
            *result_action_updates(""),
            gr.update(value=None, interactive=True),
            gr.update(elem_classes=[]),
            gr.update(visible=False),
        )

    theme = gr.themes.Base(
        primary_hue="emerald",
        neutral_hue="stone",
        radius_size="lg",
        font=["system-ui", "Segoe UI", "sans-serif"],
    ).set(
        body_background_fill="#e2ebe6",
        background_fill_primary="#faf9f5",
        background_fill_secondary="#f1f3ee",
        body_text_color="#233d34",
        body_text_color_subdued="#52645b",
        border_color_primary="#cdd7cf",
    )
    with gr.Blocks(
        title="MAI transcription",
        theme=theme,
        css=WORKSPACE_CSS,
        js=WORKSPACE_JS,
        analytics_enabled=False,
        delete_cache=(60, 600),
        fill_width=True,
    ) as demo:
        with gr.Sidebar(open=False, width=320, label="Settings", elem_id="settings-sidebar"):
            gr.Markdown("### Model configuration", elem_classes=["options-heading", "sidebar-title"])
            with gr.Column(elem_id="live-settings"):
                gr.HTML(
                    f'<h3 title="Live microphone transcription">{_unbroken(STREAMING_MODEL)}</h3>',
                    padding=False,
                    elem_classes="model-heading",
                )
                endpoint = gr.Textbox(
                    label="Endpoint",
                    lines=1,
                    max_lines=1,
                    placeholder="https://….azure.com",
                    max_length=256,
                    elem_id="live-endpoint",
                )
                api_key = gr.Textbox(
                    label="API key",
                    type="password",
                    placeholder="Enter API key",
                    max_length=256,
                    elem_id="live-key",
                )
                deployment_name = gr.Textbox(
                    label="Deployment name (optional)",
                    lines=1,
                    max_lines=1,
                    placeholder="Use model name",
                    max_length=128,
                    elem_id="live-deployment",
                )
                open_setup = gr.Button(
                    "Get setup command",
                    size="sm",
                    variant="secondary",
                    elem_id="open-setup",
                )
            with gr.Column(elem_id="file-settings"):
                gr.HTML(
                    '<h3 title="File transcription">File transcription</h3>',
                    padding=False,
                    elem_classes="model-heading",
                )
                batch_endpoint = gr.Textbox(
                    label="Endpoint",
                    lines=1,
                    max_lines=1,
                    placeholder="https://….azure.com",
                    max_length=256,
                    elem_id="batch-endpoint",
                )
                batch_api_key = gr.Textbox(
                    label="API key",
                    type="password",
                    placeholder="Enter API key",
                    max_length=256,
                    elem_id="batch-key",
                )
        with gr.Sidebar(
            open=False,
            width=320,
            label="Options",
            position="right",
            elem_id="options-sidebar",
        ) as options_sidebar:
            gr.Markdown("### Transcription options", elem_classes=["options-heading", "sidebar-title"])
            if transport == "gradio":
                # Gradio renders its device menu inside the recorder; JS moves it here.
                gr.HTML(
                    '<div id="mic-device-field">'
                    '<label for="mic-device-select">Microphone</label>'
                    '<div id="mic-device-slot"></div></div>',
                    padding=False,
                    elem_id="mic-device-block",
                )
            language = gr.Dropdown(
                [("Auto-detect", "")]
                + sorted(
                    [(f"{name} ({code})", code) for code, name in LANGUAGES.items()]
                    + [(f"{name} ({code}, 2.5 only)", code) for code, name in PREVIEW_LANGUAGES.items()]
                ),
                value="",
                label="Language",
                elem_id="option-language",
            )
            language_hint = gr.HTML("", elem_id="language-note", container=False, padding=False)
            gr.Markdown(
                "### File transcription only",
                elem_classes="options-heading",
                elem_id="file-only-note",
            )
            # Model leads the file options because it sets the languages and key phrases allowed.
            file_model = gr.Radio(
                [(f"{name} ({status})", name) for name, status in FILE_MODELS.items()],
                value=PREVIEW_MODEL,
                label="Model",
                elem_id="batch-model",
            )
            style = gr.Radio(
                [("Verbatim", "Verbatim"), ("Clean", "Clean")],
                value="Clean",
                label="Style",
                elem_id="file-style",
            )
            diarization = gr.Checkbox(
                value=False,
                label="Speaker labels",
                elem_id="option-diarization",
            )
            timestamps = gr.Radio(
                [("None", "None"), ("Segment", "Segment"), ("Word", "Word")],
                value="None",
                label="Timestamps",
                elem_id="option-timestamps",
            )
            phrases = gr.Textbox(
                label="Key phrases",
                lines=3,
                max_lines=6,
                placeholder=phrase_placeholder(PREVIEW_MODEL),
                max_length=phrase_max_length(PREVIEW_MODEL),
                elem_id="option-phrases",
            )
        recorded_audio = gr.Textbox(
            value="",
            interactive=False,
            show_label=False,
            container=False,
            elem_id="recorded-audio",
        )
        with gr.Column(elem_id="workspace") as workspace:
            with gr.Group(elem_id="transcript-card"):
                with gr.Row(elem_id="result-header"):
                    status = gr.Textbox(
                        label="Request status",
                        value="Ready",
                        show_label=False,
                        container=False,
                        interactive=False,
                        lines=1,
                        max_lines=2,
                        min_width=0,
                        elem_id="request-status",
                    )
                    with gr.Row(visible=False, elem_id="result-actions") as result_actions:
                        copy_transcript = gr.Button(
                            "Copy transcript",
                            min_width=44,
                            scale=0,
                            elem_id="copy-transcript",
                        )
                        download_recording = gr.Button(
                            "Download recording",
                            min_width=44,
                            scale=0,
                            elem_id="download-recording",
                        )
                        clear_button = gr.Button(
                            "Clear transcript and audio",
                            min_width=44,
                            scale=0,
                            elem_id="clear-result",
                        )
                    gr.HTML(
                        '<span id="result-feedback" role="status" aria-live="polite"></span>',
                        elem_id="result-feedback-host",
                    )
                live_transcript = gr.Textbox(
                    label="Live microphone transcript",
                    show_label=False,
                    placeholder="Your words appear here.",
                    lines=12,
                    max_lines=24,
                    interactive=False,
                    show_copy_button=False,
                    autoscroll=True,
                    container=False,
                    elem_id="transcript",
                )
                with gr.Row(elem_id="composer-bar"):
                    audio_input = gr.MultimodalTextbox(
                        label="Audio",
                        show_label=False,
                        placeholder="Attach audio",
                        sources=["upload"],
                        file_types=sorted(ALLOWED_EXTENSIONS),
                        file_count="single",
                        lines=1,
                        max_lines=1,
                        submit_btn=False,
                        container=False,
                        elem_id="audio-attachment",
                    )
                    # Never send updates to the WebRTC component itself. Gradio
                    # replaces an updated component in session state with a copy
                    # that has no stream handler, which breaks the next session.
                    with gr.Column(
                        scale=0,
                        min_width=52,
                        elem_id="live-mic-host",
                    ) as microphone_host:
                        microphone: WebRTC | gr.Audio
                        if transport == "fastrtc":
                            microphone = WebRTC(
                                label="Record live audio",
                                show_label=False,
                                container=False,
                                modality="audio",
                                mode="send-receive",
                                variant="textbox",
                                full_screen=False,
                                height=52,
                                width=52,
                                min_width=52,
                                scale=0,
                                button_labels={
                                    "start": "Record",
                                    "stop": "Stop",
                                    "waiting": "Connecting",
                                },
                                elem_id="live-mic",
                            )
                        else:
                            microphone = gr.Audio(
                                label="Record live audio",
                                show_label=False,
                                sources=["microphone"],
                                type="numpy",
                                streaming=True,
                                editable=False,
                                show_download_button=False,
                                show_share_button=False,
                                container=False,
                                waveform_options=gr.WaveformOptions(
                                    waveform_color="#6fae95",
                                    waveform_progress_color="#166450",
                                ),
                                min_width=0,
                                elem_id="live-mic-stream",
                            )
                    cancel_connect = gr.Button(
                        "Cancel live connection",
                        elem_id="cancel-live-connect",
                    )
                    connect_failed = gr.Button(
                        "Live connection failed",
                        elem_id="live-connect-failed",
                    )
                    run_button = gr.Button(
                        "Transcribe attached audio",
                        size="sm",
                        variant="primary",
                        scale=0,
                        min_width=52,
                        visible=False,
                        elem_id="file-submit",
                    )
        with gr.Column(visible=False, elem_id="setup-view") as setup_view:
            back_to_transcript = gr.Button(
                "← Back to transcript",
                size="sm",
                variant="secondary",
                elem_id="back-to-transcript",
            )
            gr.Markdown("## Set up the streaming model", elem_id="setup-title")
            gr.Markdown(
                "Create a deployment named **MAI-Transcribe-2-Streaming**, "
                "so the optional deployment field can stay empty.\n\n"
                "This app only generates a script. Copy it into **Bash in Azure Cloud Shell "
                "or WSL** after signing in with `az login`. Use an existing Foundry resource; "
                "creating a resource or project is not part of this script.",
            )
            with gr.Row():
                deploy_subscription = gr.Textbox(
                    label="Subscription ID",
                    placeholder="Azure subscription GUID",
                    lines=1,
                    max_lines=1,
                    max_length=36,
                    elem_id="deploy-subscription",
                )
                deploy_group = gr.Textbox(
                    label="Resource group",
                    placeholder="Resource group containing the resource",
                    lines=1,
                    max_lines=1,
                    max_length=90,
                    elem_id="deploy-group",
                )
                deploy_account = gr.Textbox(
                    label="Foundry resource name",
                    placeholder="Resource, not project",
                    lines=1,
                    max_lines=1,
                    max_length=64,
                    elem_id="deploy-account",
                )
            with gr.Row():
                deploy_capacity = gr.Number(
                    label="Requested rate limit (RPM)",
                    value=10,
                    minimum=1,
                    maximum=30000,
                    precision=0,
                    step=1,
                    info="The script checks your subscription's available quota.",
                    elem_id="deploy-capacity",
                )
                deploy_action = gr.Radio(
                    ["Check quota only", "Check and deploy"],
                    value="Check quota only",
                    label="Script action",
                    elem_id="deploy-action",
                )
            gr.Markdown(
                "**Global Standard.** The script checks the resource's current default model "
                "version and quota. It reports any listed retirement date and stops if that "
                "date has passed. Quota does not guarantee service capacity.\n\n"
                "**Public preview:** no SLA; not recommended for production. Usage can incur "
                "charges. Global Standard can process data outside your resource's Azure "
                "geography. **Check and deploy** asks you to type `DEPLOY` in your terminal "
                "before creating anything, and refuses to overwrite an existing deployment.\n\n"
                "[Model documentation](https://learn.microsoft.com/azure/ai-services/speech-service/"
                "mai-transcribe-2-streaming-realtime) · "
                "[Azure CLI reference](https://learn.microsoft.com/cli/azure/cognitiveservices/account/deployment)"
            )
            generate_deployment = gr.Button(
                "Generate script",
                variant="secondary",
                elem_id="generate-deployment",
            )
            deployment_script = gr.Code(
                label="Bash script - review, copy, then run in your terminal",
                language="shell",
                interactive=False,
                lines=10,
                max_lines=20,
                show_line_numbers=False,
                elem_id="deployment-script",
            )
            generate_deployment.click(
                build_deployment_script,
                inputs=[deploy_subscription, deploy_group, deploy_account, deploy_capacity, deploy_action],
                outputs=deployment_script,
            )
            for control in (
                deploy_subscription,
                deploy_group,
                deploy_account,
                deploy_capacity,
                deploy_action,
            ):
                control.input(lambda: "", outputs=deployment_script, queue=False)

        open_setup.click(
            lambda: show_setup(True),
            outputs=[workspace, setup_view],
            queue=False,
            api_name=False,
        )
        back_to_transcript.click(
            lambda: show_setup(False),
            outputs=[workspace, setup_view],
            queue=False,
            api_name=False,
        )
        live_result_outputs = [
            live_transcript,
            status,
            audio_input,
            recorded_audio,
            result_actions,
            copy_transcript,
            download_recording,
        ]
        if isinstance(microphone, gr.Audio):
            live_settings = [endpoint, deployment_name, api_key, language]
            microphone.start_recording(
                fn=start_gradio_microphone,
                outputs=live_result_outputs,
                queue=False,
                show_progress="hidden",
                api_name=False,
            )
            microphone.stream(
                fn=stream_gradio_microphone,
                inputs=[microphone, *live_settings],
                outputs=[live_transcript, status],
                preprocess=False,
                stream_every=GRADIO_CHUNK_SECONDS,
                time_limit=LIVE_TIME_LIMIT_SECONDS,
                concurrency_limit=LIVE_SESSION_LIMIT,
                concurrency_id="mai-live-audio",
                show_progress="hidden",
                api_name=False,
            )
            microphone.stop_recording(
                fn=stop_gradio_microphone,
                outputs=live_result_outputs,
                concurrency_limit=LIVE_SESSION_LIMIT,
                show_progress="hidden",
                api_name=False,
            )
        else:
            microphone.stream(
                fn=MaiRealtimeStreamHandler(),
                inputs=[microphone, endpoint, deployment_name, api_key, language],
                outputs=[microphone],
                concurrency_limit=LIVE_SESSION_LIMIT,
                time_limit=LIVE_TIME_LIMIT_SECONDS,
            )

            async def live_outputs(session, _previous_text, _previous_status):
                # FastRTC also emits a teardown state change with no queued outputs.
                # Gradio clears outputs for an empty generator unless it yields a skip.
                yield gr.skip(), gr.skip(), gr.skip()
                webrtc_id = _webrtc_id(session)
                # After clean_up, output_stream recreates a queue that never quits,
                # which would hold this "once" event and hide later status updates.
                if webrtc_id not in microphone.handlers:
                    return
                async for update in microphone.output_stream(webrtc_id):
                    text, message, recording = update.args
                    yield (
                        text,
                        message,
                        gr.update(interactive=not recording),
                    )

            live_output_event = microphone.state_change(
                live_outputs,
                inputs=[microphone, live_transcript, status],
                outputs=[live_transcript, status, audio_input],
                concurrency_limit=LIVE_SESSION_LIMIT,
                trigger_mode="once",
                show_progress="hidden",
                api_name=False,
            )
            microphone.start_recording(
                fn=start_microphone,
                outputs=[
                    live_transcript,
                    status,
                    audio_input,
                    recorded_audio,
                    result_actions,
                    copy_transcript,
                    download_recording,
                ],
                show_progress="hidden",
                api_name=False,
            )
            for button, handler in (
                (cancel_connect, cancel_microphone),
                (connect_failed, fail_microphone),
            ):
                button.click(
                    fn=handler,
                    inputs=microphone,
                    outputs=[
                        live_transcript,
                        status,
                        audio_input,
                        recorded_audio,
                        result_actions,
                        copy_transcript,
                        download_recording,
                    ],
                    queue=False,
                    show_progress="hidden",
                    api_name=False,
                )
            # Finalize after the queued live-output updates have drained.
            live_output_event.then(
                fn=stop_microphone,
                inputs=microphone,
                outputs=[
                    live_transcript,
                    status,
                    audio_input,
                    recorded_audio,
                    result_actions,
                    copy_transcript,
                    download_recording,
                ],
                show_progress="hidden",
                api_name=False,
            )
        file_event = run_button.click(
            fn=submit_file_result,
            inputs=[
                audio_input,
                style,
                batch_endpoint,
                batch_api_key,
                language,
                diarization,
                timestamps,
                phrases,
                file_model,
            ],
            outputs=[
                live_transcript,
                status,
                recorded_audio,
                result_actions,
                copy_transcript,
                download_recording,
            ],
            concurrency_limit=1,
            concurrency_id="mai-transcription",
            trigger_mode="once",
            show_progress="minimal",
            api_name=False,
        )
        file_model.change(
            fn=update_phrase_limit,
            inputs=[file_model, phrases],
            outputs=phrases,
            show_progress="hidden",
            api_name=False,
        )
        gr.on(
            triggers=[language.input, file_model.input],
            fn=language_note,
            inputs=[language, file_model],
            outputs=language_hint,
            queue=False,
            show_progress="hidden",
            api_name=False,
        )
        audio_input.change(
            fn=select_attachment,
            inputs=audio_input,
            outputs=[microphone_host, run_button, options_sidebar],
            queue=False,
            show_progress="hidden",
            api_name=False,
        )
        clear_button.click(
            clear_result,
            outputs=[
                live_transcript,
                status,
                recorded_audio,
                result_actions,
                copy_transcript,
                download_recording,
                audio_input,
                microphone_host,
                run_button,
            ],
            cancels=[file_event],
            queue=False,
            show_progress="hidden",
            api_name=False,
        )
        demo.unload(close_gradio_microphone if transport == "gradio" else discard_session_recording_for_request)
        credential_component_ids = {
            endpoint._id,
            deployment_name._id,
            api_key._id,
            batch_endpoint._id,
            batch_api_key._id,
        }
        for block_function in demo.fns.values():
            if credential_component_ids.intersection(component._id for component in block_function.inputs):
                # FastRTC creates browser events with an API name by default.
                block_function.api_name = False

    return demo


def main() -> None:
    demo = build_app()
    port = int(os.environ.get("PORT", "7860"))
    host = os.environ.get("GRADIO_SERVER_NAME", "0.0.0.0" if os.environ.get("PORT") else "127.0.0.1")
    demo.launch(
        server_name=host,
        server_port=port,
        share=False,
        show_error=False,
        max_file_size=MAX_UPLOAD_BYTES,
    )


if __name__ == "__main__":
    main()
