"""A VM running an old agent bundle is visible without anybody opening a page.

## What it used to do instead

Nothing. The comparison already existed — `GET /vms` reads `/agent/manifest.json` and the
Settings page shows an "update available" badge — but it only happens while a human is
LOOKING at that page, and nothing anywhere records how long a VM has been behind.

Measured cost, 2026-09-14: a fix to the agent's `.claude` handling took six days to reach a
VM, because nobody knew that VM had not been updated. The update button worked the whole
time.

## Why the verdict is a pure function with its own test

It decides which VMs a 24-hour page will name, and three of its four branches are refusals
to say anything at all. Left inline in the refresh loop, those branches would be reachable
only by driving a gRPC stub and a Prometheus registry together — which is how a metric ends
up with an untested "we do not know" path and reports 0 instead.
"""

from __future__ import annotations

from api_gateway.vm_toolkit_health import VmToolkit, judge_toolkits


def _vm(**over: object) -> VmToolkit:
    base: dict[str, object] = {
        "vm_id": "vm-1",
        "vm_name": "laptop",
        "enrollment_status": "online",
        "installed_bundle_id": "bOLD",
    }
    return VmToolkit(**{**base, **over})  # type: ignore[arg-type]


class TestWhatItReports:
    def test_a_vm_behind_the_latest_bundle_is_named(self) -> None:
        verdicts = judge_toolkits([_vm()], latest_bundle_id="bNEW")

        assert [(v.vm_id, v.vm_name, v.outdated) for v in verdicts] == [
            ("vm-1", "laptop", True),
        ]

    def test_a_vm_on_the_latest_bundle_reports_false_rather_than_vanishing(self) -> None:
        """The healthy series has to EXIST. Without it a fleet that is entirely up to date
        and a fleet nothing can see about produce the same empty query result — and the
        second is the state this whole mechanism was built to end."""
        verdicts = judge_toolkits([_vm(installed_bundle_id="bNEW")], latest_bundle_id="bNEW")

        assert [(v.vm_id, v.outdated) for v in verdicts] == [("vm-1", False)]


class TestWhatItRefusesToReport:
    def test_an_unreadable_manifest_produces_no_verdict_at_all(self) -> None:
        """"Latest" is unknown, so every VM is unjudgeable — including the ones that are
        fine. Reporting them as up to date would be a confident answer built on nothing,
        and reporting them as outdated would page the operator for our own outage."""
        assert judge_toolkits([_vm(), _vm(vm_id="vm-2")], latest_bundle_id="") == []

    def test_a_vm_that_never_reported_a_bundle_is_not_judged(self) -> None:
        """An agent too old to send `bundle_id`, or one that has not handshaken since the
        column existed. Absent is not "behind": it is unmeasured, and a 0 here would be the
        healthiest-looking cell for exactly the rows nothing is known about."""
        assert judge_toolkits([_vm(installed_bundle_id="")], latest_bundle_id="bNEW") == []

    def test_a_vm_that_is_not_online_is_not_judged(self) -> None:
        """Nothing can be updated on it, and the Settings button is disabled for it, so a
        page would name an action the operator cannot take. A revoked VM stays in the table
        for the audit trail for ever — it would page until somebody deleted the row."""
        offline = judge_toolkits([_vm(enrollment_status="offline")], latest_bundle_id="bNEW")
        revoked = judge_toolkits([_vm(enrollment_status="revoked")], latest_bundle_id="bNEW")

        assert offline == []
        assert revoked == []

    def test_the_control_the_same_vm_online_is_judged(self) -> None:
        """Without this the three refusals above would pass on an implementation that
        judges nobody."""
        judged = judge_toolkits([_vm(enrollment_status="online")], latest_bundle_id="bNEW")

        assert len(judged) == 1


class TestWhatReachesPrometheus:
    """The publish step, because "judged" and "exported" are different failures.

    A verdict computed and then dropped is the same defect one hop further along — and the
    hop here is a registry, where the wrong shape is silence rather than an error.
    """

    def test_a_vm_that_disappeared_loses_its_series(self) -> None:
        """A revoked, deleted or offline VM must LOSE its row rather than keep the last
        value it had. A stale 1 pages for ever for a machine nobody can act on; a stale 0
        vouches for a VM nothing has looked at since it vanished."""
        from api_gateway.vm_toolkit_health import VM_AGENT_OUTDATED, ToolkitVerdict, publish

        publish([ToolkitVerdict(vm_id="vm-1", vm_name="laptop", outdated=True)])
        assert VM_AGENT_OUTDATED.labels(vm_id="vm-1", vm_name="laptop")._value.get() == 1

        publish([ToolkitVerdict(vm_id="vm-2", vm_name="desktop", outdated=False)])

        exported = {
            s.labels["vm_id"]
            for metric in VM_AGENT_OUTDATED.collect()
            for s in metric.samples
        }
        assert exported == {"vm-2"}, (
            "vm-1 kept a series after it stopped being judgeable — a value nothing "
            "refreshes is a claim about a machine nobody is looking at"
        )

    def test_a_pass_that_could_not_look_publishes_nothing(self) -> None:
        """Not even an empty fleet: the previous pass's series must survive, and the
        timestamp must not advance, or the staleness rule can never fire."""
        import asyncio

        from api_gateway.vm_toolkit_health import (
            VM_AGENT_CHECK_TIMESTAMP,
            VM_AGENT_OUTDATED,
            ToolkitVerdict,
            publish,
            refresh_once,
        )

        publish([ToolkitVerdict(vm_id="vm-1", vm_name="laptop", outdated=True)], at=1000.0)

        class _Pool:
            def __getattr__(self, _name: str) -> object:  # pragma: no cover - never reached
                raise AssertionError("the roster must not be asked when latest is unknown")

        judged = asyncio.run(refresh_once(_Pool(), ""))

        assert judged == 0
        assert VM_AGENT_CHECK_TIMESTAMP._value.get() == 1000.0
        assert VM_AGENT_OUTDATED.labels(vm_id="vm-1", vm_name="laptop")._value.get() == 1
