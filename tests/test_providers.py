"""The Claude API provider's request and response handling, without the network.

The fake client below records each request and answers with canned content
blocks, which is enough to pin down what the provider sends and how it reads
the reply. The shared chunk/split/retry logic is exercised through it too.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from lingua_calc.nlp import AnthropicClaudeProvider, BedrockClaudeProvider, make_provider
from lingua_calc.nlp.claude import _is_greek, split_in_half
from lingua_calc.pipeline import analyze_docx_files
from lingua_calc.store import TokenStore

from .conftest import make_docx

TOKENS = [{"type": "noun", "lemma": "λόγος", "form": "λόγος", "parse": "nom. sg. masc."}]


def block(type_, **fields):
    return SimpleNamespace(type=type_, **fields)


class FakeResponse(SimpleNamespace):
    def to_dict(self):
        return {"stop_reason": self.stop_reason, "model": self.model}


class FakeClient:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests: list[dict] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **params):
        self.requests.append(params)
        reply = self.responses.pop(0) if self.responses else echo
        if isinstance(reply, Exception):
            raise reply
        return reply(params) if callable(reply) else reply


def reply(content, stop_reason="end_turn", stop_details=None, model="claude-sonnet-5-5"):
    return FakeResponse(
        content=content, stop_reason=stop_reason, stop_details=stop_details,
        model=model, _request_id="req_test",
    )


def text_reply(tokens=TOKENS, **kw):
    return reply([block("text", text=json.dumps(tokens, ensure_ascii=False))], **kw)


def echo(params):
    """A complete answer: one token per Greek word of the chunk the request carries."""
    chunk = params["messages"][0]["content"].split("Greek text:\n", 1)[1]
    words = [w.strip(".,·;") for w in chunk.split() if any(_is_greek(ch) for ch in w)]
    return text_reply([{"type": "noun", "lemma": w, "form": w, "parse": "nom. sg. masc."} for w in words])


@pytest.fixture
def direct(settings, tmp_path, monkeypatch):
    # Keep the payload log out of the repo's logs/ folder.
    monkeypatch.setattr("lingua_calc.nlp.claude.LOGS_DIR", tmp_path)
    # Explicit values: the `settings` fixture reads the developer's own .env.
    return settings.model_copy(update={
        "provider": "anthropic", "anthropic_model": "claude-sonnet-5-5", "anthropic_effort": "medium",
    })


def test_make_provider_follows_the_setting(direct, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    assert isinstance(make_provider(direct), AnthropicClaudeProvider)
    assert isinstance(make_provider(direct.model_copy(update={"provider": "bedrock"})), BedrockClaudeProvider)


def test_request_shape(direct):
    client = FakeClient(text_reply())
    AnthropicClaudeProvider(direct, client=client).analyze_chapter("λόγος", "Ch 1")

    sent = client.requests[0]
    assert sent["model"] == "claude-sonnet-5-5"
    # Thinking shares this budget with the JSON, so it is above Bedrock's 16000.
    assert sent["max_tokens"] == 32000
    assert sent["output_config"] == {"effort": "medium"}
    assert sent["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in sent["betas"]
    # API version 2026-10-21 rejects sampling parameters on every model.
    assert not {"temperature", "top_p", "top_k"} & sent.keys()
    assert "λόγος" in sent["messages"][0]["content"]


def test_empty_effort_sends_no_output_config(direct):
    client = FakeClient(text_reply())
    no_effort = direct.model_copy(update={"anthropic_effort": ""})
    AnthropicClaudeProvider(no_effort, client=client).analyze_chapter("λόγος", "Ch 1")

    assert "output_config" not in client.requests[0]


def test_thinking_blocks_are_ignored(direct):
    client = FakeClient(reply([
        block("thinking", thinking="[not json"),
        block("text", text=json.dumps(TOKENS, ensure_ascii=False)),
    ]))
    tokens = AnthropicClaudeProvider(direct, client=client).analyze_chapter("λόγος", "Ch 1")

    assert [t.lemma for t in tokens] == ["λόγος"]


def test_max_tokens_resplits_the_chunk(direct):
    """The shared re-split depends on the provider reporting this exact stop reason."""
    text = "λόγος. " * 300  # > 1000 chars, so the sub-split has somewhere to cut
    client = FakeClient(reply([block("text", text="[")], stop_reason="max_tokens"))  # then echo
    direct = direct.model_copy(update={"max_chunk_chars": 5000})

    tokens = AnthropicClaudeProvider(direct, client=client).analyze_chapter(text, "Ch 1")

    assert len(client.requests) == 3
    assert len(tokens) == 300


def test_a_short_answer_is_re_asked_in_halves(direct):
    """A closed JSON array with a normal stop reason can still be incomplete —
    Sonnet 5.5 at low effort returned 35 tokens for ~180 words. Keeping it
    would silently drop most of the chunk from every count."""
    words = [f"λόγος{i}" for i in range(60)]
    client = FakeClient(text_reply(TOKENS * 10))  # 10 tokens for 60 words, then echo

    tokens = AnthropicClaudeProvider(direct, client=client).analyze_chapter(" ".join(words), "Ch 1")

    assert len(client.requests) == 3
    assert [t.form for t in tokens] == words  # every word, in order, none broken by the cut


def test_a_complete_answer_is_kept_as_is(direct):
    client = FakeClient()  # echo only
    text = " ".join(f"λόγος{i}" for i in range(60))

    AnthropicClaudeProvider(direct, client=client).analyze_chapter(text, "Ch 1")

    assert len(client.requests) == 1


def test_refusal_is_reported_not_parsed(direct):
    client = FakeClient(reply([], stop_reason="refusal", stop_details=SimpleNamespace(category="cyber")))

    with pytest.raises(RuntimeError, match="declined.*cyber"):
        AnthropicClaudeProvider(direct, client=client).analyze_chapter("λόγος", "Ch 1")


def test_missing_credentials_get_a_readable_message(direct):
    error = TypeError("Could not resolve authentication method. Expected one of api_key ...")
    client = FakeClient(error)

    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        AnthropicClaudeProvider(direct, client=client).analyze_chapter("λόγος", "Ch 1")


GREEK_60 = [f"λόγος{i}" for i in range(60)]


def test_glosses_do_not_make_a_complete_answer_look_short(direct):
    """English and references are correctly skipped by the model; only Greek
    words may count toward the expected token total."""
    text = " ".join(w for g in GREEK_60 for w in (g, "word" if int(g[5:]) % 3 else "§3b"))
    client = FakeClient()  # echo: Greek only

    AnthropicClaudeProvider(direct, client=client).analyze_chapter(text, "Ch 1")

    assert len(client.requests) == 1


def test_a_short_answer_is_re_asked_only_once(direct):
    """Halves that do no better mean the text really is like that: keep the
    original rather than re-splitting down to depth 4 (up to 31 calls)."""
    two = text_reply(TOKENS * 2)
    client = FakeClient(text_reply(TOKENS * 10), two, two)

    tokens = AnthropicClaudeProvider(direct, client=client).analyze_chapter(" ".join(GREEK_60), "Ch 1")

    assert len(client.requests) == 3
    assert len(tokens) == 10


@pytest.mark.parametrize("text, expected", [
    ("λόγος", ["λόγος"]),            # one word: never cut through it
    ("λόγος ", ["λόγος"]),           # trailing space: no empty half
    ("ἐν  ἀρχῇ", ["ἐν", "ἀρχῇ"]),   # double space
    ("ἐν\nἀρχῇ", ["ἐν", "ἀρχῇ"]),    # a line break counts as a place to cut
    ("   ", []),
])
def test_split_in_half_never_returns_an_empty_piece(text, expected):
    assert split_in_half(text) == expected


def test_a_placeholder_key_is_not_sent(direct, monkeypatch):
    """Sent as a key it would override an `ant auth login` sign-in and fail."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    placeholder = direct.model_copy(update={"anthropic_api_key": "PASTE_CLAUDE_API_KEY_HERE"})

    assert AnthropicClaudeProvider(placeholder)._client.api_key is None


def test_an_inherited_base_url_is_ignored(direct, monkeypatch):
    """ANTHROPIC_BASE_URL belongs to whatever tool set it; following it would
    send the key and the text to that endpoint."""
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://proxy.invalid")

    provider = AnthropicClaudeProvider(direct.model_copy(update={"anthropic_api_key": "sk-ant-test"}))

    assert str(provider._client.base_url).startswith("https://api.anthropic.com")


def test_a_run_records_the_models_that_actually_answered(direct):
    """A refusal fallback answers with another model; the run must say so."""
    client = FakeClient(
        reply([block("text", text=json.dumps(TOKENS, ensure_ascii=False))], model="claude-opus-4-8"),
        text_reply(),
    )
    provider = AnthropicClaudeProvider(direct, client=client)
    docx = make_docx([("Chapter 1", "λόγος"), ("Chapter 2", "λόγος")])

    report = analyze_docx_files([("a.docx", docx)], provider=provider, settings=direct)

    stored = TokenStore(direct.db_path).get_run(report.run_id).model_id
    assert stored == "claude-opus-4-8 + claude-sonnet-5-5"


def test_bedrock_installs_start_without_the_anthropic_package():
    """`anthropic` is only imported for LINGUA_PROVIDER=anthropic."""
    import subprocess
    import sys

    probe = "import sys, lingua_calc.pipeline, lingua_calc.app; print('anthropic' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"
