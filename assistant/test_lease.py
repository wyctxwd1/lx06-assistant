"""Cross-process handover protocol, without SSH, a model or an audio device."""

import json
import os
import select
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
import voice


class TestHandover(unittest.TestCase):
    def test_cmd_roundtrip(self):
        for event in ("granted", "refused"):
            with (
                self.subTest(kind=event),
                tempfile.TemporaryDirectory() as d,
                patch.dict(os.environ, LX06_HOME=d),
            ):
                fd, other = os.pipe()
                with os.fdopen(fd, "rb") as a, os.fdopen(other, "wb") as b:

                    class Watcher:
                        stdin = b

                        def wait(self, timeout):
                            return 0

                    def script():
                        yield json.dumps(dict(kind="ready", text="lx06-voice.XXXXXX"))
                        yield json.dumps(dict(kind="ai", text="看看", id="d1"))
                        self.assertTrue(select.select([a], [], [], 4)[0])
                        self.assertEqual(a.readline(), b"take d1\n")
                        yield json.dumps(dict(kind=event, id="d1"))
                        self.assertTrue(select.select([a], [], [], 4)[0])
                        self.assertEqual(a.readline(), b"True\n" if event == "granted" else b"False\n")

                    p = Watcher()
                    p.stdout = script()
                    launch = subprocess.Popen

                    def stub(cmd, **opts):
                        self.assertEqual(cmd[-1], "--task")
                        task = """import sys,os,json
from voice import handover
_,dialog,_,fd=json.loads(sys.stdin.buffer.readline())
ok=handover(fd,dialog,sys.stdin.buffer)
os.write(fd,(str(ok)+'\\n').encode())"""
                        return launch(
                            [sys.executable, "-B", "-c", task], cwd=str(Path(__file__).parent), **opts
                        )

                    with (
                        patch.object(voice, "mark"),
                        patch.object(voice.subprocess, "Popen", side_effect=stub),
                    ):
                        voice.watch(p)

    def test_ids(self):
        for reply in ("ok stale\n", "no d2\n", ""):
            r, w = os.pipe()
            os.write(w, reply.encode())
            os.close(w)
            with os.fdopen(r, "rb") as fh, open(os.devnull, "wb") as null:
                self.assertFalse(voice.handover(null.fileno(), "d2", fh))
                self.assertFalse(voice.handover(null.fileno(), "bad\nid", fh))


if __name__ == "__main__":
    unittest.main()
