"""Offline tests. Only synthetic sound; device and cloud I/O are mocked."""
from unittest.mock import patch
import os, audioop, tempfile, subprocess, wave
from pathlib import Path
def synth(q):
    with tempfile.TemporaryDirectory() as td:
        f=Path(td)/'s.wav'
        subprocess.run(["/usr/bin/say","-v","Tingting","--file-format=WAVE","--data-format=LEI16@16000","-o",str(f)],input=q.encode(),check=True)
        with wave.open(str(f)) as wf: return wf.readframes(wf.getnframes())
