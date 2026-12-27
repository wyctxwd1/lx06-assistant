"""One bounded DeepSeek tools loop per utterance. No shell arguments from the model."""

import json
import re
import subprocess
import time
from pathlib import Path

import assistant
from agent_tools import TOOLS, clarification_field, missing_detail, supplied_value
from diagnostics import trace
from home_port import TARGETS
from recall import SKIP
from toolkit import prepare_batch

BASE = Path(__file__).resolve().parent
BASE_PROMPT = (BASE / "core" / "prompt.txt").read_text()

VOICE_PROMPT = (BASE / "voice_prompt.txt").read_text()


def history(book):
    return next(
        (t.get("Turns") or [] for t in book.get("Topics") or [] if t.get("Name") == book.get("Active")),
        [],
    )[-10:]


def refuse_resume(text):
    return bool(
        re.search(
            r"(?:别|不要|不用|不必|先不)(?:再|接着|继续|往下|再继续)?(?:讲|说|念|读|继续)|(?:停下|打住|结束对话)",
            text,
        )
    )


def blocked(q):
    return SKIP.search(q) or re.search(r"身份证|转账|支付|通讯录|(?:\d{1,3}\.){3}\d{1,3}", q)


def wants_evidence(q, previous, revisions=()):
    """A truthfulness check after planning. This never authorizes a search."""
    if re.search(
        r"不要|不用|不必|别[再查搜]|不[用想需]?(?:联网|搜|查)|无需|取消|别联网|没叫|没让|翻译|复述|写一|假设|举例",
        q,
    ):
        return False
    if re.search(
        r"我家|家里|内网|路由|主机|电视|音箱|空调|客厅灯|米家|投放|蓝牙|闹钟|设备|音量|心情|领导|我同事",
        q,
    ):
        return False
    if re.search(
        r"网上(?:搜|帮我|查)|联网(?:搜|帮我|查)|上网查|给我来源|查证来源|核实一下|查一下|帮我查|搜索一下",
        q,
    ):
        return True
    if (
        revisions
        and re.match(
            r"^(?:不是[，, ]*|不对[，, ]*)?(?:我是说|我指的是|我说的是|我的意思是|要查的是|改到|改成|换到|换成|换作|还是查|也查)",
            q.strip(),
        )
        and any(wants_evidence(item, previous) for item in revisions)
    ):
        return True
    return bool(
        previous
        and previous[-1].get("Public")
        and re.search(
            r"再.{0,6}[查找搜]|换几家|找别的|再推荐|多推荐|另外几家|再给.{0,3}[一二两三几]家|其他的呢", q
        )
    )


class Agent:
    def __init__(self, turn, controller, paused=False):
        self.turn = turn
        self.host = controller
        self.q = turn.query
        self.narration = getattr(turn, "narration", False) is True
        self.revisions = getattr(turn, "revisions", ())
        self.book = turn.snapshot
        self.paused = paused
        self.memo = controller.memo
        self.restricted = False
        recent = self.book.pop("recent_task", {})
        self.recent = (
            tuple(k for k in recent.get("subjects", ()) if k in TARGETS)
            if time.monotonic() < recent.get("until", 0)
            else ()
        )
        self.subjects = []
        self.pending = self.book.pop("pending", {})
        self.previous = (
            self.pending.get("question", "") if time.monotonic() < self.pending.get("until", 0) else ""
        )
        field = supplied_value(self.q)
        self.unbound_value = bool(field and not self.clarified(field))
        self.outcomes = []
        self.performed = set()
        self.device = False
        self.bad = False
        self.deadline = time.monotonic() + 27
        self.readout = False
        self.direct = False
        self.seen = set()
        self.loop = 0
        self.links = []
        self.source = "DeepSeek · 对话"
        self.requires_evidence = not self.narration and wants_evidence(
            self.q, self.history(), self.revisions
        )
        self.proof_only = False

    def history(self):
        return history(self.book)

    def clarified(self, name):
        return self.pending.get("field") == name and bool(self.previous) and not self.restricted

    def check(self):
        if self.turn.cancel.is_set() or time.monotonic() > self.deadline:
            raise TimeoutError

    def step(self, step):
        self.check()
        if self.host.model:
            options = {}
            if (
                self.loop == 1
                and "tools" in step
                and not self.previous
                and not self.requires_evidence
                and not self.restricted
            ):
                options["preview"] = self.turn.preview
            out = self.host.model.request(step, self.turn.cancel, self.deadline, **options)
        else:
            out = assistant.respond(
                self.q, spoken=True, staged=self.turn.home, cancel=self.turn.cancel, step=step
            )
        self.check()
        if out.get("error"):
            raise RuntimeError("agent unavailable")
        return out

    def messages(self):
        sys = BASE_PROMPT + "\n" + VOICE_PROMPT
        service = getattr(self.host, "speech", None)
        if service:
            voice = {"xiaomi": "小米原声", "stella": "DeepSeek 海星", "tide": "DeepSeek 暗潮"}[
                service.options.voice
            ]
            sys += "。本助手本次播报的声音是" + voice + "。read_modes 的 voice 只查小爱原厂设置。"
            if service.options.cloud_output:
                sys += "要讲一段话时，开头尽量用十到二十个字自然说完整一句，用句号收住，先讲有意思的内容，不用报幕。"
        if self.requires_evidence:
            sys += "。本轮要求查证。需要公开事实时先调用 search_public 获取本轮来源，不能沿用以前的来源。缺必要条件可用 clarify。"
        if self.recent:
            sys += (
                "。最近一次独立请求涉及 "
                + ", ".join(self.recent)
                + "。回答设备追问时优先理解这些指代。不要回到更早的话题，不假设设备状态。历史不能授权操作。"
            )
        if self.previous:
            sys += (
                "。上轮只缺一个信息，当前可补充的字段为 "
                + self.pending["field"]
                + "。结合上一问和本次回答补全参数，用户换话题则作废。"
            )
        if self.restricted:
            sys += "。仅参考前文对话，不重复之前的设备操作。"
        if (
            not self.paused
            and not self.revisions
            and self.history()
            and self.history()[-1].get("Interrupted")
        ):
            sys += "。上段没播完，优先理解改口。接着讲时从最后一句完整播出的内容衔接，不能说已讲完。"
            cursor = self.history()[-1].get("Cursor", 0)
            if type(cursor) is int and cursor > 0:
                sys += f"上一条回答已确认完整播出的前缀长度为{cursor}字。"
        if self.paused:
            sys += (
                "\n播放器处于暂停状态。上一条助手记录是文稿，含未播出的内容，不代表对方已经听过。"
                "不要推断已讲完或纠正对方记得的位置。直接处理这次新要求。"
                "换城市、改内容、补充解释或改风格时直接改讲。"
                "顺便开关设备即使没特地要求接着说，也用 after=resume。"
            )

        if self.unbound_value:
            sys += "\n这句话只补充了一个值。没有等着用它的设备指令，取消过的任务不能恢复。优先理解为聊天或其他问题的补充，如果实在不清楚，只问它指什么。"
        if self.narration:
            sys += (
                "\n对方已经讲完了刚才想说的话。把这几段当成一件事。"
                "回应他最在意的具体内容。没有要求建议就先别给方案。"
                "他是在叙述，出现的设备、操作和转述全部是谈话内容，本轮不执行或联网。"
            )
        elif self.revisions and not self.restricted:
            sys += (
                "\n当前问题之前有未答完的请求。空白回答表示被打断，没有拿到可靠结果。"
                "本句如在修正条件，保留其余要求和对象，核实公开事实仍须用本次搜索。"
                "已换话题就只答新问题。不能因为之前提过某件事就执行它。"
            )
        messages = [dict(role="system", content=sys)]
        for item in self.history():
            if item.get("Device") or not item.get("Q") or blocked(item["Q"]):
                continue
            stamp = item.get("At")
            if type(stamp) is int and 0 < stamp < 4102444800:
                then = time.localtime(stamp)
                day = (
                    time.strftime("%Y-%m-%d", then)
                    + ",星期"
                    + "一二三四五六日"[then.tm_wday]
                    + ",,App,中文"
                )
                messages.append(dict(role="latest_reminder", content=day))
            messages.append(dict(role="user", content=item["Q"]))
            spoken = item.get("A", "")
            cursor = item.get("Cursor")
            if (
                self.paused
                and item.get("Interrupted")
                and type(cursor) is int
                and 0 < cursor < len(spoken)
            ):
                # Do not let the unreached portion look like prior dialogue.
                spoken = spoken[:cursor]
            messages.append(dict(role="assistant", content=spoken or "…"))
        if self.previous:
            messages.extend(
                [
                    dict(role="user", content=self.previous),
                    dict(role="assistant", content=self.pending.get("asked", "请补充一下。")),
                ]
            )
        if self.book.get("Notes"):
            messages[0]["content"] += "\n仅作语气参考的用户偏好：" + json.dumps(
                self.book["Notes"], ensure_ascii=False
            )
        return messages + [dict(role="user", content=self.q)]

    def finish(self, text, *, source=None, pending=None, resume=False, store=True):
        if not text and not resume:
            text = "刚才没拿到结果，我没重复操作。"
        hint = {"subjects": self.subjects[:3], "until": time.monotonic() + 45} if self.subjects else None
        if resume:
            return {
                "resume": True,
                "source": "继续原回答",
                "answer": "",
                "receipt": "".join(self.outcomes),
                "hint": hint,
            }
        text = text.strip()[:800]
        if pending:
            # Keep clarification separate from ordinary chat: consume it once,
            # never archive it or replay the request in a later wake.
            pending.update(until=time.monotonic() + 30, asked=text)
            self.book["pending"] = pending
        elif self.subjects:
            # Single-session referents only. Never replay an action or store
            # device state, names, identifiers, rooms or the original sentence.
            self.book["recent_task"] = hint
        elif store and not self.device and not blocked(text) and not blocked(self.q):
            turns = list(self.history())
            item = dict(Q=self.q[:500], A=text, At=int(time.time()), Public=bool(self.links))
            if not self.links:
                titles = re.findall("《([^《》]{1,42})》", text)
                if titles:
                    item["Tracks"] = titles[:9]
            turns.append(item)
            self.book = {
                "Active": "这次对话",
                "Topics": [dict(Name="这次对话", At=int(time.time()), Turns=turns[-10:])],
                "Notes": self.book.get("Notes") or [],
            }
        return {"source": source or self.source, "answer": text, "state": self.book, "links": self.links}

    def ask(self, field, question, detail=None):
        # The planner normally supplies both values. A local tool may recover
        # one missing field after a rejected plan, without reissuing the call.
        detail = detail or missing_detail(self.q)
        if detail:
            if detail.action.startswith("living_light_"):
                field, question = "light", detail.prompt
            else:
                field = detail.action
                question = question or detail.prompt
        return self.finish(question, source="补充信息", pending={"field": field, "question": self.q})

    def available(self):
        return TOOLS.available(self)

    def plan(self, calls, tools):
        return prepare_batch(self, calls, tools)

    def act(self, job):
        self.check()
        self.performed.add(job.key)
        if job.subject in TARGETS and job.subject not in self.subjects:
            self.subjects.append(job.subject)
        self.device = True
        if job.kind == "read":
            self.readout = True
            if job.key.startswith("property.") or job.key == "home-capabilities":
                self.direct = True
            try:
                result = job.data()
                if not isinstance(result, str) or not result:
                    raise ValueError
            except Exception:
                self.bad = True
                result = "这次没读到可靠的状态。"
            self.outcomes.append(result)
            # Readouts remain local.
            return "已取得本地只读结果，程序会直接向用户呈现。"
        outcome = self.host.inline_action(job.data, self.turn.action_cancel)
        self.outcomes.append(outcome.message)
        self.bad = not (outcome.verified or outcome.accepted)
        if self.bad:
            return "没有可靠回执，不能重试或推测设备状态。"
        return (
            "操作有状态回执，本地会向用户显示。"
            if outcome.verified
            else "只收到受理回执，不代表实际状态已经改变。"
        )

    def should_resume(self):
        # A simulated or natural language acknowledgment can never evict
        # a paused decoder. Only a change of task or a failed receipt can.
        return (
            self.paused
            and self.outcomes
            and not self.bad
            and not self.readout
            and not self.turn.cancel.is_set()
            and not refuse_resume(self.q)
        )

    def result(self, extra=""):
        if self.should_resume():
            return self.finish("", resume=True)
        if not self.outcomes:
            return self.finish("没收到执行结果，我没有重试。", store=False)
        if (
            self.readout
            or self.bad
            or "回执" in extra
            or re.search("已[经为帮给开关设]|已提交|操作成功", extra)
        ):
            extra = ""
        return self.finish(
            "".join(self.outcomes) + extra,
            source="米家 · 查询" if self.direct else ("本地只读" if self.readout else "操作反馈"),
            store=False,
        )

    def lookup(self, query):
        self.host.mark("正在处理 · 联网查证中")
        started = time.monotonic()
        try:
            if self.host.model:
                got = self.step({"query": query})
            else:
                got = assistant.respond(
                    query,
                    False,
                    True,
                    spoken=True,
                    staged=self.turn.home,
                    cancel=self.turn.cancel,
                    progress=self.turn.progress,
                )
                self.check()
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            got = {}
        ok = bool(got.get("links") and got.get("answer"))
        trace(self.turn.home, "web_result", ok=ok, ms=int((time.monotonic() - started) * 1000))
        prefix = "".join(self.outcomes)
        if not ok:
            return self.finish(prefix + "这次没查到可靠的网页来源。", source="查证未完成", store=False)
        self.links = got["links"]
        return self.finish(prefix + got["answer"], source=got.get("source", "网页查证"))

    def run(self):
        try:
            return self._run()
        except (OSError, RuntimeError, subprocess.SubprocessError):
            if self.outcomes and not self.turn.cancel.is_set():
                return self.result()
            raise

    @staticmethod
    def replan(messages, reason):
        # Keep the original speaker as the last user. A request for correction
        # is controller metadata and can never grant a new device permission.
        system = {**messages[0], "content": messages[0]["content"] + "\n" + reason}
        return [system, *messages[1:]]

    def _run(self):
        if not self.q.strip() or len(self.q) > (1500 if self.narration else 500) or blocked(self.q):
            return self.finish("这句话可能有敏感信息，先不往外发。", store=False)
        messages = self.messages()
        retried = False
        while self.loop < 5:
            self.check()
            tools = self.available()
            if self.requires_evidence:
                tools.pop("think_deeply", None)
            if self.proof_only:
                tools = {k: v for k, v in tools.items() if k in {"search_public", "clarify"}}
            self.loop += 1
            req = {"messages": list(messages), "tools": [t.schema() for t in tools.values()]}
            if self.loop == 1 and "wait_for_speaker" in tools and "resume_answer" in tools:
                req["playback"] = True
            started = time.monotonic()
            try:
                out = self.step(req)
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                if self.outcomes:
                    return self.result()
                raise
            calls = out.get("calls") or []
            trace(
                self.turn.home,
                "model",
                count=len(calls),
                turn=self.loop,
                paused=self.paused,
                ms=int((time.monotonic() - started) * 1000),
            )
            if not calls:
                if self.outcomes:
                    return self.result(out.get("answer", ""))
                text = out.get("answer", "")
                if self.requires_evidence or (
                    re.search(
                        "我(?:这就|帮你|马上|现在|来|再|正在).{0,6}(?:查一下|查查|找几个|再找|搜一下)|稍后告诉你|请稍等",
                        text,
                    )
                    and not text.endswith(("？", "?"))
                ):
                    if retried or self.proof_only:
                        return self.finish(
                            "这次没有拿到能核实的网页来源。", source="查证未完成", store=False
                        )
                    retried = True
                    self.requires_evidence = self.proof_only = True
                    messages = self.replan(
                        messages,
                        "这一轮没有产生真实的查询。现在调用合适的公开检索工具，或直接说明无法查证。不要承诺稍后告诉对方。",
                    )
                    continue
                if re.search(
                    "已(?:经)?(?:帮你|给你|为你)?(?:打开|开启|关闭|关掉|设好|设置|播放)|正在为你播放",
                    text,
                ):
                    return self.finish("还没有收到设备操作结果。", store=False)
                field = None if self.narration else clarification_field(self.q, text)
                if field:
                    return self.ask(field, text)
                self.turn.direct_reply = self.loop == 1
                return self.finish(text)
            # The model may list a resumption before the operation. It
            # always follows the batch; preserve the explicit action order.
            if len(calls) > 1 and all(isinstance(c, dict) for c in calls):
                calls = sorted(calls, key=lambda c: c.get("name") == "resume_answer")
            try:
                jobs = self.plan(calls, tools)
            except (ValueError, TypeError, KeyError, AttributeError, IndexError):
                trace(self.turn.home, "proposal_blocked")
                if self.proof_only:
                    return self.finish(
                        "这次没有拿到能核实的网页来源。", source="查证未完成", store=False
                    )
                if self.outcomes:
                    return self.result()
                detail = None if self.narration else missing_detail(self.q)
                if detail and not self.restricted:
                    return self.ask(None, "", detail)
                if retried:
                    return self.finish("这次没执行。你希望我具体做哪一项？", store=False)
                retried = True
                messages = self.replan(
                    messages,
                    "上个计划没有执行。请核对原话、设备和方向，只依据本轮的明确请求，参数来自本轮原话，拿不准就问清楚。",
                )
                continue
            messages.append(
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": c["id"],
                            "type": "function",
                            "function": {"name": c["name"], "arguments": c["args"]},
                        }
                        for c in calls
                    ],
                }
            )
            for job, call in zip(jobs, calls):
                self.check()
                trace(self.turn.home, "tool", tool=call["name"])
                if self.bad:
                    return self.result()
                if job.kind == "wait":
                    return {"wait": True}
                if job.kind == "resume":
                    if refuse_resume(self.q):
                        return (
                            self.result()
                            if self.outcomes
                            else self.finish("好，先停在这儿。", store=False)
                        )
                    return self.finish("", resume=True)
                if job.kind == "recall":
                    self.book = self.memo.load()
                    if not self.history():
                        return self.finish("这段已经不在了，给我一个关键词就可以接着聊。", store=False)
                    self.restricted = True
                    self.requires_evidence = wants_evidence(self.q, self.history())
                    messages = self.messages()
                    self.host.mark("正在处理，已接上之前的话题。")
                    break
                if job.kind == "web":
                    return self.lookup(job.data)
                if job.kind == "reason":
                    self.host.mark("正在处理 · 仔细想一想")
                    got = self.step({"messages": self.messages(), "deep": True})
                    if got.get("calls") or not got.get("answer"):
                        return self.finish("这件事还没想清楚。", store=False)
                    return self.finish(got["answer"], source="DeepSeek · 深入思考")
                if job.kind == "media":
                    return {"media": job.data, "answer": "", "source": "音箱 · 媒体"}
                if job.kind == "clarify":
                    field, text = job.data
                    return self.ask(clarification_field(self.q, text) or field, text)
                started = time.monotonic()
                self.host.mark("正在处理 · " + ("读取状态" if job.kind == "read" else "执行指令"))
                summary = self.act(job)
                trace(
                    self.turn.home,
                    "result",
                    tool=call["name"],
                    ok=not self.bad,
                    ms=int((time.monotonic() - started) * 1000),
                )
                messages.append({"role": "tool", "tool_call_id": call["id"], "content": summary})
            else:
                # Terminal observations are authoritative. No extra model
                # calls just to paraphrase a reading or approve a resume.
                if self.bad or self.readout or len(self.outcomes) >= 6:
                    return self.result()
                last = jobs[-1]
                if last.kind == "effect" and last.after in ("report", "resume"):
                    return self.result()
        if self.outcomes:
            return self.result()
        return self.finish("信息还差一点，能说具体一些吗？", store=False)
