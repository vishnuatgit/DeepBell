"""LLM provider choice (Groq or Gemini), shared public-demo caps and report attribution.

No network: ChatGroq is replaced by a stub, and generate_ai_report is stubbed where only the
caller matters.
"""

import sys
import types

import pytest
import report_eval as ev

from deepbell import config, db, llm, rca, reports, runtime


@pytest.fixture
def keys(monkeypatch):
    """Set the provider environment in one call: keys(groq="g", gemini="x", provider="groq")."""

    def apply(groq="", gemini="", provider="", groq_model="", public=False):
        monkeypatch.setenv("GROQ_API_KEY", groq)
        monkeypatch.setenv("GOOGLE_API_KEY", gemini)
        monkeypatch.setenv("DEEPBELL_LLM_PROVIDER", provider)
        monkeypatch.setenv("DEEPBELL_GROQ_MODEL", groq_model)
        monkeypatch.setattr(config, "PUBLIC_DEMO", public)

    return apply


def test_no_keys_means_no_provider(keys):
    keys()
    assert llm.get_provider() == ""
    assert llm.get_api_key() == ""
    assert llm.describe() == "template"


def test_groq_key_alone_selects_groq(keys):
    keys(groq="g-key")
    assert llm.get_provider() == "groq"
    assert llm.get_api_key() == "g-key"
    assert llm.describe() == "Groq llama-3.3-70b-versatile"


def test_gemini_key_alone_selects_gemini(keys):
    keys(gemini="x-key")
    assert llm.get_provider() == "gemini"
    assert llm.get_api_key() == "x-key"
    assert llm.describe() == "Gemini gemini-2.5-flash"


def test_runtime_key_selects_gemini_locally_but_not_in_the_public_demo(keys, monkeypatch):
    keys()
    monkeypatch.setattr(runtime, "api_key", "typed-key")
    assert llm.get_provider() == "gemini"
    keys(public=True)
    assert llm.get_provider() == ""


def test_groq_wins_when_both_keys_are_set(keys):
    keys(groq="g-key", gemini="x-key")
    assert llm.get_provider() == "groq"


def test_env_var_overrides_the_auto_choice(keys):
    keys(groq="g-key", gemini="x-key", provider="gemini")
    assert (llm.get_provider(), llm.get_api_key()) == ("gemini", "x-key")
    keys(groq="g-key", gemini="x-key", provider="GROQ")
    assert (llm.get_provider(), llm.get_api_key()) == ("groq", "g-key")


def test_chosen_provider_without_its_key_means_template(keys):
    keys(gemini="x-key", provider="groq")
    assert llm.get_provider() == ""
    keys(groq="g-key", provider="gemini")
    assert llm.get_provider() == ""


def test_unknown_provider_value_falls_back_to_auto(keys):
    keys(groq="g-key", provider="openai")
    assert llm.get_provider() == "groq"


def test_groq_model_can_be_changed(keys):
    keys(groq="g-key", groq_model="llama-3.1-8b-instant")
    assert llm.get_model() == "llama-3.1-8b-instant"
    assert llm.describe() == "Groq llama-3.1-8b-instant"


def install_fake_groq(monkeypatch, reply="# AI report\n\nbody"):
    seen = {}

    class FakeChatGroq:
        def __init__(self, **kwargs):
            seen.update(kwargs)

        def __call__(self, prompt_value, *args, **kwargs):
            seen["prompt"] = prompt_value.to_string()
            return types.SimpleNamespace(content=reply)

    module = types.ModuleType("langchain_groq")
    module.ChatGroq = FakeChatGroq
    monkeypatch.setitem(sys.modules, "langchain_groq", module)
    return seen


def test_generate_ai_report_uses_chatgroq_with_low_temperature(keys, monkeypatch):
    keys(groq="g-key", groq_model="some-model")
    seen = install_fake_groq(monkeypatch, "# From Groq\n\nbody")
    rows = [{"timestamp": "2026-11-20T12:00:00Z", "cpu": 5.0, "ram": 130.0, "status": "Normal"}]
    text = llm.generate_ai_report("g-key", rows, "Memory leak", "ctx")
    assert text == "# From Groq\n\nbody"
    assert seen["model"] == "some-model"
    assert seen["api_key"] == "g-key"
    assert seen["temperature"] == 0.2
    assert "Memory leak" in seen["prompt"] and "ctx" in seen["prompt"]


def test_report_names_the_groq_model(keys, monkeypatch, client):
    keys(groq="g-key")
    monkeypatch.setattr(llm, "generate_ai_report", lambda *a: "# AI report\n\nbody")
    with open(rca.generate_rca_report_task(), encoding="utf-8") as f:
        text = f.read()
    assert "**Generator:** Groq (AI-written), model `llama-3.3-70b-versatile`" in text
    assert reports.report_source(text) == "groq"


def test_gemini_report_keeps_its_label(keys, monkeypatch, client):
    keys(gemini="x-key")
    monkeypatch.setattr(llm, "generate_ai_report", lambda *a: "# AI report\n\nbody")
    with open(rca.generate_rca_report_task(), encoding="utf-8") as f:
        text = f.read()
    assert "**Generator:** Gemini (AI-written), model `gemini-2.5-flash`" in text
    assert reports.report_source(text) == "gemini"


def test_label_without_a_model_is_unchanged():
    text = reports.label_ai_report("# AI report", "")
    assert text.startswith("> **Generator:** Gemini (AI-written). Check")


def add_row():
    conn = db.get_metrics_db()
    conn.execute(
        "INSERT INTO metrics (pid, cpu_percent, memory_mb, anomaly_status) VALUES (1, 1.0, 90.0, 'Normal')"
    )
    conn.commit()
    conn.close()


def test_public_demo_cap_is_shared_across_providers(keys, monkeypatch, client):
    keys(groq="g-key", gemini="x-key", public=True)
    calls = []

    def fake(key, rows, incident="", context=""):
        calls.append(key)
        return "# AI report\n\nbody"

    monkeypatch.setattr(llm, "generate_ai_report", fake)
    monkeypatch.setattr(config, "AI_MIN_INTERVAL_SEC", 0)
    monkeypatch.setattr(config, "AI_REPORTS_PER_DAY", 2)
    add_row()

    def write():
        with open(rca.generate_rca_report_task(), encoding="utf-8") as f:
            return reports.report_source(f.read())

    assert write() == "groq"
    monkeypatch.setenv("DEEPBELL_LLM_PROVIDER", "gemini")  # switching provider does not reset it
    assert write() == "gemini"
    assert write() == "template"
    assert calls == ["g-key", "x-key"]


def test_public_demo_interval_applies_to_groq(keys, monkeypatch, client):
    keys(groq="g-key", public=True)
    monkeypatch.setattr(llm, "generate_ai_report", lambda *a: "# AI report\n\nbody")
    monkeypatch.setattr(config, "AI_MIN_INTERVAL_SEC", 3600)
    add_row()
    first = rca.generate_rca_report_task()
    second = rca.generate_rca_report_task()
    sources = []
    for path in (first, second):
        with open(path, encoding="utf-8") as f:
            sources.append(reports.report_source(f.read()))
    assert sources == ["groq", "template"]


@pytest.mark.parametrize("flag", ["--llm", "--gemini"])
def test_report_eval_llm_without_a_key_exits_2(keys, capsys, flag):
    keys()
    assert ev.main([flag, "2"]) == 2
    assert "No LLM key is configured" in capsys.readouterr().err


def test_report_eval_llm_prints_provider_table_and_failures(keys, monkeypatch, capsys):
    keys(groq="g-key")
    monkeypatch.setattr(llm, "generate_ai_report", lambda *a: "# AI report\n\nCPU hit 99.9%.")
    assert ev.main(["--llm", "3"]) == 0
    out = capsys.readouterr().out
    assert "Provider: Groq; model: llama-3.3-70b-versatile" in out
    assert "| sections |" in out
    assert "Failures:" in out and "sections: missing" in out
    assert "g-key" not in out


def test_ollama_is_opt_in_only(keys):
    keys()
    assert llm.get_provider() == ""  # nothing set: not auto-selected
    keys(groq="g-key", gemini="x-key")
    assert llm.get_provider() == "groq"
    keys(provider="ollama")
    assert llm.get_provider() == "ollama"
    assert llm.get_api_key() == "local"
    assert llm.describe() == "Ollama qwen2.5:3b"
    keys(groq="g-key", provider="ollama")
    assert llm.get_provider() == "ollama"


def test_ollama_model_can_be_changed(keys, monkeypatch):
    keys(provider="ollama")
    monkeypatch.setenv("DEEPBELL_OLLAMA_MODEL", "llama3.2:3b")
    assert llm.get_model() == "llama3.2:3b"


def test_ollama_is_disabled_in_the_public_demo(keys):
    keys(provider="ollama", public=True)
    assert llm.get_provider() == ""
    assert llm.get_api_key() == ""
    assert llm.describe() == "template"


def install_fake_ollama(monkeypatch, reply="# AI report\n\nbody"):
    seen = {}

    class FakeChatOllama:
        def __init__(self, **kwargs):
            seen.update(kwargs)

        def __call__(self, prompt_value, *args, **kwargs):
            seen["prompt"] = prompt_value.to_string()
            return types.SimpleNamespace(content=reply)

    module = types.ModuleType("langchain_ollama")
    module.ChatOllama = FakeChatOllama
    monkeypatch.setitem(sys.modules, "langchain_ollama", module)
    return seen


def test_generate_ai_report_uses_chatollama(keys, monkeypatch):
    keys(provider="ollama")
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://example.invalid:1234")
    monkeypatch.setenv("DEEPBELL_OLLAMA_TIMEOUT_SEC", "42")
    seen = install_fake_ollama(monkeypatch)
    rows = [{"timestamp": "2026-11-20T12:00:00Z", "cpu": 5.0, "ram": 130.0, "status": "Normal"}]
    assert llm.generate_ai_report("local", rows, "Memory leak", "ctx").startswith("# AI report")
    assert seen["model"] == "qwen2.5:3b"
    assert seen["temperature"] == 0.2
    assert seen["base_url"] == "http://example.invalid:1234"
    assert seen["client_kwargs"] == {"timeout": 42.0}
    assert "Memory leak" in seen["prompt"]


def test_report_names_the_ollama_model(keys, monkeypatch, client):
    keys(provider="ollama")
    monkeypatch.setattr(llm, "generate_ai_report", lambda *a: "# AI report\n\nbody")
    with open(rca.generate_rca_report_task(), encoding="utf-8") as f:
        text = f.read()
    assert "**Generator:** Ollama (local, AI-written), model `qwen2.5:3b`" in text
    assert reports.report_source(text) == "ollama"


def test_report_eval_llm_uses_ollama_when_selected(keys, monkeypatch, capsys):
    keys(provider="ollama")
    monkeypatch.setattr(llm, "generate_ai_report", lambda *a: "# AI report\n\nCPU hit 99.9%.")
    assert ev.main(["--llm", "3"]) == 0
    out = capsys.readouterr().out
    assert "Provider: Ollama; model: qwen2.5:3b" in out
    assert "s per report" in out
