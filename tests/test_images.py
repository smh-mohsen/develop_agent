"""Image input: validation, content parts, history, compaction, vision."""

import base64
import copy
import json
import os
from types import SimpleNamespace

import pytest

from devagent import agent, images
from devagent.context import compact as compact_mod
from devagent.context.budget import count_messages
from devagent.webui import AgentSession

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
GIF = b"GIF89a" + b"\x00" * 64
WEBP = b"RIFF" + b"\x40\x00\x00\x00" + b"WEBP" + b"\x00" * 64


def data_url(mime, data):
    return f"data:{mime};base64," + base64.b64encode(data).decode()


class FakeCompletions:
    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(copy.deepcopy(kwargs))
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        message = SimpleNamespace(content=item, tool_calls=None)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=message, finish_reason="stop")],
            usage=SimpleNamespace(prompt_tokens=100, completion_tokens=10,
                                  total_tokens=110))


class FakeClient:
    def __init__(self, script):
        self.completions = FakeCompletions(script)
        self.chat = SimpleNamespace(completions=self.completions)


# ----------------------------------------------------------------------
# validation
# ----------------------------------------------------------------------

def test_validate_image_accepts_all_types():
    for mime, data in [("image/png", PNG), ("image/jpeg", JPEG),
                       ("image/gif", GIF), ("image/webp", WEBP)]:
        img = images.validate_image("shot.png", data_url(mime, data))
        assert img["mime"] == mime and img["size"] == len(data)


def test_validate_image_rejects_mismatch_and_bad_types():
    with pytest.raises(ValueError):
        images.validate_image("x.png", data_url("image/png", b"not a png"))
    with pytest.raises(ValueError):
        images.validate_image("x.bmp", data_url("image/bmp", PNG))
    with pytest.raises(ValueError):
        images.validate_image("x.png", "data:image/png;base64,!!!")
    with pytest.raises(ValueError):
        images.validate_image("x.png", "https://example.com/x.png")


def test_validate_images_caps():
    one = {"name": "a.png", "data_url": data_url("image/png", PNG)}
    assert len(images.validate_images([one] * images.MAX_IMAGES)) == 4
    with pytest.raises(ValueError):
        images.validate_images([one] * (images.MAX_IMAGES + 1))
    big = b"\x89PNG\r\n\x1a\n" + b"\x00" * (images.MAX_IMAGE_BYTES + 1)
    with pytest.raises(ValueError):
        images.validate_image("big.png", data_url("image/png", big))


def test_load_image_file(tmp_path):
    path = tmp_path / "shot.jpg"
    path.write_bytes(JPEG)
    img = images.load_image_file(str(path))
    assert img["mime"] == "image/jpeg" and img["name"] == "shot.jpg"
    bad = tmp_path / "fake.png"
    bad.write_bytes(b"hello")
    with pytest.raises(ValueError):
        images.load_image_file(str(bad))
    with pytest.raises(ValueError):
        images.load_image_file(str(tmp_path / "x.txt"))


# ----------------------------------------------------------------------
# content parts + agent loop
# ----------------------------------------------------------------------

def test_agent_sends_multimodal_parts(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    fake = FakeClient(["I see a screenshot."])
    monkeypatch.setattr(agent, "client", fake)
    img = images.validate_image("shot.png", data_url("image/png", PNG))
    messages = [{"role": "system", "content": "sys"},
                {"role": "user",
                 "content": images.content_parts("what is this?", [img])}]
    answer = agent.run_agent(messages, lambda *a: "yes")
    assert answer == "I see a screenshot."
    sent = fake.completions.calls[0]["messages"][1]["content"]
    assert sent[0] == {"type": "text", "text": "what is this?"}
    assert sent[1]["type"] == "image_url"
    assert sent[1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_vision_error_clear_and_message_kept(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    fake = FakeClient([
        RuntimeError("400: model does not support image input"),
        "text-only answer",
    ])
    monkeypatch.setattr(agent, "client", fake)
    img = images.validate_image("shot.png", data_url("image/png", PNG))
    messages = [{"role": "system", "content": "sys"},
                {"role": "user",
                 "content": images.content_parts("look at this", [img])}]
    with pytest.raises(agent.VisionNotSupported) as exc:
        agent.run_agent(messages, lambda *a: "yes")
    assert "does not support image input" in str(exc.value)
    # Message kept, payload stripped: next turn works text-only.
    assert not images.messages_have_images(messages)
    assert "look at this" in images.text_of(messages[1]["content"])
    messages.append({"role": "user", "content": "and now?"})
    assert agent.run_agent(messages, lambda *a: "yes") == "text-only answer"


def test_budget_estimate_ignores_base64_length():
    img = images.validate_image(
        "shot.png", data_url("image/png", PNG + b"\x00" * 300_000))
    messages = [{"role": "user",
                 "content": images.content_parts("hi", [img])}]
    # Fixed per-image estimate, not ~100k tokens of base64.
    assert count_messages(messages) < 5_000


# ----------------------------------------------------------------------
# history storage + compaction
# ----------------------------------------------------------------------

def test_stored_messages_caps_oversized_payloads():
    small = images.validate_image("a.png", data_url("image/png", PNG))
    big_data = PNG + b"\x00" * 600_000
    big = images.validate_image("b.png", data_url("image/png", big_data))
    messages = [
        {"role": "user", "content": images.content_parts("small", [small])},
        {"role": "user", "content": images.content_parts("big", [big])},
    ]
    stored = images.stored_messages(messages)
    assert images.message_has_images(stored[0])
    assert not images.message_has_images(stored[1])
    assert "omitted from stored history" in stored[1]["content"] \
        if isinstance(stored[1]["content"], str) else \
        "omitted" in images.text_of(stored[1]["content"])
    # Live list untouched, and stored form round-trips through JSON.
    assert images.message_has_images(messages[1])
    json.loads(json.dumps(stored))


def test_compaction_drops_image_payloads_with_note(monkeypatch):
    fake = FakeClient(["summary text"])
    monkeypatch.setattr(compact_mod, "client", fake)
    img = images.validate_image("shot.png", data_url("image/png", PNG))
    messages = [{"role": "system", "content": "sys"},
                {"role": "user",
                 "content": images.content_parts("see shot", [img])},
                {"role": "assistant", "content": "seen"}]
    for i in range(8):
        messages.append({"role": "user", "content": f"q{i}"})
        messages.append({"role": "assistant", "content": f"a{i}"})
    compacted = compact_mod.compact(messages, force=True)
    # Summarizer never saw the payload; boundary notes the drop.
    sent = fake.completions.calls[0]["messages"]
    assert not images.messages_have_images(sent)
    assert "omitted in compaction" in images.text_of(sent[0]["content"])
    assert "attached image(s) were dropped" in compacted[1]["content"]


# ----------------------------------------------------------------------
# web session
# ----------------------------------------------------------------------

def _wait_idle(session):
    import time
    for _ in range(200):
        if not session.busy:
            return
        time.sleep(0.02)
    raise AssertionError("session stayed busy")


def test_web_session_image_turn_and_history(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    fake = FakeClient(["nice screenshot"])
    monkeypatch.setattr(agent, "client", fake)
    state = tmp_path / "state"
    session = AgentSession(str(tmp_path), prefetch=False,
                           state_dir=str(state))
    session.start_turn("این چیست؟", attachments=[
        {"kind": "image", "name": "shot.png",
         "data_url": data_url("image/png", PNG)}])
    _wait_idle(session)
    sent = fake.completions.calls[0]["messages"][-1]["content"]
    assert sent[1]["type"] == "image_url"
    user_item = next(i for i in session.timeline if i["kind"] == "user")
    assert user_item["attachments"][0]["kind"] == "image"
    assert user_item["attachments"][0]["thumbnail"].startswith("data:image/png")
    # Persisted chat reloads with thumbnail + image part (small enough).
    session2 = AgentSession(str(tmp_path), prefetch=False,
                            state_dir=str(state))
    user_item2 = next(i for i in session2.timeline if i["kind"] == "user")
    assert user_item2["attachments"][0]["thumbnail"]
    assert images.messages_have_images(session2.messages)


def test_web_session_rejects_bad_image(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    session = AgentSession(str(tmp_path), prefetch=False,
                           state_dir=str(tmp_path / "state"))
    with pytest.raises(ValueError):
        session.start_turn("x", attachments=[
            {"kind": "image", "name": "evil.png",
             "data_url": data_url("image/png", b"MZ executable")}])
    assert not session.busy


def test_web_vision_error_shown_message_kept(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    fake = FakeClient([RuntimeError("image_url is not supported")] * 2)
    monkeypatch.setattr(agent, "client", fake)
    session = AgentSession(str(tmp_path), prefetch=False,
                           state_dir=str(tmp_path / "state"))
    session.start_turn("ببین", attachments=[
        {"kind": "image", "name": "shot.png",
         "data_url": data_url("image/png", PNG)}])
    _wait_idle(session)
    error_item = session.timeline[-1]
    assert "پشتیبانی نمی‌کند" in error_item["content"]
    user_item = next(i for i in session.timeline if i["kind"] == "user")
    assert user_item["content"] == "ببین"
    assert not images.messages_have_images(session.messages)


def test_composer_image_wiring_present():
    root = os.path.join(os.path.dirname(__file__), "..", "devagent", "web")
    js = open(os.path.join(root, "app.js"), encoding="utf-8").read()
    assert "prepareImage" in js and "attachment-thumb" in js
    assert '"paste"' in js and "clipboardData" in js
    assert "user-attachment-thumb" in js
