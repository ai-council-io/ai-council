"""What the VM is actually doing, measured — the heartbeat used to send zeros.

`AgentHeartbeat` has carried `cpu_pct`, `mem_used_bytes` and `disk_used_bytes`
since T3.5.b, documented in the proto as a "coarse resource signal for the
Developer VMs UI". All three were hardcoded to `0` in the agent, agent-gateway
read only `vm_host` off the frame, and the VM page rendered none of them: a field
declared for a UI, filled with zeros, dropped by its consumer.

The cost showed up on 2026-08-10. council-vm-laptop ran to 95 % of a 39 GB disk,
a live task could not build its stack, and nothing anywhere surfaced it — not to
the admin, not to the user in the task. The reclaim added the same day frees the
cache, but a system that silently recovers from pressure it never reports is
still a system nobody can reason about.

Measured from `/proc` and `shutil.disk_usage` rather than `psutil`: the VM agent
is deliberately minimal (see the claude-bridge runner-core/service deps split),
and adding a wheel to every developer VM to read two text files is a bad trade.
"""
from __future__ import annotations

from pathlib import Path

from council_agent.host_resources import HostResourceSampler

_MEMINFO = """\
MemTotal:       16316360 kB
MemFree:          312456 kB
MemAvailable:    8158180 kB
Buffers:          123456 kB
"""


def _stat(*, busy: int, idle: int) -> str:
    """A `/proc/stat` cpu line: user nice system idle iowait …"""
    return (
        f"cpu  {busy} 0 0 {idle} 0 0 0 0 0 0\n"
        "cpu0 1 2 3 4 5 6 7 8 9 10\n"
        "intr 12345\n"
    )


def _sampler(tmp_path: Path, **kw) -> HostResourceSampler:  # noqa: ANN003
    return HostResourceSampler(
        disk_path=tmp_path,
        meminfo_path=tmp_path / "meminfo",
        stat_path=tmp_path / "stat",
        **kw,
    )


class TestMemory:
    def test_used_is_total_minus_available_not_minus_free(
        self, tmp_path: Path,
    ) -> None:
        """`MemFree` excludes reclaimable cache, so total-free reports a Linux box
        as permanently near-full and the number becomes noise. `MemAvailable` is
        the kernel's own estimate of what a new workload could get."""
        (tmp_path / "meminfo").write_text(_MEMINFO)
        s = _sampler(tmp_path).sample()

        assert s.mem_total_bytes == 16316360 * 1024
        assert s.mem_used_bytes == (16316360 - 8158180) * 1024

    def test_an_unreadable_meminfo_reports_zero_not_a_crash(
        self, tmp_path: Path,
    ) -> None:
        """A heartbeat is liveness. Losing it because a metric could not be read
        would turn a cosmetic gap into an agent that looks dead."""
        s = _sampler(tmp_path).sample()

        assert s.mem_total_bytes == 0
        assert s.mem_used_bytes == 0

    def test_garbage_in_meminfo_is_ignored(self, tmp_path: Path) -> None:
        (tmp_path / "meminfo").write_text("MemTotal: not-a-number kB\nnonsense\n")
        s = _sampler(tmp_path).sample()

        assert s.mem_total_bytes == 0


class TestCpu:
    def test_the_first_sample_has_no_delta_to_report(self, tmp_path: Path) -> None:
        """CPU percent is a rate, and a rate needs two readings. Reporting the
        cumulative busy ratio since boot on the first beat would draw a flat line
        that looks like a measurement."""
        (tmp_path / "stat").write_text(_stat(busy=1000, idle=9000))
        assert _sampler(tmp_path).sample().cpu_pct == 0.0

    def test_the_second_sample_is_the_delta_between_beats(
        self, tmp_path: Path,
    ) -> None:
        stat = tmp_path / "stat"
        stat.write_text(_stat(busy=1000, idle=9000))
        sampler = _sampler(tmp_path)
        sampler.sample()

        # 250 more busy ticks, 750 more idle: 25 % over the interval.
        stat.write_text(_stat(busy=1250, idle=9750))
        assert sampler.sample().cpu_pct == 25.0

    def test_iowait_counts_as_idle(self, tmp_path: Path) -> None:
        """A box blocked on disk is not busy on CPU, and during the incident this
        is exactly the state a full disk produces. Counting iowait as busy would
        blame the CPU for a storage problem."""
        stat = tmp_path / "stat"
        stat.write_text("cpu  1000 0 0 9000 0 0 0 0 0 0\n")
        sampler = _sampler(tmp_path)
        sampler.sample()

        # All 1000 new ticks are iowait (field 5), none are busy.
        stat.write_text("cpu  1000 0 0 9000 1000 0 0 0 0 0\n")
        assert sampler.sample().cpu_pct == 0.0

    def test_a_counter_reset_does_not_report_a_negative_or_absurd_rate(
        self, tmp_path: Path,
    ) -> None:
        """A VM restart (or a suspend/resume) rewinds these counters. A naive
        delta then goes negative and the chart grows a spike out of nothing."""
        stat = tmp_path / "stat"
        stat.write_text(_stat(busy=10_000, idle=90_000))
        sampler = _sampler(tmp_path)
        sampler.sample()

        stat.write_text(_stat(busy=5, idle=10))
        assert sampler.sample().cpu_pct == 0.0

    def test_an_unreadable_stat_reports_zero(self, tmp_path: Path) -> None:
        assert _sampler(tmp_path).sample().cpu_pct == 0.0


class TestDisk:
    def test_total_and_used_come_from_the_work_dir_filesystem(
        self, tmp_path: Path,
    ) -> None:
        """The number that matters is the filesystem the STANDS live on — that is
        what fills, and what the reclaim reads. A box can have plenty of room on
        `/` and none where the work is."""
        s = _sampler(tmp_path).sample()

        assert s.disk_total_bytes > 0
        assert 0 < s.disk_used_bytes <= s.disk_total_bytes

    def test_a_work_dir_that_does_not_exist_yet_measures_its_parent(
        self, tmp_path: Path,
    ) -> None:
        """A freshly enrolled VM has no ``dev/`` until its first clone. Reporting
        zeros there blinds the operator during setup — exactly when a too-small
        disk is cheapest to fix — so the nearest existing ancestor answers, which
        is the same filesystem in every layout we ship."""
        s = HostResourceSampler(
            disk_path=tmp_path / "not-here" / "deeper-still",
            meminfo_path=tmp_path / "meminfo",
            stat_path=tmp_path / "stat",
        ).sample()

        assert s.disk_total_bytes > 0
        assert s.disk_used_bytes > 0


class TestTheSampleIsAlwaysUsable:
    def test_unreadable_metrics_are_zero_and_never_an_exception(
        self, tmp_path: Path,
    ) -> None:
        """The caller puts this straight on the wire; a heartbeat has no error
        branch. Zero means "unknown" — what every pre-metrics agent already sends
        — so Council's reader needs no new case.

        Disk is exempt and stays measurable: it resolves through the nearest
        existing ancestor, and on a real host `/` always exists. So a box reports
        "unknown CPU" far more plausibly than "unknown disk", and the disk figure
        — the one the incident turned on — is the hardest to lose.
        """
        s = HostResourceSampler(
            disk_path=tmp_path / "gone",
            meminfo_path=tmp_path / "gone",
            stat_path=tmp_path / "gone",
        ).sample()

        assert (s.cpu_pct, s.mem_used_bytes, s.mem_total_bytes) == (0.0, 0, 0)
        assert s.disk_total_bytes > 0

    def test_defaults_point_at_the_real_host(self) -> None:
        """Constructed with no arguments in production; the paths are injectable
        only so the tests above can exist."""
        sampler = HostResourceSampler()

        assert sampler._meminfo_path == Path("/proc/meminfo")  # noqa: SLF001
        assert sampler._stat_path == Path("/proc/stat")  # noqa: SLF001
