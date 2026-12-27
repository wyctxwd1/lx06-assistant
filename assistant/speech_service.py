"""Speech choices owned by the user, outside the model's tools.

Local endpointing, interruption and echo filtering are identical with either
provider. Nothing calls ASR except a completed, accepted speech segment. No
credentials are sent through the speaker channel, no audio is saved.
"""

import base64
import threading
import time
from concurrent.futures import CancelledError, ThreadPoolExecutor
from dataclasses import dataclass

from diagnostics import trace
from model_session import SessionModel
from runtime_paths import ARM_LINUX, CORE


@dataclass(frozen=True)
class SpeechOptions:
    recognition: str = "local"
    voice: str = "xiaomi"

    def __post_init__(self):
        if self.recognition not in ("local", "deepseek") or self.voice not in (
            "xiaomi",
            "stella",
            "tide",
        ):
            raise ValueError("语音选项不受支持。")

    @classmethod
    def from_args(cls, args):
        # The user chooses the data boundary at launch. An environment
        # variable, model response or misheard utterance cannot enable it.
        valid = {"--task", "--deepseek-asr", "--stella", "--tide"}
        if set(args) - valid or len(args) != len(set(args)) or {"--tide", "--stella"} <= set(args):
            raise ValueError
        return cls(
            "deepseek" if "--deepseek-asr" in args else "local",
            "stella" if "--stella" in args else "tide" if "--tide" in args else "xiaomi",
        )

    @property
    def args(self):
        return (["--deepseek-asr"] if self.cloud_input else []) + (
            ["--" + self.voice] if self.cloud_output else []
        )

    @property
    def cloud_input(self):
        return self.recognition == "deepseek"

    @property
    def cloud_output(self):
        return self.voice != "xiaomi"

    def notice(self):
        hear = (
            "已选 DeepSeek 转写。将提交检测到的后续话音片段。"
            if self.cloud_input
            else "首句后的收音在语音主机本地转写。"
        )
        voice = "待朗读的文字交给 DeepSeek 合成。" if self.cloud_output else "回答由小米合成。"
        return (
            "正在连接小爱。首句由小米识别。"
            + hear
            + "提问和上下文交给 DeepSeek。"
            + voice
            + "请让家人知情。"
        )


class Opening:
    """One silent, bounded sentence. No audio can leave until the host admits it.

    Block the first packet in its own channel. That gives the producer
    backpressure and leaves all model/ASR and other voice channels independent.
    """

    def __init__(self, service, text, owner):
        self.text = text
        self.service = service
        self.owner = owner
        self.stop = threading.Event()
        self.ready = threading.Event()
        self.use = None
        self.sending = threading.Lock()
        self.deadline = time.monotonic() + 12
        self.future = service.primer.submit(self.prepare)

    def discard(self):
        self.stop.set()
        self.ready.set()

    def prepare(self):
        def forward(blob):
            while not self.ready.wait(0.04):
                if (
                    self.owner.is_set()
                    or self.service.stop.is_set()
                    or time.monotonic() >= self.deadline
                ):
                    raise InterruptedError
            with self.sending:
                if self.stop.is_set() or self.owner.is_set() or not self.use:
                    raise InterruptedError
                self.use(blob)

        try:
            if self.stop.is_set() or self.owner.is_set() or self.service.stop.is_set():
                raise InterruptedError
            return self.service.tts.request(
                {"text": self.text, "voice": self.service.options.voice},
                self.stop,
                self.deadline,
                audio=forward,
            )
        finally:
            self.use = None

    def admit(self, packet):
        self.use = packet
        self.ready.set()

    def wait(self):
        reply = self.future.result(timeout=max(0.01, self.deadline - time.monotonic()))
        if type(reply.get("bytes")) is not int or reply["bytes"] < 3200:
            raise ValueError
        return reply["bytes"]


class SpeechService:
    def __init__(self, home, options):
        self.options = options
        self.home = home
        self.stop = threading.Event()
        self.asr_failed = threading.Event()
        self.converter = None
        self.shared = None
        self.primer = ThreadPoolExecutor(max_workers=1) if options.cloud_output else None
        self.asr = self.client() if options.cloud_input else None
        self.tts = self.client() if options.cloud_output else None
        self.sender = ThreadPoolExecutor(max_workers=1) if self.tts else None

    def share(self, cloud):
        # Called before the first turn, while the individual clients are
        # still lazy. The wake controller owns the shared process lifetime.
        if self.asr:
            self.asr = cloud
        if self.tts:
            self.tts = cloud
        self.shared = cloud

    def client(self):
        client = SessionModel(self.home, [str(CORE), "--speech"])
        client.limit = 1300000
        return client

    def decode(self, frames):
        if not self.asr or self.stop.is_set() or self.asr_failed.is_set():
            raise InterruptedError
        try:
            return self._decode(frames)
        except Exception:
            # Never send a queued follow-up or replay a batch after a gap.
            self.asr_failed.set()
            trace(self.home, "ds_asr", ok=False)
            raise

    def _decode(self, frames):
        start = time.monotonic()
        if ARM_LINUX:
            from speech_linux import MonoConverter

            if self.converter is None:
                self.converter = MonoConverter()
            frames = self.converter.convert(frames)
        if not 3200 <= len(frames) <= 960000 or len(frames) % 2:
            raise ValueError
        if not frames.strip(b"\0"):
            return ""
        request = frames if self.shared else {"pcm": base64.b64encode(frames).decode("ascii")}
        out = self.asr.request(request, self.stop, start + 9)
        text = out.get("text")
        ok = (
            isinstance(text, str)
            and len(text) <= 500
            and type(out.get("duration")) is int
            and abs(out["duration"] - len(frames) // 32) <= 120
        )
        if not ok:
            raise RuntimeError("语音转写未完成。")
        trace(self.home, "ds_asr", ms=round(1000 * (time.monotonic() - start)), ok=True)
        return text.strip()

    def prepare_opening(self, text, owner):
        # Only complete sentences. Splitting a mid-sentence phrase between
        # two synthesizers creates an audible change in cadence.
        if (
            not self.shared
            or not self.primer
            or not 10 <= len(text) <= 34
            or not text.endswith(("。", "！", "？", "!", "?"))
        ):
            return None
        if owner.is_set() or self.stop.is_set():
            return None
        trace(self.home, "opening_queued")
        return Opening(self, text, owner)

    def start(self, link, n, turn):
        if not self.tts or link.streaming is not True or self.stop.is_set() or turn.cancel.is_set():
            return False
        opening = turn.opening
        if not link.send("stream", n):
            if opening:
                opening.discard()
            return False
        if opening:
            if (
                not turn.direct_reply
                or not turn.spoken.startswith(opening.text)
                or len(turn.spoken) - len(opening.text) < 6
                or opening.future.done()
                or time.monotonic() + 1 >= opening.deadline
            ):
                opening.discard()
                opening = None
        self.sender.submit(self._stream, link, n, turn.spoken, turn.cancel, opening)
        return True

    def _stream(self, link, n, text, cancel, opening=None):
        start = time.monotonic()
        count = 0

        def packet(blob):
            nonlocal count
            if self.stop.is_set() or cancel.is_set():
                raise InterruptedError
            b = base64.b64decode(blob, validate=True)
            if not 2 <= len(b) <= 3840 or len(b) % 2 or count + len(b) > 90 * 48000:
                raise ValueError
            if not link.send("pcm", n, blob):
                raise BrokenPipeError
            if count == 0:
                trace(self.home, "ds_audio", turn=n, ms=round(1000 * (time.monotonic() - start)))
            count += len(b)

        lead_size = 0

        def send_tail(blob):
            nonlocal lead_size
            if opening and not lead_size:
                lead_size = opening.wait()
                if count != lead_size:
                    raise ValueError
                trace(self.home, "opening_ready", turn=n, ms=round(1000 * (time.monotonic() - start)))
            packet(blob)

        try:
            if opening:
                opening.admit(packet)
                text = text[len(opening.text) :]
            out = self.tts.request(
                {"text": text, "voice": self.options.voice}, cancel, start + 22, audio=send_tail
            )
            if self.stop.is_set() or cancel.is_set():
                return
            if count < 3200 or out.get("bytes") != count - lead_size or opening and not lead_size:
                raise ValueError
            if not link.send("finish", n, str(count)):
                raise BrokenPipeError
            trace(self.home, "ds_tts", ms=round(1000 * (time.monotonic() - start)), turn=n, ok=True)
        except (ValueError, OSError, RuntimeError, CancelledError):
            if opening:
                opening.discard()
                # No packets after the terminal failure, even on a late header.
                with opening.sending:
                    opening.use = None
            if not self.stop.is_set() and not cancel.is_set():
                link.send("failed", n)
                trace(self.home, "ds_tts", turn=n, ok=False)

        finally:
            if opening:
                opening.discard()

    def cancel(self):
        self.stop.set()
        if self.shared:
            return
        if self.asr:
            self.asr.close()
        if self.tts:
            self.tts.close()

    def close(self):
        self.cancel()
        if self.sender:
            self.sender.shutdown(wait=True, cancel_futures=True)
        if self.primer:
            self.primer.shutdown(wait=True, cancel_futures=True)
        if self.converter:
            self.converter.close()
