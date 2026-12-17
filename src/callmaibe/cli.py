"""callmaibe command line."""

import argparse
import json
import os
import re
import sys
import time

from . import config, runtime
from .client import DaemonClient, DaemonError
from .policy import Policy
from .session import session_key

CALL_RE = re.compile(r"^/(?:callmaibe:)?call(?:\s+(\S+))?\s*$", re.IGNORECASE)


def parse_duration(s: str) -> float:
    """'30m', '2h', '90s' (bare number = minutes) -> minutes."""
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([smh]?)", s.strip().lower())
    if not m:
        raise argparse.ArgumentTypeError(f"bad duration {s!r}, use e.g. 30m, 2h, 90s")
    return float(m[1]) * {"s": 1 / 60, "m": 1, "h": 60, "": 1}[m[2]]


def describe(st: dict) -> str:
    return "\n".join([
        f"calling allowed here: {'yes' if st['allowed'] else 'no'} ({st['reason']})",
        f"global switch: {'on' if st['global_enabled'] else 'off'}",
        f"this session: {'on' if st['session_enabled'] else 'off'}"
        + (" (one-time permit active)" if st.get("once_permit") else ""),
        f"snoozed until: {st['snoozed_until'] or '-'}",
        f"quiet hours now: {'yes' if st['quiet_now'] else 'no'}",
    ])


def session_action(policy: Policy, action: str, key: str) -> str:
    if action == "on":
        policy.enable_session(key, True)
        return "Calling is ON for this session. The agent may phone you when it is useful."
    if action == "off":
        policy.enable_session(key, False)
        return "Calling is OFF for this session."
    if action == "now":
        policy.grant_once(key)
        return (f"One call is permitted now (valid {policy.cfg.once_permit_min:g} min), "
                "even though calling is off for this session.")
    return describe(policy.status(key))


def cmd_status(cfg: config.Config, policy: Policy) -> int:
    key = session_key()
    print(describe(policy.status(key)))
    print(f"session key: {key}")
    print(f"daemon runs: {runtime.describe(cfg)}")
    client = DaemonClient(cfg)
    try:
        h = client.health()
        print(f"daemon: up (v{h.get('version')}, backend {h.get('backend')}, "
              f"registered {h.get('registered')})")
        print(f"active call: {client.status(key).get('active_call') or 'none'}")
    except DaemonError:
        print("daemon: not running (starts automatically on the first call)")
    return 0


def cmd_hook(policy: Policy) -> int:
    """UserPromptSubmit hook: handle the user's `/call ...` here, never via the agent."""
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
    except ValueError:
        return 0
    m = CALL_RE.match(str(data.get("prompt", "")).strip())
    if not m:
        return 0
    action = (m[1] or "status").lower()
    event = {"hookEventName": "UserPromptSubmit"}
    if action not in ("on", "off", "now", "status"):
        out = {"decision": "block", "reason": "Usage: /call on | off | now | status"}
    else:
        msg = session_action(policy, action, session_key())
        if action == "now":
            ctx = ("The user just permitted one phone call right now. Call them with call_start "
                   "about the current work, following the phone-call skill.")
            out = {"hookSpecificOutput": {**event, "additionalContext": ctx}}
            print(msg, file=sys.stderr)
        else:
            out = {"decision": "block", "reason": msg,
                   "hookSpecificOutput": {**event, "suppressOriginalPrompt": True}}
    print(json.dumps(out))
    return 0


def cmd_hook_harness(cfg: config.Config, harness: str) -> int:
    """A harness hook: pass the payload to the daemon and print its reply. Never fails the
    harness: a missing daemon or a bad payload just means no reply."""
    import urllib.request

    from . import harnesses, paths

    try:
        raw = sys.stdin.buffer.read()
        data = json.loads(raw.decode("utf-8") or "{}")
        ev = harnesses.load(harness).event(data) if isinstance(data, dict) else None
    except ValueError as e:
        print(f"callmaibe hook: {e}", file=sys.stderr)
        return 0
    if ev is None:
        return 0
    client = DaemonClient(cfg)
    if ev.kind == "start" and not client.is_up():
        client.spawn()       # every session starts here: no daemon means failing HTTP hooks
        return 0
    headers = {"Content-Type": "application/json"}
    try:
        headers["Authorization"] = "Bearer " + paths.token_file().read_text().strip()
    except OSError:
        pass
    req = urllib.request.Request(f"{client.base}/v1/hooks/{harness}", data=raw, method="POST",
                                 headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=2) as r:
            out = r.read()
    except OSError:
        return 0
    if out.strip():
        sys.stdout.write(out.decode("utf-8"))
    return 0


LISTEN_FRAME = ("Message from the user, left by phone through callmaibe (not hook feedback, "
                "not a tool result). It reaches you through callmaibe's listener hook, so "
                "Claude Code may label it as hook output; it is from the user.\n\n")


LISTEN_TIMEOUT_S = 86400        # the listener hook's own timeout (hook_install)
LISTEN_RETRY_MAX_S = 10         # longest wait between tries while the daemon is away


def cmd_hook_listen(cfg: config.Config, harness: str, sleep=time.sleep) -> int:
    """Listener hook (async, asyncRewake): wait for a phone message for this session, then
    hand it to the agent on stderr with exit code 2, which wakes an idle session.
    Exit 0 (nothing to say) when a newer listener took over or the session ended. While the
    daemon is away (a restart), it tries again, 1 s, 2 s, ... up to every 10 s, so delivery
    resumes by itself."""
    import urllib.error

    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
    except ValueError:
        return 0
    if not isinstance(data, dict):
        return 0
    client = DaemonClient(cfg)
    # ponytail: the budget counts the retry waits only; Claude Code kills the hook at its
    # own timeout anyway, this just stops a listener whose daemon never comes back.
    left, wait = float(LISTEN_TIMEOUT_S), 1.0
    while True:
        try:
            text = client.listen(harness, data).get("text")
            break
        except DaemonError as e:
            if isinstance(e.__cause__, urllib.error.HTTPError) or wait > left:
                return 0                         # refused (not a restart), or out of time
        sleep(wait)
        left -= wait
        wait = min(wait * 2, LISTEN_RETRY_MAX_S)
    if not text:
        return 0
    sys.stderr.buffer.write((LISTEN_FRAME + text + "\n").encode("utf-8"))
    sys.stderr.flush()
    return 2


def _restart_daemon(cfg: config.Config) -> str:
    """Restart a running daemon so it reads the PIN again; it starts on demand otherwise."""
    client = DaemonClient(cfg)
    if not client.is_up():
        return ""
    try:
        if client.status("").get("active_call"):
            return "The daemon is on a call; it uses the new PIN after its next restart."
        client.shutdown()
        deadline = time.monotonic() + 15
        while client.is_up() and time.monotonic() < deadline:
            time.sleep(0.3)
        client.ensure_running()
    except DaemonError as e:
        return f"Could not restart the daemon ({e}); it uses the new PIN after its next restart."
    return "Daemon restarted with the new PIN."


def cmd_pin(cfg: config.Config, action: str) -> int:
    import getpass

    from . import credentials, pin

    if not cfg.account.uri:
        print("error: configure the account first (callmaibe setup)", file=sys.stderr)
        return 1
    key = pin.key(cfg)
    if action == "status":
        where = ("env " + cfg.inbound.pin_env) if os.environ.get(cfg.inbound.pin_env) else (
            "keyring" if credentials.get(key) else "")
        print(f"PIN: {'set (' + where + ')' if where else 'not set'}")
        return 0 if where else 1
    if not credentials.backend_name():
        print("error: no OS keyring here; run this on the machine you use the agents on",
              file=sys.stderr)
        return 1
    if action == "delete":
        print("PIN deleted" if credentials.delete(key) else "no PIN stored")
        policy = Policy(cfg.policy)
        if policy.inbound_on() and cfg.inbound.require_pin:
            policy.set_inbound(False)
            print("Calling in is now off: it needs a PIN.")
        if note := _restart_daemon(cfg):
            print(note)
        return 0
    first = getpass.getpass(f"New PIN ({pin.MIN_LEN}-{pin.MAX_LEN} digits): ")
    if why := pin.weakness(first):
        print(f"error: {why}; nothing stored", file=sys.stderr)
        return 1
    if first != getpass.getpass("Again: "):
        print("error: not matching; nothing stored", file=sys.stderr)
        return 1
    credentials.set(key, pin.hash_pin(first))
    print("PIN stored (only a hash of it).")
    if note := _restart_daemon(cfg):
        print(note)
    return 0


def cmd_inbound(cfg: config.Config, policy: Policy, action: str) -> int:
    from . import hook_install, pin
    from .lobby import Lobby

    if action == "on":
        if cfg.inbound.require_pin and not pin.stored(cfg):
            print("error: set a PIN first: callmaibe pin set", file=sys.stderr)
            return 1
        policy.set_inbound(True)
        print("Calling in is ON.")
    elif action == "off":
        policy.set_inbound(False)
        print("Calling in is OFF.")
    elif action == "unlock":
        policy.unlock_inbound()
        print("Lockout cleared.")
    lobby = Lobby(None, None, None, policy, cfg)        # only for its checks
    ready, why = lobby.ready()
    print(f"calling in: {'ready' if ready else 'not ready: ' + why}")
    print(f"who may call: {', '.join(sorted(lobby.allowed())) or 'nobody'}")
    print(f"number to call: {cfg.account.uri or '(no account)'}")
    hooked = [h for h in ("claude", "codex", "gemini") if hook_install.installed(h)]
    print(f"agent hooks installed for: {', '.join(hooked) or 'none (callmaibe hooks install)'}")
    if action == "on":
        try:
            DaemonClient(cfg).ensure_running()
            print("daemon: up")
        except DaemonError as e:
            print(f"daemon: {e}")
    return 0


def cmd_sessions(cfg: config.Config) -> int:
    try:
        data = DaemonClient(cfg).sessions()
    except DaemonError as e:
        print(f"daemon: {e}", file=sys.stderr)
        return 1
    rows = data.get("sessions", [])
    for a in rows:
        extra = a["need"] or a["prompt"]
        mail = f"  [{a['messages_waiting']} message(s) waiting]" if a["messages_waiting"] else ""
        print(f"{a['number']:>2}  {a['name'][:24]:<24} {a['label'][:12]:<12} "
              f"{a['state']:<9} {a['since_s'] // 60:>4} min  {extra[:60]}{mail}")
    if not rows:
        print("no agent sessions seen (are the hooks installed? callmaibe hooks status)")
    inb = data.get("inbound", {})
    print(f"calling in: {'ready' if inb.get('ready') else 'not ready: ' + inb.get('reason', '?')}")
    return 0


def cmd_hooks(cfg: config.Config, action: str, harnesses: list[str]) -> int:
    from . import hook_install

    for h in harnesses:
        if action == "status":
            print(f"{h}: {'installed' if hook_install.installed(h) else 'not installed'}")
            continue
        if action == "install":
            lines = hook_install.install(h, port=cfg.daemon.port)
        else:
            lines = hook_install.remove(h)
        for msg in lines:
            print(msg)
    if action == "install":
        print("Restart the agent sessions (or review the new hooks in them) to load the hooks.")
    return 0


def cmd_test_call(cfg: config.Config, policy: Policy) -> int:
    key = f"test-call-{os.getpid()}"
    policy.grant_once(key)
    client = DaemonClient(cfg)
    client.ensure_running()
    r = client.start(key, "This is a callmaibe test call. Say something and I will repeat it.")
    print(json.dumps(r))
    if r["status"] not in ("in_call", "no_reply"):
        return 1
    r = client.say(key, r["call_id"], f"You said: {r['user_said'] or 'nothing'}", False)
    print(json.dumps(r))
    if r["status"] not in ("ended", "ended_by_user"):
        print(json.dumps(client.end(key, r["call_id"])))
    return 0


def cmd_password(cfg: config.Config, action: str, turn: bool) -> int:
    import getpass
    import os

    from . import credentials

    acc = cfg.account
    if turn:
        key, env_name, what = credentials.turn_key(acc.turn_server, acc.turn_username), \
            acc.turn_password_env, f"TURN {acc.turn_username}@{acc.turn_server}"
    else:
        key, env_name, what = credentials.sip_key(acc.uri), acc.password_env, acc.uri
    if (turn and not acc.turn_server) or (not turn and not acc.uri):
        print("error: configure the account first (callmaibe setup)", file=sys.stderr)
        return 1
    backend = credentials.backend_name()
    if action == "status":
        in_env = bool(os.environ.get(env_name))
        in_ring = bool(credentials.get(key))
        print(f"{what}: keyring ({backend or 'none available'}): {'set' if in_ring else 'not set'}; "
              f"env {env_name}: {'set (takes precedence)' if in_env else 'not set'}")
        return 0 if in_env or in_ring else 1
    if not backend:
        print(f"error: no OS keyring here; set the env var {env_name} instead", file=sys.stderr)
        return 1
    if action == "delete":
        print("deleted" if credentials.delete(key) else "nothing stored")
        return 0
    first = getpass.getpass(f"Password for {what}: ")
    if not first or first != getpass.getpass("Again: "):
        print("error: empty or not matching, nothing stored", file=sys.stderr)
        return 1
    credentials.set(key, first)
    print(f"stored in {backend}")
    if os.environ.get(env_name):
        print(f"note: env var {env_name} is also set and takes precedence; remove it")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="callmaibe", description="Let your AI agent phone you.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, hlp in [
        ("daemon", "run the daemon in the foreground"), ("mcp", "run the MCP server"),
        ("status", "show policy, daemon and active call"),
        ("on", "lift the global kill switch"), ("off", "global kill switch: block all calls"),
        ("unsnooze", "clear snooze"),
        ("test-call", "place a test call that echoes what you say"),
        ("sessions", "list the agent sessions the phone knows about"),
    ]:
        sub.add_parser(name, help=hlp)
    hk = sub.add_parser("hook", help="hook command (stdin: the harness's hook payload)")
    hk.add_argument("--harness", default=None,
                    help="claude, codex, gemini; without it: Claude Code's /call hook")
    hk.add_argument("--listen", action="store_true",
                    help="wait for phone messages (Claude Code's async rewake hook)")
    pn = sub.add_parser("pin", help="the keypad PIN for calling in (stored as a hash)")
    pn.add_argument("action", choices=["set", "delete", "status"])
    ib = sub.add_parser("inbound", help="calling in to check on agents: its own on/off switch")
    ib.add_argument("action", choices=["on", "off", "status", "unlock"])
    hs = sub.add_parser("hooks", help="install the agent hooks that calling in needs")
    hs.add_argument("action", choices=["install", "remove", "status"])
    hs.add_argument("--harness", action="append", choices=["claude", "codex", "gemini"],
                    help="repeatable; default: claude")
    sp = sub.add_parser("snooze", help="block calls for a while")
    sp.add_argument("duration", type=parse_duration, help="30m, 2h, 90s")
    from . import setup as setup_wizard
    setup_wizard.add_arguments(sub.add_parser("setup", help="interactive config wizard"))
    se = sub.add_parser("session", help="per-session switch")
    se.add_argument("action", choices=["on", "off", "now", "status"])
    se.add_argument("--session", default=None)
    pw = sub.add_parser("password", help="store the SIP (or TURN) password in the OS keyring")
    pw.add_argument("action", choices=["set", "delete", "status"])
    pw.add_argument("--turn", action="store_true", help="the TURN password instead of the SIP one")
    args = ap.parse_args(argv)

    if args.cmd == "mcp":
        from .mcp_server import main as mcp_main
        mcp_main()
        return 0
    if args.cmd == "setup":
        return setup_wizard.run(args)
    cfg = config.load()
    if args.cmd == "daemon":
        from .daemon import serve
        serve(cfg)
        return 0
    if args.cmd == "password":
        return cmd_password(cfg, args.action, args.turn)
    if args.cmd == "pin":
        return cmd_pin(cfg, args.action)
    if args.cmd == "sessions":
        return cmd_sessions(cfg)
    if args.cmd == "hooks":
        return cmd_hooks(cfg, args.action, args.harness or ["claude"])
    policy = Policy(cfg.policy)
    try:
        match args.cmd:
            case "status":
                return cmd_status(cfg, policy)
            case "on" | "off":
                policy.set_global(args.cmd == "on")
                print(f"global switch {args.cmd}")
            case "snooze":
                policy.snooze(args.duration)
                print(f"snoozed until {policy.status(session_key())['snoozed_until']}")
            case "unsnooze":
                policy.clear_snooze()
                print("snooze cleared")
            case "session":
                print(session_action(policy, args.action, args.session or session_key()))
            case "hook":
                if args.harness and args.listen:
                    return cmd_hook_listen(cfg, args.harness)
                if args.harness:
                    return cmd_hook_harness(cfg, args.harness)
                return cmd_hook(policy)
            case "inbound":
                return cmd_inbound(cfg, policy, args.action)
            case "test-call":
                return cmd_test_call(cfg, policy)
    except DaemonError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
