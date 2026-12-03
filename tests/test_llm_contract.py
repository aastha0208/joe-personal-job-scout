"""Contract test: our wrapper against the real Anthropic SDK, with a fake HTTP transport.
Catches SDK changes (e.g. a removed parameter) without an API key or network."""
import json

import pytest

anthropic = pytest.importorskip("anthropic")
httpx = pytest.importorskip("httpx2", reason="the Anthropic SDK's HTTP library")


def _reply(handler_store, payload):
    def handler(req):
        handler_store.update(json.loads(req.content))
        return httpx.Response(200, json={
            "id": "m1", "type": "message", "role": "assistant", "model": "claude-sonnet-5-5",
            "content": [{"type": "text", "text": json.dumps(payload)}],
            "stop_reason": "end_turn", "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}})
    return handler


def _llm(handler):
    from joe import llm as L

    x = L.AnthropicLLM.__new__(L.AnthropicLLM)
    x.client = anthropic.Anthropic(api_key="sk-ant-api03-test", http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    x.model, x.use_cache = "claude-sonnet-5-5", False
    return x


def test_structured_outputs_for_every_schema():
    """Uses output_config json_schema (not forced tool use, which current models reject), for each schema JOE sends."""
    from evals.judge import JudgeVerdict
    from joe.models import Assessment, PostingFacts
    from joe.tailor import Tailoring
    from tests.test_pipeline import ASSESS, FACTS

    cases = [(PostingFacts, FACTS), (Assessment, ASSESS),
             (Tailoring, {"title_used": "x", "changes": [], "coverage": [], "questions": []}),
             (JudgeVerdict, {"critique": "ok", "offending_text": [], "verdict": "PASS"})]
    for schema, payload in cases:
        sent = {}
        out = _llm(_reply(sent, payload)).structured("sys", "user", schema, "n")
        assert isinstance(out, schema)
        assert "tools" not in sent and "tool_choice" not in sent
        assert sent["output_config"]["format"]["type"] == "json_schema"
        sch = json.dumps(sent["output_config"]["format"]["schema"])
        assert '"minimum"' not in sch and '"maxItems"' not in sch  # unsupported constraints moved out by the SDK


@pytest.mark.parametrize("key", ["sk-ant-api03-" + "a" * 90, "sk-ant-usr-" + "b" * 400])
def test_key_and_workspace_headers(key, monkeypatch):
    from joe import secrets

    monkeypatch.setattr(secrets, "get_secret", lambda name: "wrkspc_01Test" if name == secrets.WORKSPACE_ID else None)
    headers = {}

    def handler(req):
        headers.update({k.lower(): v for k, v in req.headers.items()})
        return httpx.Response(200, json={"data": [], "has_more": False, "first_id": None, "last_id": None})

    client = anthropic.Anthropic(**secrets.client_kwargs(key), http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    client.models.list(limit=1)
    auth = headers.get("authorization") or headers.get("x-api-key")
    assert auth and key in auth and not ("authorization" in headers and "x-api-key" in headers)  # exactly one
    assert headers["anthropic-workspace-id"] == "wrkspc_01Test"


def test_cache_saves_non_ascii_answers(tmp_path, monkeypatch):
    """Regression: on Windows the cache file was written in cp1252, so an answer containing '→'
    crashed with UnicodeEncodeError and the (already paid-for) evaluation was lost."""
    import types

    from pydantic import BaseModel

    import joe.llm as llm_mod

    class Answer(BaseModel):
        text: str

    calls = []

    class FakeMessages:
        def parse(self, **kw):
            calls.append(kw)
            return types.SimpleNamespace(stop_reason="end_turn", parsed_output=Answer(text="Delivery → AI quality “fit” — ok"))

    monkeypatch.setattr(llm_mod, "CACHE_DIR", tmp_path)
    llm = object.__new__(llm_mod.AnthropicLLM)
    llm.client, llm.model, llm.use_cache = types.SimpleNamespace(messages=FakeMessages()), "m", True
    assert llm.structured("sys", "user", Answer, "assessment").text.startswith("Delivery →")
    saved = next(tmp_path.iterdir())
    assert "→" in saved.read_bytes().decode("utf-8")
    assert llm.structured("sys", "user", Answer, "assessment").text.startswith("Delivery →")  # read back from cache
    assert len(calls) == 1


def test_text_files_always_name_their_encoding():
    """Windows defaults to cp1252; every read_text/write_text/open in text mode must say encoding='utf-8'."""
    import re
    from pathlib import Path

    bad = []
    for f in [*Path("joe").rglob("*.py"), *Path("evals").rglob("*.py")]:
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"\.(read_text|write_text)\(|\bopen\(", line) and "encoding=" not in line \
                    and not re.search(r"['\"][rwa]b['\"]|ZipFile|Popen|webbrowser|urlopen", line):
                bad.append(f"{f}:{n}: {line.strip()}")
    assert bad == []


def _fake_llm(tmp_path, monkeypatch, calls):
    import types

    import joe.llm as llm_mod

    class FakeMessages:
        def parse(self, **kw):
            calls.append(kw)
            return types.SimpleNamespace(stop_reason="end_turn", parsed_output=kw["output_format"](text="ok →"))

    monkeypatch.setattr(llm_mod, "CACHE_DIR", tmp_path)
    llm = object.__new__(llm_mod.AnthropicLLM)
    llm.client, llm.model, llm.use_cache = types.SimpleNamespace(messages=FakeMessages()), "m", True
    return llm


def test_empty_cache_file_is_ignored_and_repaired(tmp_path, monkeypatch):
    """Regression: a crashed save left a 0-byte cache file, and every retry then failed with
    'EOF while parsing a value'. A broken cache file now counts as a miss."""
    from pydantic import BaseModel

    class Answer(BaseModel):
        text: str

    calls = []
    llm = _fake_llm(tmp_path, monkeypatch, calls)
    llm.structured("s", "u", Answer, "assessment")
    cached = next(tmp_path.glob("assessment-*.json"))
    cached.write_bytes(b"")  # what the crash left behind
    assert llm.structured("s", "u", Answer, "assessment").text == "ok →"
    assert len(calls) == 2 and cached.stat().st_size > 0
    assert not list(tmp_path.glob("*.tmp"))


def test_failed_cache_save_keeps_the_answer(tmp_path, monkeypatch):
    from pydantic import BaseModel

    import joe.llm as llm_mod

    class Answer(BaseModel):
        text: str

    def boom(*a, **kw):
        raise OSError("disk full")

    llm = _fake_llm(tmp_path, monkeypatch, [])
    monkeypatch.setattr(llm_mod.os, "replace", boom)
    assert llm.structured("s", "u", Answer, "assessment").text == "ok →"
    assert list(tmp_path.iterdir()) == []  # no half-written or temp file left behind


def test_no_hidden_control_characters_in_code():
    """A stray backspace (\x08) once replaced a regex word boundary and silently broke a filter."""
    from pathlib import Path
    bad = [f"{f}:{n}" for f in [*Path("joe").rglob("*.py"), *Path("joe").rglob("*.html"), *Path("evals").rglob("*.py")]
           for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1)
           if any(ord(c) < 32 and c != "\t" for c in line)]
    assert bad == []
