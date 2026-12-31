"""`lm.time_limit`: a late model answer is given up on, without retries."""

import socket
import threading
import time

import dspy
import pytest

from sopops_server.ai.lm import AIError, Models, time_limit


@pytest.fixture
def silent_model(monkeypatch):
    """A provider that accepts connections and never answers."""
    accepted = []
    with socket.create_server(("127.0.0.1", 0)) as server:
        def accept():
            while True:
                try:
                    accepted.append(server.accept()[0])
                except OSError:
                    return

        threading.Thread(target=accept, daemon=True).start()
        monkeypatch.setenv("OPENAI_API_KEY", "test")
        monkeypatch.setenv("SOPOPS_LLM_API_BASE", f"http://127.0.0.1:{server.getsockname()[1]}/v1")
        monkeypatch.setenv("SOPOPS_MODEL_FAST", "openai/test-model")
        yield accepted
        for conn in accepted:
            conn.close()


def test_a_silent_model_is_tried_once_and_given_up(silent_model):
    models = Models()
    started = time.monotonic()
    with pytest.raises(AIError), time_limit(1):
        models.predict("fast", dspy.Signature("question -> answer"), question="hi")
    assert time.monotonic() - started < 5
    assert len(silent_model) == 1
    assert models.client("fast").num_retries == 3  # other calls keep their own limits
    assert models.client("fast").kwargs["timeout"] > 1
