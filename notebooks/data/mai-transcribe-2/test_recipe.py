"""Offline tests for the MAI-Transcribe-2 app and notebook."""

import ast
import asyncio
import base64
import hashlib
import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
import wave
from contextlib import chdir, redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import urlsplit

import app
import nbformat
import numpy as np
import requests
from recipe_helpers import excerpt, prepare_recording

NOTEBOOK_DIR = Path(__file__).resolve().parents[2]
SLUG = "mai-transcribe-2"
NOTEBOOK = nbformat.read(NOTEBOOK_DIR / f"{SLUG}.ipynb", as_version=4)
CELLS = {cell.id: cell.source for cell in NOTEBOOK.cells}
MEDIA_DIR = NOTEBOOK_DIR / "media" / SLUG
DATA_DIR = NOTEBOOK_DIR / "data" / SLUG
_TEST_AUDIO_DIR = tempfile.TemporaryDirectory(prefix="mai-test-audio-")
TEST_AUDIO = Path(_TEST_AUDIO_DIR.name) / "meeting.wav"
with wave.open(str(TEST_AUDIO), "wb") as audio:
    audio.setnchannels(1)
    audio.setsampwidth(2)
    audio.setframerate(16000)
    audio.writeframes(np.full(16000, 1200, dtype="<i2").tobytes())
unittest.addModuleCleanup(_TEST_AUDIO_DIR.cleanup)


def collect_async(iterator):
    async def collect():
        return [item async for item in iterator]

    return asyncio.run(collect())


class FixtureTests(unittest.TestCase):
    def test_notebook_cleanup_handles_skipped_app_and_close_failure(self):
        for launch_app in (False, True):
            with self.subTest(launch_app=launch_app):
                session_files = Mock()
                namespace = {"session_files": session_files}
                if launch_app:
                    namespace["demo"] = Mock()
                    namespace["demo"].close.side_effect = RuntimeError("App close failed")
                with redirect_stdout(StringIO()):
                    if launch_app:
                        with self.assertRaisesRegex(RuntimeError, "App close failed"):
                            exec(CELLS["cleanup"], namespace)
                    else:
                        exec(CELLS["cleanup"], namespace)
                session_files.cleanup.assert_called_once()

    def test_notebook_schema_and_python_syntax(self):
        nbformat.validate(NOTEBOOK)
        for cell in NOTEBOOK.cells:
            if cell.cell_type == "code" and cell.id != "install":
                compile(
                    cell.source,
                    f"<{cell.id}>",
                    "exec",
                    flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT,
                )

    def test_notebook_keeps_file_lesson_and_optional_streaming_separate(self):
        text = "\n".join(cell.source for cell in NOTEBOOK.cells)
        self.assertIn("MAI_ENDPOINT", text)
        self.assertIn("MAI_API_KEY", text)
        self.assertNotIn("DefaultAzureCredential", text)
        self.assertIn("MAI-Transcribe-2-Streaming", text)
        self.assertIn("public preview", text)
        self.assertLess(text.index("def transcribe(definition)"), text.index("def streaming_session"))
        self.assertIn("demo.launch(", CELLS["launch-app"])
        self.assertNotIn("Status pending owner confirmation", text)

    def test_notebook_lists_file_and_streaming_region_guidance_separately(self):
        text = "\n".join(CELLS.values())
        file_regions = text.split("The currently listed resource regions are", 1)[1].split(
            "For live transcription", 1
        )[0]
        self.assertIn("lists `centralus`", text)
        streaming_regions = text.split("lists `centralus`", 1)[1].split(
            "as serving", 1
        )[0]
        for region in ("centralindia", "centralus", "eastus", "northeurope", "southeastasia", "swedencentral",
                       "westeurope", "westus", "westus2"):
            self.assertIn(f"`{region}`", file_regions)
        for region in ("eastus2", "southeastasia", "swedencentral"):
            self.assertIn(f"`{region}`", streaming_regions)

    def test_notebook_app_launch_does_not_require_sample_setup(self):
        demo = Mock()
        build_app = Mock(return_value=demo)
        icon = Path("icon.svg")
        fake_app = SimpleNamespace(APP_ICON=icon, MAX_UPLOAD_BYTES=12345, build_app=build_app)
        namespace = {}
        with (
            chdir(NOTEBOOK_DIR),
            patch.dict(os.environ, {}, clear=True),
            patch.dict(sys.modules, {"app": fake_app}),
            patch.object(sys, "path", list(sys.path)),
            redirect_stdout(StringIO()),
        ):
            exec(CELLS["launch-app"], namespace)
            self.assertIn(str(DATA_DIR.resolve()), sys.path)
        build_app.assert_called_once_with()
        demo.launch.assert_called_once()
        self.assertIs(namespace["demo"], demo)
        self.assertTrue(demo.launch.call_args.kwargs["inline"])
        self.assertFalse(demo.launch.call_args.kwargs["share"])
        self.assertTrue(demo.launch.call_args.kwargs["pwa"])
        self.assertIs(demo.launch.call_args.kwargs["favicon_path"], icon)
        cell_ids = [cell.id for cell in NOTEBOOK.cells]
        self.assertLess(cell_ids.index("launch-app"), cell_ids.index("prepare-audio"))

    def test_script_launch_is_an_installable_app_with_its_icon(self):
        demo = Mock()
        with patch.object(app, "build_app", return_value=demo), patch.dict(os.environ, {}, clear=True):
            app.main()
        self.assertTrue(demo.launch.call_args.kwargs["pwa"])
        self.assertEqual(demo.launch.call_args.kwargs["favicon_path"], app.APP_ICON)
        self.assertTrue(app.APP_ICON.is_file())

    def test_notebook_transcribe_sends_definition_and_rejects_redirect(self):
        response = Mock(status_code=200)
        response.json.return_value = {"combinedPhrases": [{"text": "A test"}]}
        post = Mock(return_value=response)
        namespace = {
            "os": os,
            "urlsplit": urlsplit,
            "json": json,
            "requests": SimpleNamespace(post=post),
            "AUDIO": TEST_AUDIO,
        }
        with patch.dict(
            os.environ, {"MAI_ENDPOINT": "https://example.services.ai.azure.com", "MAI_API_KEY": " test-key "}
        ):
            exec(CELLS["request-helper"], namespace)
        definition = {
            "enhancedMode": {
                "enabled": True,
                "model": "MAI-Transcribe-2",
                "modelOptions": {"transcribeStyle": "clean"},
            },
            "diarization": {"enabled": True},
        }
        self.assertEqual(namespace["transcribe"](definition), response.json.return_value)
        args, kwargs = post.call_args
        self.assertEqual(args[0], "https://example.services.ai.azure.com/speechtotext/transcriptions:transcribe")
        self.assertEqual(kwargs["params"], {"api-version": "2025-10-15"})
        self.assertEqual(json.loads(kwargs["data"]["definition"]), definition)
        self.assertEqual(kwargs["headers"], {"Ocp-Apim-Subscription-Key": "test-key"})
        self.assertFalse(kwargs["allow_redirects"])
        response.status_code = 302
        with self.assertRaisesRegex(RuntimeError, "unexpected redirect"):
            namespace["transcribe"](definition)

    def test_notebook_excerpts_limit_text_and_outputs_have_no_errors(self):
        self.assertEqual(excerpt(" ".join(f"word{index}" for index in range(5)), 2), "word0 word1 ...")
        for cell in NOTEBOOK.cells:
            for output in cell.get("outputs", []):
                self.assertNotIn("error", output["output_type"])
                self.assertNotIn("data:audio", json.dumps(output))

    def test_recording_conversion_failure_cleans_temporary_files(self):
        files = tempfile.TemporaryDirectory(prefix="mai-helper-test-")
        try:
            with (
                patch("recipe_helpers.tempfile.TemporaryDirectory", return_value=files),
                self.assertRaises(app.av.FFmpegError),
            ):
                prepare_recording(DATA_DIR / "requirements.txt")
            self.assertFalse(Path(files.name).exists())
        finally:
            files.cleanup()

    def test_bundled_meeting_sample_converts_and_is_preserved(self):
        sample = DATA_DIR / "meeting_b.m4a"
        self.assertIn("meeting_b.m4a", CELLS["prepare-audio"])
        preview = MEDIA_DIR / "07-meeting-sample.m4a"
        self.assertEqual(preview.read_bytes(), sample.read_bytes())
        self.assertEqual(
            hashlib.sha256(sample.read_bytes()).hexdigest(),
            "b04a54ce0edfb335733f7e1c10ce252ad82c1b7f9e020e2a64d2fe3bbb345f88",
        )
        self.assertNotIn("<audio controls", CELLS["lesson-5"])
        self.assertNotIn("Download the sample recording", CELLS["lesson-5"])
        self.assertIn("07-meeting-sample-transcript.txt", CELLS["lesson-5"])
        self.assertIn("Recording source:", CELLS["lesson-5"])
        self.assertTrue((MEDIA_DIR / "07-meeting-sample-transcript.txt").is_file())
        files, audio = prepare_recording(sample)
        try:
            with wave.open(str(audio), "rb") as converted:
                self.assertEqual(converted.getframerate(), 16000)
                self.assertEqual(converted.getnchannels(), 1)
                self.assertAlmostEqual(converted.getnframes() / 16000, 31.2, delta=0.1)
            self.assertTrue(sample.is_file())
        finally:
            files.cleanup()

    def test_notebook_stream_config_needs_no_stream_endpoint(self):
        namespace = {"json": json, "os": os}
        with redirect_stdout(StringIO()):
            exec(CELLS["stream-config"], namespace)
        audio_input = namespace["streaming_session"]("deployment")["session"]["audio"]["input"]
        self.assertEqual(audio_input["transcription"], {"model": "deployment"})
        self.assertEqual(audio_input["format"]["rate"], 16_000)
        self.assertIsNone(audio_input["turn_detection"])

    def test_notebook_stream_meeting_separates_committed_and_provisional_text(self):
        prefix = "conversation.item.input_audio_transcription."
        events = [
            {"type": "session.created"},
            {"type": "session.updated"},
            {"type": prefix + "intermediate", "intermediate": "Q2."},
            {"type": prefix + "intermediate", "intermediate": "Q3 budget."},
            {"type": prefix + "intermediate", "intermediate": "Q3 budget."},
            {"type": prefix + "delta", "delta": "Q3"},
            {"type": prefix + "intermediate", "intermediate": " budget."},
            {"type": "input_audio_buffer.committed"},
            {"type": prefix + "completed", "transcript": "Q3 budget."},
        ]
        sent, opened = [], {}

        class FakeSocket:
            async def recv(self):
                await asyncio.sleep(0)
                return json.dumps(events.pop(0))

            async def send(self, message):
                sent.append(json.loads(message))

        class FakeConnection:
            async def __aenter__(self):
                return FakeSocket()

            async def __aexit__(self, *error):
                return False

        def fake_connect(url, additional_headers):
            opened.update(url=url, headers=additional_headers)
            return FakeConnection()

        namespace = {
            "json": json,
            "os": os,
            "wave": wave,
            "urlsplit": urlsplit,
            "AUDIO": TEST_AUDIO,
            "ENDPOINT": "https://example.services.ai.azure.com",
            "API_KEY": "file-key",
        }
        with (
            patch("websockets.asyncio.client.connect", fake_connect),
            patch("asyncio.sleep", AsyncMock()),
            patch.dict(os.environ, {"MAI_STREAMING_API_KEY": "stream-key"}, clear=False),
            redirect_stdout(StringIO()),
        ):
            os.environ.pop("MAI_STREAMING_ENDPOINT", None)
            exec(CELLS["stream-config"], namespace)
            captions, final = asyncio.run(namespace["stream_meeting"]("deployment"))
        self.assertEqual(captions, [("", "Q2."), ("", "Q3 budget."), ("Q3", " budget.")])
        self.assertEqual(final, "Q3 budget.")
        self.assertEqual(opened["url"], "wss://example.services.ai.azure.com/mai/v1/realtime?intent=transcription")
        self.assertEqual(opened["headers"], {"api-key": "stream-key"})
        self.assertEqual(sent[0]["session"]["audio"]["input"]["transcription"], {"model": "deployment"})
        self.assertEqual({message["type"] for message in sent[1:-1]}, {"input_audio_buffer.append"})
        self.assertEqual(sent[-1], {"type": "input_audio_buffer.commit"})


class EndpointAndUploadTests(unittest.TestCase):
    def test_endpoint_accepts_only_resource_custom_subdomains(self):
        self.assertEqual(
            app.validate_endpoint("https://speech-resource.cognitiveservices.azure.com/"),
            "https://speech-resource.cognitiveservices.azure.com",
        )
        self.assertEqual(
            app.validate_endpoint("https://foundry-devx.services.ai.azure.com/"),
            "https://foundry-devx.services.ai.azure.com",
        )
        for project_endpoint in (
            "https://foundry-devx.services.ai.azure.com/api/projects/foundry-devx",
            "  https://foundry-devx.services.ai.azure.com/api/projects/foundry-devx/  ",
        ):
            with self.subTest(project_endpoint=project_endpoint):
                self.assertEqual(
                    app.validate_endpoint(project_endpoint),
                    "https://foundry-devx.services.ai.azure.com",
                )
        for endpoint in (
            "",
            "http://speech-resource.cognitiveservices.azure.com",
            "https://speech-resource.cognitiveservices.azure.com.attacker.test",
            "https://foundry-devx.services.ai.azure.com.attacker.test",
            "https://user:password@speech-resource.cognitiveservices.azure.com",
            "https://speech-resource.cognitiveservices.azure.com:443",
            "https://speech-resource.cognitiveservices.azure.com/path",
            "https://speech-resource.cognitiveservices.azure.com?query=1",
            "https://speech-resource.cognitiveservices.azure.com/api/projects/p",
            "https://foundry-devx.services.ai.azure.com/api/projects/",
            "https://foundry-devx.services.ai.azure.com/api/projects/p/extra",
            "https://foundry-devx.services.ai.azure.com/api/projects/p?api-version=1",
            "https://foundry-devx.services.ai.azure.com//api/projects/p",
            "http://foundry-devx.services.ai.azure.com/api/projects/foundry-devx",
        ):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                app.validate_endpoint(endpoint)

    def test_uploaded_audio_is_limited_and_restricted_to_temp_paths(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            audio_path = Path(temp_dir) / "clip.wav"
            audio_path.write_bytes(b"wav")
            self.assertEqual(app.validate_audio({"files": [{"path": str(audio_path)}]}), audio_path)

            unsupported = Path(temp_dir) / "clip.exe"
            unsupported.write_bytes(b"not audio")
            with self.assertRaisesRegex(ValueError, "WAV"):
                app.validate_audio(str(unsupported))

            oversized = Path(temp_dir) / "large.wav"
            with oversized.open("wb") as file:
                file.truncate(app.MAX_UPLOAD_BYTES)
            with self.assertRaisesRegex(ValueError, "under 500 MB"):
                app.validate_audio(str(oversized))

        with self.assertRaisesRegex(ValueError, "recorded or attached"):
            app.validate_audio(str(Path(__file__).resolve()))
        with self.assertRaisesRegex(ValueError, "recorded or attached"):
            app.validate_audio(str(MEDIA_DIR / "07-meeting-sample.m4a"))

    def test_two_hour_live_recording_and_upload_limit_preserve_the_original_file(self):
        two_hour_wav_bytes = app.MAX_RECORDING_BYTES + 44
        with tempfile.TemporaryDirectory() as temp_dir:
            for size in (two_hour_wav_bytes, app.MAX_UPLOAD_BYTES - 1):
                with self.subTest(size=size):
                    audio_path = Path(temp_dir) / "meeting.wav"
                    with audio_path.open("wb") as file:
                        file.truncate(size)
                    self.assertEqual(app.validate_audio({"files": [str(audio_path)]}), audio_path)
                    self.assertEqual(audio_path.stat().st_size, size)

    def test_uploaded_audio_must_be_under_five_hours(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            # At 1 Hz, a 5-hour WAV is only 36 KB.
            for seconds, accepted in ((app.MAX_AUDIO_SECONDS - 1, True), (app.MAX_AUDIO_SECONDS, False)):
                with self.subTest(seconds=seconds):
                    audio_path = Path(temp_dir) / f"long-{seconds}.wav"
                    with wave.open(str(audio_path), "wb") as audio:
                        audio.setnchannels(1)
                        audio.setsampwidth(2)
                        audio.setframerate(1)
                        audio.writeframes(b"\x00\x00" * seconds)
                    if accepted:
                        self.assertEqual(app.validate_audio(str(audio_path)), audio_path)
                    else:
                        with self.assertRaisesRegex(ValueError, "under 5 hours"):
                            app.validate_audio(str(audio_path))


class TranscriptionTests(unittest.TestCase):
    def setUp(self):
        self.audio = TEST_AUDIO

    @staticmethod
    def response(payload, status_code=200):
        response = Mock(status_code=status_code)
        response.json.return_value = payload
        response.raise_for_status.return_value = None
        return response

    def test_batch_request_uses_maitranscribe_model_and_style(self):
        payload = {"combinedPhrases": [{"text": "Test speech."}]}
        with patch.object(requests, "post", return_value=self.response(payload)) as post:
            result = app.transcribe_file(
                self.audio,
                "https://speech-resource.cognitiveservices.azure.com",
                "private-key",
                "Verbatim",
            )
        self.assertEqual(result, "Test speech.")
        kwargs = post.call_args.kwargs
        self.assertEqual(
            json.loads(kwargs["data"]["definition"]),
            {
                "enhancedMode": {
                    "enabled": True,
                    "model": "MAI-Transcribe-2.5",
                    "modelOptions": {"transcribeStyle": "verbatim"},
                }
            },
        )
        self.assertEqual(kwargs["params"], {"api-version": "2025-10-15"})
        self.assertEqual(kwargs["headers"], {"Ocp-Apim-Subscription-Key": "private-key"})
        self.assertTrue(kwargs["files"]["audio"][1].closed)
        self.assertFalse(kwargs["allow_redirects"])
        self.assertEqual(kwargs["timeout"], (10, 180))
        self.assertEqual(kwargs["files"]["audio"][2], "audio/wav")

    def test_project_endpoint_uses_resource_root_for_file_and_live_calls(self):
        project = "https://foundry-devx.services.ai.azure.com/api/projects/foundry-devx/"
        payload = {"combinedPhrases": [{"text": "ok"}]}
        with patch.object(requests, "post", return_value=self.response(payload)) as post:
            app.transcribe_file(self.audio, project, "private-key", "Verbatim")
        self.assertEqual(
            post.call_args.args[0],
            "https://foundry-devx.services.ai.azure.com/speechtotext/transcriptions:transcribe",
        )
        self.assertEqual(
            app._realtime_url(project),
            "wss://foundry-devx.services.ai.azure.com/mai/v1/realtime?intent=transcription",
        )

    def test_file_dns_failure_says_nothing_was_sent(self):
        # Real requests/urllib3 wrapping; only the resolver is replaced.
        with patch("socket.getaddrinfo", side_effect=socket.gaierror(-3, "synthetic")):
            with self.assertRaises(RuntimeError) as raised:
                app.transcribe_file(
                    self.audio,
                    "https://r.services.ai.azure.com",
                    "k",
                    "Verbatim",
                )
        self.assertEqual(str(raised.exception), app.SPEECH_DNS_ERROR)

        async def run():
            with patch.object(app, "transcribe_file", side_effect=RuntimeError(app.SPEECH_DNS_ERROR)):
                return [
                    item
                    async for item in app.submit_attached_file(
                        {"files": [str(TEST_AUDIO)]},
                        "Clean",
                        "https://r.services.ai.azure.com",
                        "k",
                    )
                ]

        self.assertEqual(asyncio.run(run())[-1][1], app.SPEECH_DNS_ERROR)

    def test_file_connection_errors_other_than_dns_keep_request_status_warning(self):
        with patch.object(requests, "post", side_effect=requests.ConnectionError("reset")):
            with self.assertRaises(requests.ConnectionError):
                app.transcribe_file(
                    self.audio,
                    "https://r.services.ai.azure.com",
                    "k",
                    "Verbatim",
                )

    def test_file_non_json_success_is_unexpected_response_not_network(self):
        response = self.response(None)
        response.json.side_effect = requests.JSONDecodeError("Expecting value", "<html>", 0)
        with patch.object(requests, "post", return_value=response):
            with self.assertRaises(ValueError) as raised:
                app.transcribe_file(
                    self.audio,
                    "https://r.services.ai.azure.com",
                    "k",
                    "Verbatim",
                )
        self.assertNotIsInstance(raised.exception, requests.RequestException)
        self.assertEqual(str(raised.exception), app.UNEXPECTED_SPEECH_RESPONSE)

    def test_api_key_is_not_printed(self):
        output = StringIO()
        with (
            redirect_stdout(output),
            patch.object(requests, "post", return_value=self.response({"combinedPhrases": [{"text": "ok"}]})) as post,
        ):
            app.transcribe_file(
                self.audio,
                "https://speech-resource.cognitiveservices.azure.com",
                "private-key",
                "Clean",
            )
        self.assertNotIn("private-key", output.getvalue())
        self.assertEqual(post.call_args.kwargs["headers"]["Ocp-Apim-Subscription-Key"], "private-key")

    def test_blank_deployment_streams_with_model_name_default(self):
        self.assertEqual(app._streaming_deployment(""), app.STREAMING_MODEL)

    def test_batch_does_not_fall_back_to_streaming_credentials(self):
        with patch.object(requests, "post") as post, patch.object(app, "connect") as stream:
            events = collect_async(
                app.submit_attached_file(
                    self.audio,
                    "Clean",
                    "",
                    "",
                )
            )
        post.assert_not_called()
        stream.assert_not_called()
        self.assertIn("endpoint", events[-1][1])

    def test_batch_resource_change_is_not_deduplicated(self):
        with patch.object(app, "transcribe_file", return_value="Batch transcript.") as batch:
            collect_async(
                app.submit_attached_file(
                    self.audio,
                    "Clean",
                    "https://first.cognitiveservices.azure.com",
                    "first-key",
                )
            )
            collect_async(
                app.submit_attached_file(
                    self.audio,
                    "Clean",
                    "https://second.cognitiveservices.azure.com",
                    "second-key",
                )
            )
        self.assertEqual(batch.call_count, 2)
        self.assertEqual(
            [call.args[1:3] for call in batch.call_args_list],
            [
                ("https://first.cognitiveservices.azure.com", "first-key"),
                ("https://second.cognitiveservices.azure.com", "second-key"),
            ],
        )

    def test_redirect_is_rejected_and_http_errors_are_not_retried(self):
        redirect = self.response({}, status_code=302)
        with patch.object(requests, "post", return_value=redirect) as post:
            with self.assertRaisesRegex(RuntimeError, "redirect"):
                app.transcribe_file(
                    self.audio,
                    "https://speech-resource.cognitiveservices.azure.com",
                    "private-key",
                    "Clean",
                )
            post.assert_called_once()

        failure = self.response({}, status_code=403)
        failure.raise_for_status.side_effect = requests.HTTPError(response=Mock(status_code=403))
        with patch.object(requests, "post", return_value=failure) as post:
            events = collect_async(
                app.submit_attached_file(
                    self.audio,
                    "Clean",
                    "https://batch-resource.cognitiveservices.azure.com",
                    "batch-private-key",
                )
            )
            text, status = events[-1]
            self.assertEqual(text, "")
            self.assertIn("HTTP 403", status)
            post.assert_called_once()

    def test_realtime_service_error_exposes_code_and_parameter(self):
        websocket = Mock()
        websocket.recv = AsyncMock(
            return_value=json.dumps(
                {
                    "type": "error",
                    "error": {
                        "code": "invalid_type",
                        "param": "session.audio.input.transcription.language",
                    },
                }
            )
        )

        with self.assertRaisesRegex(RuntimeError, r"invalid_type.*session\.audio\.input\.transcription\.language"):
            asyncio.run(app._next_realtime_event(websocket))

    def test_realtime_service_error_without_detail_suggests_settings(self):
        websocket = Mock()
        websocket.recv = AsyncMock(return_value=json.dumps({"type": "error"}))

        with self.assertRaisesRegex(RuntimeError, r"^Speech error\. Check the deployment name and region\.$"):
            asyncio.run(app._next_realtime_event(websocket))

    def test_realtime_endpoint_and_auth_are_resource_scoped(self):
        self.assertEqual(
            app._realtime_url("https://speech-resource.cognitiveservices.azure.com"),
            "wss://speech-resource.services.ai.azure.com/mai/v1/realtime?intent=transcription",
        )
        with self.assertRaises(ValueError):
            app._realtime_url("https://speech-resource.cognitiveservices.azure.com.attacker.test")

        self.assertEqual(app._realtime_headers(" private-key "), {"api-key": "private-key"})
        with self.assertRaisesRegex(ValueError, "API key"):
            app._realtime_headers("")

    def test_build_app_keeps_meeting_controls_without_samples_or_demo_pages(self):
        demo = app.build_app()
        config = demo.get_config_file()
        component_types = {component["type"] for component in config["components"]}
        self.assertIn("multimodaltextbox", component_types)
        self.assertIn("sidebar", component_types)
        self.assertNotIn("accordion", component_types)
        labels = {component.get("props", {}).get("label") for component in config["components"]}
        elem_ids = {component.get("props", {}).get("elem_id") for component in config["components"]}
        self.assertTrue(
            {
                "live-endpoint",
                "live-deployment",
                "live-key",
                "batch-endpoint",
                "batch-key",
            }.issubset(elem_ids)
        )
        self.assertFalse({"live-auth", "batch-auth"} & elem_ids)
        self.assertNotIn(
            "dropdown",
            {c["type"] for c in config["components"] if c["props"].get("elem_id", "").startswith(("live-", "batch-"))},
        )
        self.assertNotIn("Also run batch transcription", labels)
        sidebars = {c["props"].get("elem_id"): c for c in config["components"] if c["type"] == "sidebar"}
        self.assertFalse(sidebars["settings-sidebar"]["props"]["open"])
        self.assertFalse(sidebars["options-sidebar"]["props"]["open"])
        self.assertEqual(sidebars["options-sidebar"]["props"]["position"], "right")

        def subtree(node, target):
            if node["id"] == target:
                return node
            return next((found for child in node.get("children", []) if (found := subtree(child, target))), None)

        def ids_in(node):
            return [node["id"], *(i for child in node.get("children", []) for i in ids_in(child))]

        by_elem = {c["props"].get("elem_id"): c["id"] for c in config["components"]}
        settings_ids = ids_in(subtree(config["layout"], sidebars["settings-sidebar"]["id"]))
        options_ids = ids_in(subtree(config["layout"], sidebars["options-sidebar"]["id"]))
        self.assertNotIn(by_elem["batch-model"], settings_ids)
        self.assertIn(by_elem["batch-endpoint"], settings_ids)
        self.assertLess(options_ids.index(by_elem["option-language"]), options_ids.index(by_elem["language-note"]))
        self.assertLess(options_ids.index(by_elem["language-note"]), options_ids.index(by_elem["file-only-note"]))
        self.assertLess(options_ids.index(by_elem["file-only-note"]), options_ids.index(by_elem["batch-model"]))
        self.assertLess(options_ids.index(by_elem["batch-model"]), options_ids.index(by_elem["file-style"]))
        setup = next(c for c in config["components"] if c["props"].get("elem_id") == "setup-view")
        self.assertFalse(setup["props"]["visible"])
        self.assertTrue(
            {
                "open-setup",
                "back-to-transcript",
                "option-language",
                "file-style",
                "option-diarization",
                "option-timestamps",
                "option-phrases",
            }.issubset(elem_ids)
        )
        defaults = {
            c["props"]["elem_id"]: c["props"].get("value")
            for c in config["components"]
            if c["props"].get("elem_id", "").startswith("option-") or c["props"].get("elem_id") == "file-style"
        }
        self.assertEqual(defaults["option-language"], "")
        self.assertEqual(defaults["file-style"], "Clean")
        self.assertFalse(defaults["option-diarization"])
        self.assertEqual(defaults["option-timestamps"], "None")
        self.assertEqual(
            sum(c["type"] == "textbox" and c["props"].get("show_copy_button", False) for c in config["components"]),
            0,
        )
        self.assertNotIn("examples", elem_ids)
        self.assertNotIn("Included sample", labels)
        self.assertNotIn("audio", component_types)
        self.assertNotIn("tabitem", component_types)
        self.assertTrue(
            {
                "transcript",
                "live-mic",
                "audio-attachment",
                "file-submit",
                "copy-transcript",
                "download-recording",
                "clear-result",
            }.issubset(elem_ids)
        )

    def test_attachment_only_changes_controls_and_batch_requires_a_click(self):
        demo = app.build_app()
        config = demo.get_config_file()
        components = config["components"]
        composer = next(c for c in components if c["type"] == "multimodaltextbox")
        submit = next(c for c in components if c["props"].get("elem_id") == "file-submit")
        self.assertFalse(submit["props"]["visible"])
        handler_id = next(dep["id"] for dep in config["dependencies"] if (composer["id"], "change") in dep["targets"])
        handler = demo.fns[handler_id].fn
        with patch.object(app, "transcribe_file") as batch:
            mic, button, options = handler({"files": ["audio.wav"], "text": ""})
            self.assertEqual(mic["elem_classes"], ["attachment-active"])
            self.assertTrue(button["visible"])
            self.assertTrue(options["open"])
            self.assertEqual(handler(None)[2], app.gr.skip())
            self.assertEqual(handler(None)[0]["elem_classes"], [])
            batch.assert_not_called()
        batch_function = next(
            fn for fn in demo.fns.values() if fn.fn is not None and fn.fn.__name__ == "submit_file_result"
        )
        self.assertIn((submit["id"], "click"), batch_function.targets)
        self.assertEqual(
            [getattr(c, "elem_id", None) for c in batch_function.inputs],
            [
                "audio-attachment",
                "file-style",
                "batch-endpoint",
                "batch-key",
                "option-language",
                "option-diarization",
                "option-timestamps",
                "option-phrases",
                "batch-model",
            ],
        )

    def test_switching_file_model_updates_the_phrase_limit(self):
        demo = app.build_app()
        config = demo.get_config_file()
        ids = {c["props"].get("elem_id"): c["id"] for c in config["components"]}
        box = next(c for c in config["components"] if c["id"] == ids["option-phrases"])
        self.assertIn("10,000", box["props"]["placeholder"])
        dep = next(d for d in config["dependencies"] if (ids["batch-model"], "change") in d["targets"])
        self.assertEqual(dep["outputs"], [ids["option-phrases"]])
        handler = demo.fns[dep["id"]].fn
        over_ga = "\n".join(f"p{i}" for i in range(app.MAX_PHRASES[app.GA_MODEL] + 1))
        with patch.object(app.gr, "Warning") as warning:
            ga = handler(app.GA_MODEL, over_ga)
            self.assertEqual(ga["max_length"], 200 * (app.MAX_PHRASE_LENGTH + 1))
            self.assertIn("Up to 200 phrases", ga["placeholder"])
            warning.assert_called_once()
            self.assertIn("Remove 1 before", warning.call_args.args[0])
            preview = handler(app.PREVIEW_MODEL, over_ga)
            self.assertEqual(preview["max_length"], 10_000 * (app.MAX_PHRASE_LENGTH + 1))
            self.assertIn("Up to 10,000 phrases", preview["placeholder"])
            warning.assert_called_once()

    def test_preview_only_languages_show_a_persistent_language_note(self):
        demo = app.build_app()
        config = demo.get_config_file()
        ids = {c["props"].get("elem_id"): c["id"] for c in config["components"]}
        dropdown = next(c for c in config["components"] if c["id"] == ids["option-language"])
        labels = dict((value, label) for label, value in dropdown["props"]["choices"])
        self.assertEqual(len(labels), 1 + len(app.LANGUAGES) + len(app.PREVIEW_LANGUAGES))
        self.assertEqual(labels["cy"], "Welsh (cy, 2.5 only)")
        self.assertEqual(labels["fr"], "French (fr)")
        self.assertEqual(labels["zh"], "Chinese, simplified (zh)")
        dep = next(d for d in config["dependencies"] if (ids["option-language"], "input") in d["targets"])
        self.assertIn((ids["batch-model"], "input"), dep["targets"])
        self.assertEqual(dep["inputs"], [ids["option-language"], ids["batch-model"]])
        self.assertEqual(dep["outputs"], [ids["language-note"]])
        note = demo.fns[dep["id"]].fn
        with patch.object(app.gr, "Warning") as warning:
            self.assertEqual(
                note("cy", app.PREVIEW_MODEL),
                '<p class="language-note" data-state="info"><span>Welsh works only for file transcription '
                "with MAI-Transcribe-2.5. Live captions don't support it.</span></p>",
            )
            self.assertEqual(
                note("my", app.GA_MODEL),
                '<p class="language-note" data-state="conflict"><span><strong>MAI-Transcribe-2 doesn\'t '
                "support Burmese.</strong> Switch Model to MAI-Transcribe-2.5 to transcribe files in Burmese. "
                "Live captions don't support it either.</span></p>",
            )
            for language in ("", "fr"):
                self.assertEqual(note(language, app.GA_MODEL), "")
            warning.assert_not_called()

    def test_setup_view_toggles_without_resetting_state(self):
        demo = app.build_app()
        config = demo.get_config_file()
        ids = {c["props"].get("elem_id"): c["id"] for c in config["components"]}
        for button, workspace_visible in (("open-setup", False), ("back-to-transcript", True)):
            dep = next(d for d in config["dependencies"] if (ids[button], "click") in d["targets"])
            self.assertEqual(dep["outputs"], [ids["workspace"], ids["setup-view"]])
            workspace, setup = demo.fns[dep["id"]].fn()
            self.assertEqual(workspace["visible"], workspace_visible)
            self.assertEqual(setup["visible"], not workspace_visible)

    def test_explicit_file_submission_is_batch_only_and_allows_deliberate_repeat(self):
        async def run():
            with (
                patch.object(app, "transcribe_file", return_value="File words") as batch,
                patch.object(app, "connect") as live,
            ):
                args = (
                    {"files": [str(TEST_AUDIO)], "text": ""},
                    "Verbatim",
                    "https://batch.services.ai.azure.com",
                    "batch-key",
                )
                first = [item async for item in app.submit_attached_file(*args)]
                second = [item async for item in app.submit_attached_file(*args)]
                self.assertEqual(first[-1][:2], ("File words", "File transcription complete."))
                self.assertEqual(second[-1][0], "File words")
                self.assertEqual(batch.call_count, 2)
                self.assertEqual(
                    batch.call_args.args[1:],
                    ("https://batch.services.ai.azure.com", "batch-key", "Verbatim"),
                )
                live.assert_not_called()

        asyncio.run(run())

    def test_file_submission_without_attachment_never_calls_speech(self):
        async def run():
            with patch.object(requests, "post") as batch, patch.object(app, "connect") as live:
                results = [
                    item
                    async for item in app.submit_attached_file(
                        {"files": [], "text": "not audio"},
                        "Clean",
                        "",
                        "",
                    )
                ]
                self.assertTrue(results[-1][1])
                batch.assert_not_called()
                live.assert_not_called()

        asyncio.run(run())


class DeploymentScriptTests(unittest.TestCase):
    subscription = "00000000-0000-0000-0000-000000000001"

    def script(self, action="Check quota only", capacity=10):
        return app.build_deployment_script(
            self.subscription,
            "rg-test",
            "foundry-test",
            capacity,
            action,
        )

    def run_script(self, action="Check quota only", confirmation="", **overrides):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executable = root / "az"
            fixture = root / "az_fixture.py"
            fixture.write_text(
                "import json, os, sys\n"
                "args = sys.argv[1:]\n"
                "with open(os.environ['CALL_LOG'], 'a') as log:\n"
                "    log.write(json.dumps(args) + '\\n')\n"
                "if os.environ.get('AZ_FAIL'):\n"
                "    sys.exit('Authorization failed in fixture')\n"
                "if args[:3] == ['cognitiveservices', 'account', 'show']:\n"
                "    print('eastus2' if 'location' in args else 'https://fixture.services.ai.azure.com')\n"
                "elif args[:3] == ['cognitiveservices', 'account', 'list-models']:\n"
                "    if not os.environ.get('NO_MODEL'):\n"
                "        print('2026-08-06\\tMicrosoft\\t' + os.environ.get('RETIREMENT', '2099-12-04T00:00:00Z')\n"
                "              + '\\tAIServices.GlobalStandard.MAI-Transcribe-2-Streaming\\t'\n"
                "              + os.environ.get('RATE', '1.0') + '\\t60.0')\n"
                "elif args[:3] == ['cognitiveservices', 'usage', 'list']:\n"
                "    if not os.environ.get('NO_QUOTA'):\n"
                "        print('0.0\\t' + os.environ.get('QUOTA_LIMIT', '10.0') + '\\tGlobal')\n"
                "elif args[:4] == ['cognitiveservices', 'account', 'deployment', 'list']:\n"
                "    print('MAI-Transcribe-2-Streaming' if os.environ.get('EXISTING') else '')\n"
                "elif args[:4] == ['cognitiveservices', 'account', 'deployment', 'create']:\n"
                "    print('Fixture create command; no Azure call')\n"
                "else:\n"
                "    sys.exit('Unexpected CLI command in fixture')\n",
                encoding="utf-8",
            )
            executable.write_text(
                "#!/usr/bin/env bash\n"
                f"exec {shlex.quote(Path(sys.executable).as_posix())} "
                f'{shlex.quote(fixture.as_posix())} "$@"\n',
                encoding="utf-8",
                newline="\n",
            )
            executable.chmod(0o755)
            script = root / "setup.sh"
            script.write_text(self.script(action), encoding="utf-8", newline="\n")
            confirmation_file = root / "confirmation.txt"
            confirmation_file.write_bytes(confirmation.encode("utf-8"))
            log = root / "calls.jsonl"
            bash = shutil.which("bash")
            self.assertIsNotNone(bash, "Bash is required to exercise the setup script.")
            with confirmation_file.open("rb") as stdin:
                result = subprocess.run(
                    [bash, script.as_posix()],
                    stdin=stdin,
                    text=True,
                    capture_output=True,
                    timeout=15,
                    check=False,
                    env={
                        **os.environ,
                        "PATH": f"{root}{os.pathsep}{os.environ['PATH']}",
                        "CALL_LOG": str(log),
                        **overrides,
                    },
                )
            self.assertTrue(log.is_file(), result.stderr)
            calls = [json.loads(line) for line in log.read_text().splitlines()]
            creates = [call for call in calls if call[:4] == ["cognitiveservices", "account", "deployment", "create"]]
            return result, creates

    def test_bad_target_or_capacity_never_produces_a_runnable_script(self):
        valid = [self.subscription, "rg-test", "foundry-test", 10, "Check quota only"]
        for index, value in (
            (0, "not-a-subscription"),
            (1, "rg;echo injected"),
            (2, "$(echo injected)"),
            (3, 0),
            (3, 1.5),
            (3, float("nan")),
            (4, "unexpected"),
        ):
            with self.subTest(index=index, value=value):
                args = valid.copy()
                args[index] = value
                with self.assertRaises(app.gr.Error):
                    app.build_deployment_script(*args)

    def test_preflight_and_confirmation_gate_creation(self):
        for action, confirmation, expected_creates in (
            ("Check quota only", "DEPLOY\n", 0),
            ("Check and deploy", "\n", 0),
            ("Check and deploy", "DEPLOY\n", 1),
        ):
            with self.subTest(action=action, confirmation=confirmation):
                result, creates = self.run_script(action, confirmation)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(len(creates), expected_creates)
                self.assertIn("Available: 10 RPM", result.stdout)
                if creates:
                    flags = creates[0]
                    for flag, expected in (
                        ("--deployment-name", "MAI-Transcribe-2-Streaming"),
                        ("--model-name", "MAI-Transcribe-2-Streaming"),
                        ("--model-format", "Microsoft"),
                        ("--model-version", "2026-08-06"),
                        ("--sku-name", "GlobalStandard"),
                        ("--sku-capacity", "10"),
                        ("--subscription", self.subscription),
                    ):
                        self.assertEqual(flags[flags.index(flag) + 1], expected)

    def test_failed_checks_cannot_reach_creation_even_with_confirmation(self):
        for environment, message in (
            ({"QUOTA_LIMIT": "9.0"}, "Insufficient unallocated quota"),
            ({"EXISTING": "1"}, "already exists"),
            ({"RETIREMENT": "2000-01-01T00:00:00Z"}, "retirement date"),
            ({"NO_MODEL": "1"}, "No unique default model"),
            ({"NO_QUOTA": "1"}, "No unique quota entry"),
            ({"RATE": "1000.0"}, "capacity units have changed"),
            ({"AZ_FAIL": "1"}, "Authorization failed"),
        ):
            with self.subTest(environment=environment):
                result, creates = self.run_script("Check and deploy", "DEPLOY\n", **environment)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertEqual(creates, [])


class TranscriptionOptionTests(unittest.TestCase):
    def test_file_definition_sends_only_selected_options(self):
        self.assertEqual(
            app.file_definition(
                "Clean",
                language="en",
                diarization=True,
                timestamps="Word",
                phrases="Contoso, Fabrikam\nContoso",
            ),
            {
                "enhancedMode": {
                    "enabled": True,
                    "model": "MAI-Transcribe-2.5",
                    "modelOptions": {"transcribeStyle": "clean", "timestamps": "word"},
                },
                "locales": ["en"],
                "diarization": {"enabled": True},
                "phraseList": {"phrases": ["Contoso", "Fabrikam"]},
            },
        )
        for bad in (
            {"language": "xx"},
            {"timestamps": "Sentence"},
            {"model": "MAI-Transcribe-1"},
            {"phrases": "x" * (app.MAX_PHRASE_LENGTH + 1)},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                app.file_definition("Verbatim", **bad)

    def test_file_models_apply_their_own_languages_and_phrase_limits(self):
        ga_limit = app.MAX_PHRASES[app.GA_MODEL]
        ga_max = "\n".join(f"p{i}" for i in range(ga_limit))
        ga_over = "\n".join(f"p{i}" for i in range(ga_limit + 1))
        ga = app.file_definition("Clean", model=app.GA_MODEL, phrases=ga_max)
        self.assertEqual(ga["enhancedMode"]["model"], "MAI-Transcribe-2")
        self.assertEqual(len(ga["phraseList"]["phrases"]), ga_limit)
        with self.assertRaisesRegex(ValueError, "MAI-Transcribe-2 accepts up to 200"):
            app.file_definition("Clean", model=app.GA_MODEL, phrases=ga_over)
        preview = app.file_definition("Clean", phrases=ga_over, language="cy")
        self.assertEqual(preview["locales"], ["cy"])
        self.assertEqual(len(preview["phraseList"]["phrases"]), ga_limit + 1)
        preview_limit = app.MAX_PHRASES[app.PREVIEW_MODEL]
        with self.assertRaisesRegex(ValueError, "MAI-Transcribe-2.5 accepts up to 10,000"):
            app.file_definition("Clean", phrases="\n".join(f"p{i}" for i in range(preview_limit + 1)))
        long_phrases = "\n".join(f"{i}" + " w" * 48 for i in range(210))
        self.assertEqual(len(app.file_definition("Clean", phrases=long_phrases)["phraseList"]["phrases"]), 210)
        two_word = "\n".join(f"Contoso {i}" for i in range(150))
        ga_two_word = app.file_definition("Clean", model=app.GA_MODEL, phrases=two_word)
        self.assertEqual(len(ga_two_word["phraseList"]["phrases"]), 150)
        with self.assertRaisesRegex(ValueError, r"Welsh needs MAI-Transcribe-2\.5\. Change the model or language\."):
            app.file_definition("Clean", model=app.GA_MODEL, language="cy")
        with self.assertRaisesRegex(ValueError, "Serbian"):
            app.validate_language("sr")

    def test_invalid_option_never_reads_the_key_or_calls_speech(self):
        with (
            patch.object(app, "_api_key") as key,
            patch.object(requests, "post") as post,
            self.assertRaises(ValueError),
        ):
            app.transcribe_file(
                TEST_AUDIO,
                "https://r.services.ai.azure.com",
                "private-key",
                "Verbatim",
                language="xx",
            )
        key.assert_not_called()
        post.assert_not_called()

    def test_format_phrases_renders_speakers_and_times(self):
        phrases = [
            {
                "text": "Hello there.",
                "speaker": 1,
                "offsetMilliseconds": 61250,
                "words": [
                    {"text": "Hello", "offsetMilliseconds": 61250},
                    {"text": "there.", "offsetMilliseconds": 61700},
                ],
            }
        ]
        self.assertEqual(
            app.format_phrases(phrases, diarization=True, timestamps="Segment"),
            "[01:01.2] Speaker 1: Hello there.",
        )
        self.assertEqual(
            app.format_phrases(phrases, diarization=False, timestamps="Word"),
            "[01:01.2] Hello there.\n    Hello 01:01.2 · there. 01:01.7",
        )

    def test_streaming_session_sends_language_only_when_set(self):
        self.assertNotIn(
            "language",
            json.loads(app._session_update("dep"))["session"]["audio"]["input"]["transcription"],
        )
        update = json.loads(app._session_update("dep", "fr"))
        self.assertEqual(update["session"]["audio"]["input"]["transcription"]["language"], "fr")
        with self.assertRaises(ValueError):
            app._session_update("dep", "xx")

    def test_file_formatting_matrix_preserves_service_text_and_selected_metadata(self):
        for style in app.STYLES:
            for speakers in (False, True):
                for timestamps in app.TIMESTAMPS:
                    with self.subTest(style=style, speakers=speakers, timestamps=timestamps):
                        text = "Um, hello." if style == "Verbatim" else "Hello."
                        payload = {
                            "combinedPhrases": [{"text": text}],
                            "phrases": [
                                {
                                    "text": text,
                                    "speaker": 0,
                                    "offsetMilliseconds": 1200,
                                    "words": [{"text": text, "offsetMilliseconds": 1200}],
                                }
                            ],
                        }
                        with patch.object(requests, "post", return_value=TranscriptionTests.response(payload)) as post:
                            rendered = app.transcribe_file(
                                TEST_AUDIO,
                                "https://r.services.ai.azure.com",
                                "test-key",
                                style,
                                diarization=speakers,
                                timestamps=timestamps,
                                phrases="MAI, Foundry",
                            )
                        expected = "[00:01.2] " if timestamps != "None" else ""
                        expected += ("Speaker 0: " if speakers else "") + text
                        if timestamps == "Word":
                            expected += f"\n    {text} 00:01.2"
                        self.assertEqual(rendered, expected)
                        definition = json.loads(post.call_args.kwargs["data"]["definition"])
                        self.assertEqual(definition["phraseList"]["phrases"], ["MAI", "Foundry"])
                        self.assertEqual(
                            definition["enhancedMode"]["modelOptions"]["transcribeStyle"],
                            style.lower(),
                        )
                        self.assertEqual("diarization" in definition, speakers)
                        self.assertEqual(
                            definition["enhancedMode"]["modelOptions"].get("timestamps"),
                            timestamps.lower() if timestamps != "None" else None,
                        )

    def test_missing_speakers_and_timestamps_are_not_invented(self):
        for offset in (None, True, -1, float("nan"), float("inf"), "100"):
            with self.subTest(offset=offset):
                self.assertEqual(
                    app.format_phrases(
                        [
                            {
                                "text": "No metadata.",
                                "offsetMilliseconds": offset,
                                "words": [{"text": "No", "offsetMilliseconds": offset}],
                            }
                        ],
                        diarization=True,
                        timestamps="Word",
                    ),
                    "No metadata.",
                )

    def test_file_submission_forwards_non_default_options(self):
        async def run():
            with patch.object(app, "transcribe_file", return_value="Words") as batch:
                audio = {"files": [str(TEST_AUDIO)], "text": ""}
                base = (audio, "Clean", "https://b.services.ai.azure.com", "k")
                [_ async for _ in app.submit_attached_file(*base)]
                self.assertEqual(
                    batch.call_args.kwargs,
                    {
                        "model": "MAI-Transcribe-2.5",
                        "language": "",
                        "diarization": False,
                        "timestamps": "None",
                        "phrases": "",
                    },
                )
                [_ async for _ in app.submit_attached_file(*base, "de", True, "Segment", "Contoso", app.GA_MODEL)]
                self.assertEqual(
                    batch.call_args.kwargs,
                    {
                        "model": "MAI-Transcribe-2",
                        "language": "de",
                        "diarization": True,
                        "timestamps": "Segment",
                        "phrases": "Contoso",
                    },
                )

        asyncio.run(run())


class LiveMicrophoneTests(unittest.TestCase):
    def test_silence_does_not_end_the_live_session(self):
        async def run():
            events = asyncio.Queue()

            class FakeWebSocket:
                async def recv(self):
                    return json.dumps(await events.get())

            handler = app.MaiRealtimeStreamHandler()
            session = app._LiveServiceSession(FakeWebSocket())
            handler._session = session
            original_timeout = asyncio.timeout

            def shorten_response_timeout(seconds):
                return original_timeout(0.01 if seconds == 30 else seconds)

            with patch.object(app.asyncio, "timeout", side_effect=shorten_response_timeout):
                receiver = asyncio.create_task(handler._receive_events(session))
                await asyncio.sleep(0.04)
                self.assertFalse(receiver.done())
                events.put_nowait(
                    {
                        "type": "conversation.item.input_audio_transcription.completed",
                        "transcript": "Speech after a pause.",
                    }
                )
                await asyncio.wait_for(receiver, timeout=1)

            self.assertEqual(session.final, "Speech after a pause.")
            self.assertEqual(handler._receive_error, "")

        asyncio.run(run())

    def test_missing_transcript_shows_guidance_and_later_recovers(self):
        async def run_case(transcript_arrives_early):
            events = asyncio.Queue()
            events.put_nowait({"type": "session.created"})

            class FakeWebSocket:
                async def recv(self):
                    return json.dumps(await events.get())

                async def send(self, payload):
                    message = json.loads(payload)
                    if message["type"] == "session.update":
                        events.put_nowait({"type": "session.updated"})
                    elif message["type"] == "input_audio_buffer.commit":
                        events.put_nowait(
                            {
                                "type": "conversation.item.input_audio_transcription.completed",
                                "transcript": "Live speech.",
                            }
                        )

                async def close(self):
                    pass

            handler = app.MaiRealtimeStreamHandler()
            handler.set_args(
                [
                    "notice-session",
                    "https://r.services.ai.azure.com",
                    "streaming-deployment",
                    "test-key",
                ]
            )
            with (
                patch.object(app, "connect", new=AsyncMock(return_value=FakeWebSocket())),
                patch.object(app, "LIVE_NO_TRANSCRIPT_SECONDS", 0.01, create=True),
            ):
                try:
                    await handler.start_up()
                    connected = await handler.emit()
                    self.assertTrue(connected.args[2])
                    if not transcript_arrives_early:
                        warning = await asyncio.wait_for(handler.emit(), timeout=1)
                        self.assertIn("No transcript yet", warning.args[1])
                        self.assertIn("deployment", warning.args[1])
                        self.assertTrue(warning.args[2])
                        self.assertEqual(handler._receive_error, "")

                    events.put_nowait(
                        {
                            "type": "conversation.item.input_audio_transcription.delta",
                            "delta": "Live ",
                        }
                    )
                    update = await asyncio.wait_for(handler.emit(), timeout=1)
                    self.assertEqual(update.args[0], "Live ")
                    await asyncio.sleep(0.03)
                    self.assertTrue(handler._updates.empty())
                    self.assertEqual(await handler.finish_recording(), "Live speech.")
                finally:
                    await handler._close()
                    app._forget_live_handler("notice-session", handler)

        async def run():
            for early in (False, True):
                with self.subTest(transcript_arrives_early=early):
                    await run_case(early)

        asyncio.run(run())

    def test_fastrtc_stream_resamples_chunks_and_commits_once_on_stop(self):
        events = asyncio.Queue()
        events.put_nowait({"type": "session.created"})
        sent = []

        class FakeWebSocket:
            async def recv(self):
                return json.dumps(await events.get())

            async def send(self, payload):
                message = json.loads(payload)
                sent.append(message)
                if message["type"] == "session.update":
                    events.put_nowait({"type": "session.updated"})
                elif message["type"] == "input_audio_buffer.commit":
                    events.put_nowait(
                        {
                            "type": "conversation.item.input_audio_transcription.delta",
                            "delta": "Live ",
                        }
                    )
                    events.put_nowait(
                        {
                            "type": "conversation.item.input_audio_transcription.completed",
                            "transcript": "Live speech.",
                        }
                    )

            async def close(self):
                return None

        async def run(deployment_name, expected_model):
            if events.empty():
                events.put_nowait({"type": "session.created"})
            sent.clear()
            handler = app.MaiRealtimeStreamHandler()
            handler.set_args(
                [
                    "mic-session",
                    "https://speech-resource.cognitiveservices.azure.com",
                    deployment_name,
                    "private-key",
                ]
            )
            frame = app.av.AudioFrame.from_ndarray(
                np.full((2, 960), 1200, dtype=np.int16),
                format="s16p",
                layout="stereo",
            )
            frame.sample_rate = 48000
            original_sleep = asyncio.sleep

            async def no_audio_pacing(delay):
                if delay < app.SERVICE_SESSION_SECONDS - 1:
                    raise AssertionError("live audio must not be paced")
                await original_sleep(delay)

            with (
                patch.object(app, "_realtime_headers", wraps=app._realtime_headers) as headers,
                patch.object(app, "connect", new=AsyncMock(return_value=FakeWebSocket())) as connect_mock,
                patch.object(app.asyncio, "sleep", side_effect=no_audio_pacing),
            ):
                await handler.start_up()
                for converted in handler.resample(frame):
                    await handler.receive((converted.sample_rate, converted.to_ndarray()))
                transcript, status, recording = await app.finish_live_recording({"webrtc_id": "mic-session"})
                await handler.shutdown()

            connect_mock.assert_called_once()
            headers.assert_called_once_with("private-key")
            self.assertEqual(
                connect_mock.call_args.kwargs["additional_headers"],
                {"api-key": "private-key"},
            )
            self.assertEqual(
                connect_mock.call_args.args[0],
                "wss://speech-resource.services.ai.azure.com/mai/v1/realtime?intent=transcription",
            )
            self.assertEqual(transcript, "Live speech.")
            self.assertEqual(status, "Live transcription complete.")
            self.assertEqual(
                sum(message["type"] == "input_audio_buffer.commit" for message in sent),
                1,
            )
            audio_messages = [message for message in sent if message["type"] == "input_audio_buffer.append"]
            self.assertTrue(audio_messages)
            streamed_pcm = b"".join(base64.b64decode(message["audio"]) for message in audio_messages)
            with wave.open(recording, "rb") as audio:
                self.assertEqual(audio.getnchannels(), 1)
                self.assertEqual(audio.getsampwidth(), 2)
                self.assertEqual(audio.getframerate(), app.STREAM_SAMPLE_RATE)
                self.assertEqual(audio.readframes(audio.getnframes()), streamed_pcm)
            # The browser session owns the file now; the handler keeps no copy.
            self.assertIsNone(handler._recording_path)
            app.keep_session_recording("mic-owner", recording)
            app.discard_session_recording("mic-owner")
            self.assertFalse(Path(recording).exists())
            self.assertIsNone(await app.finish_live_recording("mic-session"))
            self.assertTrue(all(len(base64.b64decode(message["audio"])) <= 960 for message in audio_messages))
            self.assertEqual(
                sum(len(base64.b64decode(message["audio"])) for message in audio_messages),
                960,
            )
            self.assertEqual(
                next(message for message in sent if message["type"] == "session.update")["session"]["audio"]["input"][
                    "format"
                ],
                {"type": "audio/pcm", "rate": 24000},
            )
            self.assertEqual(
                next(message for message in sent if message["type"] == "session.update")["session"]["audio"]["input"][
                    "transcription"
                ]["model"],
                expected_model,
            )

        async def run_cases():
            for deployment, expected in (
                ("", "MAI-Transcribe-2-Streaming"),
                ("   ", "MAI-Transcribe-2-Streaming"),
                ("mai-stream-deployment", "mai-stream-deployment"),
            ):
                with self.subTest(deployment=deployment):
                    await run(deployment, expected)

        asyncio.run(run_cases())

    def test_recordings_are_private_files_bounded_and_discarded(self):
        first = app.MaiRealtimeStreamHandler()
        second = first.copy()
        first._record(b"\x01\x00" * 4)
        second._record(b"\x02\x00" * 3)
        first_path = first._recording_path
        self.assertNotEqual(first_path, second._recording_path)
        self.assertEqual(first_path.parent.name, "mai-recordings")
        self.assertGreaterEqual(len(first_path.stem), 40)
        with self.assertRaisesRegex(RuntimeError, "Stop recording"):
            first.take_recording()
        with patch.object(app, "MAX_RECORDING_BYTES", 8):
            with self.assertRaisesRegex(RuntimeError, "2-hour limit"):
                first._record(b"\x00\x00")
        first._finalized = True
        path = first.take_recording()
        with wave.open(path, "rb") as audio:
            self.assertEqual(audio.readframes(audio.getnframes()), b"\x01\x00" * 4)
        self.assertEqual(first.take_recording(), "")
        second_path = second._recording_path
        app._forget_live_handler("discarded", second)
        self.assertFalse(second_path.exists())
        outsider = first_path.parent / "not-a-recording.wav"
        outsider.write_bytes(b"keep")
        try:
            app._delete_recording(outsider)
            self.assertTrue(outsider.exists())
            app.keep_session_recording("tab", path)
            app.keep_session_recording("tab", "")
            self.assertFalse(Path(path).exists())
        finally:
            outsider.unlink(missing_ok=True)

    def _live_service(self, transcripts, *, fail_after=None, connect_errors=None):
        """Fake MAI streaming service: socket N commits to transcripts[N]."""
        sockets = []
        test = self

        class FakeWebSocket:
            def __init__(self, index):
                self.index = index
                self.events = asyncio.Queue()
                self.events.put_nowait({"type": "session.created"})
                self.audio = bytearray()
                self.appends = 0
                self.commits = 0

            async def recv(self):
                return json.dumps(await self.events.get())

            async def send(self, payload):
                message = json.loads(payload)
                if message["type"] == "session.update":
                    self.events.put_nowait({"type": "session.updated"})
                elif message["type"] == "input_audio_buffer.append":
                    if fail_after and fail_after.get(self.index) == self.appends:
                        raise OSError("network dropped")
                    self.appends += 1
                    self.audio.extend(base64.b64decode(message["audio"]))
                    if self.appends == 1:
                        self.events.put_nowait(
                            {
                                "type": "conversation.item.input_audio_transcription.delta",
                                "delta": transcripts[self.index],
                            }
                        )
                elif message["type"] == "input_audio_buffer.commit":
                    self.commits += 1
                    self.events.put_nowait(
                        {
                            "type": "conversation.item.input_audio_transcription.completed",
                            "transcript": transcripts[self.index],
                        }
                    )

            async def close(self):
                return None

        attempts = []

        async def connect(*_args, **_kwargs):
            attempts.append(asyncio.get_running_loop().time())
            error = (connect_errors or {}).get(len(attempts) - 1)
            if error == "block":
                await asyncio.Event().wait()
            if error is not None:
                raise error
            socket = FakeWebSocket(len(sockets))
            sockets.append(socket)
            return socket

        async def start(identifier):
            handler = app.MaiRealtimeStreamHandler()
            handler.set_args(
                [
                    identifier,
                    "https://speech-resource.services.ai.azure.com",
                    "stream-deployment",
                    "private-key",
                ]
            )
            await handler.start_up()
            test.assertFalse(handler._startup_error)
            return handler

        return connect, sockets, start

    @staticmethod
    async def _speak(handler, frames):
        for _ in range(frames):
            await handler.receive((app.STREAM_SAMPLE_RATE, np.full((1, 480), 1200, dtype=np.int16)))
            await asyncio.sleep(0.01)

    def test_long_meeting_rotates_service_sessions_without_losing_audio(self):
        async def run():
            connect, sockets, start = self._live_service(["First hour.", "Second hour."])
            with patch.object(app, "connect", new=connect), patch.object(app, "SERVICE_SESSION_BYTES", 1920):
                handler = await start("rotation")
                await self._speak(handler, 3)
                text, status, recording = await app.finish_live_recording("rotation")
            try:
                self.assertEqual(len(sockets), 2)
                self.assertEqual(text, "First hour.\n\nSecond hour.")
                self.assertEqual(status, "Live transcription complete.")
                self.assertEqual([s.commits for s in sockets], [1, 1])
                self.assertEqual(len(sockets[0].audio) + len(sockets[1].audio), 2880)
                with wave.open(recording, "rb") as audio:
                    self.assertEqual(audio.getnframes(), 1440)
            finally:
                app._delete_recording(recording)

        asyncio.run(run())

    def test_service_session_rotates_by_elapsed_time_when_audio_pauses(self):
        async def run():
            connect, sockets, start = self._live_service(["Before pause.", "After pause."])
            with (
                patch.object(app, "connect", new=connect),
                patch.object(app, "SERVICE_SESSION_SECONDS", 0.1),
                patch.object(app, "SERVICE_SESSION_BYTES", 100000),
            ):
                handler = await start("wall-clock-rotation")
                await self._speak(handler, 1)

                async def wait_for_rotation():
                    while len(sockets) < 2 or handler._session is None:
                        await asyncio.sleep(0.01)

                await asyncio.wait_for(wait_for_rotation(), timeout=1)
                await self._speak(handler, 1)
                text, status, recording = await app.finish_live_recording("wall-clock-rotation")
                await asyncio.sleep(0.15)
            try:
                self.assertEqual(len(sockets), 2)
                self.assertEqual(text, "Before pause.\n\nAfter pause.")
                self.assertEqual(status, "Live transcription complete.")
                self.assertEqual([socket.commits for socket in sockets], [1, 1])
                with wave.open(recording, "rb") as audio:
                    self.assertEqual(audio.getnframes(), 960)
            finally:
                app._delete_recording(recording)

        asyncio.run(run())

    def test_dropped_connection_reconnects_without_notes_in_the_transcript(self):
        async def run():
            connect, sockets, start = self._live_service(["Before drop.", "After reconnect."], fail_after={0: 1})
            with patch.object(app, "connect", new=connect), patch.object(app, "RECONNECT_DELAYS_SECONDS", (0,)):
                handler = await start("reconnect")
                await self._speak(handler, 2)
                text, status, recording = await app.finish_live_recording("reconnect")
            try:
                self.assertEqual(len(sockets), 2)
                self.assertEqual(text, "Before drop.\n\nAfter reconnect.")
                self.assertEqual(status, app.GAP_COMPLETED_STATUS)
                # The frame that failed to send was buffered and sent after reconnecting.
                self.assertEqual(len(sockets[1].audio), 960)
                with wave.open(recording, "rb") as audio:
                    self.assertEqual(audio.getnframes(), 960)
            finally:
                app._delete_recording(recording)

        asyncio.run(run())

    def test_speech_outage_keeps_recording_and_resumes_captions(self):
        async def run():
            offline = OSError("offline")
            connect, sockets, start = self._live_service(
                ["Before drop.", "After outage."],
                fail_after={0: 1},
                connect_errors={1: offline, 2: offline, 3: offline},
            )
            with patch.object(app, "connect", new=connect), patch.object(app, "RECONNECT_DELAYS_SECONDS", (0.02,)):
                handler = await start("outage")
                statuses = []
                publish = handler._publish_update

                def record_status(text, status):
                    statuses.append((text, status))
                    publish(text, status)

                handler._publish_update = record_status
                await self._speak(handler, 2)
                # Speech is down: microphone audio must keep flowing to the recording.
                await self._speak(handler, 3)
                self.assertFalse(handler._receive_error)
                self.assertNotIsInstance(await handler.emit(), app.CloseStream)

                async def wait_for_resume():
                    while handler._session is None:
                        await asyncio.sleep(0.01)

                await asyncio.wait_for(wait_for_resume(), timeout=1)
                await self._speak(handler, 1)
                text, status, recording = await app.finish_live_recording("outage")
            try:
                published = [status for _text, status in statuses]
                self.assertIn(app.SPEECH_WAITING_STATUS, published)
                self.assertIn(app.SPEECH_RESUMED_STATUS, published)
                self.assertLess(
                    published.index(app.SPEECH_WAITING_STATUS),
                    published.index(app.SPEECH_RESUMED_STATUS),
                )
                # Captions after the break keep the resumed state instead of a generic status.
                after_resume = published[published.index(app.SPEECH_RESUMED_STATUS) :]
                self.assertGreaterEqual(after_resume.count(app.SPEECH_RESUMED_STATUS), 2)
                self.assertNotIn("Listening…", after_resume)
                self.assertTrue(all("connect" not in t.lower() for t, _s in statuses))
                self.assertEqual(len(sockets), 2)
                self.assertEqual(text, "Before drop.\n\nAfter outage.")
                self.assertEqual(status, app.GAP_COMPLETED_STATUS)
                with wave.open(recording, "rb") as audio:
                    self.assertEqual(audio.getnframes(), 6 * 480)
            finally:
                app._delete_recording(recording)

        asyncio.run(run())

    def test_reconnect_backoff_is_capped_at_the_last_delay(self):
        async def run():
            offline = OSError("offline")
            connect, _sockets, start = self._live_service(
                ["Before drop.", "Back."],
                fail_after={0: 1},
                connect_errors={n: offline for n in range(1, 6)},
            )
            delays = []
            real_sleep = asyncio.sleep

            async def fake_sleep(seconds, *args, **kwargs):
                if seconds in (1, 2, 4):
                    delays.append(seconds)
                    seconds = 0
                await real_sleep(seconds, *args, **kwargs)

            with (
                patch.object(app, "connect", new=connect),
                patch.object(app, "RECONNECT_DELAYS_SECONDS", (1, 2, 4)),
                patch.object(app.asyncio, "sleep", new=fake_sleep),
            ):
                handler = await start("backoff")
                await self._speak(handler, 2)

                async def wait_for_resume():
                    while handler._session is None:
                        await real_sleep(0.01)

                await asyncio.wait_for(wait_for_resume(), timeout=1)
                _text, _status, recording = await app.finish_live_recording("backoff")
            try:
                self.assertEqual(delays, [1, 2, 4, 4, 4, 4])
            finally:
                app._delete_recording(recording)

        asyncio.run(run())

    def test_stop_during_reconnect_returns_promptly_with_the_recording(self):
        async def run():
            connect, _sockets, start = self._live_service(
                ["Before drop."], fail_after={0: 1}, connect_errors={1: "block"}
            )
            with (
                patch.object(app, "connect", new=connect),
                patch.object(app, "RECONNECT_DELAYS_SECONDS", (0,)),
                patch.object(app, "LIVE_RECONNECT_WAIT_SECONDS", 0.05),
            ):
                handler = await start("stopping")
                await self._speak(handler, 2)
                text, status, recording = await asyncio.wait_for(app.finish_live_recording("stopping"), timeout=2)
            try:
                self.assertIn("The transcript may end early", status)
                self.assertTrue(text.startswith("Before drop."))
                self.assertTrue(Path(recording).exists())
            finally:
                app._delete_recording(recording)

        asyncio.run(run())

    def test_result_actions_follow_completion_and_clear_resets_session_content(self):
        async def run():
            async def file_results():
                yield "", "Working"
                yield "File words", "Done"

            results = [
                result async for result in app.results_with_actions(file_results(), "Previous words", "old-audio")
            ]
            self.assertTrue(all(not result[3]["visible"] for result in results[:-1]))
            self.assertEqual(results[-1][0], "File words")
            self.assertEqual(results[-1][2], "")
            self.assertTrue(results[-1][3]["visible"])
            self.assertTrue(results[-1][4]["visible"])
            self.assertTrue(results[-1][5]["visible"])
            self.assertEqual(results[-1][5]["value"], "Download transcript")
            demo = app.build_app()
            stop = next(fn.fn for fn in demo.fns.values() if fn.fn is not None and fn.fn.__name__ == "stop_microphone")
            owned = app.MaiRealtimeStreamHandler()
            owned._record(b"\x01\x00")
            owned._finalized = True
            wav_path = owned.take_recording()
            browser = SimpleNamespace(session_hash="browser-tab")
            with patch.object(
                app, "finish_live_recording", new=AsyncMock(return_value=("Microphone words", "Done", wav_path))
            ):
                completed = await stop("session", browser)
            self.assertEqual(completed[3], wav_path)
            self.assertTrue(Path(wav_path).exists())
            self.assertTrue(all(update["visible"] for update in completed[4:7]))
            self.assertTrue(completed[2]["interactive"])
            with patch.object(app, "finish_live_recording", new=AsyncMock(return_value=None)):
                self.assertEqual(await stop("session"), (app.gr.skip(),) * 7)
            cancel = next(
                fn.fn for fn in demo.fns.values() if fn.fn is not None and fn.fn.__name__ == "cancel_microphone"
            )
            with patch.object(app, "finish_live_recording", new=AsyncMock(return_value=None)):
                cancelled = await cancel("session")
            self.assertEqual(cancelled[1], "Stopped before connecting.")
            self.assertTrue(cancelled[2]["interactive"])
            self.assertEqual(cancelled[0], app.gr.skip())
            with patch.object(app, "finish_live_recording", new=AsyncMock(return_value=("Late words", "Done", None))):
                late = await cancel("session")
            self.assertEqual(late[:2], ("Late words", "Done"))
            fail = next(fn.fn for fn in demo.fns.values() if fn.fn is not None and fn.fn.__name__ == "fail_microphone")
            with patch.object(app, "finish_live_recording", new=AsyncMock(return_value=None)):
                failed = await fail("session")
            self.assertEqual(failed[1], app.LIVE_CONNECTION_FAILED)
            self.assertTrue(failed[2]["interactive"])
            clear = next(fn.fn for fn in demo.fns.values() if fn.fn is not None and fn.fn.__name__ == "clear_result")
            cleared = clear(browser)
            self.assertFalse(Path(wav_path).exists())
            self.assertEqual(cleared[:3], ("", "Ready", ""))
            self.assertTrue(all(not update["visible"] for update in cleared[3:6]))
            self.assertIsNone(cleared[6]["value"])
            self.assertEqual(len(cleared), 9)
            self.assertFalse(cleared[-1]["visible"])

        asyncio.run(run())

    def test_file_submit_clears_previous_result_and_clear_cancels_pending_result(self):
        async def run():
            demo = app.build_app()
            functions = {fn.fn.__name__: fn for fn in demo.fns.values() if fn.fn is not None}
            file_fn = functions["submit_file_result"]
            clear_fn = functions["clear_result"]
            self.assertFalse(clear_fn.queue)
            self.assertTrue(any(file_fn._id in dep["cancels"] for dep in demo.get_config_file()["dependencies"]))
            waiting = asyncio.Event()
            released = asyncio.Event()

            async def pending_result(*_args):
                waiting.set()
                await released.wait()
                yield "Stale words", "Done"

            outputs = []
            with patch.object(app, "submit_attached_file", new=pending_result):

                async def consume():
                    async for result in file_fn.fn(*([None] * 9)):
                        outputs.append(result)

                pending = asyncio.create_task(consume())
                await waiting.wait()
                self.assertEqual(outputs[0][:3], ("", "Transcribing file…", ""))
                self.assertTrue(outputs[0][3]["visible"])
                self.assertFalse(outputs[0][4]["visible"])
                self.assertFalse(outputs[0][5]["visible"])
                pending.cancel()
                clear_fn.fn()
                released.set()
                with self.assertRaises(asyncio.CancelledError):
                    await pending
                self.assertEqual(len(outputs), 1)

        asyncio.run(run())

    def test_live_microphone_allows_parallel_browser_sessions(self):
        demo = app.build_app()
        webrtc = next(block for block in demo.blocks.values() if type(block).__name__ == "WebRTC")
        self.assertGreater(webrtc.concurrency_limit, 1)
        self.assertEqual(webrtc.time_limit, app.LIVE_TIME_LIMIT_SECONDS)

    def test_ui_events_never_replace_the_webrtc_stream_handler(self):
        # Any output to WebRTC, even gr.skip(), makes Gradio store a session
        # copy without the stream handler, so the next recording never connects.
        demo = app.build_app()
        webrtc = next(block for block in demo.blocks.values() if type(block).__name__ == "WebRTC")
        writers = [function.name for function in demo.fns.values() if webrtc in function.outputs]
        self.assertEqual(writers, [])
        host = next(block for block in demo.blocks.values() if getattr(block, "elem_id", None) == "live-mic-host")
        self.assertIn(webrtc, host.children)

    def test_result_icons_do_not_depend_on_cached_image_files(self):
        demo = app.build_app()
        for elem_id in ("copy-transcript", "download-recording", "clear-result", "file-submit"):
            button = next(block for block in demo.blocks.values() if getattr(block, "elem_id", None) == elem_id)
            self.assertIsNone(button.icon)
            self.assertIn(f"#{elem_id}::before", app.WORKSPACE_CSS)
        self.assertIn('#copy-transcript[data-copied="true"]::before', app.WORKSPACE_CSS)

    def test_long_transcript_stays_scrollable_and_opens_at_first_line(self):
        transcript_css = app.WORKSPACE_CSS.split("#transcript textarea {", 1)[1].split("}", 1)[0]
        self.assertIn("overflow-y: auto", transcript_css)
        # A disabled textarea cannot take keyboard focus, so the JS swaps it to read-only.
        self.assertIn("transcript.disabled = false", app.WORKSPACE_JS)
        self.assertIn("transcript.readOnly = true", app.WORKSPACE_JS)
        complete = app.WORKSPACE_JS.split("startsWith('File transcription complete')", 1)[1]
        self.assertIn("transcript.scrollTop = 0", complete.split("}, 200);", 1)[0])

    def test_reconnecting_status_keeps_its_warning_style(self):
        self.assertIn(
            f"'speech-waiting', current === {json.dumps(app.SPEECH_WAITING_STATUS)},",
            app.WORKSPACE_JS,
        )
        self.assertIn("#request-status.speech-waiting textarea", app.WORKSPACE_CSS)

    def test_live_updates_reach_the_transcript_component(self):
        async def run():
            demo = app.build_app()
            webrtc = next(block for block in demo.blocks.values() if type(block).__name__ == "WebRTC")
            callback = next(
                function.fn
                for function in demo.fns.values()
                if function.fn is not None
                and [getattr(component, "label", None) for component in function.inputs]
                == ["Record live audio", "Live microphone transcript", "Request status"]
            )
            webrtc.handlers["ui-test"] = Mock()
            webrtc.set_additional_outputs("ui-test")(
                app.AdditionalOutputs("Live words", "Listening…", True)
            )
            updates = callback("ui-test", "Previous words", "Previous status")
            try:
                self.assertEqual(await anext(updates), (app.gr.skip(),) * 3)
                self.assertEqual(
                    await anext(updates),
                    (
                        "Live words",
                        "Listening…",
                        app.gr.update(interactive=False),
                    ),
                )
                webrtc.set_additional_outputs("ui-test")(
                    app.AdditionalOutputs("Live words", "Connection failed.", False)
                )
                failure = await anext(updates)
                self.assertEqual(failure[1], "Connection failed.")
                self.assertEqual(failure[2], app.gr.update(interactive=True))
            finally:
                await updates.aclose()
                webrtc.clean_up("ui-test")
            # FastRTC emits a teardown state change after clean_up; it must end.
            teardown = callback("ui-test", "Keep these words", "Done")
            self.assertEqual(
                await asyncio.wait_for(collect_teardown(teardown), timeout=1),
                [(app.gr.skip(),) * 3],
            )
            self.assertNotIn("ui-test", webrtc.additional_outputs)
            live_function = next(function for function in demo.fns.values() if function.fn is callback)
            self.assertEqual(live_function.concurrency_limit, app.LIVE_SESSION_LIMIT)

        async def collect_teardown(updates):
            return [item async for item in updates]

        asyncio.run(run())

    def test_mic_ui_uses_fastrtc_and_leaves_composer_for_uploads(self):
        demo = app.build_app()
        config = demo.get_config_file()
        components = config["components"]
        self.assertIn("webrtc", {component["type"] for component in components})
        credential_ids = {
            component["id"]
            for component in components
            if component["props"].get("elem_id")
            in {
                "live-endpoint",
                "live-deployment",
                "live-key",
                "batch-endpoint",
                "batch-key",
            }
        }
        credential_dependencies = [
            dependency for dependency in config["dependencies"] if credential_ids.intersection(dependency["inputs"])
        ]
        self.assertTrue(credential_dependencies)
        self.assertTrue(all(dependency["api_name"] is False for dependency in credential_dependencies))
        labels_by_id = {component["id"]: component["props"].get("elem_id") for component in components}
        mic_id = next(c["id"] for c in components if c["type"] == "webrtc")
        start = next(
            dependency for dependency in config["dependencies"] if (mic_id, "start_recording") in dependency["targets"]
        )
        attachment_index = [labels_by_id[i] for i in start["outputs"]].index("audio-attachment")
        self.assertEqual(demo.fns[start["id"]].fn()[attachment_index], app.gr.update(interactive=False))
        input_events = [dependency for dependency in credential_dependencies if dependency["inputs"][0] == mic_id]
        self.assertTrue(input_events)
        for dependency in input_events:
            self.assertEqual(
                [labels_by_id[i] for i in dependency["inputs"][1:]],
                ["live-endpoint", "live-deployment", "live-key", "option-language"],
            )
        composer = next(component for component in components if component["type"] == "multimodaltextbox")
        self.assertEqual(composer["props"]["sources"], ["upload"])
        finalizer = next(
            dependency
            for dependency in config["dependencies"]
            if dependency["trigger_after"] is not None and labels_by_id.get(dependency["outputs"][0]) == "transcript"
        )
        self.assertIn("recorded-audio", [labels_by_id[i] for i in finalizer["outputs"]])

    def test_failed_startup_closes_socket_and_requests_stream_shutdown(self):
        async def run():
            handler = app.MaiRealtimeStreamHandler()
            handler.set_args(
                [
                    "failed-session",
                    "https://speech-resource.cognitiveservices.azure.com",
                    "stream-deployment",
                    "private-key",
                ]
            )
            socket = AsyncMock()
            socket.recv.return_value = json.dumps(
                {
                    "type": "error",
                    "error": {"code": "invalid_request"},
                }
            )
            with patch.object(app, "connect", new=AsyncMock(return_value=socket)):
                await handler.start_up()
            socket.close.assert_awaited_once()
            failed_update = await handler.emit()
            self.assertIsInstance(failed_update, app.AdditionalOutputs)
            self.assertFalse(failed_update.args[2])
            self.assertIn("invalid_request", failed_update.args[1])
            closed = await handler.emit()
            self.assertIsInstance(closed, app.CloseStream)
            self.assertEqual(closed.msg, "Live transcription stopped.")
            await asyncio.wait_for(handler.shutdown(), timeout=1)
            self.assertIsNone(handler._session)
            app._forget_live_handler("failed-session", handler)

        asyncio.run(run())

    def test_unexpected_startup_error_reaches_status_and_closes(self):
        async def run():
            handler = app.MaiRealtimeStreamHandler()
            handler.set_args(
                [
                    "unexpected-failed-session",
                    "https://r.services.ai.azure.com",
                    "",
                    "private-key",
                    "",
                ]
            )
            try:
                with (
                    patch.object(app, "_realtime_headers", side_effect=LookupError("secret")),
                    patch.object(app, "connect", new=AsyncMock()) as connect,
                ):
                    await handler.start_up()
                update = await handler.emit()
                self.assertEqual(update.args[1], "Couldn't start live transcription. Try again.")
                self.assertNotIn("secret", update.args[1])
                self.assertIsInstance(await handler.emit(), app.CloseStream)
                connect.assert_not_called()
            finally:
                await handler._close()
                app._forget_live_handler("unexpected-failed-session", handler)

        asyncio.run(run())

    def test_shutdown_before_settings_arrive_does_not_hang(self):
        async def run():
            handler = app.MaiRealtimeStreamHandler()
            with patch.object(handler, "wait_for_args", side_effect=asyncio.Event().wait):
                startup = asyncio.create_task(handler.start_up())
                await asyncio.sleep(0)
                await asyncio.wait_for(handler.shutdown(), timeout=1)
                self.assertTrue(startup.done())
                self.assertEqual(handler.latest_args, [])
                self.assertIsNone(handler._session)

        asyncio.run(run())


class GradioMicrophoneTests(unittest.TestCase):
    """MIC_TRANSPORT=gradio: microphone chunks arrive over Gradio's queue, not WebRTC."""

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory(prefix="mai-gradio-mic-")
        self.addCleanup(self._temp.cleanup)
        self.upload = Path(self._temp.name).resolve()
        env = patch.dict(os.environ, {"GRADIO_TEMP_DIR": str(self.upload)})
        env.start()
        self.addCleanup(env.stop)
        self._chunk_number = 0

    def chunk(self, seconds=0.5, rate=48000):
        """Write one uploaded chunk the way Gradio's /upload stores it."""
        self._chunk_number += 1
        samples = np.full(int(rate * seconds), 900 + self._chunk_number, dtype=np.int16)
        folder = self.upload / hashlib.sha256(samples.tobytes()).hexdigest()
        folder.mkdir()
        path = folder / "audio.wav"
        with wave.open(str(path), "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(rate)
            audio.writeframes(samples.tobytes())
        return {"path": str(path), "meta": {"_type": "gradio.FileData"}}

    @staticmethod
    def functions(demo):
        return {
            function.name: function.fn
            for function in demo.fns.values()
            if function.name and "gradio_microphone" in function.name
        }

    def fake_speech(self):
        sent = []

        class FakeWebSocket:
            def __init__(self):
                self.events = asyncio.Queue()
                self.events.put_nowait({"type": "session.created"})

            async def recv(self):
                return json.dumps(await self.events.get())

            async def send(self, payload):
                message = json.loads(payload)
                sent.append(message)
                if message["type"] == "session.update":
                    self.events.put_nowait({"type": "session.updated"})
                elif message["type"] == "input_audio_buffer.commit":
                    self.events.put_nowait(
                        {
                            "type": "conversation.item.input_audio_transcription.completed",
                            "transcript": "Live speech.",
                        }
                    )

            async def close(self):
                return None

        return sent, AsyncMock(side_effect=lambda *args, **kwargs: FakeWebSocket())

    def test_transport_defaults_to_fastrtc_and_rejects_unknown_values(self):
        with patch.dict(os.environ, {"MIC_TRANSPORT": ""}):
            self.assertEqual(app.mic_transport(), "fastrtc")
        with patch.dict(os.environ, {"MIC_TRANSPORT": " Gradio "}):
            self.assertEqual(app.mic_transport(), "gradio")
        with self.assertRaises(ValueError):
            app.mic_transport("webrtc")

    def test_only_gradio_upload_chunks_are_accepted(self):
        chunk = self.chunk()
        self.assertEqual(app._gradio_chunk_path(chunk), Path(chunk["path"]).resolve())
        outside = Path(self._temp.name).parent / "audio.wav"
        not_hashed = self.upload / "folder" / "audio.wav"
        wrong_type = Path(chunk["path"]).with_suffix(".txt")
        traversal = self.upload / ("0" * 64) / ".." / ".." / "audio.wav"
        sibling = Path(str(self.upload) + "-other") / ("0" * 64) / "audio.wav"
        for path in (outside, not_hashed, wrong_type, traversal, sibling):
            self.assertIsNone(app._gradio_chunk_path({"path": str(path)}))
        self.assertIsNone(app._gradio_chunk_path("/etc/passwd"))
        self.assertIsNone(app._gradio_chunk_path({"path": 1}))

    def test_gradio_chunk_rejects_symlink_outside_upload_folder(self):
        with tempfile.TemporaryDirectory(prefix="mai-outside-") as directory:
            target = Path(directory) / "audio.wav"
            target.write_bytes(b"audio")
            folder = self.upload / ("0" * 64)
            folder.mkdir()
            link = folder / "audio.wav"
            try:
                link.symlink_to(target)
            except OSError as error:
                self.skipTest(f"Creating a symlink is unavailable: {error}")
            self.assertIsNone(app._gradio_chunk_path({"path": str(link)}))
            self.assertTrue(target.exists())

    def test_empty_stop_upload_is_swept_and_other_uploads_are_kept(self):
        kept = Path(self.chunk()["path"])
        empty_dir = self.upload / ("0" * 64)
        empty_dir.mkdir()
        (empty_dir / "audio.wav").touch()
        other = self.upload / ("1" * 64)
        other.mkdir()
        (other / "notes.txt").touch()
        app._sweep_empty_gradio_chunks()
        self.assertFalse(empty_dir.exists())
        self.assertTrue(kept.is_file())
        self.assertTrue((other / "notes.txt").is_file())

    def test_gradio_mode_streams_without_webrtc_or_public_api(self):
        demo = app.build_app("gradio")
        config = demo.get_config_file()
        types = {component["type"] for component in config["components"]}
        self.assertNotIn("webrtc", types)
        microphone = next(
            block for block in demo.blocks.values() if getattr(block, "elem_id", None) == "live-mic-stream"
        )
        self.assertTrue(microphone.streaming)
        self.assertEqual(microphone.sources, ["microphone"])
        stream = next(function for function in demo.fns.values() if function.name == "stream_gradio_microphone")
        self.assertFalse(stream.preprocess)
        self.assertEqual(stream.stream_every, app.GRADIO_CHUNK_SECONDS)
        self.assertEqual(stream.time_limit, app.LIVE_TIME_LIMIT_SECONDS)
        self.assertEqual(stream.concurrency_limit, app.LIVE_SESSION_LIMIT)
        dependency = next(dependency for dependency in config["dependencies"] if dependency["id"] == stream._id)
        self.assertIs(dependency["api_name"], False)

    def test_chunks_stream_once_and_commit_once_on_stop(self):
        async def run():
            demo = app.build_app("gradio")
            fns = self.functions(demo)
            request = SimpleNamespace(session_hash="browser-a")
            settings = (
                "https://speech-resource.cognitiveservices.azure.com",
                "",
                "private-key",
                "",
            )
            sent, connect = self.fake_speech()
            with (
                patch.object(app, "connect", new=connect),
                patch.object(
                    app,
                    "GRADIO_STOP_QUIET_SECONDS",
                    0.05,
                ),
            ):
                self.assertEqual(fns["start_gradio_microphone"](request)[1], "Connecting…")
                first = self.chunk()
                await fns["stream_gradio_microphone"](first, *settings, request)
                self.assertFalse(Path(first["path"]).exists())
                self.assertFalse(Path(first["path"]).parent.exists())
                # Gradio replays the last input when the queue lags; it must not resend.
                await fns["stream_gradio_microphone"](first, *settings, request)
                await fns["stream_gradio_microphone"](self.chunk(), *settings, request)
                await asyncio.sleep(0.2)
                result = await fns["stop_gradio_microphone"](request)
                late = self.chunk()
                self.assertEqual(
                    await fns["stream_gradio_microphone"](late, *settings, request),
                    (app.gr.skip(), app.gr.skip()),
                )
                self.assertFalse(Path(late["path"]).exists())
                self.assertNotIn("browser-a", app._GRADIO_SESSIONS)
            try:
                connect.assert_called_once()
                self.assertEqual(result[0], "Live speech.")
                self.assertEqual(result[1], "Live transcription complete.")
                self.assertEqual(
                    sum(message["type"] == "input_audio_buffer.commit" for message in sent),
                    1,
                )
                streamed = b"".join(
                    base64.b64decode(message["audio"])
                    for message in sent
                    if message["type"] == "input_audio_buffer.append"
                )
                with wave.open(result[3], "rb") as audio:
                    self.assertEqual(audio.getframerate(), app.STREAM_SAMPLE_RATE)
                    frames = audio.getnframes()
                    self.assertEqual(audio.readframes(frames), streamed)
                # Two half-second chunks at 24 kHz, without the replayed chunk.
                self.assertGreater(frames, app.STREAM_SAMPLE_RATE // 2)
                self.assertLessEqual(frames, app.STREAM_SAMPLE_RATE)
            finally:
                await fns["close_gradio_microphone"](request)
            self.assertNotIn("browser-a", app._GRADIO_STOPPED)

        asyncio.run(run())

    def test_browser_sessions_record_separately(self):
        async def run():
            demo = app.build_app("gradio")
            fns = self.functions(demo)
            requests_by_browser = [SimpleNamespace(session_hash=name) for name in ("browser-a", "browser-b")]
            settings = ("https://example.services.ai.azure.com", "", "fake-key", "")
            _, connect = self.fake_speech()
            with patch.object(app, "connect", new=connect):
                for request in requests_by_browser:
                    fns["start_gradio_microphone"](request)
                    await fns["stream_gradio_microphone"](self.chunk(), *settings, request)
                sessions = [app._GRADIO_SESSIONS[r.session_hash] for r in requests_by_browser]
                for session in sessions:
                    self.addCleanup(
                        app._forget_live_handler,
                        session.identifier,
                        session.handler,
                    )
                self.assertNotEqual(sessions[0].identifier, sessions[1].identifier)
                for request in requests_by_browser:
                    await fns["close_gradio_microphone"](request)
            self.assertFalse({"browser-a", "browser-b"} & set(app._GRADIO_SESSIONS))

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
