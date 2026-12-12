"""The reliability benchmark runs and returns sane numbers (tiny M and N)."""

import benchmark_detection as bench


def test_benchmark_runs_with_sane_fields():
    result = bench.run_benchmark(m=1, n=2)
    fp = result["false_positive"]
    assert fp["runs"] == 1 and fp["incidents_per_hour"] >= 0
    assert 0 <= fp["runs_with_false_incident"] <= 1
    assert set(result["faults"]) == {"cpu_spike", "memory_leak"}
    for f in result["faults"].values():
        assert 0 <= f["detection_rate"] <= 1
        assert 0 <= f["recovery_rate"] <= 1
        assert f["detect_p50"] is None or f["detect_p50"] <= f["detect_p95"] <= f["detect_max"]
    assert "| Fault |" in bench.render(result, 1, 2, "cmd")


# The regression gate: the real detector on seeded streams must stay quiet when nothing is wrong
# and must notice and close every injected fault. Sizes keep this test near 20 s in CI; the
# README benchmark uses larger runs (M=20, N=30) with the same thresholds.
GATE_M, GATE_N = 6, 15


def test_detection_regression_gate():
    result = bench.run_benchmark(m=GATE_M, n=GATE_N)
    fp = result["false_positive"]
    assert fp["incidents"] == 0, f"{fp['incidents']} false incident(s) on jitter-only streams"
    for kind, f in result["faults"].items():
        assert f["detected"] == GATE_N, f"{kind}: detected {f['detected']} of {GATE_N} faults"
        assert f["detect_max"] <= bench.DETECT_WITHIN_SEC, (
            f"{kind}: slowest detection {f['detect_max']} s"
        )
        assert f["recovery_rate"] == 1.0, f"{kind}: recovery rate {f['recovery_rate']}"
        assert f["close_max"] <= bench.CLOSE_WITHIN_SEC, f"{kind}: slowest close {f['close_max']} s"
