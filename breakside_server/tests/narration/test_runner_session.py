"""
What the runner asks of the speech provider, checked without asking it.

Runs in the ordinary suite: it only builds the message and never opens a
connection. The scenarios themselves (test_scenarios.py) are opt-in.
"""
import inspect

import pytest

from .runner import stream_audio_for_transcription, transcription_session_update


def _audio_input(model):
    message = transcription_session_update(model)
    assert message["type"] == "session.update"
    assert message["session"]["type"] == "transcription"
    return message["session"]["audio"]["input"]


def test_the_default_is_the_model_the_app_uses():
    params = inspect.signature(stream_audio_for_transcription).parameters
    assert params["transcription_model"].default == "gpt-live-transcribe"


def test_the_live_model_is_sent_no_turn_detection():
    sent = _audio_input("gpt-live-transcribe")
    assert sent["transcription"] == {"model": "gpt-live-transcribe"}
    # Said out loud rather than left out: null is what the guide shows.
    assert "turn_detection" in sent and sent["turn_detection"] is None


@pytest.mark.parametrize(
    "model", ["gpt-transcribe", "gpt-4o-transcribe", "gpt-4o-mini-transcribe"])
def test_the_others_leave_the_turns_to_the_server(model):
    sent = _audio_input(model)
    assert sent["transcription"] == {"model": model}
    assert sent["turn_detection"]["type"] == "server_vad"
    assert sent["format"] == {"type": "audio/pcm", "rate": 24000}
