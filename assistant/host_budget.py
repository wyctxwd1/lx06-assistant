"""Conservative Linux appliance budget. Reads local files only, never a router API."""

import os
import time
from pathlib import Path

# Measured with this exact ARM64 bundle, not a requirement of the router hardware.
START_MIB = 224
FLOOR_MIB = 112


def available_mib(mem=Path("/proc/meminfo"), group=Path("/sys/fs/cgroup")):
    """Use the tighter host or cgroup-v2 margin. Keep anonymous and socket charges."""
    rows = mem.read_text().splitlines()
    try:
        fields = next(s for s in rows if s.startswith("MemAvailable:")).split()
        if len(fields) != 3 or fields[2] != "kB":
            raise ValueError
        size = int(fields[1]) * 1024
        if size <= 0:
            raise ValueError
        if (group / "memory.max").exists():
            limit = (group / "memory.max").read_text().strip()
            if limit != "max":
                usage = int((group / "memory.current").read_text())
                inactive = 0
                if (group / "memory.stat").exists():
                    for row in (group / "memory.stat").read_text().splitlines():
                        if row.startswith("inactive_file "):
                            inactive = int(row.split()[1])
                if not 0 <= inactive <= usage:
                    raise ValueError
                size = min(size, int(limit) - usage + inactive)
        return max(0, size // (1 << 20))
    except (ValueError, StopIteration, IndexError) as ex:
        raise RuntimeError("不能确认这台主机的可用内存。") from ex


def admit():
    try:
        room = available_mib()
    except (OSError, RuntimeError, ValueError):
        raise RuntimeError("内存统计不可用，未启动语音识别。") from None
    threshold = START_MIB
    if room < threshold:
        raise RuntimeError(f"语音主机还可用 {room} MiB，低于试运行门槛 {threshold} MiB，先保留给网络。")
    return room


def lower_priority():
    """Applied only to this worker and children. Never change network service priorities."""
    if os.nice(0) < 6:
        os.nice(6 - os.nice(0))
    os.environ.update(GOMAXPROCS="1", GOMEMLIMIT="24MiB")


class Pressure:
    def __init__(self, read=available_mib, clock=time.monotonic):
        self.read, self.clock = read, clock
        self.next = 0
        self.low = 0

    def check(self):
        now = self.clock()
        if now < self.next:
            return
        self.next = now + 1
        try:
            room = self.read()
        except (OSError, ValueError, RuntimeError):
            room = 0
        self.low = self.low + 1 if room < FLOOR_MIB else 0
        if self.low >= 2 or room < FLOOR_MIB // 2:
            raise RuntimeError("语音主机可用内存不足，本次语音已停止。")
