"""Adapter for the portable MIoT helper. The launcher never reads an account session."""

import contextlib
import json
import os
import signal
import subprocess
import time
from pathlib import Path

import skills
from diagnostics import trace
from runtime_paths import CORE

SWITCHES = {"tv", "ac", "living_light"}
TARGETS = ("tv", "ac", "living_light", "environment", "purifier", "washer")
FIELDS = ("power", "brightness", "temperature", "target_temperature", "humidity", "tds")


class Home:
    def __init__(self, home):
        self.home = home
        self.config = Path.home() / ".config" / "lx06-home" / "mi-home"

    def _call(self, job, cancel):
        started = time.monotonic()
        if cancel.is_set():
            raise InterruptedError
        with subprocess.Popen(
            [str(CORE), "--home"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        ) as p:
            try:
                data = json.dumps(job).encode()
                while not cancel.is_set() and time.monotonic() - started < 9:
                    try:
                        out, _ = p.communicate(data, timeout=0.06)
                        if p.returncode or len(out) > 1024:
                            raise ValueError
                        obj = json.loads(out)
                        if not isinstance(obj, dict) or not isinstance(obj.get("message"), str):
                            raise ValueError
                        if obj.get("status") not in {
                            "verified",
                            "different",
                            "accepted",
                            "unknown",
                            "blocked",
                            "read",
                            "unbound",
                            "error",
                            "unsupported",
                        }:
                            raise ValueError
                        return obj
                    except subprocess.TimeoutExpired:
                        data = None
                raise InterruptedError
            finally:
                if p.poll() is None:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(p.pid, signal.SIGKILL)
                    p.wait()

    def read(self, target, field, cancel):
        query = (
            {"op": "inventory"}
            if target == "inventory"
            else {"op": "get", "target": target, "field": field}
        )
        return self._call(query, cancel)["message"]

    def apply(self, skill, cancel, active):
        device, _, operation = skill.action.rpartition("_")
        if device not in SWITCHES or operation not in {"on", "off"}:
            return None
        unbound = (
            skills.Outcome("这项操作要先知道开关状态。还没绑定米家直连，这次没动。")
            if skill.require_read
            else None
        )
        # Only absence of a binding permits the original path. Errors are never
        # a reason to replay an operation through another provider.
        try:
            try:
                self.config.lstat()
            except FileNotFoundError:
                return unbound
            if cancel.is_set() or not active():
                return skills.Outcome("这条语音已经结束。")
            t = time.monotonic()
            desired = {"target": device, "field": "power", "value": operation == "on"}
            if skill.require_read:
                check = self._call({"op": "compare", **desired}, cancel)
                trace(
                    self.home,
                    "power_compare",
                    ok=check["status"] in ("verified", "different"),
                    verified=check["status"] == "verified",
                    ms=round((time.monotonic() - t) * 1000),
                )
                if check["status"] == "verified":
                    return skills.Outcome(check["message"], verified=True)
                if check["status"] != "different":
                    return skills.Outcome("没有可靠的开关读数，这次没有操作。")
                # The speaker may have been muted or another turn may have
                # arrived during the read. Never carry forward a stale permission.
                if cancel.is_set() or not active() or time.monotonic() - t > 5:
                    return skills.Outcome("这次读取已经过期，没有操作。")
            result = self._call({"op": "set", **desired}, cancel)
            status = result["status"]
            if status == "unbound":
                return unbound
            trace(
                self.home,
                "mijia",
                ms=int(1000 * (time.monotonic() - t)),
                ok=status in ("accepted", "verified"),
                verified=status == "verified",
            )
            return skills.Outcome(
                result["message"], accepted=status == "accepted", verified=status == "verified"
            )
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            trace(self.home, "mijia", ok=False)
            return skills.Outcome("没能确认米家操作的结果，我没重复发。")
