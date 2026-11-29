"""Faithfulness checks for incident reports: does a report say only what the record supports?

The checker is deterministic and uses no model. Given an incident record (as the incident store
returns it), the telemetry rows the report was written from and the report's Markdown, it runs
these checks:

- sections:    the sections the report's writer promises are present (template: Summary, Likely
               cause, Recommended actions; LLM: the five sections its prompt asks for)
- incident:    the incident's type is named, and a "#id" reference, if any, is the right id
- fault:       when the timeline has an injected fault, the report mentions a fault
- times:       every timestamp and clock time stated is one of the record's times
- durations:   every duration stated (seconds or minutes) is the incident's time to detect or
               recover, the length of a timeline interval, or a duration the record itself states;
               "time to detect/recover" claims must equal the record's values
- metrics:     every value with a % or MB unit is a telemetry value, a min, mean or max of the
               telemetry, a spread between those, or a number the record itself states
- numbers:     every other number is supported by the record, or is a small count (see below)

Rules for "supported". A number is supported when it appears in the record (incident detail and
timeline text, telemetry rows), is derived from it (counts, min/mean/max, differences between
record times), or is a plain integer from 0 to 10 (counts such as "3 samples", list numbers). The
small-integer allowance is a judgement call: it keeps ordinary prose from failing, and it means an
invented "5 samples" would pass. Numbers are compared to the precision the report writes: "95.0"
matches within 0.05, "95" within 0.5. Clock times without a date ("12:00:04") match the time of
day of any record time. The "Evidence given to the AI" block of an LLM report is the record
itself and is not checked.

Run from the repository root (no key, no network):

    .venv/Scripts/python target_app/report_eval.py

With a Groq or Gemini key in the environment (never used in CI), generate N AI reports with the
configured provider and score them (the provider and model are printed, then the per-check table
and each failure):

    .venv/Scripts/python target_app/report_eval.py --llm 6
"""

import argparse
import json
import os
import random
import re
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import benchmark_detection as bench

from deepbell import config, correlation, incident_store, reports, timeutil
from deepbell.detection import Detector

CHECKS = ("sections", "incident", "fault", "times", "durations", "metrics", "numbers")
SMALL_INTEGER_MAX = 10
EVIDENCE_MARKER = "# Evidence given to the AI"

TEMPLATE_SECTIONS = {
    "summary": r"summary",
    "likely cause": r"likely cause|root cause",
    "recommended actions": r"recommended|preventative|actions",
}
GEMINI_SECTIONS = {
    "executive summary": r"summary",
    "timeline": r"timeline",
    "root cause": r"root cause|likely cause",
    "preventative actions": r"preventative|preventive|recommended|actions",
    "confidence": r"confidence",
}
INCIDENT_ALIASES = {
    "cpu_spike": ("cpu spike", "cpu lockup"),
    "memory_leak": ("memory leak",),
    "db_corruption": ("database corruption", "database error", "db corruption"),
}

ISO_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z?")
DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
CLOCK_RE = re.compile(r"(?<![\d:])(\d{2}):(\d{2})(?::(\d{2}))?(?![\d:])")
DURATION_RE = re.compile(
    r"(?<![\w.])(\d+(?:\.\d+)?)\s*(ms|seconds?|secs?|s|minutes?|mins?|min)\b", re.IGNORECASE
)
METRIC_RE = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*(%|MB)(?!\w)", re.IGNORECASE)
NUMBER_RE = re.compile(r"(?<![\w.#])(\d+(?:\.\d+)?)(?![\w])")
ID_RE = re.compile(r"#(\d+)")
HEADING_RE = re.compile(r"^#{1,6}\s*(?:\d+\.\s*)?(.*?)\s*$", re.MULTILINE)
LIST_NUMBER_RE = re.compile(r"^\s*(?:#{1,6}\s*)?\d+[.)]\s", re.MULTILINE)
UNIT_SECONDS = {"ms": 0.001, "s": 1, "sec": 1, "min": 60}


@dataclass
class Result:
    name: str
    passed: bool
    applicable: bool = True
    detail: str = ""


def decimals(text: str) -> int:
    return len(text.split(".")[1]) if "." in text else 0


def close_enough(value: float, written: str, supported) -> bool:
    """True if `value`, written with the precision of `written`, matches a supported value."""
    tolerance = 0.5 * 10 ** -decimals(written) + 1e-9
    return any(abs(value - s) <= tolerance for s in supported)


def numbers_in(text: str) -> list[float]:
    return [float(m) for m in re.findall(r"(?<![\w.])\d+(?:\.\d+)?", text)]


def record_times(incident: dict, rows: list[dict]) -> list[datetime]:
    """Every timestamp the record holds."""
    stamps = [incident.get(k) for k in ("started_at", "detected_at", "resolved_at")]
    stamps += [e["at"] for e in incident["timeline"]]
    stamps += [r["timestamp"] for r in rows]
    return sorted({t for t in map(timeutil.parse_utc, stamps) if t})


def record_text(incident: dict) -> str:
    """The prose the record states itself: the detail and the timeline events."""
    return " ".join([incident.get("detail") or ""] + [e["text"] for e in incident["timeline"]])


def _unit_key(unit: str) -> str:
    unit = unit.lower()
    if unit == "ms":
        return "ms"
    return "min" if unit.startswith("m") else "s"


def supported_durations(incident: dict, times: list[datetime]) -> list[float]:
    values = [incident.get("ttd_sec"), incident.get("ttr_sec")]
    values += [e.get("offset_sec") for e in incident["timeline"]]
    # Intervals between the incident's own times (not between telemetry samples, which would
    # make nearly every even number of seconds "supported").
    own = [incident.get(k) for k in ("started_at", "detected_at", "resolved_at")]
    own += [e["at"] for e in incident["timeline"]]
    own = [t for t in map(timeutil.parse_utc, own) if t]
    values += [abs((a - b).total_seconds()) for a in own for b in own]
    text = record_text(incident)
    for value, unit in DURATION_RE.findall(text):
        values.append(float(value) * UNIT_SECONDS[_unit_key(unit)])
    # Limits the template's own wording quotes (the correlation rules' windows).
    values += [config.FAULT_LINK_SEC, correlation.HIGH_CONFIDENCE_SEC]
    return [v for v in values if v is not None]


def supported_metrics(incident: dict, rows: list[dict]) -> list[float]:
    cpus, rams = [r["cpu"] for r in rows], [r["ram"] for r in rows]
    values = list(cpus) + list(rams) + numbers_in(record_text(incident))
    for series in (cpus, rams):
        if series:
            lo, hi = min(series), max(series)
            values += [lo, hi, sum(series) / len(series), hi - lo, hi - series[0]]
    return values


def supported_counts(incident: dict, rows: list[dict]) -> list[float]:
    flagged = sum(1 for r in rows if "Anomalous" in (r["status"] or ""))
    counts = [len(rows), flagged, len(incident["timeline"]), incident["id"]]
    counts += [config.OPEN_AFTER, config.CLOSE_AFTER, config.FAULT_LINK_SEC]
    counts += numbers_in(record_text(incident))
    counts += supported_metrics(incident, rows)
    return counts


def split_report(report: str) -> str:
    """The report body: without the evidence block and the Generated line."""
    body = report.split(EVIDENCE_MARKER)[0]
    return "\n".join(
        line for line in body.splitlines() if not line.lstrip("*").startswith("Generated:")
    )


def check_sections(body: str, source: str) -> Result:
    required = TEMPLATE_SECTIONS if source.startswith("template") else GEMINI_SECTIONS
    headings = [h.lower() for h in HEADING_RE.findall(body)]
    missing = [
        name
        for name, pattern in required.items()
        if not any(re.search(pattern, h) for h in headings)
    ]
    return Result(
        "sections", not missing, detail=f"missing: {', '.join(missing)}" if missing else ""
    )


def check_incident(body: str, incident: dict) -> Result:
    low = body.lower()
    names = (incident["name"], incident["label"]) + INCIDENT_ALIASES.get(incident["kind"], ())
    problems = []
    if not any(n.lower() in low for n in names):
        problems.append(f"incident type not named (expected one of {names[:2]})")
    wrong = sorted({int(i) for i in ID_RE.findall(body)} - {incident["id"]})
    if wrong:
        problems.append(f"wrong incident id(s) {wrong}")
    return Result("incident", not problems, detail="; ".join(problems))


def check_fault(body: str, incident: dict) -> Result:
    fault = next((e for e in incident["timeline"] if e["type"] == "fault"), None)
    if fault is None:
        return Result("fault", True, applicable=False)
    low = body.lower()
    named = fault["text"].rstrip(".").lower() in low or any(
        w in low for w in ("fault", "inject", "chaos")
    )
    return Result("fault", named, detail="" if named else "the injected fault is not mentioned")


def stated_times(body: str) -> tuple[list[str], list[tuple[str, str, str | None]]]:
    """ISO timestamps (and bare dates) and clock times in the text, with the ISO ones removed."""
    isos = ISO_RE.findall(body)
    rest = ISO_RE.sub(" ", body)
    dates = DATE_RE.findall(rest)
    rest = DATE_RE.sub(" ", rest)
    return isos + dates, CLOCK_RE.findall(rest)


def check_times(body: str, times: list[datetime]) -> Result:
    isos, clocks = stated_times(body)
    seconds_of_day = {t.strftime("%H:%M:%S") for t in times}
    minutes_of_day = {t.strftime("%H:%M") for t in times}
    dates = {t.strftime("%Y-%m-%d") for t in times}
    exact = {t.strftime("%Y-%m-%dT%H:%M:%S") for t in times}
    bad = []
    for stamp in isos:
        if len(stamp) == 10:
            if stamp not in dates:
                bad.append(stamp)
        elif stamp.rstrip("Z") not in exact:
            bad.append(stamp)
    for h, m, s in clocks:
        if not (f"{h}:{m}:{s}" in seconds_of_day if s else f"{h}:{m}" in minutes_of_day):
            bad.append(f"{h}:{m}" + (f":{s}" if s else ""))
    return Result("times", not bad, detail=f"unsupported: {', '.join(bad[:5])}" if bad else "")


def check_durations(body: str, incident: dict, times: list[datetime]) -> Result:
    supported = supported_durations(incident, times)
    bad = []
    for text, unit in DURATION_RE.findall(body):
        seconds = float(text) * UNIT_SECONDS[_unit_key(unit)]
        slack = 0.5 * 10 ** -decimals(text) * UNIT_SECONDS[_unit_key(unit)]
        if not any(abs(seconds - s) <= slack + 1e-9 for s in supported):
            bad.append(f"{text} {unit}")
    for label, key in (("detect", "ttd_sec"), ("recover", "ttr_sec")):
        pattern = rf"(?:time to {label}|TTD|TTR)[^\d\n]{{0,60}}?(\d+)\s*s\b"
        if label == "detect":
            pattern = r"(?:time to detect|TTD)[^\d\n]{0,60}?(\d+)\s*s\b"
        else:
            pattern = r"(?:time to recover|TTR)[^\d\n]{0,60}?(\d+)\s*s\b"
        for claimed in re.findall(pattern, body, re.IGNORECASE):
            if incident.get(key) is None or int(claimed) != incident[key]:
                bad.append(f"time to {label} {claimed} s (record: {incident.get(key)})")
    return Result("durations", not bad, detail=f"unsupported: {', '.join(bad[:5])}" if bad else "")


def check_metrics(body: str, incident: dict, rows: list[dict]) -> Result:
    supported = supported_metrics(incident, rows)
    bad = [
        f"{value}{unit}"
        for value, unit in METRIC_RE.findall(body)
        if not close_enough(float(value), value, supported)
    ]
    return Result("metrics", not bad, detail=f"unsupported: {', '.join(bad[:5])}" if bad else "")


def check_numbers(body: str, incident: dict, rows: list[dict]) -> Result:
    """Numbers that are not times, durations or metric values."""
    rest = ISO_RE.sub(" ", body)
    rest = DATE_RE.sub(" ", rest)
    rest = CLOCK_RE.sub(" ", rest)
    rest = DURATION_RE.sub(" ", rest)
    rest = METRIC_RE.sub(" ", rest)
    rest = LIST_NUMBER_RE.sub(" ", rest)
    rest = ID_RE.sub(" ", rest)
    supported = supported_counts(incident, rows)
    bad = []
    for text in NUMBER_RE.findall(rest):
        value = float(text)
        if decimals(text) == 0 and value <= SMALL_INTEGER_MAX:
            continue
        if not close_enough(value, text, supported):
            bad.append(text)
    return Result("numbers", not bad, detail=f"unsupported: {', '.join(bad[:5])}" if bad else "")


def evaluate(
    report: str, incident: dict, rows: list[dict], source: str | None = None
) -> list[Result]:
    """Run every check. `source` is "template" or an LLM name (read from the report if omitted)."""
    source = source or reports.report_source(report)
    body = split_report(report)
    times = record_times(incident, rows)
    return [
        check_sections(body, source),
        check_incident(body, incident),
        check_fault(body, incident),
        check_times(body, times),
        check_durations(body, incident, times),
        check_metrics(body, incident, rows),
        check_numbers(body, incident, rows),
    ]


# --- incidents from the benchmark simulation ---------------------------------------------------

BASE_TIME = datetime(2026, 11, 20, 12, 0, 0, tzinfo=UTC)
SIM_KINDS = ("cpu_spike", "memory_leak", "db_corruption")


class Sim:
    """The benchmark's real Detector on a fake clock, recording rows and timeline as the app does."""

    def __init__(self, seed: int):
        self.rng, self.clock, self.det = random.Random(seed), bench.Clock(), Detector()
        self.rows: list[dict] = []
        self.events: list[dict] = []
        self.opened_at = self.closed_at = self.flagged_at = None

    def at(self) -> str:
        return timeutil.iso(BASE_TIME + timedelta(seconds=self.clock.t))

    def step(self, cpu: float, ram: float, kind: str | None = None) -> None:
        cpu, ram = round(cpu, 1), round(ram, 1)
        now = self.clock.tick()
        kinds, opened, closed = self.det.observe(cpu, ram, now)
        stamp = self.at()
        status = "Learning baseline" if self.det.baseline is None else "Normal"
        if kinds:
            status = f"Anomalous ({', '.join(config.SAMPLE_LABELS[k] for k in kinds)})"
        self.rows.append({"timestamp": stamp, "cpu": cpu, "ram": ram, "status": status})
        if kind and kind in kinds and self.det.streak[kind] == 1:
            base = self.det.baseline
            text = (
                f"First anomalous sample: CPU {cpu}% (alert above {base['cpu'] + config.CPU_MIN_DELTA:.1f}%)."
                if kind == "cpu_spike"
                else f"First anomalous sample: memory {ram} MB (alert above {base['ram'] + config.RAM_MIN_DELTA_MB:.0f} MB)."
            )
            self.events.append({"at": stamp, "type": "flagged", "text": text})
        if kind and kind in opened:
            base = self.det.baseline
            detail = (
                f"CPU {cpu}% (baseline {base['cpu']}%), {config.OPEN_AFTER} anomalous samples in a row."
                if kind == "cpu_spike"
                else f"Memory {ram} MB (baseline {base['ram']} MB), "
                f"{config.OPEN_AFTER} anomalous samples in a row."
            )
            self.detail = detail
            self.opened_at = stamp
            self.events.append(
                {"at": stamp, "type": "detected", "text": f"Incident opened. {detail}"}
            )
        if kind and kind in closed:
            self.closed_at = stamp
            text = config.INCIDENT_RESOLUTIONS[kind].format(n=config.CLOSE_AFTER)
            self.events.append({"at": stamp, "type": "resolved", "text": text})


def simulate_incident(kind: str, seed: int) -> tuple[dict, list[dict]]:
    """A resolved incident and the telemetry window of a report written at its end.

    CPU and memory incidents run the real detector (as the benchmark does); the database
    incident has no anomalous samples, as in the app: its fault is a failed integrity check.
    Returns (incident record as the store returns it, last 15 telemetry rows).
    """
    sim = Sim(seed)
    for _ in range(bench.WARMUP_SAMPLES):
        sim.step(*bench.idle(sim.rng))
    fault_at = sim.at()
    if kind == "db_corruption":
        fault_text = "Chaos Lab: garbage written over the database file header."
        sim.events.append({"at": fault_at, "type": "fault", "text": fault_text})
        sim.step(*bench.idle(sim.rng))
        sim.step(*bench.idle(sim.rng))
        detail = "file is not a database"
        sim.events.append(
            {"at": sim.at(), "type": "detected", "text": f"Incident opened. {detail}"}
        )
        opened = sim.at()
        for _ in range(3):
            sim.step(*bench.idle(sim.rng))
        closed = sim.at()
        sim.events.append(
            {"at": closed, "type": "resolved", "text": config.INCIDENT_RESOLUTIONS[kind]}
        )
    else:
        if kind == "cpu_spike":
            fault_text = "Chaos Lab: CPU spike for 5 s."
            fault = [
                (bench.SPIKE_CPU + sim.rng.uniform(-3, 3), 130.0 + sim.rng.uniform(-1.5, 1.5))
                for _ in range(bench.SPIKE_SAMPLES)
            ]
        else:
            fault_text = f"Chaos Lab: leaked {int(bench.LEAK_MB)} MB."
            fault = [
                (sim.rng.uniform(0.5, 6.0), 130.0 + bench.LEAK_MB + sim.rng.uniform(-1, 1))
                for _ in range(bench.LEAK_HOLD_SAMPLES)
            ]
        sim.events.insert(0, {"at": fault_at, "type": "fault", "text": fault_text})
        for cpu, ram in fault:
            sim.step(cpu, ram, kind)
            if kind == "memory_leak" and sim.opened_at:
                break
        for _ in range(40):
            if sim.closed_at:
                break
            sim.step(*bench.idle(sim.rng), kind)
        if not (sim.opened_at and sim.closed_at):
            raise RuntimeError(f"{kind} seed {seed}: the detector missed or never closed it")
        opened, closed, detail = sim.opened_at, sim.closed_at, sim.detail
    sim.events.sort(key=lambda e: (e["at"], incident_store.EVENT_ORDER.get(e["type"], 9)))
    row = (
        seed + 1,
        kind,
        "resolved",
        fault_at,
        opened,
        closed,
        detail,
        None,
        json.dumps(sim.events),
    )
    return incident_store.incident_from_row(row), sim.rows[-15:]


def template_report(incident: dict, rows: list[dict]) -> str:
    """The template report plus the download appendix, as the app serves it."""
    likely = correlation.likely_cause(
        incident,
        [
            {"at": r["timestamp"], "cpu": r["cpu"], "ram": r["ram"], "status": r["status"] or ""}
            for r in rows
        ],
    )
    generated = timeutil.iso(timeutil.parse_utc(incident["resolved_at"]) + timedelta(seconds=1))
    content = reports.build_template_report(
        rows, generated, "", incident["label"], incident["detail"], incident["timeline"], likely
    )
    return content.rstrip() + "\n" + reports.download_appendix(incident, content)


def cases(per_kind: int):
    for kind in SIM_KINDS:
        for seed in range(per_kind):
            yield kind, seed, *simulate_incident(kind, seed)


def summarise(results_by_case: list[list[Result]]) -> dict[str, tuple[int, int]]:
    """Per check: (passed, applicable) over all cases."""
    table = {}
    for i, name in enumerate(CHECKS):
        applicable = [r[i] for r in results_by_case if r[i].applicable]
        table[name] = (sum(1 for r in applicable if r.passed), len(applicable))
    return table


def render(table: dict[str, tuple[int, int]], cases_run: int, whole_passes: int) -> str:
    lines = ["| Check | Passed | Rate |", "|---|---|---|"]
    for name, (ok, total) in table.items():
        rate = f"{ok / total:.1%}" if total else "n/a"
        lines.append(f"| {name} | {ok}/{total} | {rate} |")
    lines.append(
        f"| all checks on one report | {whole_passes}/{cases_run} | {whole_passes / cases_run:.1%} |"
    )
    return "\n".join(lines)


def run_template(per_kind: int) -> tuple[dict, int, int, list[str]]:
    all_results, failures = [], []
    for kind, seed, incident, rows in cases(per_kind):
        results = evaluate(template_report(incident, rows), incident, rows, "template")
        all_results.append(results)
        failures += [f"{kind} seed {seed}: {r.name}: {r.detail}" for r in results if not r.passed]
    whole = sum(1 for r in all_results if all(x.passed for x in r))
    return summarise(all_results), len(all_results), whole, failures


def run_llm(n: int, save_dir: str | None = None) -> int:
    """Generate N reports with the configured provider (Groq or Gemini) and score them."""
    from deepbell import llm

    api_key = llm.get_api_key()
    if not api_key:
        print(
            "No LLM key is configured: GROQ_API_KEY is not set and GOOGLE_API_KEY is not set "
            "(DEEPBELL_LLM_PROVIDER picks between them; ollama needs no key), "
            "so no AI reports were generated.",
            file=sys.stderr,
        )
        return 2
    provider, model = llm.get_provider(), llm.get_model()
    print(f"Provider: {llm.PROVIDER_NAMES[provider]}; model: {model}")

    all_results, failures, skipped, seconds = [], [], 0, []
    if save_dir:
        os.makedirs(save_dir, exist_ok=True)
    sims = [(SIM_KINDS[i % 3], i // 3) for i in range(n)]
    for kind, seed in sims:
        incident, rows = simulate_incident(kind, seed)
        likely = correlation.likely_cause(
            incident,
            [
                {
                    "at": r["timestamp"],
                    "cpu": r["cpu"],
                    "ram": r["ram"],
                    "status": r["status"] or "",
                }
                for r in rows
            ],
        )
        context = reports.incident_context(incident["detail"], incident["timeline"], likely)
        started = time.perf_counter()
        try:
            text = llm.generate_ai_report(api_key, rows, incident["label"], context)
        except Exception as e:
            skipped += 1
            message = str(e).replace(api_key, "[key]")[:200]
            print(f"{kind} seed {seed}: generation failed ({type(e).__name__}: {message}); skipped")
            continue
        took = time.perf_counter() - started
        seconds.append(took)
        print(f"{kind} seed {seed}: report written in {took:.1f} s")
        report = reports.label_ai_report(text, context, provider, model)
        if save_dir:
            with open(os.path.join(save_dir, f"{kind}-{seed}.md"), "w", encoding="utf-8") as f:
                f.write(report)
        results = evaluate(report, incident, rows, "llm")
        all_results.append(results)
        for r in results:
            if not r.passed:
                failures.append(f"{kind} seed {seed}: {r.name}: {r.detail}")
    if not all_results:
        print("No report could be generated.", file=sys.stderr)
        return 2
    whole = sum(1 for r in all_results if all(x.passed for x in r))
    print(f"\n{len(all_results)} reports scored, {skipped} skipped")
    print(
        f"Wall time: {sum(seconds) / len(seconds):.1f} s per report ({sum(seconds):.0f} s total)\n"
    )
    print(render(summarise(all_results), len(all_results), whole))
    if failures:
        print("\nFailures:")
        print("\n".join(failures))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Faithfulness checks for incident reports.")
    parser.add_argument("--per-kind", type=int, default=10, help="simulated incidents per kind")
    parser.add_argument(
        "--llm",
        "--gemini",
        dest="llm",
        type=int,
        metavar="N",
        help="generate N reports with the configured provider (needs GROQ_API_KEY or "
        "GOOGLE_API_KEY, or DEEPBELL_LLM_PROVIDER=ollama); --gemini is an alias",
    )
    parser.add_argument("--save-dir", help="with --llm: write each generated report here")
    args = parser.parse_args(argv)
    if args.llm:
        return run_llm(args.llm, args.save_dir)
    table, total, whole, failures = run_template(args.per_kind)
    print(
        f"Template reports for {total} simulated incidents ({args.per_kind} per kind: "
        f"{', '.join(SIM_KINDS)}), seeds 0..{args.per_kind - 1}\n"
    )
    print(render(table, total, whole))
    for line in failures:
        print(line)
    return 0 if whole == total else 1


if __name__ == "__main__":
    sys.exit(main())
