"""Offline voice and simulated device test. Pass --deepseek for billed synthetic
text only. Hardware access is denied even during the optional cloud test.
No recording or audio playback. Run on the Mac in the application's venv.
"""

import argparse
import json
import os
import tempfile
import time
from collections import deque
from pathlib import Path
from unittest.mock import patch

import numpy as np

import assistant
import skills
from bench_voice import wave_fixture
from duplex import Conversation
from duplex_audio import pcm
from keys_local import HOME
from recall import SessionMemory, WakeMemory

SCRIPT = [
    ("介绍苏州的园林和街道，用五句话", 0, "苏州"),
    ("等一下，换成南京", 38, "南京"),
    ("换成上海", 16, "上海"),
    ("帮我开一下电视，接着说", 35, "resume"),
    ("顺便把客厅灯关了，再打开空调", 41, "resume"),
    ("我今天开会的时候总被打断，只想和你聊聊", 30, "chat"),
    ("我在意的是我说了半天，没人听到。", 0, "chat"),
    ("电视现在开着吗", 0, "state"),
    ("你别关电视", 0, "no-effect"),
]


def plan(i):
    def action(label, device, verb):
        return {
            "id": "sim-" + device,
            "name": "home_switch",
            "args": json.dumps(
                dict(device=device, power=verb, quote=label, after="resume"), ensure_ascii=False
            ),
        }

    if i == 3:
        return {"calls": [action("开一下电视", "tv", "on")]}
    if i == 4:
        return {"calls": [action("把客厅灯关了", "living_light", "off"), action("打开空调", "ac", "on")]}
    if i == 7:
        return {
            "calls": [
                {
                    "id": "sim-read",
                    "name": "read_home",
                    "args": json.dumps({"device": "tv", "field": "power"}),
                }
            ]
        }
    return {
        "answer": [
            "苏州有很多园林。",
            "南京有老城墙。",
            "上海有外滩。",
            "",
            "",
            "我听到了。",
            "你很认真地准备了。",
            "",
            "好，先不动。",
        ][i]
    }


def packet(data):
    a = pcm(data)
    return (
        np.column_stack((a[:, :6].sum(axis=1, dtype="<i4"), a[:, 6:].sum(axis=1, dtype="<i4")))
        .astype("<i4")
        .tobytes()
    )


class Stream:
    def __init__(self, c):
        self.c = c
        self.sent = []
        self.actions = []
        self.heard = []
        self.i = 0
        self.queue = deque()
        self.last = time.monotonic()
        self.tape = {}
        for i, (line, level, _) in enumerate(SCRIPT[1:], 1):
            lo = level or 30
            arr, mic, _, _ = wave_fixture(c.front, line, lo, i % 4, level > 0, i, 1.35)
            self.tape[i] = (arr, mic)
        self.started = None
        self.expect = 1
        self.active = False

    def asr(self, samples):
        q = assistant.transcribe(samples)
        self.heard.append(q)
        return q

    def act(self, k, **kwargs):
        self.actions.append(k.action)
        return skills.Outcome("模拟设备回执。", accepted=True)

    def send(self, op, n=0, text=""):
        self.sent.append((op, n))
        if op == "hold":
            self.cut = self.pos + 1280
            return True
        if op not in ("speak", "release"):
            return True
        q = SCRIPT[self.i][2]
        print(
            json.dumps(
                {
                    "case": self.i,
                    "event": op,
                    "turn": n,
                    "heard": self.heard[-1] if self.heard else None,
                    "text": text[:75],
                    "actions": list(self.actions),
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        if q == "resume":
            assert op == "release" and n == 3
        else:
            assert op == "speak"
            if self.i < 3:
                assert q in text
            if q == "state":
                assert "开着" in text
            self.queue.append({"kind": "playing", "n": n})
        if self.i == 3:
            assert self.actions == ["tv_on"]
        if self.i >= 4:
            assert self.actions == ["tv_on", "living_light_off", "ac_on"]
        self.i += 1
        if self.i == len(SCRIPT):
            self.queue.extend([{"kind": "done", "n": n}, {"kind": "closed"}])
            return True
        if not SCRIPT[self.i][1]:
            self.queue.append({"kind": "done", "n": n})
        self.pos = 0
        self.active = True
        self.cut = 10**7
        self.started = time.monotonic()
        return True

    def event(self, timeout):
        if self.queue:
            return self.queue.popleft()
        if not self.active:
            time.sleep(0.006)
            if time.monotonic() - (self.started or self.last) > 28:
                raise TimeoutError("no next response")
            return {"kind": "audio", "pcm": bytes(2560)}
        arr, mic = self.tape[self.i]
        i = self.pos
        self.pos += 320
        chunk = arr[i : i + 320].copy()
        if i >= self.cut:
            chunk[:, :6] -= mic[i : i + 320, None]
            chunk[:, 6:] = 0
        if self.pos >= len(arr):
            self.active = False
        return {"kind": "audio", "pcm": packet(chunk)}


def run(live):
    with (
        tempfile.TemporaryDirectory() as td,
        SessionMemory(td),
        patch.dict(os.environ, LX06_KEYS=str(HOME), LX06_PANEL="0"),
        patch.object(assistant.audio, "remote", side_effect=AssertionError("No SSH")),
        patch("home_port.Home.read", return_value="米家显示电视开着。"),
        patch("native.read", return_value="模拟只读结果。"),
        patch("speaker_queries.read", return_value="模拟读数。"),
    ):
        c = Conversation(
            Path(td),
            lambda _: None,
            recognize=lambda _: None,
            agent=True,
            execute=lambda *x: None,
            acquire=lambda: True,
            memo=WakeMemory(td, os.getpid()),
        )
        p = Stream(c)
        c.execute = p.act
        c.asr = p.asr
        assistant.recognizer()
        try:
            c.gate.set()
            if live:
                c.start_model()
            with patch("assistant.respond", side_effect=lambda *a, **kw: plan(p.i)):
                c.new_turn(SCRIPT[0][0]).result(timeout=30)
                c.interact(p, c.turn)
            assert p.i == len(SCRIPT), (p.i, p.heard, p.sent)
            assert not list(Path(td).glob("*.json"))
            print("PASS", len(p.heard), "spoken turns", len(p.actions), "mocked operations")
        finally:
            c.close()


def check_interruption_timing():
    """Sweep alignment of 20 ms audio packets and the 32 ms neural vote.

    Keep the audio front end running between the first two corrections.
    Different ASR / playback delays must not drop the second interruption.
    """
    from duplex_audio import FrontEnd, Speech

    reference = FrontEnd()

    def fixture(k):
        word, level, _ = SCRIPT[k]
        raw, echo, start, stop = wave_fixture(reference, word, level, k % 4, True, k, 1.35)
        original = packet(raw)
        raw[:, :6] -= echo[:, None]
        raw[:, 6:] = 0
        return original, packet(raw), start, stop

    tapes = [fixture(k) for k in (1, 2)]

    def play(front, clip):
        before, after, onset, finish = tapes[clip]
        seg = Speech()
        hold = len(before)
        began = None
        for offset in range(0, len(before), 2560):
            signal, voice, active = front.process(
                (before if offset < hold else after)[offset : offset + 2560]
            )
            kind = seg.frame(signal, voice, active, front.laststats["neural"])
            if kind == "start":
                hold = offset + 12800
                began = (offset // 8 + 320 - onset) // 16
            elif kind:
                assert (
                    kind == "end"
                    and began is not None
                    and -40 <= began <= 560
                    and offset // 8 + 320 >= finish - 2880
                ), (clip, kind, began)
                return began, offset + 2560
        raise AssertionError("missed interruption")

    lags = []
    for gap in range(148):
        front = FrontEnd()
        _, end = play(front, 0)
        for pos in range(end, end + gap * 2560, 2560):
            front.process(tapes[0][1][pos : pos + 2560] or bytes(2560))
        lag, _ = play(front, 1)
        lags.append(lag)
    print("PASS", len(lags), "gaps, second detection ms", np.percentile(lags, [10, 50, 90]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--deepseek", action="store_true")
    mode.add_argument("--spacing", action="store_true")
    options = parser.parse_args()
    if options.spacing:
        check_interruption_timing()
    else:
        run(options.deepseek)
