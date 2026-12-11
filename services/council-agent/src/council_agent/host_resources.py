"""Coarse host resource sampling for ``AgentHeartbeat``.

These three numbers have been declared in the proto since T3.5.b as a "coarse
resource signal for the Developer VMs UI" and sent as literal zeros ever since.
The gap cost a day: council-vm-laptop filled to 95 % of a 39 GB disk, a live task
could not build its stack, and nobody — admin or user — had a surface that said
so.

Read from ``/proc`` and ``shutil.disk_usage``, deliberately NOT ``psutil``. The
VM agent is installed on every developer machine and kept minimal on purpose
(the same reason ``claude-bridge`` splits runner-core from the service extra);
adding a wheel to read two text files is a bad trade.

Everything here is best-effort and never raises. A heartbeat is the agent's
liveness signal — losing one because a metric was unreadable would turn a
cosmetic gap into an agent that looks dead. Unreadable means zero, which is
exactly what every pre-metrics agent already sends, so Council's reader needs no
new case for "unknown".
"""
from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

_MEMINFO_PATH = Path("/proc/meminfo")
_STAT_PATH = Path("/proc/stat")

# ``/proc/meminfo`` reports kB (1024 bytes), whatever the unit column says.
_KB = 1024


@dataclass(frozen=True, slots=True)
class HostResourceSample:
    """One reading. Zero in any field means "could not measure"."""

    cpu_pct: float = 0.0
    mem_used_bytes: int = 0
    mem_total_bytes: int = 0
    disk_used_bytes: int = 0
    disk_total_bytes: int = 0


class HostResourceSampler:
    """Samples the host on demand; holds the previous CPU counters.

    CPU percent is a RATE, so it needs two readings — the first ``sample()``
    reports ``0.0`` rather than the cumulative busy ratio since boot, which would
    draw a flat line that looks like a measurement. The heartbeat runs every ~10 s,
    so every beat after the first carries a real interval average.
    """

    def __init__(
        self,
        *,
        disk_path: Path | None = None,
        meminfo_path: Path | None = None,
        stat_path: Path | None = None,
    ) -> None:
        # The stands' filesystem, not ``/``: a box can have room on the root and
        # none where the work lives, and the full one is what wedges a task.
        self._disk_path = disk_path if disk_path is not None else Path("/")
        self._meminfo_path = meminfo_path if meminfo_path is not None else _MEMINFO_PATH
        self._stat_path = stat_path if stat_path is not None else _STAT_PATH
        self._prev_cpu: tuple[int, int] | None = None

    def sample(self) -> HostResourceSample:
        mem_used, mem_total = self._memory()
        disk_used, disk_total = self._disk()
        return HostResourceSample(
            cpu_pct=self._cpu_pct(),
            mem_used_bytes=mem_used,
            mem_total_bytes=mem_total,
            disk_used_bytes=disk_used,
            disk_total_bytes=disk_total,
        )

    # -- individual readings, each independently best-effort ----------------

    def _memory(self) -> tuple[int, int]:
        """``(used, total)`` in bytes.

        Used is ``MemTotal - MemAvailable``, NOT ``MemTotal - MemFree``:
        ``MemFree`` excludes reclaimable page cache, so on any warm Linux box it
        reports near-full forever and the number stops carrying information.
        ``MemAvailable`` is the kernel's own estimate of what a new workload
        could actually get.
        """
        fields: dict[str, int] = {}
        try:
            text = self._meminfo_path.read_text(encoding="utf-8")
        except OSError:
            return 0, 0
        for line in text.splitlines():
            key, _, rest = line.partition(":")
            if key not in ("MemTotal", "MemAvailable"):
                continue
            parts = rest.split()
            if not parts:
                continue
            try:
                fields[key] = int(parts[0]) * _KB
            except ValueError:
                continue
        total = fields.get("MemTotal", 0)
        available = fields.get("MemAvailable", 0)
        if total <= 0 or "MemAvailable" not in fields:
            return 0, total if total > 0 else 0
        return max(0, total - available), total

    def _disk(self) -> tuple[int, int]:
        """``(used, total)`` in bytes for the filesystem holding the work dir.

        Walks up to the nearest EXISTING ancestor when the work dir itself is not
        there yet. A freshly enrolled VM has no ``dev/`` directory until its first
        clone, and reporting zeros for it would blind the operator during setup —
        precisely when a too-small disk is cheapest to fix. The ancestor sits on
        the same filesystem in every layout we ship, and if it does not, a
        neighbouring mount is still a far better answer than "unknown".
        """
        for candidate in (self._disk_path, *self._disk_path.parents):
            try:
                usage = shutil.disk_usage(candidate)
            except OSError:
                continue
            return usage.used, usage.total
        return 0, 0

    def _cpu_pct(self) -> float:
        """Busy percentage over the interval since the previous call.

        Over ALL cores, so >100 is impossible here (the aggregate ``cpu`` line is
        already normalised across them) — unlike the per-core sums the proto's
        original comment warned about.
        """
        counters = self._read_cpu_counters()
        if counters is None:
            return 0.0
        busy, total = counters
        prev = self._prev_cpu
        self._prev_cpu = counters
        if prev is None:
            return 0.0
        busy_delta = busy - prev[0]
        total_delta = total - prev[1]
        # A VM restart or a suspend/resume rewinds these counters; a naive delta
        # then goes negative and the chart grows a spike out of nothing.
        if total_delta <= 0 or busy_delta < 0:
            return 0.0
        return round(100.0 * busy_delta / total_delta, 1)

    def _read_cpu_counters(self) -> tuple[int, int] | None:
        """``(busy, total)`` jiffies from the aggregate ``cpu`` line.

        ``iowait`` counts as IDLE, not busy: a box blocked on storage is not
        consuming CPU, and a full disk — the very condition this telemetry exists
        to surface — produces exactly that state. Counting it as busy would blame
        the CPU for a storage problem.
        """
        try:
            text = self._stat_path.read_text(encoding="utf-8")
        except OSError:
            return None
        for line in text.splitlines():
            if not line.startswith("cpu "):
                continue
            try:
                values = [int(v) for v in line.split()[1:]]
            except ValueError:
                return None
            if len(values) < 5:  # noqa: PLR2004 — need at least through iowait
                return None
            total = sum(values)
            idle = values[3] + values[4]  # idle + iowait
            return total - idle, total
        return None
