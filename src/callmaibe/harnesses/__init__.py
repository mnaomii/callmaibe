"""Harness hook mappings: one JSON file per harness, read as data.

A mapping turns a harness's hook payload into a normalized `Event`, and renders the
harness's own JSON output for handing text to the agent. Adding a harness usually means
adding one file here. Schema (see claude.json for a full example):

    harness, label         short id ("claude") and the name said on the phone
    docs, verified         where the facts come from, and when they were checked
    fields                 normalized name -> dotted path in the payload (null = not sent)
                           event, session_id, cwd, prompt, title, message,
                           notification_type, last_message, tool_name, question
    events                 harness event name -> normalized kind (KINDS)
    needs_you              notification_types / tools that mean "waiting for the user"
    output                 normalized kind -> the JSON that hands `{text}` to the agent.
                           prompt: before the model reads the user's prompt
                           tool:   after a tool call, while the agent keeps working
                           stop:   at the end of a turn, making the agent continue
"""

import copy
import json
from dataclasses import dataclass
from functools import cache
from importlib import resources
from typing import Any

KINDS = ("start", "prompt", "tool", "ask", "waiting", "stop", "end")
OUTPUT_KINDS = ("prompt", "tool", "stop")


@dataclass(frozen=True)
class Event:
    harness: str
    kind: str                     # one of KINDS
    session_id: str
    cwd: str = ""
    prompt: str = ""
    title: str = ""
    message: str = ""             # notification text
    notification_type: str = ""
    last_message: str = ""        # the agent's final text of the turn
    tool_name: str = ""
    question: str = ""            # a question the agent put to the user
    needs_you: bool = False       # this event means the agent waits for the user


@dataclass(frozen=True)
class Mapping:
    harness: str
    label: str
    fields: dict[str, str | None]
    events: dict[str, str]
    needs_you_types: frozenset[str]
    needs_you_tools: frozenset[str]
    output: dict[str, Any]

    def event(self, payload: dict) -> Event | None:
        """The normalized event, or None for an event this mapping doesn't follow."""
        name = _get(payload, self.fields.get("event"))
        kind = self.events.get(name)
        sid = _get(payload, self.fields.get("session_id"))
        if kind is None or not sid:
            return None
        got = {k: _get(payload, self.fields.get(k)) for k in
               ("cwd", "prompt", "title", "message", "notification_type", "last_message",
                "tool_name", "question")}
        needs = (kind == "waiting" and got["notification_type"] in self.needs_you_types) or (
            kind == "ask" and (not self.needs_you_tools or got["tool_name"] in self.needs_you_tools))
        return Event(self.harness, kind, sid, needs_you=needs, **got)

    def render(self, kind: str, text: str) -> dict | None:
        """The harness's JSON output that hands `text` to the agent at a `kind` event."""
        tpl = self.output.get(kind)
        return None if tpl is None else _fill(copy.deepcopy(tpl), text)


def _get(payload: dict, path: str | None) -> str:
    if not path:
        return ""
    node: Any = payload
    for part in path.split("."):
        if isinstance(node, list):
            node = node[0] if node else None
        if not isinstance(node, dict):
            return ""
        node = node.get(part)
    if isinstance(node, list):
        node = node[0] if node else None
    return node.strip() if isinstance(node, str) else ""


def _fill(node: Any, text: str) -> Any:
    if isinstance(node, str):
        return node.replace("{text}", text)
    if isinstance(node, list):
        return [_fill(v, text) for v in node]
    if isinstance(node, dict):
        return {k: _fill(v, text) for k, v in node.items()}
    return node


def names() -> list[str]:
    return sorted(p.name.removesuffix(".json") for p in resources.files(__package__).iterdir()
                  if p.name.endswith(".json"))


@cache
def load(harness: str) -> Mapping:
    if harness not in names():
        raise ValueError(f"unknown harness {harness!r} (known: {', '.join(names())})")
    raw = json.loads(resources.files(__package__).joinpath(f"{harness}.json").read_text("utf-8"))
    bad = set(raw["events"].values()) - set(KINDS)
    if bad or set(raw.get("output", {})) - set(OUTPUT_KINDS):
        raise ValueError(f"{harness}.json: unknown kinds {sorted(bad)}")
    need = raw.get("needs_you", {})
    return Mapping(raw["harness"], raw["label"], raw["fields"], raw["events"],
                   frozenset(need.get("notification_types", ())),
                   frozenset(need.get("tools", ())), raw.get("output", {}))
