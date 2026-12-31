from __future__ import annotations

from lingua_calc.__main__ import _check_credentials
from lingua_calc.config import Settings


def _settings(**kw) -> Settings:
    base = {"aws_access_key_id": None, "anthropic_api_key": None}
    return Settings(_env_file=None).model_copy(update=base | kw)


def test_bedrock_without_aws_keys_warns_about_aws(capsys):
    _check_credentials(_settings(provider="bedrock"))
    assert "AWS credentials" in capsys.readouterr().out


def test_claude_api_user_is_not_told_to_set_up_aws(capsys, monkeypatch):
    """Someone on the Claude API has no AWS keys; that is not a problem."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    _check_credentials(_settings(provider="anthropic"))
    out = capsys.readouterr().out
    assert "AWS" not in out
    assert "ANTHROPIC_API_KEY" in out


def test_claude_api_with_a_key_is_silent(capsys):
    _check_credentials(_settings(provider="anthropic", anthropic_api_key="sk-ant-x"))
    assert capsys.readouterr().out == ""
