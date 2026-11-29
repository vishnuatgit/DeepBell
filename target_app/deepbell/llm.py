"""The LLM clients (through LangChain): provider choice, API keys, lazy loading, AI reports.

Two providers are supported: Groq (ChatGroq) and Google Gemini (ChatGoogleGenerativeAI). The
provider is `DEEPBELL_LLM_PROVIDER` (groq or gemini) if set. Otherwise it is Groq when
`GROQ_API_KEY` is set, Gemini when a Gemini key is set (`GOOGLE_API_KEY`, or the key entered in
Settings on a local run), and none (template reports) when neither is.

A third provider, a local model served by Ollama, is opt-in only: it is used just when
`DEEPBELL_LLM_PROVIDER=ollama` is set, never by auto-detection, and never in the public demo.
"""

import os

from . import config, eventlog, reports, runtime

PROVIDERS = ("groq", "gemini", "ollama")
PROVIDER_NAMES = {"groq": "Groq", "gemini": "Gemini", "ollama": "Ollama"}
OLLAMA_KEY = "local"  # Ollama needs no key; this non-empty stand-in marks it as configured
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_MODEL = "qwen2.5:3b"
DEFAULT_OLLAMA_TIMEOUT_SEC = 300  # a small model on a CPU can need minutes for one report
DEFAULT_GROQ_MODEL = "llama-3.3-70b-versatile"
DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"


def gemini_key() -> str:
    if runtime.api_key and not config.PUBLIC_DEMO:
        return runtime.api_key
    return os.getenv("GOOGLE_API_KEY", "").strip()


def groq_key() -> str:
    return os.getenv("GROQ_API_KEY", "").strip()


def get_provider() -> str:
    """ "groq", "gemini" or "" (no key for the chosen provider: reports use the template)."""
    chosen = os.getenv("DEEPBELL_LLM_PROVIDER", "").strip().lower()
    if chosen == "ollama":
        return "" if config.PUBLIC_DEMO else "ollama"
    if chosen == "groq":
        return "groq" if groq_key() else ""
    if chosen == "gemini":
        return "gemini" if gemini_key() else ""
    if groq_key():
        return "groq"
    return "gemini" if gemini_key() else ""


def get_api_key() -> str:
    """The key of the provider in use ("" if none)."""
    provider = get_provider()
    if provider == "ollama":
        return OLLAMA_KEY
    return {"groq": groq_key, "gemini": gemini_key}.get(provider, lambda: "")()


def get_model(provider: str | None = None) -> str:
    provider = get_provider() if provider is None else provider
    if provider == "groq":
        return os.getenv("DEEPBELL_GROQ_MODEL", "").strip() or DEFAULT_GROQ_MODEL
    if provider == "ollama":
        return os.getenv("DEEPBELL_OLLAMA_MODEL", "").strip() or DEFAULT_OLLAMA_MODEL
    if provider == "gemini":
        return os.getenv("GEMINI_MODEL", "").strip() or DEFAULT_GEMINI_MODEL
    return ""


def describe() -> str:
    """ "Groq llama-3.3-70b-versatile", "Gemini gemini-2.5-flash" or "template"."""
    provider = get_provider()
    return f"{PROVIDER_NAMES[provider]} {get_model(provider)}" if provider else "template"


def load_llm(relearn: bool) -> None:
    """Import the LangChain client of the provider in use before the first AI report.

    The import grows the process by about 30 MB, which the watchdog would otherwise report as a
    memory leak, so after a late import the detector re-learns its baseline.
    """
    if runtime.llm_loaded:
        return
    try:
        import langchain_core.prompts  # noqa: F401

        provider = get_provider()
        if provider == "groq":
            import langchain_groq  # noqa: F401
        elif provider == "ollama":
            import langchain_ollama  # noqa: F401
        else:
            import langchain_google_genai  # noqa: F401
    except Exception as e:
        config.logger.error(f"Could not load the LLM client: {e}")
        return
    runtime.llm_loaded = True
    if relearn:
        with runtime.lock:
            runtime.detector.reset()
        eventlog.log_event(
            "info", "LLM client loaded; the watchdog is re-learning its memory baseline."
        )


def generate_ai_report(
    api_key: str, rows: list[dict], incident: str = "", context: str = ""
) -> str:
    """Ask the provider in use (Groq, Gemini or a local Ollama model, through LangChain) for an RCA report.

    Imported lazily. Both providers get the same prompt and a low temperature.
    """
    from langchain_core.prompts import PromptTemplate

    provider = get_provider() or "gemini"
    if provider == "groq":
        from langchain_groq import ChatGroq

        llm = ChatGroq(model=get_model("groq"), temperature=0.2, api_key=api_key)
    elif provider == "ollama":
        from langchain_ollama import ChatOllama

        llm = ChatOllama(
            model=get_model("ollama"),
            temperature=0.2,
            base_url=os.getenv("OLLAMA_BASE_URL", "").strip() or DEFAULT_OLLAMA_URL,
            client_kwargs={
                "timeout": float(
                    os.getenv("DEEPBELL_OLLAMA_TIMEOUT_SEC", "") or DEFAULT_OLLAMA_TIMEOUT_SEC
                )
            },
        )
    else:
        from langchain_google_genai import ChatGoogleGenerativeAI

        llm = ChatGoogleGenerativeAI(
            model=get_model("gemini"), temperature=0.2, google_api_key=api_key
        )
    prompt_template = """
You are an expert Site Reliability Engineer (SRE).
The system watchdog has detected an anomaly or database incident.
Incident type reported by the watchdog: {incident}

Here is the telemetry data (timestamps in UTC) from the last few minutes before the incident:
{telemetry_data}

What DeepBell recorded about this incident (its detail, timeline and the likely cause from
its correlation rules):
{context}

Use only the data above. Do not invent events, numbers or causes. If the data does not
support a cause, say so. If you disagree with the likely cause above, explain why from the data.

Write a Root Cause Analysis (RCA) report in Markdown with:
1. Executive Summary
2. Timeline of Anomaly (when values started deviating)
3. Suspected Root Cause (CPU lockup, memory leak or database corruption, based on the data)
4. Recommended Preventative Actions
5. Confidence (high, medium or low) in one line, naming the evidence it rests on
"""
    prompt = PromptTemplate(
        input_variables=["telemetry_data", "incident", "context"], template=prompt_template
    )
    response = (prompt | llm).invoke(
        {
            "telemetry_data": reports.telemetry_table(rows),
            "incident": incident or "manual request",
            "context": context or "Nothing recorded beyond the telemetry.",
        }
    )
    content = response.content
    if isinstance(content, list):
        content = "".join(c if isinstance(c, str) else c.get("text", "") for c in content)
    return content
