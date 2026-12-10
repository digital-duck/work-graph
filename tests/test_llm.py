"""The LLM seam: every backend is a dd-llm adapter; what workgraph adds is the names, the resolution order, and the stop-on-limit."""
import subprocess

import pytest

from workgraph import llm


class _Done:
    def __init__(self, rc=0, out=b"hello", err=b""):
        self.returncode, self.stdout, self.stderr = rc, out, err


def test_names_map_to_dd_llm_adapters():
    assert llm.adapter_name("cc_cli") == "claude_cli" and llm.adapter_name("claude-cli") == "claude_cli"
    assert llm.adapter_name("claude") == "anthropic" and llm.adapter_name("bedrock") == "bedrock"
    assert llm.resolve_backend("echo") == "echo"                       # any dd-llm name is accepted


def test_strips_billing_vars_and_uses_stdin(monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen.update(cmd=cmd, **kw)
        return _Done()

    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "CLAUDECODE", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "AWS_PROFILE"):
        monkeypatch.setenv(k, "x")
    monkeypatch.setenv("WORKGRAPH_CC_MODEL", "m1")
    monkeypatch.delenv("WORKGRAPH_MODEL", raising=False)
    monkeypatch.setattr(subprocess, "run", fake_run)
    assert llm.complete("the prompt", backend="cc_cli") == "hello"
    assert seen["input"] == b"the prompt" and "the prompt" not in seen["cmd"]                 # via stdin, not argv
    assert seen["cmd"][-2:] == ["--tools", ""] and seen["cmd"][seen["cmd"].index("--model") + 1] == "m1"
    assert not (llm.STRIP_VARS & set(seen["env"])) and seen["env"]["AWS_PROFILE"] == "x"      # subscription only; unrelated vars pass


def test_model_and_timeout_come_from_the_environment(monkeypatch):
    seen = {}
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: seen.update(cmd=cmd, **kw) or _Done())
    monkeypatch.delenv("WORKGRAPH_CC_MODEL", raising=False)
    monkeypatch.setenv("WORKGRAPH_MODEL", "m2")
    monkeypatch.setenv("WORKGRAPH_CC_TIMEOUT", "77")
    llm.complete("p", backend="cc_cli")
    assert seen["cmd"][seen["cmd"].index("--model") + 1] == "m2" and seen["timeout"] == 77


def test_allowed_tools_replaces_tools_off(monkeypatch):
    seen = {}
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: seen.update(cmd=cmd) or _Done())
    llm.complete("p", backend="cc_cli", allowed_tools=["WebSearch", "Read"])
    assert "--allowedTools" in seen["cmd"] and "WebSearch,Read" in seen["cmd"] and "--tools" not in seen["cmd"]


def test_limit_error_is_distinct_and_not_retried(monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: calls.append(1) or _Done(1, b"Session limit reached"))
    with pytest.raises(llm.BackendLimitError):
        llm.complete("p", backend="cc_cli")
    assert len(calls) == 1


def test_launch_errors_retry_but_timeouts_do_not(monkeypatch):
    import time
    monkeypatch.setattr(time, "sleep", lambda s: None)
    n = {"c": 0}

    def flaky(*a, **k):
        n["c"] += 1
        if n["c"] < 3:
            raise FileNotFoundError("claude")
        return _Done()

    monkeypatch.setattr(subprocess, "run", flaky)
    assert llm.complete("p", backend="cc_cli") == "hello" and n["c"] == 3                   # rode out the updater race

    def hang(*a, **k):
        n["c"] += 1
        raise subprocess.TimeoutExpired("claude", 1)

    n["c"] = 0
    monkeypatch.setattr(subprocess, "run", hang)
    with pytest.raises(RuntimeError, match="timed out"):
        llm.complete("p", backend="cc_cli")
    assert n["c"] == 1


def test_any_other_backend_goes_through_its_dd_llm_adapter():
    assert llm.complete("ping", backend="echo")                         # dd-llm's echo adapter answers without a model
    assert [c for c in llm.check_backend("echo")][0][1] is True


# ---- readiness checks (`check_backend`) and the login probe, with nothing from this machine -------------------------------------------------------

def _rows(rows):
    return {name: (ok, detail) for name, ok, detail in rows}


def test_the_bedrock_model_comes_from_the_environment_and_the_general_variable_wins(monkeypatch):
    from workgraph import llm
    for var in ("WORKGRAPH_MODEL", "GRAPHIFY_BEDROCK_MODEL"):
        monkeypatch.delenv(var, raising=False)
    assert llm._model("bedrock") == ""
    monkeypatch.setenv("GRAPHIFY_BEDROCK_MODEL", "old-name-model")
    assert llm._model("bedrock") == "old-name-model"
    monkeypatch.setenv("WORKGRAPH_MODEL", "chosen")
    assert llm._model("bedrock") == "chosen"


def test_cc_cli_without_claude_on_the_path_says_how_to_fix_it(monkeypatch):
    from workgraph import llm
    monkeypatch.setattr(llm.shutil, "which", lambda name: None)
    rows = _rows(llm.check_backend("cc_cli"))
    assert rows["`claude` on PATH"][0] is False and "install Claude Code" in rows["`claude` on PATH"][1]
    assert "subscription login" not in rows                      # no point probing a login without the program


def test_cc_cli_reports_the_login_it_finds(monkeypatch):
    from workgraph import llm
    monkeypatch.setattr(llm.shutil, "which", lambda name: "/bin/claude")
    monkeypatch.setattr(llm, "_claude_login", lambda: (True, "claude.ai / pro"))
    rows = _rows(llm.check_backend("cc_cli"))
    assert rows["`claude` on PATH"] == (True, "/bin/claude") and rows["subscription login"] == (True, "claude.ai / pro")
    assert rows["billing env vars stripped for the call"][0] is True


@pytest.mark.parametrize("status, ok, needle", [
    ({"loggedIn": True, "authMethod": "claude.ai", "subscriptionType": "max"}, True, "claude.ai / max"),
    ({"loggedIn": True, "authMethod": "api_key"}, False, "not a subscription login"),
    ({"loggedIn": False, "authMethod": "claude.ai"}, False, "not a subscription login"),
])
def test_the_login_probe_accepts_only_a_subscription_login(monkeypatch, status, ok, needle):
    import json
    import types
    from workgraph import llm
    import subprocess
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: types.SimpleNamespace(stdout=json.dumps(status)))
    got_ok, detail = llm._claude_login()
    assert got_ok is ok and needle in detail


@pytest.mark.parametrize("failure", [OSError("no such file"), "not json"])
def test_the_login_probe_says_so_when_it_cannot_read_the_status(monkeypatch, failure):
    import types
    import subprocess
    from workgraph import llm

    def run(*a, **k):
        if isinstance(failure, Exception):
            raise failure
        return types.SimpleNamespace(stdout=failure)
    monkeypatch.setattr(subprocess, "run", run)
    ok, detail = llm._claude_login()
    assert ok is False and "could not read `claude auth status`" in detail


def test_bedrock_checks_the_sdk_the_credentials_and_the_region(monkeypatch):
    import sys
    from workgraph import llm
    for var in ("AWS_PROFILE", "AWS_ACCESS_KEY_ID", "AWS_WEB_IDENTITY_TOKEN_FILE", "AWS_REGION", "AWS_DEFAULT_REGION"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setitem(sys.modules, "boto3", None)             # `import boto3` fails
    rows = _rows(llm.check_backend("bedrock"))
    assert rows["boto3 installed"][0] is False and "pip install boto3" in rows["boto3 installed"][1]
    assert rows["AWS credentials in env"][0] is False
    assert rows["AWS region"] == (False, "defaults to us-east-1")
    monkeypatch.setenv("AWS_PROFILE", "work")
    monkeypatch.setenv("AWS_REGION", "eu-west-1")
    rows = _rows(llm.check_backend("bedrock"))
    assert rows["AWS credentials in env"][0] is True and rows["AWS region"] == (True, "eu-west-1")


def test_any_other_backend_is_ready_when_its_adapter_can_be_built_and_says_why_when_not(monkeypatch):
    from workgraph import llm
    monkeypatch.setattr(llm, "get_adapter", lambda name: object())
    assert _rows(llm.check_backend("ollama"))["adapter `ollama` ready"][0] is True

    def boom(name):
        raise RuntimeError("OPENAI_API_KEY is not set " + "x" * 300)
    monkeypatch.setattr(llm, "get_adapter", boom)
    ok, detail = _rows(llm.check_backend("openai"))["adapter `openai` ready"]
    assert ok is False and detail.startswith("OPENAI_API_KEY is not set") and len(detail) <= 160
