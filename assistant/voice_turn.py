"""Turn lifetime. Generated text becomes history only after the floor is granted."""

import subprocess
import threading
import time
from copy import deepcopy
from pathlib import Path

import assistant as app
import skills
from agent import Agent, blocked
from conversation_policy import split_spoken


class Turn:
    """A candidate reply. No writes to the conversation until it has the floor."""

    def __init__(self, query, home, book=None):
        self.query = query
        self.cancel = threading.Event()
        # A real but undecodable interruption revokes pending effects without
        # terminating a harmless read or the answer already being played.
        self.action_cancel = threading.Event()
        self.home = Path(home)
        self.book = book if book is not None else {}
        self.snapshot = deepcopy(self.book)
        self.out = None
        self.spoken = self.rest = ""
        self.played_chars = 0
        self.skill = None
        self.missing = None
        self.sealed = False
        self.failure = False
        self.progress = None
        self.controller = None
        self.prefix = ""
        self.preparing = False
        self.opening = None
        self.direct_reply = False
        self.revisions = ()
        self.narration = False
        self.listen_only = False

    def inherit_unanswered(self, revisions):
        """Install context on this private snapshot, never on the live book.

        A correction can arrive during a model call with a player already
        paused. Restore that player's context first, then append the last
        unanswered questions. Neither an old proposal nor a grant crosses over.
        """
        self.revisions = tuple(q for q in revisions[-2:] if q and len(q) <= 500 and not blocked(q))
        if not self.revisions:
            return
        book = self.snapshot
        name = book.get("Active") or "这次对话"
        topics = book.get("Topics") or []
        topic = next((item for item in topics if item.get("Name") == name), None)
        if topic is None:
            topic = dict(Name=name, At=int(time.time()), Turns=[])
            book.update(Active=name, Topics=[topic] + topics[:7])
        rows = list(topic.get("Turns") or [])
        rows.extend(dict(Q=q, A="", Interrupted=True) for q in self.revisions)
        topic["Turns"] = rows[-10:]

    def preview(self, text):
        # The playback thread alone can submit a prefix to the speaker.
        if not self.cancel.is_set() and not self.prefix and 0 < len(text) <= 34:
            self.prefix = text
            service = getattr(self.controller, "speech", None)
            if service and service.options.cloud_output:
                self.opening = service.prepare_opening(text, self.cancel)

    def local(self, answer, source="本地"):
        self.out = {"answer": answer, "source": source}
        self.spoken, self.rest = split_spoken(answer)
        return self.spoken

    def run(self):
        try:
            if self.controller:
                host = self.controller
                self.out = Agent(self, host, host.suspended is not None).run()
                if self.cancel.is_set():
                    return None
                if self.out.get("resume") or self.out.get("wait"):
                    return True
                if self.out.get("media"):
                    self.skill = self.out["media"]
                    return self.skill
                # The bridge streams clauses in order, so the full answer
                # can use its real budget even for five-sentence requests.
                self.spoken, self.rest = split_spoken(self.out.get("answer", ""), limit=300)
                return self.spoken
            self.skill = skills.named_appliance(self.query)
            if self.skill:
                return self.local(self.skill.question, "待确认")
            unsupported = skills.unsupported_home_request(self.query)
            if unsupported:
                return self.local(unsupported, "设备能力")
            self.out = app.respond(
                self.query,
                True,
                spoken=True,
                staged=self.home,
                cancel=self.cancel,
                state=self.snapshot,
                progress=self.progress,
            )
            if self.cancel.is_set():
                return None
            self.missing = skills.needs_detail(self.query)
            if self.missing:
                return self.local(self.missing.prompt, "补充信息")
            if self.out.get("operation"):
                self.skill = skills.decide(self.query, self.out["operation"])
                if not self.skill:
                    return self.local("我没听准要做的事，先不动。你可以说得具体一点吗？")
                if not self.skill.confirm:
                    return self.skill
                # Confirmation only becomes valid when this whole question finishes.
                return self.local(self.skill.question, "待确认")
            if self.out.get("answer") and not self.out.get("error"):
                self.spoken, self.rest = split_spoken(self.out["answer"])
                return self.spoken
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            pass
        finally:
            if self.opening and (
                self.cancel.is_set()
                or not (self.direct_reply and self.spoken.startswith(self.opening.text))
            ):
                self.opening.discard()
                self.opening = None
        if self.cancel.is_set():
            return None
        self.failure = True
        error = (self.out or {}).get("error", "")
        if "文案" in error:
            return self.local("我不太确定细节。你想让这段话里提到哪些安排？", "文案待确认")
        if "引用" in error or "查询" in error:
            return self.local("这条没查到可靠的来源。要不要换个问法？", "查证未完成")
        if "敏感" in error:
            return self.local("这句可能有隐私信息，我没发出去。", "隐私保护")
        if "操作" in error or "工具" in error:
            return self.local("刚才这件事我没办成，没有执行操作。", "未执行")
        return self.local("刚才没连上。你可以直接说再试一次。", "连接未完成")

    def seal(self, interrupted=False):
        if self.sealed or self.cancel.is_set():
            return
        self.sealed = True
        if self.failure or self.skill or not self.out:
            return
        state = self.out.get("state")
        if not isinstance(state, dict):
            return
        if interrupted or self.rest:
            topics = state.get("Topics") or []
            turns = (topics[0].get("Turns") or []) if topics else []
            if not turns or turns[-1].get("Q") != self.query.strip():
                return
            turns[-1]["Interrupted"] = True
            turns[-1]["Cursor"] = self.played_chars if interrupted else len(self.spoken)
        self.book.clear()
        self.book.update(state)

    def abort(self):
        self.action_cancel.set()
        self.cancel.set()
        if self.opening:
            self.opening.discard()

    def clear(self):
        if self.opening:
            self.opening.discard()
            self.opening = None
        self.snapshot.clear()
        self.revisions = ()
        self.prefix = ""
        self.out = None
        self.query = self.spoken = self.rest = ""
        self.skill = None
