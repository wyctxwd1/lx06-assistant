"""LX06 local double-talk frontend. No sockets, no files containing captured audio."""

import re
from collections import deque
from pathlib import Path

from runtime_paths import ARM_LINUX

if not ARM_LINUX:
    import numpy as np
    import webrtcvad

    from echo import RATE, Cancel, pcm

# 20ms/16k per packet, 6 physical inputs and the two playback references.
NS = 320
PACKET = NS * 8 * 2


def power(x):
    return float(np.sqrt(np.mean(x * x)))


def clean(q):
    return re.sub(r"[\s，。？！、,.!?：:‘’“”'…]+", "", q).lower()


def looks_like_echo(heard, spoken):
    from difflib import SequenceMatcher

    a, b = clean(heard), clean(spoken)
    if not a or not b:
        return False
    if a in b:
        return True
    if len(a) < 4:
        return False
    matcher = SequenceMatcher(None, a, b, autojunk=False)
    n = sum(k.size for k in matcher.get_matching_blocks() if k.size > 1)
    return n >= 0.71 * len(a)


def voice_pcm(samples):
    if ARM_LINUX:
        return b"".join(samples)
    if not samples:
        return b""
    x = np.concatenate(samples)
    # Remove DC and low-frequency room rumble. Keep a stable gain within a turn.
    X = np.fft.rfft(x)
    hz = np.fft.rfftfreq(len(x), 1 / 16000)
    X *= np.clip((hz - 70) / 90, 0, 1)
    y = np.fft.irfft(X, n=len(x))
    p = max(float(np.percentile(np.abs(y), 99.93)), 1)
    return pcm(y * min(750, 19900 / p)).tobytes()


class Reference:
    """Align the measured speaker response without learning the user's voice.

    Hold four milliseconds of both signals to compare either sign of skew.
    Match by normalized correlation so a louder, offset transient cannot win.
    Only highly coherent **playback** frames are allowed to update the delay.
    """

    def __init__(self, radius=64):
        self.radius = radius
        self.ear = np.zeros(radius, dtype=np.float32)
        self.ref = np.zeros(radius, dtype=np.float32)
        self.predicted = np.zeros(2 * radius, dtype=np.float32)
        self.shift = radius
        self.gain = 1.0
        self.matches = deque(maxlen=5)
        self.fit = 0.0
        self.spread = 0.02
        self.quality = deque(maxlen=135)

    def align(self, mic, ref, estimate):
        n = self.radius
        x = np.concatenate((self.ear, mic[:-n]))
        y = np.concatenate((self.predicted, estimate))
        wire = np.concatenate((self.ref, ref[:-n]))
        self.ear = mic[-n:].copy()
        self.ref = ref[-n:].copy()
        self.predicted = estimate[-2 * n :].copy()
        self.fit = 0.0
        just_echo = False
        probe = x - x.mean()
        xx = float(probe @ probe)
        if xx > NS and float(y @ y) > NS * 4:
            xy = np.correlate(y, probe, "valid")
            prefix = np.empty(len(y) + 1, np.float64)
            prefix[0] = 0
            np.cumsum(y * y, dtype=np.float64, out=prefix[1:])
            sums = np.cumsum(y, dtype=np.float64)
            means = sums[NS - 1 :].copy()
            means[1:] -= sums[:-NS]
            yy = np.maximum(prefix[NS:] - prefix[:-NS] - means**2 / NS, 1.0)
            projected = xy * xy / yy
            k = int(np.argmax(projected))
            explained = float(projected[k]) / xx
            gain = float(xy[k] / yy[k])
            if explained >= 0.84 and 0.25 <= gain <= 3.5:
                if xx > NS * 24**2:
                    self.fit = min(1.0, explained)
                self.matches.append((k, gain))
                if len(self.matches) < 4 and explained >= 0.91:
                    # A confident initial delay keeps the first far-end
                    # transient out of the adaptive canceller's reference.
                    self.shift, self.gain = k, gain
                if sum(1 for pos, _ in self.matches if pos == k) >= 3:
                    self.shift = k
                    gains = sorted(g for pos, g in self.matches if pos == k)
                    self.gain = gains[len(gains) // 2]
                # A correlated waveform with only the microphone noise left.
                # A simultaneous softer, uncorrelated voice keeps its residual.
                residual = max(0.0, xx - projected[k])
                if xx > NS * 42**2:
                    self.quality.append(residual / xx)
                    if len(self.quality) >= 10:
                        self.spread = sorted(self.quality)[len(self.quality) // 3]
                if self.spread > 0.0004:
                    just_echo = (
                        explained >= 0.985 and residual <= NS * 20**2
                    ) or residual <= NS * 5.0**2
                else:
                    just_echo = (explained >= 0.995 and residual <= NS * 8**2) or residual <= NS * 3.6**2
        return x, wire, y[self.shift : self.shift + NS] * self.gain, bool(just_echo)


class FrontEnd:
    def __init__(self, ir=None):
        path = Path(__file__).resolve().parent / "dsp/lx06-ir.npy"
        measured = path.parent.parent / "lx06-echo.f32"
        if ir is not None:
            choices = [ir]
        else:
            choices = [np.load(str(path), allow_pickle=False)]
            if measured.is_file():
                choices.insert(0, np.fromfile(measured, dtype="<f4"))
        for h in choices:
            if h.shape != (768,) or not np.all(np.isfinite(h)) or not (0 < np.linalg.norm(h) < 8):
                raise ValueError("Invalid acoustic profile")
        self.h = choices[0].astype(np.float32)
        self.prior = np.zeros(len(self.h) - 1, dtype=np.float32)
        self.paths = [(h.astype(np.float32), Reference()) for h in choices]
        self.preferred = 0
        self.vote = 0.0
        self.compared = 0
        self.alignment = self.paths[0][1]
        self.cancel = Cancel()
        self.last = 0.0
        self.vad = webrtcvad.Vad(2)
        import sherpa_onnx as so

        config = so.VadModelConfig()
        config.silero_vad.model = str(path.parent / "silero_vad.onnx")
        config.silero_vad.threshold = 0.35
        config.silero_vad.min_speech_duration = 0.096
        config.silero_vad.min_silence_duration = 0.20
        config.silero_vad.max_speech_duration = 16.0
        config.num_threads = 1
        config.sample_rate = RATE
        self.neural = so.VoiceActivityDetector(config, buffer_size_in_seconds=19)
        self.agc = 15.0
        self.noise = deque(maxlen=130)
        self.window = np.hanning(NS).astype(np.float32)
        self.leak = np.zeros(77, np.float32)
        self.playing_age = 0
        self.tail = 0
        self.refmax = 0.0
        self.count = self.refcount = 0
        self.maxima = np.zeros(4)
        self.laststats = {}

    def process(self, chunk):
        if len(chunk) == PACKET // 2:
            sums = np.frombuffer(chunk, dtype="<i4").reshape((NS, 2)).astype(np.float32)
            m, ref = sums[:, 0] / 6, sums[:, 1] / 2
        else:
            data = np.frombuffer(chunk, dtype="<i2").reshape((NS, 8)).astype(np.float32)
            m = data[:, :6].mean(axis=1)
            ref = data[:, 6:].mean(axis=1)
        u = np.concatenate((self.prior, ref))
        aligned = [
            refpath.align(m, ref, np.convolve(u, coeffs, "valid")) for coeffs, refpath in self.paths
        ]
        self.prior = u[-len(self.prior) :].copy()
        # Choose from fixed local calibrations only. Compare the residuals of
        # well-explained playback windows. Lock for the rest of this wake.
        if len(self.paths) == 2:
            a, b = [item[1].fit for item in self.paths]
            if max(a, b) >= 0.84:
                self.compared += 1
                self.vote = 0.97 * self.vote + (b - a) / max(1e-4, 2 - a - b)
                if abs(self.vote) > 0.33:
                    self.preferred = int(self.vote > 0)
        m, ref, estimate, just_echo = aligned[self.preferred]
        self.alignment = self.paths[self.preferred][1]
        if len(self.paths) == 2 and (abs(self.vote) > 6 or self.compared >= 36):
            self.paths = [self.paths[self.preferred]]
            self.preferred = 0
        err = m - estimate
        if self.alignment.spread > 0.0004:
            err -= np.mean(err)

        post = np.concatenate([self.cancel.step(err[s : s + 160], ref[s : s + 160]) for s in (0, 160)])
        r = power(ref)
        self.count += 1
        if r > 4:
            self.tail = 9
            self.refcount += 1
        else:
            self.tail = max(0, self.tail - 1)
        active = self.tail > 0
        self.refmax = max(r, self.refmax * 0.74)
        out = post if active else m
        high = out - 0.965 * np.r_[np.float32(self.last), out[:-1]]
        self.last = float(out[-1])

        # Separate the voice band from subsonic noise and the high-frequency
        # PDM floor. A digital loopback is reliable even when playback stalls.
        def band(x):
            f = np.fft.rfft(x)
            return np.sqrt(np.sum(np.abs(f[4:81]) ** 2) * 2) / NS

        br, bs, bm = map(float, (band(ref), band(out), band(m)))
        e = power(high)
        speech = self.vad.is_speech(pcm(high * min(490, 1150 / max(e, 2))).tobytes(), 16000)
        floor = (
            1.9 if len(self.noise) < 8 else min(18.0, max(0.9, sorted(self.noise)[len(self.noise) // 5]))
        )
        if not active:
            self.noise.append(min(10, bs))
        strong = bs >= max(3.0, floor * 1.9) and e >= 1.18
        if active:
            strong = bs >= max(7.0, floor * 2.7, 0.154 * bm, 0.067 * self.refmax) and e >= max(
                2.9, 0.017 * br
            )
        # Once echo cancellation has converged, a quieter syllable can still
        # be part of a genuine correction. Keep a strict startup gate.
        self.playing_age = self.playing_age + 1 if active else 0
        softer = (
            active
            and self.playing_age >= 20
            and bs >= max(5.0, floor * 2.0, 0.10 * bm, 0.035 * self.refmax)
            and e >= max(1.8, 0.010 * br)
        )
        if active and self.alignment.spread > 0.0004:

            def levels(signal):
                return np.abs(np.fft.rfft(signal * self.window)[4:81]) / NS

            p = levels(estimate)
            predicted = np.maximum.reduce([p[1:-1], p[:-2], p[2:]])
            self.leak = np.maximum(self.leak * 0.48, p)
            residual = np.maximum(levels(out)[1:-1] - (0.33 * predicted + 0.11 * self.leak[1:-1]), 0.0)
            near = np.linalg.norm(residual) * 2.31
            if near < max(4.6, floor * 1.85, 0.026 * self.refmax, 0.025 * bm):
                strong = softer = False
        else:
            self.leak.fill(0.0)
        if active and just_echo:
            strong = softer = False
        self.agc = max(bs, self.agc * 0.945, 6)
        filtered = out - np.mean(out)
        self.neural.accept_waveform(np.clip(filtered * (0.095 / self.agc), -1, 1).astype(np.float32))
        neural = self.neural.is_speech_detected()
        while not self.neural.empty():
            self.neural.pop()
        self.maxima = np.maximum(self.maxima, (bm, br, bs, e))
        self.laststats = dict(
            active=active,
            echo=just_echo,
            ref=br,
            mic=bm,
            voice=bs,
            hi=e,
            floor=floor,
            vad=speech,
            strong=strong,
            softer=softer,
            neural=neural,
        )
        return out, bool((strong or softer) and speech), active


if ARM_LINUX:
    from speech_linux import LinuxInput

    FrontEnd = LinuxInput


class Speech:
    """Retain a short pre-roll, start once, then wait through natural pauses."""

    def __init__(self):
        self.frames = deque(maxlen=36)
        self.recent_voice = deque(maxlen=45)
        self.patient = False
        self.neural_run = 0
        self.neural_gap = 0
        self.hits = deque(maxlen=15)
        self.captured = []
        self.silence = 0
        self.voiced = 0
        self.no_speech = 0
        self.started = False
        self.overlap = False

    def frame(self, signal, voiced, playing, neural=True):
        self.frames.append(signal)
        self.hits.append(bool(voiced))
        self.recent_voice.append(bool(voiced))
        self.neural_run = self.neural_run + 1 if neural else 0
        self.neural_gap = 0 if neural else self.neural_gap + 1
        if not self.started:
            # Sustained evidence from both detectors is stronger than
            # a single neural hit at a loud reference peak.
            needed = 4
            recent = voiced
            if playing:
                recent_hits = list(self.hits)[-8:]
                # Silero advances 32 ms at a time, audio arrives every 20 ms.
                # Preserve a compact 100 ms burst through a delayed neural
                # vote. Sparse noise cannot qualify for the extension.
                burst = any(len(recent_hits) >= n and all(recent_hits[-n : 5 - n]) for n in (7, 8))
                recent = any(recent_hits[-3:]) or burst
                if self.neural_run < 5:
                    needed = 5 if burst or sum(recent_hits[-6:]) >= 5 else 6
            if sum(self.hits) < needed or not recent or not neural:
                return ""
            self.started = True
            # Recover the onset of short phrases spoken under the playback.
            first = list(self.hits).index(True)
            lead = 20 if playing else 8
            start = max(0, len(self.frames) - len(self.hits) + first - lead)
            self.captured = list(self.frames)[start:]
            self.voiced = sum(self.hits)
            self.overlap = playing
            return "start"
        self.captured.append(signal)
        if voiced:
            self.voiced += 1
            self.silence = 0
        else:
            self.silence += 1
        # Distinguish a short correction from a thought with a natural
        # mid-clause pause. The endpoint is separate from the 30s follow-up.
        if self.patient:
            tail, quiet_limit = (55, 44) if self.voiced < 180 else (68, 58)
        elif self.voiced < 76:
            tail, quiet_limit = (22 if self.overlap else 25), 18
        elif self.voiced < 180:
            tail, quiet_limit = (29 if self.overlap else 36), 26
        else:
            tail, quiet_limit = 54, 43
        # A brief echo can tentatively pause playback. Drop a weak
        # candidate once there has been no supporting voice for 200 ms.
        # A long, deliberate pause remains possible after real speech.
        if self.overlap and self.voiced < 9 and self.silence >= 10 and self.neural_gap >= 6:
            return "discard"
        # A one-word false start ("等等，…") is often followed by a
        # second phrase. Allow a small extension only on very short speech.
        if self.overlap and self.voiced < 28 and not self.patient:
            tail, quiet_limit = 31, 26
        self.no_speech = 0 if neural or sum(self.hits) >= 7 else self.no_speech + 1
        # A steady fan can hold WebRTC open, even with no neural speech
        # for almost a second. Preserve continuous speech on detector dropout.
        if (
            self.overlap
            and not self.patient
            and len(self.captured) < 185
            and self.neural_gap >= 45
            and sum(self.recent_voice) <= 32
        ):
            self.silence = max(self.silence, self.neural_gap)
            return "end" if self.voiced >= 9 else "discard"
        if self.no_speech >= quiet_limit:
            self.silence = max(self.silence, self.no_speech)
        if self.silence >= tail or self.no_speech >= quiet_limit or len(self.captured) >= 1500:
            return "end" if self.voiced >= 9 else "discard"
        return ""

    def finish(self):
        # The longer silence for an unfinished thought belongs to the turn
        # detector, not to the transcriber. Retain ~180ms for quiet endings.
        trim = max(0, self.silence - 9)
        return voice_pcm(self.captured[:-trim] if trim else self.captured)
