"""A gauge declared in `ai_council_shared` exports no sample until somebody sets it.

WHAT THIS DOES NOT DO, first. It does not judge counters or histograms: a counter at 0 in a
process that never counted is TRUE of that process ("nothing happened here"), while a gauge at 0
is a MEASUREMENT nobody took. It cannot see a metric built inside a function body, only the ones
a module creates when it is imported. And it says nothing about gauges declared inside a service
package — there the importer and the owner are the same process by construction.

## Why it exists — measured on production, 2026-09-15

`ai_council_analysis_jobs_reconcile_last_success_timestamp_seconds` was declared in
`ai_council_shared.metrics`, which every service imports for its `/metrics` route. A Gauge with
no labels exports its initial 0 from the moment it is created, so ten services published a
"last successful sweep" of 0 beside the one real stamp the orchestrator wrote 238 s earlier. The
staleness rule read each zero as thirty minutes of silence and raised ten warnings on the admin
page while the sweep was healthy. `ai_council_analysis_jobs_open_beyond_floor` leaked the same
way: ten "0 analyses open" readings from processes that never looked.

## What it checks, and why in a fresh interpreter

The harm is a SAMPLE present before anything set the gauge, so that is what is read — through
`collect()`, the same call the `/metrics` route makes, rather than by inspecting how the gauge
was constructed. A labelled gauge exports nothing until `.labels(...)` is called, so it passes
without being named here, and so would any future way of declaring a gauge that does not leak.

It runs in a child interpreter because the test session's registry is shared: another test that
sets a labelled gauge would make it export samples and read as a leak. The child imports every
`ai_council_shared` module and nothing else, so what it sees is what an importing service sees
at startup.
"""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap

from prometheus_client import CollectorRegistry, Gauge

_PROBE = textwrap.dedent(
    """
    import importlib, json, pkgutil
    import ai_council_shared
    from prometheus_client import Gauge

    modules, failures, gauges = [], [], {}
    for info in pkgutil.walk_packages(ai_council_shared.__path__, "ai_council_shared."):
        try:
            module = importlib.import_module(info.name)
        except Exception as exc:
            failures.append(f"{info.name}: {type(exc).__name__}: {exc}")
            continue
        modules.append(info.name)
        for attr, value in vars(module).items():
            if isinstance(value, Gauge) and id(value) not in gauges:
                exported = [s for family in value.collect() for s in family.samples]
                gauges[id(value)] = {
                    "module": info.name,
                    "attr": attr,
                    "exported": [s.name for s in exported],
                }
    print(json.dumps({"modules": modules, "failures": failures, "gauges": list(gauges.values())}))
    """,
)


def _exports_before_set(gauge: Gauge) -> bool:
    """The predicate the child applies, run here on gauges whose answer is known."""
    return any(family.samples for family in gauge.collect())


def _walk() -> dict[str, list]:
    done = subprocess.run(  # noqa: S603 — a fixed probe run by the interpreter running this test
        [sys.executable, "-c", _PROBE],
        capture_output=True, text=True, check=False, timeout=120,
    )
    assert done.returncode == 0, f"the probe could not run:\n{done.stdout}\n{done.stderr}"
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_the_predicate_tells_a_leaking_gauge_from_a_silent_one() -> None:
    """Control: without it, a probe that never saw a sample would pass every gauge."""
    registry = CollectorRegistry()
    unlabelled = Gauge("probe_unlabelled", "control", registry=registry)
    labelled = Gauge("probe_labelled", "control", ["key"], registry=registry)

    assert _exports_before_set(unlabelled)
    assert not _exports_before_set(labelled)
    labelled.labels(key="set").set(1)
    assert _exports_before_set(labelled), "a set labelled gauge must be seen, or the probe is blind"


def test_the_walk_reaches_the_module_every_service_imports() -> None:
    """A walk that imported nothing would find no leak. `ai_council_shared.metrics` is the
    module the production leak came from, so it must be in the population, and every module
    the walk found must import — a module that fails is one whose gauges were never read."""
    walked = _walk()
    assert "ai_council_shared.metrics" in walked["modules"], walked["modules"]
    assert not walked["failures"], "\n".join(walked["failures"])
    assert walked["gauges"], "no Gauge found anywhere in shared — the walk is not reading modules"


def test_no_shared_gauge_exports_a_value_nobody_set() -> None:
    leaking = [
        f"{g['module']}.{g['attr']} exports {g['exported']} at import"
        for g in _walk()["gauges"]
        if g["exported"]
    ]
    assert not leaking, (
        "A gauge declared in ai_council_shared publishes a value from every process that "
        "imports it, including the ones that never measure it — move it into the service that "
        "sets it, or give it labels so it exports nothing until set:\n  " + "\n  ".join(leaking)
    )
