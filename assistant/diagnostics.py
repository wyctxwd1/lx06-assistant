"""Short-lived voice events. No utterance, model text, filenames, credentials or sound."""

import json
import os
import re
import time
from pathlib import Path


def trace(home, event, **fields):
    # Static event names, allowlisted IDs and counters only; no transcript, URL, result or audio.
    if os.environ.get("LX06_PANEL") != "1" and os.environ.get("LX06_DIAGNOSTICS") != "1":
        return
    if not re.fullmatch("[a-z_]{1,32}", event):
        return
    safe = {
        k: v
        for k, v in fields.items()
        if k
        in (
            "ms",
            "turn",
            "count",
            "ok",
            "paused",
            "verified",
            "code",
            "frames",
            "reference",
            "neural",
            "hits",
            "speech",
            "rss_kb",
            "at_ms",
        )
        and type(v) in (bool, int)
    }
    if isinstance(fields.get("tool"), str):
        from agent_tools import TOOLS

        if fields["tool"] in TOOLS:
            safe["tool"] = fields["tool"]
    try:
        p = Path(home) / "events.jsonl"
        mode = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW
        if p.exists() and p.stat().st_size > 65536:
            mode |= os.O_TRUNC
        fd = os.open(p, mode, 0o600)
        try:
            os.write(
                fd,
                (
                    json.dumps(
                        dict(
                            t=int(time.time()),
                            ts_ms=time.time_ns() // 1_000_000,
                            pid=os.getpid(),
                            event=event,
                            **safe,
                        )
                    )
                    + "\n"
                ).encode(),
            )
        finally:
            os.close(fd)
    except OSError:
        pass
