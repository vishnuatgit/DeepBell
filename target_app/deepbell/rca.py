"""Report generation in the background: an LLM (Groq or Gemini) when a key is set, the template otherwise."""

import os
import threading
import time

from . import (
    config,
    correlation,
    eventlog,
    incident_store,
    llm,
    metrics,
    reports,
    runtime,
    timeutil,
)


def claim_ai_report() -> str | None:
    """Reserve one AI report (any provider: the budget is shared). Returns None if it may go ahead, else why it may not.

    Only the public demo is limited: its key is shared by every visitor. A local run uses the
    owner's own key and is not capped.
    """
    if not config.PUBLIC_DEMO:
        return None
    with runtime.lock:
        today = timeutil.utcnow().strftime("%Y-%m-%d")
        if runtime.ai_report_day != today:
            runtime.ai_report_day, runtime.ai_reports_today = today, 0
        if runtime.ai_reports_today >= config.AI_REPORTS_PER_DAY:
            return (
                f"This public demo's limit of {config.AI_REPORTS_PER_DAY} AI-written reports a "
                "day was reached, so this one is a template report. The limit resets at "
                "00:00 UTC."
            )
        last = runtime.last_ai_report_at
        if last is not None and time.monotonic() - last < config.AI_MIN_INTERVAL_SEC:
            return (
                f"AI reports are limited to one every {config.AI_MIN_INTERVAL_SEC} s on this "
                "shared demo, so this one is a template report."
            )
        runtime.ai_reports_today += 1
        runtime.last_ai_report_at = time.monotonic()
    return None


def trigger_auto_rca(incident: str = "") -> None:
    """Write a report in a background thread. Reports are serialised, never dropped."""
    with runtime.lock:
        runtime.reports_in_flight += 1
        # Capture the incident now: by the time a queued report runs, it may have closed.
        record = dict(runtime.open_incidents.get(incident) or {})

    def run():
        try:
            generate_rca_report_task(incident, record)
        finally:
            with runtime.lock:
                runtime.reports_in_flight -= 1

    threading.Thread(target=run, daemon=True).start()


def generate_rca_report_task(incident: str = "", record: dict | None = None) -> str:
    """Generate a report (AI if a key is set, template otherwise) and save it. Returns the path.

    `record` is the open incident the report is for (captured when it was triggered); the
    report is linked to it and listed on its timeline.
    """
    with runtime.report_lock:
        config.logger.info("Starting Root Cause Analysis...")
        try:
            rows = reports.fetch_recent_metrics(15)
            generated_at = timeutil.iso(timeutil.utcnow())
            label = config.INCIDENT_LABELS.get(incident, "")
            record = record or {}
            with runtime.lock:
                detail = record.get("detail") or runtime.open_incidents.get(incident, {}).get(
                    "detail", ""
                )
            incident_id = record.get("id")
            stored = incident_store.get_incident(incident_id) if incident_id else None
            api_key = llm.get_api_key()
            provider = llm.get_provider()
            model = llm.get_model(provider)
            content = None
            note = ""
            if api_key:
                limit_note = claim_ai_report()
                if limit_note:
                    api_key, note = "", limit_note
            timeline = stored["timeline"] if stored else None
            likely = correlation.analyse(stored) if stored else None
            if api_key:
                try:
                    context = reports.incident_context(detail, timeline, likely)
                    content = llm.generate_ai_report(api_key, rows, label, context)
                    if content:
                        content = reports.label_ai_report(content, context, provider, model)
                except Exception as e:
                    config.logger.error(f"AI report failed, using template instead: {e}")
                    note = (
                        f"The AI report failed ({type(e).__name__}); this is the template fallback."
                    )
            source = llm.PROVIDER_NAMES.get(provider, "Gemini") if content else "template"
            if not content:
                content = reports.build_template_report(
                    rows, generated_at, note, label, detail, timeline, likely
                )
            report_path = reports.write_report(content)
            name = os.path.basename(report_path)
            metrics.REPORTS.labels(source).inc()
            incident_store.update_incident(
                incident_id, ("report", f"Report written ({source}): {name}"), report=name
            )
            eventlog.log_event("success", f"Incident report written ({source}): {name}")
            return report_path
        except Exception as e:
            config.logger.error(f"RCA generation error: {e}")
            return ""
