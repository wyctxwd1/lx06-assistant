"""Foreground, bounded duplex session. Speech and conversation state stay in RAM.

The remote player only receives text for the foreground turn. Media starts only after capture closes. Inline tools can run during an interruption.
"""

import json
import os
import resource
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path

import assistant as app
import skills
import voice_input
from action_scope import ActionScope
from conversation_policy import (
    ASK_NOW,
    CANCEL,
    CLEAR,
    DONE_FLOOR,
    END,
    FACTORY,
    FLOW,
    FRESH,
    HOLD_FLOOR,
    JOIN_PAUSE,
    MAX_TURNS,
    PATIENT,
    REPEAT,
    SESSION,
    SPACE,
    STORY_PAUSE,
    THANKS,
    TRAIL,
    WAIT,
    WAIT_FOR_ME,
    held_content,
    is_backchannel,
    split_spoken,
)
from diagnostics import trace
from duplex_audio import FrontEnd, Speech, clean, looks_like_echo
from home_port import Home
from speaker_link import SpeakerLink
from speech_service import SpeechOptions, SpeechService
from voice_turn import Turn


def panel(kind, message="", source="", links=None):
    if os.getenv("LX06_PANEL") == "1":
        event = dict(kind=kind, message=message[:800], source=source[:110], links=(links or [])[:3])
        try:
            os.write(1, (json.dumps(event, ensure_ascii=False) + "\n").encode())
        except BrokenPipeError:
            pass


def announce(text):
    return split_spoken(text)[0]


class Conversation:
    def __init__(
        self,
        home,
        mark,
        frontend=None,
        recognize=None,
        *,
        execute=None,
        receipt=None,
        acquire=None,
        memo=None,
        agent=False,
        speech=SpeechOptions(),
    ):
        self.home = Path(home)
        self.mark = mark
        self.front = frontend if frontend is not None else FrontEnd()
        self.speech = SpeechService(self.home, speech)
        self.asr = recognize or (self.speech.decode if speech.cloud_input else app.transcribe)
        self.preheat = recognize is None and not speech.cloud_input
        self.acquire = acquire
        self.devices = Home(self.home) if agent and execute is None else None
        self.execute = execute or skills.perform
        self.receipt = receipt or skills.speak_receipt
        self.book = {}
        self.memo = memo
        self.agent = agent
        self.model = None
        self.suspended = None
        self.gate = threading.Event()
        self.guard = threading.Lock()
        self.input_clear = threading.Event()
        self.input_clear.set()
        self.handed = False
        self.last_effect = {}
        self.forgetting = False
        self.turn = None
        self.sequence = 0
        self.pending = None
        self.mode = "idle"
        self.utterance = Speech()
        self.captures = []
        self.floor_since = None
        self.held = False
        self.overlap = False
        self.reference_count = 0
        self.window_stats = {}
        self.quiet_hits = self.neural_hits = 0
        self.peak = 0
        self.barge_count = 0
        self.failure_status = ""
        self.reopening = False
        self.has_started = False
        self.deadline = 0.0
        self.notice = None
        self.partial_grace = False
        self.last_audio = None
        self.last_response = self.last_full = self.remainder = ""
        self.pending_since = 0.0
        self.shutdown = False
        self.workers = ThreadPoolExecutor(max_workers=2)
        self.decoder = ThreadPoolExecutor(max_workers=1)
        self.confirmation = None
        self.reminded = False
        self.missing = None
        self.action = None
        self.patient = False
        self.listening_long = False
        self.fragment = ""
        self.retry = ""
        self.finish_after = False
        self.dialog = ""
        self.scope = None
        self.preheated = False
        self.recognizing_at = None
        self.answered_after = None
        self.synthesis_at = None
        self.revisions = ()

    def start_model(self):
        from model_session import SessionModel, WakeCloud

        if self.model is None:
            if self.speech.options.cloud_input or self.speech.options.cloud_output:
                self.model = WakeCloud(self.home)
                self.speech.share(self.model)
            else:
                self.model = SessionModel(self.home)

    def checkpoint(self):
        # Store only foreground, model-authored dialogue. Actions, their
        # confirmations and playback commands never cross physical wakes.
        if self.memo is None or not self.turn or self.turn.skill or self.turn.failure:
            return
        state = (self.turn.out or {}).get("state")
        if not state or not self.turn.sealed or state.get("pending") or self.forgetting:
            return
        topics = self.book.get("Topics") or []
        rows = (topics[0].get("Turns") or []) if topics else []
        if not rows or rows[-1].get("Q") != self.turn.query.strip() or rows[-1].get("Device"):
            return
        self.memo.save(self.book)

    def new_turn(self, q, *, narration=False):
        self.confirmation = None
        self.reminded = False
        if SPACE.search(q):
            self.patient = True
        self.turn = Turn(q, self.home, self.book)
        self.turn.progress = self.mark
        if self.agent:
            self.turn.controller = self
            self.book.pop("pending", None)
            if self.suspended:
                prior = self.suspended[0]
                st = (prior.out or {}).get("state")
                if st and not st.get("pending"):
                    self.turn.snapshot = deepcopy(st)
                    topics = self.turn.snapshot.get("Topics") or []
                    if (
                        topics
                        and topics[0].get("Turns")
                        and topics[0]["Turns"][-1].get("Q") == prior.query.strip()
                    ):
                        topics[0]["Turns"][-1]["Interrupted"] = True
                        topics[0]["Turns"][-1]["Cursor"] = prior.played_chars
        if not narration:
            self.turn.inherit_unanswered(self.revisions)
        self.revisions = ()
        self.turn.narration = narration
        self.pending = self.workers.submit(self.turn.run)
        self.mode = "thinking"
        self.pending_since = time.monotonic()
        return self.pending

    def say(self, link):
        if self.sequence >= MAX_TURNS or self.turn.cancel.is_set():
            return False
        t = self.turn
        self.pending = None
        if (t.skill and t.skill.confirm) or t.missing:
            # Household confirmations are independent of the previous topic.
            self.book.clear()
            self.last_full = self.remainder = self.retry = self.fragment = ""
            self.revisions = ()
            self.patient = False
        if t.skill and not t.skill.confirm:
            self.action = (t.skill, False)
            return False
        if not t.spoken:
            return False
        self.flush_window()
        self.sequence += 1
        self.mode = "loading"
        self.pending_since = time.monotonic()
        self.synthesis_at = self.pending_since
        self.last_response = t.spoken
        if t.out.get("forget"):
            panel("clear")
        if not self.reopening:
            panel("answer", t.out["answer"], t.out.get("source", "助手"), t.out.get("links"))
        self.reopening = False
        self.mark(t.out.get("source", "助手") + " · 准备播报")
        if self.speech.options.cloud_output:
            return self.speech.start(link, self.sequence, t)
        return link.send("speak", self.sequence, t.spoken)

    def local(self, link, message, source="本地"):
        self.turn = Turn("", self.home, self.book)
        self.turn.local(message, source)
        return self.say(link)

    def listen(self, period=None):
        self.mode = "waiting"
        self.notice = None
        self.deadline = time.monotonic() + (
            period if period is not None else (PATIENT if self.patient else WAIT)
        )
        self.pending = None

    def completed(self, now):
        t = self.turn
        t.seal()
        self.checkpoint()
        self.held = False
        if t.missing:
            if self.floor_since is None:
                self.missing = (t.missing, now + WAIT)
        elif t.skill and t.skill.confirm:
            # Speech that began before the prompt finished is not consent.
            if self.floor_since is None:
                self.confirmation = (t.skill, now + 10)
        elif t.failure:
            self.retry = t.query
        else:
            self.last_full = t.out["answer"]
            self.remainder = t.rest
            self.retry = ""
        if self.finish_after or self.sequence >= MAX_TURNS:
            return False
        window = 10 if self.confirmation else (PATIENT if self.patient else WAIT)
        self.listen(window)
        if self.confirmation:
            self.mark("正在听，请在 10 秒内确认或取消。")
        else:
            self.mark(f"可以直接追问，安静 {window:g} 秒后结束。")
        return True

    def release_suspended(self, link, hint=None):
        """Resume only the original live decoder. A paused plan never owns playback."""
        old, mode, n = self.suspended
        if n != self.sequence:
            return False
        self.suspended = None
        self.turn = old
        self.revisions = ()
        if hint:
            state = (old.out or {}).get("state")
            if isinstance(state, dict):
                state["recent_task"] = hint
        if mode == "done":
            self.held = False
            trace(self.home, "resumed_at_end", turn=n)
            return self.completed(time.monotonic())
        self.mode = mode
        self.pending_since = time.monotonic()
        trace(self.home, "resumed", turn=n)
        return self.resume(link)

    def drop_suspended(self, link):
        old, mode, n = self.suspended
        self.suspended = None
        old.seal(interrupted=mode != "done")
        if (
            old.sealed
            and old.out
            and old.out.get("state")
            and self.memo
            and not old.out["state"].get("pending")
            and not self.forgetting
        ):
            self.memo.save(old.out["state"])
        old.abort()
        if mode != "done":
            link.send("interrupt", n)
        self.held = False
        self.barge_count += 1
        trace(self.home, "replaced", turn=n)

    def abandon_plan(self):
        # Same policy whether a previous decoder is held or the current
        # question was asked while quiet. No old effect or proposed answer
        # is permitted to take the floor after this point.
        t = self.turn
        t.abort()
        self.revisions = () if t.narration else (*t.revisions, t.query)[-2:]
        if self.pending:
            self.pending.cancel()
        self.pending = None
        trace(self.home, "superseded", turn=self.sequence)

    def interrupt(self, link):
        # A real utterance supersedes the old generation, including a model call
        # that may have finished while local speech recognition was in flight.
        if self.suspended:
            self.drop_suspended(link)
        if self.mode in ("playing", "loading"):
            self.turn.seal(interrupted=True)
            self.checkpoint()
            if not self.turn.skill and not self.turn.failure:
                self.last_full = self.turn.out.get("answer", "")
                self.remainder = self.turn.rest
            self.turn.abort()
            link.send("interrupt", self.sequence)
            self.barge_count += 1
        elif self.mode == "thinking":
            self.abandon_plan()
        self.pending = None
        self.finish_after = False
        self.held = False
        self.listen()

    def resume(self, link):
        self.answered_after = None
        if self.held and not self.suspended:
            self.held = False
            self.pending_since = time.monotonic()
            trace(self.home, "release", turn=self.sequence)
            if not link.send("release", self.sequence):
                return False
        if self.mode == "playing":
            self.mark("正在回答，可以直接插话。")
        elif self.mode == "waiting":
            self.mark("正在听，不用再喊小爱。")
        elif self.mode == "thinking":
            self.mark("正在处理。")
        else:
            self.mark("准备播报。")
        return True

    def flush_window(self):
        if self.window_stats:
            trace(self.home, "vad_window", turn=self.sequence, **self.window_stats)
            self.window_stats = {}

    def audio(self, link, b):
        if not self.last_audio:
            trace(self.home, "audio_started", turn=self.sequence)
        self.last_audio = time.monotonic()
        sig, hit, active = self.front.process(b)
        self.reference_count += int(active)
        if not active:
            self.quiet_hits += int(hit)
            self.neural_hits += int(self.front.laststats["neural"])
            self.peak = max(self.peak, self.front.laststats["voice"])
        if not self.utterance.started:
            self.utterance.patient = self.listening_long
        state = self.utterance.frame(sig, hit, active, self.front.laststats["neural"])
        stats = self.window_stats
        for name, value in (
            ("frames", 1),
            ("reference", active),
            ("hits", hit),
            ("neural", self.front.laststats["neural"]),
            ("speech", hit and self.front.laststats["neural"]),
        ):
            stats[name] = stats.get(name, 0) + int(value)
        if state == "start" or stats["frames"] >= 125:
            self.flush_window()
        if state == "start":
            self.input_clear.clear()
            if self.pending and self.turn and self.turn.preparing:
                link.send("discard", self.sequence + 1)
                self.turn.prefix = ""
                self.turn.preparing = False
            trace(self.home, "speech_start", turn=self.sequence, paused=active)
            if self.floor_since is None:
                self.floor_since = self.last_audio
            self.overlap |= self.utterance.overlap
            if self.mode in ("loading", "playing") and not self.held:
                if not link.send("hold", self.sequence):
                    return False
                self.held = True
                trace(self.home, "hold", turn=self.sequence)
            self.mark("正在听你说。")
        if state in ("discard", "end"):
            trace(self.home, "speech_" + state, turn=self.sequence)
            self.recognizing_at = self.last_audio if state == "end" else None
            speech = self.utterance
            self.utterance = Speech()
            if state == "end":
                if self.speech.options.cloud_input and len(self.captures) >= 2:
                    self.failure_status = "已回待机 · 转写稍慢，已丢弃未处理的语音。"
                    trace(self.home, "asr_pressure", ok=False)
                    return False
                self.captures.append(self.decoder.submit(self.asr, speech.finish()))
                self.mark(
                    "正在处理 · DeepSeek 转写" if self.speech.options.cloud_input else "正在本地识别。"
                )
            elif not self.captures:
                self.input_clear.set()
                self.floor_since = None
                self.overlap = False
                return self.resume(link)
        return True

    def take_floor(self, body):
        """Open a bounded speaking turn without starting a new reply."""
        self.patient = True
        if body is not None:
            self.listening_long = True
            # A monologue is never the missing target of an older action.
            self.book.pop("pending", None)
            self.revisions = ()
            if body:
                self.fragment = "，".join(x for x in (self.fragment, body) if x)
        self.partial_grace = False
        self.listen(STORY_PAUSE if body and self.fragment else PATIENT)
        if self.suspended:
            trace(self.home, "waiting_silent", turn=self.sequence)
        if self.listening_long:
            trace(self.home, "listening_story", turn=self.sequence)
            self.mark("正在听，可以接着说。说「我说完了」后我再答。")
        else:
            self.mark("正在听，等你说完。")

    def accept(self, link, q, overlap=False):
        key = clean(q)
        playing = self.mode in ("playing", "loading")
        extra = {}
        if self.recognizing_at is not None:
            extra["ms"] = round(1000 * (time.monotonic() - self.recognizing_at))
            if key:
                self.answered_after = self.recognizing_at
        self.recognizing_at = None
        trace(self.home, "recognized", ok=bool(key), paused=playing, turn=self.sequence, **extra)
        if not key:
            if self.agent:
                # A confirmed speech segment with no usable transcript may
                # have been a cancellation. Never infer authorization from it.
                self.book.pop("pending", None)
                if not self.listening_long:
                    self.fragment = ""
                if self.mode == "thinking" and self.turn:
                    self.turn.action_cancel.set()
                    trace(self.home, "unclear_interruption", turn=self.sequence)
            return self.resume(link)
        if key in END and not self.confirmation:
            if self.memo and key in {
                "结束对话",
                "不聊了",
                "退出对话",
                "结束聊天",
                "不说了",
                "结束本次对话",
            }:
                self.forgetting = True
                self.memo.clear()
            return False
        if key in FACTORY:
            (self.home / "factory.request").touch(mode=0o600)
            return False
        if "小爱同学" in key:
            return False
        if key in CLEAR or key in FRESH:
            self.interrupt(link)
            self.forget()
            return self.local(
                link, "好，我们换个话题。" if key in FRESH else "好，刚才这段已经从这里清掉了。"
            )
        if not self.agent:
            from legacy_confirm import resolve

            handled = resolve(self, link, q, key, overlap)
            if handled is not None:
                return handled
        if key not in WAIT_FOR_ME and overlap and looks_like_echo(q, self.last_response):
            trace(self.home, "echo_filtered", turn=self.sequence)
            return self.resume(link)
        if (
            self.agent
            and self.suspended
            and self.mode == "waiting"
            and key in FLOW
            and not self.fragment
        ):
            # An explicit "wait" kept the player. No LLM call is needed to
            # undo that local pause, and no device command can be repeated.
            self.listening_long = False
            return self.release_suspended(link)
        if is_backchannel(key, playing, self.last_response) and key not in WAIT_FOR_ME:
            trace(self.home, "backchannel", turn=self.sequence)
            return self.resume(link)
        # Hold owns an exact audio position. Thinking is cancellable and
        # never takes ownership of that player until there is a replacement.
        body = held_content(q) if self.agent else ("" if HOLD_FLOOR.fullmatch(key) else None)
        pausing = body is not None or key in WAIT_FOR_ME
        suspendable = self.suspended or (
            playing and self.held and self.turn and not self.turn.skill and not self.turn.failure
        )
        if self.agent and suspendable and key not in CANCEL | THANKS | REPEAT:
            if self.suspended:
                if self.mode == "thinking":
                    self.abandon_plan()
            else:
                self.suspended = (self.turn, self.mode, self.sequence)
            self.listen()
        else:
            self.interrupt(link)
        if pausing:
            self.take_floor(body)
            return True
        if self.suspended:
            # An answer can arrive before the assistant finishes asking the
            # question. Don't resume that question after filling the slot.
            prior, phase, _ = self.suspended
            state = (prior.out or {}).get("state") or {}
            missing = state.get("pending")
            if missing:
                self.drop_suspended(link)
                if phase in ("playing", "done") and time.monotonic() < missing["until"]:
                    self.book["pending"] = deepcopy(missing)
        if key in CANCEL:
            self.book.pop("pending", None)
            trace(self.home, "cancelled", turn=self.sequence)
            self.fragment = ""
            self.revisions = ()
            self.listening_long = False
            self.listen()
            self.mark("已取消，正在听。")
            return True
        if self.listening_long and DONE_FLOOR.fullmatch(key):
            self.listening_long = False
            if self.fragment:
                fragment, self.fragment = self.fragment, ""
                return self.request(fragment, narration=self.agent)
            self.listen(PATIENT)
            return True
        if key in THANKS:
            self.finish_after = True
            return self.local(link, "不客气。")
        if key in REPEAT and self.last_full:
            self.revisions = ()
            self.fragment = ""
            return self.local(link, self.last_full, "再说一遍")
        if key in FLOW and self.remainder:
            self.revisions = ()
            self.fragment = ""
            return self.local(link, self.remainder, "接着读")
        if key in {"再试一次", "再试试", "重试", "再试一下"} and self.retry:
            q, self.retry = self.retry, ""
        else:
            q = voice_input.normalize(q)
            if not q:
                self.mark("本地过滤，未发给模型。")
                return False
        latest = clean(q)
        if self.fragment:
            q = self.fragment + "，" + q
            self.fragment = ""
        if self.listening_long:
            # Buffer the request locally after recognition, then let the
            # planner hear a single account. Never treat narration as consent.
            if len(q) > 1500:
                self.listening_long = False
                self.revisions = ()
                if self.suspended:
                    self.drop_suspended(link)
                return self.local(link, "这段太长了。能不能告诉我你最想说的那一部分？")
            asked = ASK_NOW.search(latest)
            if asked and asked.end() == len(latest):
                return self.request(q, narration=self.agent)
            self.fragment = q
            self.listen(STORY_PAUSE)
            self.mark("正在听，可分段讲。停顿 12 秒后回答，或说「我说完了」。")
            return True
        if TRAIL.search(clean(q)) and len(q) < 415:
            self.fragment = q
            self.partial_grace = False
            self.listen(JOIN_PAUSE)
            self.mark("正在听，等你接着说。")
            return True
        return self.request(q)

    def request(self, q, *, narration=False):
        self.listening_long = False
        self.mark("正在处理。")
        self.new_turn(q, narration=narration)
        return True

    def poll(self, link):
        if self.utterance.started:
            return True
        if self.captures:
            if self.speech.options.cloud_input and self.speech.asr_failed.is_set():
                self.failure_status = "已回待机 · 转写失败，已结束收音，没有重发。"
                return False
            if not all(task.done() for task in self.captures):
                return True
            try:
                parts = [(task.result() or "").strip() for task in self.captures]
                # A lost 'don't' on either side invalidates the whole batch.
                q = (
                    ""
                    if self.agent and not all(clean(piece) for piece in parts)
                    else "，".join(piece for piece in parts if piece)
                )
            except Exception:
                if self.speech.options.cloud_input:
                    self.failure_status = "已回待机 · 转写未完成，没有重发。"
                    return False
                q = ""
            overlap = self.overlap
            self.captures = []
            self.floor_since = None
            self.overlap = False
            keep = self.accept(link, q, overlap)
            if keep:
                self.input_clear.set()
            return keep
        if not self.pending or not self.pending.done():
            # Only the latest live candidate can use one speculative slot.
            # The speaker will compare it byte-for-byte with the final first
            # clause before playing anything. No early device permission.
            if (
                not self.speech.options.cloud_output
                and self.pending
                and self.turn.prefix
                and not self.turn.preparing
                and not self.turn.cancel.is_set()
                and getattr(link, "preparable", False) is True
                and self.sequence < MAX_TURNS
            ):
                self.turn.preparing = link.send("prepare", self.sequence + 1, self.turn.prefix)
                if self.turn.preparing:
                    trace(self.home, "prepare", turn=self.sequence + 1)
            return True
        try:
            result = self.pending.result()
        except Exception:
            result = None
        self.pending = None
        if not result:
            return False
        if self.turn.skill and self.turn.action_cancel.is_set():
            self.turn.skill = None
            self.turn.local("有句话没听清，先不切换播放。", "操作已暂停")
        if self.turn.out and self.turn.out.get("wait"):
            # No new player or content. Stay within one normal follow-up
            # window and never resume on a timer or replay a device command.
            if not self.suspended or self.suspended[2] != self.sequence:
                return False
            self.turn.abort()
            self.turn.clear()
            self.answered_after = None
            self.listen(WAIT)
            trace(self.home, "waiting_silent", turn=self.sequence)
            self.mark("正在听，原回答已暂停。可以说「继续」或换个话题。")
            return True
        if self.suspended:
            if self.turn.out.get("resume") and self.suspended[2] == self.sequence:
                if self.turn.out.get("receipt"):
                    panel("answer", self.turn.out["receipt"], "操作反馈")
                return self.release_suspended(link, self.turn.out.get("hint"))
            self.drop_suspended(link)
        return self.say(link)

    def wait_tick(self, now, end):
        # A mid-sentence pause does not grant permission to search or operate.
        left = int(min(end, self.deadline) - now + 0.999)
        if left <= 0:
            if not self.fragment:
                if self.confirmation:
                    self.confirmation = None
                    panel("answer", "确认超时，未执行。", "音箱 · 未提交")
                return False
            if TRAIL.search(clean(self.fragment)):
                if self.partial_grace:
                    return False
                self.partial_grace = True
                self.listen(WAIT - JOIN_PAUSE)
                self.mark("正在听，这句话还没说完。还可以接着说，不会自动搜索。")
                return True
            q, self.fragment = self.fragment, ""
            return self.request(q, narration=self.agent and self.listening_long)
        if left in (20, 10, 5, 4, 3, 2, 1) and self.notice != left:
            self.notice = left
            if self.confirmation:
                what = "确认或取消"
            elif self.fragment and self.listening_long:
                what = "继续讲，或说「我说完了」"
            elif self.fragment and not self.partial_grace:
                return True
            else:
                what = "直接接着说"
            self.mark(f"正在听，还剩 {left} 秒，可以{what}。")
        return True

    def interact(self, link, first, *, early=False):
        self.turn = first
        if first.listen_only and getattr(link, "prelisten", False) is True and not self.sequence:
            if not link.send("listen", 0):
                return
            self.listen(STORY_PAUSE if self.fragment else PATIENT)
            self.answered_after = None
            self.mark("正在听，可以分段讲。说「我说完了」后回应。")
            trace(self.home, "early_input")
        elif early:
            if not link.send("listen", 0):
                return
            self.mark("正在处理，可以接着说。")
            trace(self.home, "early_input")
        elif not self.say(link):
            return
        if self.preheat and not self.preheated:
            self.preheated = True
            self.decoder.submit(app.recognizer)
        end = time.monotonic() + SESSION
        while time.monotonic() < end:
            event = link.event(0.05)
            now = time.monotonic()
            kind = event["kind"]
            if kind in ("wake", "closed", "busy", "tts_error", "play_error", "expired"):
                trace(
                    self.home,
                    "link_" + kind,
                    turn=self.sequence,
                    code=getattr(getattr(link, "proc", None), "returncode", None),
                )
                if (
                    kind == "busy"
                    and not self.has_started
                    and self.sequence <= 1
                    and self.mode in ("thinking", "loading")
                    and self.floor_since is None
                ):
                    return "before_play_busy"
                if self.speech.options.cloud_output and kind in ("tts_error", "play_error"):
                    self.failure_status = "已回待机 · 这次朗读没完成，可在面板查看回答。"
                self.mark(
                    dict(
                        wake="新唤醒，已结束上一段。",
                        busy="通话、闹钟或媒体正在使用音箱。",
                        tts_error="音箱暂时没能合成语音。",
                        play_error="未能播放本轮。",
                    ).get(kind, "音箱连接已结束。")
                )
                return
            if kind == "audio" and not self.audio(link, event["pcm"]):
                return
            if event.get("n") == self.sequence:
                if kind == "part":
                    self.pending_since = now
                    spoken = self.suspended[0] if self.suspended else self.turn
                    chars = event.get("chars", 0)
                    if type(chars) is int and 0 < chars < len(spoken.spoken):
                        spoken.played_chars = chars
                    trace(self.home, "part", turn=self.sequence)
                if kind in ("playing", "done", "cut"):
                    trace(self.home, kind, turn=self.sequence)
                if self.suspended and kind == "playing":
                    self.suspended = (self.suspended[0], "playing", self.sequence)
                if self.suspended and kind == "done":
                    self.suspended = (self.suspended[0], "done", self.sequence)
                    self.held = False
                if kind == "playing":
                    self.has_started = True
                    if self.synthesis_at is not None:
                        trace(
                            self.home,
                            "synthesis",
                            turn=self.sequence,
                            ms=round(1000 * (now - self.synthesis_at)),
                        )
                        self.synthesis_at = None
                    if self.answered_after is not None and not self.suspended and not self.held:
                        trace(
                            self.home,
                            "reply_time",
                            turn=self.sequence,
                            ms=round(1000 * (now - self.answered_after)),
                        )
                        self.answered_after = None
                if kind == "playing" and self.mode == "loading":
                    self.mode = "playing"
                    self.pending_since = now
                    if not self.held:
                        self.mark("正在回答，可以直接插话。")
                if kind == "done" and self.mode == "playing":
                    if not self.completed(now):
                        return
            if not self.poll(link):
                return
            if self.floor_since is not None:
                if now - self.floor_since > 35:
                    trace(self.home, "speech_timeout")
                    return
            elif self.mode == "waiting":
                if not self.wait_tick(now, end):
                    trace(self.home, "wait_end", turn=self.sequence)
                    return
            elif self.mode in ("loading", "thinking", "playing") and now - self.pending_since > (
                100 if self.speech.options.cloud_output and self.mode == "playing" else 42
            ):
                trace(self.home, "reply_timeout", turn=self.sequence)
                return
            if self.last_audio and now - self.last_audio > 3:
                trace(self.home, "audio_timeout", turn=self.sequence)
                return
        self.mark("已到这次对话的时长上限。")

    def permission(self):
        if self.handed:
            return True
        if not self.acquire or not self.acquire():
            return False
        self.handed = True
        return True

    def inline_action(self, skill, cancel):
        # The watcher disarms stopReply once per wake. Each RPC still checks
        # the current dialog, mic, call, and alarm state on the LX06 itself.
        start = time.monotonic()
        while not (self.gate.wait(0.04) and self.input_clear.wait(0.04)):
            if cancel.is_set() or self.shutdown or time.monotonic() - start > 12:
                return skills.Outcome("这次没有取得执行权限。")
        with self.guard:
            if (
                self.turn
                and cancel is self.turn.action_cancel
                and cancel.is_set()
                and not self.turn.cancel.is_set()
                and not self.shutdown
            ):
                return skills.Outcome("刚才有句话没听清，先不执行。")
            now = time.monotonic()
            if (
                cancel.is_set()
                or self.shutdown
                or not self.input_clear.is_set()
                or not self.permission()
                or cancel.is_set()
                or not self.input_clear.is_set()
            ):
                return skills.Outcome("当前语音已经结束，未执行。")
            effect_key = (skill.action, skill.value)
            if now - self.last_effect.get(effect_key, -100) < 5:
                return skills.Outcome("同一指令刚刚提交过，没有重复操作。")
            self.last_effect[effect_key] = now

            def guarded_send(method, body, dialog):
                if cancel.is_set() or self.shutdown or not self.input_clear.is_set():
                    raise RuntimeError("指令已被更新的语音取代")
                return self.scope.send(method, body, dialog)

            options = {"send": guarded_send} if self.scope is not None else {}

            def active_scope():
                return (
                    self.scope is not None
                    and self.scope.current()
                    and not cancel.is_set()
                    and not self.shutdown
                    and self.input_clear.is_set()
                )

            out = self.devices.apply(skill, cancel, active_scope) if self.devices is not None else None
            if out is None and skill.require_read:
                return skills.Outcome("没读到可靠的开关状态，这次没有操作。")
            if out is None:
                if cancel.is_set() or self.shutdown or not self.input_clear.is_set():
                    return skills.Outcome("有新的话音，先不执行。")
                out = self.execute(skill, confirmed=True, dialog=self.dialog, cancel=cancel, **options)
            trace(
                self.home,
                "device",
                turn=self.sequence,
                ok=out.accepted or out.verified,
                verified=out.verified,
            )
            return out

    def transfer_media(self, link):
        # Keep the session proof alive after a preceding Nlp.Request, while
        # positively confirming the microphone and decoder have both stopped.
        if not self.action or not self.scope or getattr(link, "supports_transfer", False) is not True:
            return
        ok = False
        try:
            ok = link.drain_for_media(self.sequence)
        finally:
            trace(self.home, "media_drained", ok=ok, turn=self.sequence)
            if not ok:
                self.action = None
        if ok:
            self.commit_action(self.scope)
        else:
            self.mark("没能确认收音已停止，本次不启动音乐。")

    def commit_action(self, scope=None):
        if not self.action or self.shutdown:
            return
        (skill, confirmed), self.action = self.action, None
        if self.turn.action_cancel.is_set() or not self.permission() or self.turn.action_cancel.is_set():
            panel("answer", "这次没有取得执行确认，未重复发送指令。", "音箱 · 未提交")
            self.mark("这句话已经过期或由音箱处理，没有重复操作。")
            return
        self.mark("正在处理音箱操作。")
        options = {"send": scope.send} if scope else {}
        outcome = self.execute(
            skill, confirmed=confirmed, dialog=self.dialog, cancel=self.turn.action_cancel, **options
        )
        panel("answer", outcome.message, "音箱 · " + ("已核实" if outcome.verified else "操作反馈"))
        self.mark(outcome.message)
        if not outcome.playing and not self.turn.cancel.is_set():
            try:
                self.receipt(outcome.message, self.dialog)
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                pass

    def connect_and_speak(self, folder, dialog, check):
        # Retry only admission, never a model request, device action, or started audio.
        for attempt in range(2):
            with SpeakerLink.connect(folder, dialog) as link:
                started = time.monotonic()
                status = link.wait_ready()
                if status not in {
                    "ready",
                    "gate_busy",
                    "busy",
                    "unmounted",
                    "muted",
                    "not_ready",
                    "call",
                    "closed",
                    "expired",
                    "disconnected",
                    "timeout",
                }:
                    status = "unknown"
                trace(
                    self.home,
                    "admit_" + status,
                    ms=int((time.monotonic() - started) * 1000),
                    count=attempt + 1,
                    code=getattr(getattr(link, "proc", None), "returncode", None),
                )
                if status == "ready":
                    wake = getattr(link, "wake", "") or getattr(check, "wake", "")
                    if self.agent and wake and self.execute is skills.perform:
                        self.scope = ActionScope(folder, dialog, wake, self.home)
                    self.gate.set()
                    try:
                        early = bool(
                            self.agent
                            and getattr(link, "prelisten", False) is True
                            and self.pending
                            and not self.pending.done()
                            and not self.sequence
                        )
                        if not early and self.pending and not self.pending.result(timeout=31):
                            return
                        if self.turn.skill and not self.turn.skill.confirm:
                            self.action = (self.turn.skill, False)
                        else:
                            status = self.interact(link, self.turn, early=early)
                        self.transfer_media(link)
                    finally:
                        if self.scope:
                            self.scope.closed = True
                    if status != "before_play_busy":
                        return
            if (
                attempt
                or self.has_started
                or self.handed
                or status not in {"gate_busy", "busy", "before_play_busy"}
            ):
                break
            trace(self.home, "admission_retry")
            if self.turn.cancel.is_set() or (check and not check(dialog)):
                break
            self.sequence = 0
            self.reopening = True
        reason = {
            "unmounted": "共享音频未挂载",
            "muted": "音箱静音",
            "call": "正在通话",
            "not_ready": "语音服务尚未就绪",
            "expired": "唤醒已失效",
            "gate_busy": "原厂播放器忙",
            "busy": "音箱正忙",
            "before_play_busy": "原厂播放器抢先开始播报",
        }.get(status, "本轮连接未建立")
        self.failure_status = "已回待机 · " + reason + "，这次未进入插话模式。"

    def launch(self, q, dialog, folder, wait_for_player):
        self.dialog = dialog
        self.answered_after = time.monotonic()
        trace(self.home, "begin")
        try:
            if clean(q) in CLEAR:
                self.forget()
                return
            if clean(q) in FRESH:
                self.forget()
            if clean(q) in END:
                if self.memo:
                    self.memo.clear()
                return
            self.mark("正在处理首句。")
            body = held_content(q) if self.agent else None
            if body is not None:
                self.take_floor(body)
                self.turn = Turn("", self.home, self.book)
                self.turn.listen_only = True
                self.turn.local("我在听。")
            elif (
                TRAIL.search(clean(q))
                and clean(q) not in WAIT_FOR_ME
                and not HOLD_FLOOR.fullmatch(clean(q))
                and len(q) < 415
            ):
                self.fragment = q
                self.partial_grace = True
                self.turn = Turn(q, self.home, self.book)
                self.turn.local("你接着说。")
            elif clean(q) in WAIT_FOR_ME | FRESH or HOLD_FLOOR.fullmatch(clean(q)):
                self.patient = True
                self.listening_long = bool(HOLD_FLOOR.fullmatch(clean(q)))
                self.turn = Turn(q, self.home, self.book)
                self.turn.local("我在听。")
            else:
                self.new_turn(q)
            if wait_for_player and not wait_for_player(dialog):
                trace(self.home, "player_busy")
                self.failure_status = "已回待机 · 有新对话、通话或媒体占用，本轮未播放。"
                return
            self.connect_and_speak(folder, dialog, wait_for_player)
            # In particular, never capture the music we are about to request.
            self.commit_action()
        finally:
            self.close()

    def forget(self):
        if self.memo:
            self.memo.clear()
        self.book.clear()
        self.retry = self.fragment = self.last_response = self.last_full = self.remainder = ""
        self.revisions = ()
        self.patient = False
        self.listening_long = False
        self.confirmation = self.missing = None
        panel("clear")

    def close(self):
        if self.shutdown:
            return
        self.shutdown = True
        self.flush_window()
        trace(
            self.home,
            "end",
            count=self.barge_count,
            turn=self.sequence,
            ok=self.has_started,
            frames=self.front.count,
            reference=self.reference_count,
            neural=self.neural_hits,
            hits=self.quiet_hits,
            rss_kb=int(
                resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1 if app.ARM_LINUX else 1024)
            ),
        )
        if self.turn:
            # If a new wake preempted actual playback, label the prior message
            # as interrupted. Never cache an unspoken draft or an action.
            if self.suspended and not self.forgetting:
                old = self.suspended[0]
                old.seal(interrupted=True)
                if (
                    old.sealed
                    and self.memo
                    and old.out
                    and old.out.get("state")
                    and not old.out["state"].get("pending")
                ):
                    self.memo.save(old.out["state"])
            if self.mode == "playing" and not self.turn.sealed and not self.turn.skill:
                self.turn.seal(interrupted=True)
                self.checkpoint()
            self.turn.abort()
        self.speech.cancel()
        if self.model:
            self.model.close()
        self.workers.shutdown(wait=True, cancel_futures=True)
        self.decoder.shutdown(wait=True, cancel_futures=True)
        self.speech.close()
        if hasattr(self.front, "close"):
            self.front.close()
        self.captures.clear()
        self.book.clear()
        if self.turn:
            self.turn.clear()
        if os.getenv("LX06_METRICS") == "1":
            print(
                "本地计数 · 总帧 %d · 参考 %d · 余段语音 %d · 二次判定 %d · 峰值 %.1f"
                % (self.front.count, self.reference_count, self.quiet_hits, self.neural_hits, self.peak),
                flush=True,
            )
        self.mark(
            self.failure_status
            or "已回待机 · 本次收音 %.1f 秒 · 插话 %d 次" % (self.front.count * 0.02, self.barge_count)
        )
