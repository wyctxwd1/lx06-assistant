"""Typed model-facing declarations and all-before-any batch validation.

A tool builds a job, never performs I/O while decoding model output. The runner
owns cancellation, ordering, deduplication and receipts. Only local app code can
register adapters. The model cannot name paths, commands, processes or endpoints.
"""

import json
import re
from dataclasses import dataclass, replace
from typing import Any, Callable

from conversation_policy import grants_no_effects


# These categories describe the execution boundary, not a vocabulary of intents.
@dataclass(frozen=True)
class Contract:
    title: str
    sequence: str
    receipt: str
    writes: bool = False
    recalled: bool = False


CONTRACTS = {
    "read": Contract("本地只读", "前台", "本地格式化并播报，读数不回传规划模型"),
    "effect": Contract("受限操作", "前台", "逐项检查指令、唤醒和设备回执", writes=True),
    "media": Contract("播放控制", "关闭收音后", "播放器状态，不能证明具体曲目或耳听效果", writes=True),
    "web": Contract("公开搜索", "末项", "隔离上下文，要求网页来源", recalled=True),
    "recall": Contract("短时记忆", "独立", "只取同一前台进程的最近话题"),
    "clarify": Contract("补问", "独立", "本次缺失字段，30 秒失效", recalled=True),
    "wait": Contract("静默等候", "独立", "原位暂停，当前续听窗口内等对方开口"),
    "resume": Contract("续播", "末项", "只恢复当下暂停的播放器", recalled=True),
    "reason": Contract("专注思考", "独立", "限一次，只生成文字", recalled=True),
}


@dataclass(frozen=True)
class Job:
    kind: str
    data: Any
    key: str = ""
    after: str = "auto"
    subject: str = ""


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    kind: str
    fields: dict
    prepare: Callable[..., Job]

    @property
    def policy(self):
        return CONTRACTS[self.kind]

    def schema(self):
        props = {}
        for k, v in self.fields.items():
            props[k] = {
                "type": "string",
                **({"enum": list(v)} if isinstance(v, tuple) else {"description": v}),
            }
        if self.kind == "effect":
            props["after"] = {
                "type": "string",
                "enum": ["report", "resume", "continue"],
                "description": "只办事用 report，插话顺便办事用 resume，另有任务需要规划用 continue。",
            }
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {
                    "type": "object",
                    "properties": props,
                    "required": list(props),
                    "additionalProperties": False,
                },
            },
        }

    def allowed(self, request):
        # Re-check the whole utterance even when a model extracts only a
        # plausible command fragment. New effect tools inherit the boundary.
        if getattr(request, "narration", False) is True:
            return False
        return not self.policy.writes or not (
            request.restricted
            or getattr(request, "unbound_value", False) is True
            or grants_no_effects(request.q)
            or (getattr(request, "previous", "") and grants_no_effects(request.previous))
        )

    def plan(self, request, args):
        if not isinstance(args, dict):
            raise ValueError
        args = dict(args)
        after = "auto"
        if self.kind == "effect" and "after" in args:
            after = args.pop("after")
            if after not in ("report", "resume", "continue"):
                raise ValueError
        if set(args) != set(self.fields):
            raise ValueError
        for k, v in self.fields.items():
            a = args[k]
            if not isinstance(a, str) or len(a) > 250 or (isinstance(v, tuple) and a not in v):
                raise ValueError
        if not self.allowed(request):
            raise ValueError
        job = self.prepare(request, **args)
        if not isinstance(job, Job) or self.kind != job.kind:
            raise ValueError
        if self.policy.writes and not job.key:
            raise ValueError
        return replace(job, after=after)

    def available(self, request):
        if not self.allowed(request) or (request.restricted and not self.policy.recalled):
            return False
        if self.kind == "wait":
            return request.paused and not (
                request.previous
                or request.loop
                or request.requires_evidence
                or request.performed
                or request.bad
                or request.readout
            )
        if self.kind == "resume":
            return request.paused and not request.bad and not request.readout
        if self.kind == "recall":
            return not (request.history() or request.loop or request.previous) and bool(
                request.memo and request.memo.available()
            )
        if self.kind == "web":
            return not (request.links or request.bad or request.readout)
        if self.kind in ("clarify", "reason"):
            return not request.performed
        if self.kind == "media" and request.readout:
            return False
        return True


class Registry(dict):
    def declare(self, name, description, *, kind="read", **fields):
        if kind not in CONTRACTS or not re.fullmatch("[a-z][a-z_0-9]{1,43}", name) or "after" in fields:
            raise ValueError(name)

        def register(fn):
            if name in self:
                raise ValueError(name)
            self[name] = Tool(name, description, kind, fields, fn)
            return fn

        return register

    def available(self, request):
        return {k: t for k, t in self.items() if t.available(request)}


def _object(pairs):
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError
    return out


def prepare_batch(req, calls, tools):
    if not isinstance(calls, list) or not 0 < len(calls) <= 6:
        raise ValueError
    jobs = []
    ids = set()
    keys = set()
    for c in calls:
        if (
            not isinstance(c, dict)
            or not isinstance(c.get("id"), str)
            or not c["id"]
            or c["id"] in ids | req.seen
        ):
            raise ValueError
        if c["name"] not in tools or not isinstance(c["args"], str) or len(c["args"]) > 2400:
            raise ValueError
        ids.add(c["id"])
        job = tools[c["name"]].plan(req, json.loads(c["args"], object_pairs_hook=_object))
        if job.key:
            if job.key in keys | req.performed:
                raise ValueError
            keys.add(job.key)
        jobs.append(job)
    kinds = [j.kind for j in jobs]
    if any(k in ("recall", "clarify", "reason", "wait") for k in kinds) and (
        len(jobs) > 1 or req.performed
    ):
        raise ValueError
    if len(req.performed) + len(jobs) > 7:
        raise ValueError
    if any(k in ("resume", "media", "web") for k in kinds[:-1]):
        raise ValueError
    if "read" in kinds and any(k in ("resume", "media", "web") for k in kinds):
        raise ValueError
    req.seen.update(ids)
    return jobs
