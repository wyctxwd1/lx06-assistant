"""Reproducible offline LX06 voice benchmark, using synthetic speech only.
No microphone, device actions, network or API. On Mac run with Python 3.12.
Results are simulation timings (20ms packets), not speaker round-trip times.
"""

import json
import time
from functools import lru_cache
from unittest.mock import patch

import numpy as np

import assistant
from duplex_audio import FrontEnd, Speech, clean, pcm, power
from test_dialog import synth


@lru_cache(maxsize=24)
def sample(text):
    wave = np.frombuffer(synth(text), "<i2").astype(np.float32)
    # Trim synthetic file padding to a reproducible approximate human speech boundary.
    frames = wave[: len(wave) // 160 * 160].reshape(-1, 160)
    rms = np.sqrt(np.mean(frames**2, axis=1))
    active = np.flatnonzero(rms > max(65, np.max(rms) * 0.04))
    return wave[active[0] * 160 : (active[-1] + 1) * 160]


SCRIPT = [
    ("等等，改成南京", "南京"),
    ("换成上海", "上海"),
    ("改成北京", "北京"),
    ("先停一下", "停"),
    ("再加三呢", "加"),
    ("把客厅灯关了", "客厅灯"),
    ("帮我打开一下电视，你继续说", "电视"),
    ("我今天有点累，只想聊聊", "累"),
]
REFERENCE = (
    "这里是江南水乡，拙政园里有很多值得一看的地方。走到桥边就能看到白墙黑瓦。山塘街一带的小吃也很有名。"
)


def wave_fixture(front, word, level, shift, playback, seed, noise):
    rng = np.random.default_rng(seed)
    near = sample(word) if word else np.zeros(40000, np.float32)
    start = 320 * (32 + seed % 13)
    stop = start + len(near)
    size = (stop + 48000) // 320 * 320
    ref = np.resize(np.roll(sample(REFERENCE), 3001 * seed), size)
    ref = ref * (1550 / max(np.max(abs(ref)), 1) if playback else 0)
    mic = np.roll(np.convolve(ref, front.h, "full")[:size], shift)
    arr = rng.normal(0, noise, (size, 8)).astype("float32")
    arr[:, 6:] = ref[:, None]
    arr[:, :6] += mic[:, None]
    for i, lag in enumerate([0, 1, 2, 4, 2, 1]):
        arr[start + lag : stop + lag, i] += near * (level / max(1, power(near)))
    return arr, mic, start, stop


def trial(front, word, target, level, shift, playback, seed, noise=0.8):
    arr, mic, start, stop = wave_fixture(front, word, level, shift, playback, seed, noise)
    size = len(arr)
    segment = Speech()
    on = None
    end = None
    spoken = ""
    elapsed = None
    for k in range(0, size, 320):
        out, h, r = front.process(pcm(arr[k : k + 320]))
        ev = segment.frame(out, h, r, front.laststats["neural"])
        if ev == "start":
            on = (k + 320 - start) // 16
            # Mute the reference only after the actual hold, with 80ms playback tail.
            idx = k + 1600
            arr[idx:, :6] -= mic[idx:, None]
            arr[idx:, 6:] = 0
        if ev in ("end", "discard"):
            end = (k + 320 - stop) // 16
            if ev == "end" and word:
                t = time.monotonic()
                spoken = assistant.transcribe(segment.finish())
                elapsed = round(1000 * (time.monotonic() - t), 1)
            break
    ok = bool(
        word
        and target in clean(spoken)
        and on is not None
        and on >= -40
        and end is not None
        and end >= -180
    )
    return dict(
        word=word,
        target=target,
        level=level,
        shift=shift,
        playback=playback,
        seed=seed,
        hold_ms=on,
        end_ms=end,
        asr_ms=elapsed,
        synthetic_heard=spoken,
        ok=ok if word else on is None,
    )


def summary(rows):
    def stats(r, key):
        nums = [a[key] for a in r if a["ok"] and a[key] != None]
        return [round(float(np.percentile(nums, p))) for p in (50, 90)] if nums else []

    groups = {}
    for key, pred in [
        ("ordinary", lambda a: not a["playback"] and a["word"]),
        ("interrupt", lambda a: a["playback"] and a["level"] >= 32),
        ("weak", lambda a: a["playback"] and 0 < a["level"] < 32),
        ("no_user", lambda a: not a["word"]),
    ]:
        r = [a for a in rows if pred(a)]
        groups[key] = dict(
            n=len(r),
            passed=sum(a["ok"] for a in r),
            hold_ms=stats(r, "hold_ms"),
            end_ms=stats(r, "end_ms"),
        )
    return groups


def run():
    rows = []
    with patch.object(assistant.audio, "remote", side_effect=AssertionError("offline only")):
        assistant.recognizer()
        for level, shift, playback in [
            (20, 0, False),
            (16, 0, True),
            (24, 1, True),
            (36, 0, True),
            (46, 2, True),
            (70, 0, True),
        ]:
            f = FrontEnd()
            for i, (phrase, target) in enumerate(SCRIPT):
                # Same frontend throughout a conversation, including multiple changes.
                rows.append(trial(f, phrase, target, level, shift, playback, i + 1))
                for _ in range(28):
                    f.process(bytes(5120))
        for shift in [0, 1, -2, 3, 5, 7]:
            for i in [3, 6, 15]:
                rows.append(trial(FrontEnd(), "", "", 0, shift, True, i, 1.5))
        for noise in [1, 5, 10]:
            rows.append(trial(FrontEnd(), "", "", 0, 0, False, 1, noise))
    return dict(summary=summary(rows), samples=rows)


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False))
