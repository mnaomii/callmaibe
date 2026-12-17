"""Install and remove callmaibe's hooks in a coding agent's own config file.

Every supported harness keeps hooks as `{"hooks": {Event: [{matcher?, hooks: [...]}]}}` in a
JSON file. We add our entries beside the user's and only ever touch entries that are ours:
a URL containing "/v1/hooks/" or a command containing "hook --harness".
"""

import json
import shutil
from datetime import datetime
from pathlib import Path

from . import setup

URL_MARK = "/v1/hooks/"
CMD_MARK = "hook --harness"

# harness -> (config path relative to home, [(event, matcher, kinds)]); kinds "+"-joined:
# "http", "command", or "listen" (Claude Code's background hook that wakes the session
# when a phone message comes; it starts again after each turn).
_EVENTS = {
    "claude": (".claude/settings.json", [
        ("SessionStart", None, "command+listen"), ("UserPromptSubmit", None, "http"),
        ("PreToolUse", "AskUserQuestion", "http"), ("PostToolUse", None, "http"),
        ("Notification", None, "http"), ("Stop", None, "http+listen"),
        ("SessionEnd", None, "http")]),
    "codex": (".codex/hooks.json", [
        ("SessionStart", None, "command"), ("UserPromptSubmit", None, "command"),
        ("PostToolUse", None, "command"), ("PermissionRequest", None, "command"),
        ("Stop", None, "command"), ("SessionEnd", None, "command")]),
    "gemini": (".gemini/settings.json", [
        ("SessionStart", None, "command"), ("BeforeAgent", None, "command"),
        ("AfterTool", None, "command"), ("Notification", None, "command"),
        ("AfterAgent", None, "command"), ("SessionEnd", None, "command")]),
}


def _spec(harness: str):
    if harness not in _EVENTS:
        raise ValueError(f"no hook installer for {harness!r} (known: {', '.join(_EVENTS)})")
    return _EVENTS[harness]


def _is_ours(hook) -> bool:
    return isinstance(hook, dict) and (URL_MARK in str(hook.get("url", ""))
                                       or CMD_MARK in str(hook.get("command", "")))


def _has_ours(group) -> bool:
    hs = group.get("hooks") if isinstance(group, dict) else None
    return isinstance(hs, list) and any(_is_ours(h) for h in hs)


def _hook(harness: str, event: str, kind: str, port: int, exe: str) -> dict:
    if kind == "listen":
        return {"type": "command", "command": f"{exe} {CMD_MARK} {harness} --listen",
                "async": True, "asyncRewake": True, "timeout": 86400}
    if kind == "http":
        return {"type": "http", "url": f"http://127.0.0.1:{port}{URL_MARK}{harness}", "timeout": 5}
    # SessionEnd hooks get about a second; Gemini counts milliseconds, the others seconds.
    secs = 3 if event == "SessionEnd" else 10
    return {"type": "command", "command": f"{exe} {CMD_MARK} {harness}",
            "timeout": secs * 1000 if harness == "gemini" else secs}


def _path(harness: str, home: Path | None) -> Path:
    return (home or setup.user_home()) / _spec(harness)[0]


def _read(path: Path) -> dict | None:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig") or "{}")
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _write(path: Path, data: dict, dry: bool) -> None:
    if dry:
        return
    if path.exists():
        bak = path.with_name(f"{path.name}.bak-{datetime.now():%Y%m%d-%H%M%S}")
        shutil.copy2(path, bak)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def install(harness: str, *, home: Path | None = None, port: int = 47823,
            exe: str = "callmaibe", dry: bool = False) -> list[str]:
    path = _path(harness, home)
    data = _read(path)
    if data is None:
        return [f"! {path} is not a JSON object; left untouched"]
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        return [f"! {path}: 'hooks' is not an object; left untouched"]
    lines, changed = [], False
    for event, matcher, kinds in _spec(harness)[1]:
        ours = [_hook(harness, event, k, port, exe) for k in kinds.split("+")]
        groups = hooks.setdefault(event, [])
        if not isinstance(groups, list):
            lines.append(f"! {path}: hooks.{event} is not a list; skipped")
            continue
        for g in groups:
            if _has_ours(g):
                i = next(i for i, h in enumerate(g["hooks"]) if _is_ours(h))
                new = g["hooks"][:i] + ours + [h for h in g["hooks"][i:] if not _is_ours(h)]
                if new != g["hooks"]:
                    g["hooks"] = new
                    lines.append(f"updated {event}")
                    changed = True
                break
        else:
            groups.append(({"matcher": matcher} if matcher else {}) | {"hooks": ours})
            lines.append(f"added {event}" + (f" (matcher {matcher})" if matcher else ""))
            changed = True
    if not changed:
        return [f"{path}: hooks already up to date"]
    _write(path, data, dry)
    note = [f"{path}: {'would change' if dry else 'changed'}"] + lines
    if harness == "codex":
        note.append("Codex asks you to review new hooks once: run /hooks in Codex and trust them")
        toml = path.with_name("config.toml")
        if toml.exists() and "[[hooks." in toml.read_text(encoding="utf-8", errors="replace"):
            note.append(f"! {toml} also defines hooks; Codex wants one format per folder")
    return note


def remove(harness: str, *, home: Path | None = None, dry: bool = False) -> list[str]:
    path = _path(harness, home)
    data = _read(path)
    if data is None or not isinstance(data.get("hooks"), dict):
        return [f"{path}: no hooks of ours"]
    hooks, lines = data["hooks"], []
    for event in list(hooks):
        groups = hooks[event]
        if not isinstance(groups, list):
            continue
        kept = []
        for g in groups:
            if _has_ours(g):
                lines.append(f"removed {event}")
                g["hooks"] = [h for h in g["hooks"] if not _is_ours(h)]
                if not g["hooks"]:
                    continue
            kept.append(g)
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]
    if not lines:
        return [f"{path}: no hooks of ours"]
    if not hooks:
        del data["hooks"]
    if not data:
        if not dry:
            path.unlink()
        return [f"{path}: {'would be ' if dry else ''}deleted (it held only our hooks)"] + lines
    _write(path, data, dry)
    return [f"{path}: {'would change' if dry else 'changed'}"] + lines


def installed(harness: str, *, home: Path | None = None) -> bool:
    data = _read(_path(harness, home))
    hooks = data.get("hooks") if data else None
    if not isinstance(hooks, dict):
        return False
    for event, _, _ in _spec(harness)[1]:
        groups = hooks.get(event)
        if not isinstance(groups, list) or not any(_has_ours(g) for g in groups):
            return False
    return True
