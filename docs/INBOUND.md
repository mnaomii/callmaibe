# Inbound calls: phone in to check on your agents

Status: S1 and M1 built (calling in, PIN, briefing, messages), plus the Claude Code listener
(messages arrive within seconds, idle sessions wake). M2 live talk is built for Claude Code:
pick an agent and talk with it, then go back to reception (see "M2 results").
Research date: 2026-11-02. Facts marked (unverified) come from secondary sources.

## Goal

Call your agent's SIP address from any softphone at any time, hear what every running
coding-agent session is doing, and talk to one of them. Several sessions at once, in any
mix of harnesses (Claude Code, Codex CLI, Gemini CLI, Copilot CLI, Cursor, OpenCode, ...),
on Linux, macOS or Windows.

## Design principles

1. **The core never touches a harness.** Telephony, lobby, call legs, policy and speech know
   nothing about Claude Code or any other agent. They talk to sessions only through the
   Session Bus (a small local HTTP API).
2. **Adapters run inside the harness's own environment**, as the session's MCP server and
   hook commands. That one rule handles WSL vs Windows, containers and remote dev: whatever
   can reach the harness is already running next to it.
3. **Two universal channels, one optional upgrade.**
   - MCP tools = how an agent *talks* on the call (every harness has MCP).
   - Hooks = how the phone *gets noticed* at a tool boundary or end of turn (every major
     harness now has hooks with a "keep going" signal).
   - A wake API = how an *idle* session gets woken. Only some harnesses have one; it is an
     optional adapter.
4. **Graceful degradation, said out loud.** Each session has a capability tier, and the
   lobby says what is possible ("Gemini is idle and can't be woken from the phone. Want to
   leave a message?").
5. **Content-free doorbell.** Whatever wakes or nudges a session only says "the user is on
   the phone for you, call `call_pickup`". The conversation itself flows through MCP tool
   results, the same trusted path outbound calls use today.
6. **Documented interfaces by default.** Anything undocumented sits behind feature detection
   with a documented fallback, and `callmaibe doctor` tests it on the user's machine.
7. **Any SIP provider, any softphone.** Phone numbers (a SIP trunk) and a browser phone
   (WebRTC) can come later as more `Telephony` backends.

## The voice experience

| Style | Feels like | Picking a session | Verdict |
|---|---|---|---|
| Switchboard | an old phone menu | "say one for..." | predictable, slow past 3 sessions |
| **Briefing** | a chief of staff | a number, a name, or "the one that needs me" | **recommended** |
| Straight through | a voicemail inbox | connects to the most urgent session | used automatically with one session |
| Operator | an AI receptionist | you ask, it relays | later add-on: slower, costs an extra session |

```
Phone: Hi. Three agents are running. Two needs you: thesis, a question about the chart.
       One is done: callmaibe. Three is still working on the API tests.
You:   Two.
Phone: Putting you through to thesis.
Agent: Hi, I'm halfway through the results chapter. Should the chart use log scale?
You:   Yes. Switch to one.
```

- Urgent first: waiting for you, then finished, then working.
- **Stable numbers** for as long as a session lives; also names and "the one that needs me".
- The phone itself handles "switch to...", "back", "who else", "leave a message for three:
  ...", the star key and hang-up. Only short phrases that start with a command word count
  (a message may also follow filler: "another message for two", "can you tell two that"),
  so "switch the chart to log scale" still reaches the agent. A pick may be phrased
  naturally: "I want to talk to two", "can I talk to two", "put me through to two",
  "connect me with two". A lone "to" or "too" is two.
- Star and the back-to-reception phrases ("take me back", "reception") work anywhere on the
  call and are never taken as a message.
- **Interrupting reception**: talk over it (a lone "two" is enough, 300 ms of speech:
  `reception_barge_in_min_ms`; an agent's live talk keeps 700 ms) or press a digit. A digit
  stops what plays at once and picks that agent like saying its number. With more than nine
  agents a number ends with hash or a 1.5 s pause. Digits are ignored while an agent talks.
- **Coming back to reception** (star, "take me back", the agent's hand-back, a timeout) says a
  short line, "You're back at reception. Say a number, or list.", plus any notice ("api is
  still busy", "thesis wanted to talk to you"). "List", "who's there", "repeat" or "the
  agents" read the whole briefing. The first briefing after the PIN is always whole.
- "No" at "Want to leave it a message?" goes back to reception; "bye" hangs up.
- A dictated message ends after 2 s of silence, not the usual 0.9 s, so a pause to think
  doesn't cut it in two.
- Two agents with the same name (two sessions in one folder) also say their topic:
  "One, callmaibe, about: fix the lobby tests, finished just now."
- The briefing is daemon code, no LLM: instant, free, private.

## Capability tiers

| Tier | Status in the briefing | Busy session | Idle session |
|---|---|---|---|
| **A: Live** | live (harness API) | reached between tool calls | woken now |
| **B: Boundary** | from hooks | reached at the next tool boundary or end of turn | message waits for your next prompt |
| **C: Presence** | "running in folder X" | message only | message only |

- Every session with our MCP server is at least tier C.
- Installing our hooks lifts it to B.
- A wake adapter lifts it to A.
- A session reports its tier; the lobby never promises more.

## Harness matrix (latest versions, 2026-11-02)

| Harness | Notice a busy session (hook) | End-of-turn "keep going" | Wake idle / API | Live status |
|---|---|---|---|---|
| Claude Code | PostToolUse `additionalContext` | Stop `decision: block` | async command hook with `asyncRewake` (documented; used by the listener); inbox pipe/socket (message format undocumented); channels (dev flag every launch) | `claude agents --json` |
| Codex CLI | PostToolUse `additionalContext` | Stop `decision: block` | app-server `turn/start` / `turn/steer`, only if the TUI runs `--remote` on an app-server (experimental) | app-server `thread/status/changed` |
| Gemini CLI | AfterTool `additionalContext` | AfterAgent `deny` + reason | none official | hooks |
| Copilot CLI | postToolUse `additionalContext` | agentStop `block` | SDK server mode (unverified) | hooks |
| Cursor | postToolUse `additional_context` | stop `followup_message` | none local (cloud agents only) | hooks (CLI coverage unverified) |
| OpenCode | plugin `tool.execute.after` | plugin `session.idle` | `POST /session/:id/prompt_async`, when its server is on | `GET /session/status` |
| Kiro CLI | postToolUse | stop `block` | none | hooks |
| Goose, Cline, Windsurf, Zed, Amp | partial or unverified | | Goose `goosed` API (unverified) | |

Standards checked:

- **MCP**: no standard server-to-model push exists. The Triggers & Events working group is
  only "ideating" one.
- **MCP 2026-07-28**: removes protocol sessions and the initialize handshake, and deprecates
  roots and sampling. So we must not rely on any of those.
- **ACP** (Agent Client Protocol): one client owns the agent process. It cannot attach to a
  session you started in your terminal.
- **A2A** (Agent2Agent protocol): no coding harness accepts external tasks over it natively.

Optional universal wake: `callmaibe run -- <any terminal agent>` runs the agent in a pseudo
terminal and types the doorbell when it is idle. It works with any CLI agent, but types into
your terminal, so it is opt-in.

## Architecture

```
 softphone --SIP/TLS--> provider --> daemon
                                     |-- Telephony   inbound + outbound, caller check, PIN
                                     |-- Lobby       briefing, voice commands, transfers
                                     |-- Calls       one physical call, many legs
                                     |-- Policy      outbound switches; separate inbound switch
                                     `-- Session Bus /v1 (HTTP 127.0.0.1 + token)
                                            ^                 ^
                     register, long-poll    |                 |  normalized events
                                            |                 |
   per session:   callmaibe mcp --harness X                  callmaibe hook --harness X <event>
                  - call_* tools, call_pickup                 - status events
                  - wake adapter (optional)                   - inject the doorbell at boundaries
```

### Session identity (no harness ids needed)

- MCP servers get no session id from any harness, and MCP 2026-07-28 drops protocol
  sessions. So identity stays process-based, as `session.py` does today. It is generalized
  in two ways:
  - The hook and the MCP server each send their ancestor PID chain.
  - The daemon joins them on the **nearest common ancestor**, which is the harness process.
- This needs no table of process names, so new harnesses work unchanged.
- Each harness's own `session_id`, title and transcript path come from hook payloads and
  are stored as attributes.
- `CALLMAIBE_SESSION` still overrides.
- Limit: an IDE that runs several chats in one process looks like one session per window.
- **M1 needs no join.** The briefing and messages come from hooks only, so a session is
  keyed by `harness:session_id` from the hook payload. M2 has to link the MCP server to its
  session, either with this join or with a one-time code in the doorbell that `call_pickup`
  passes back.

### Session Bus API (v1)

| Endpoint | Caller | Purpose |
|---|---|---|
| `POST /v1/sessions` | MCP server at startup | register: harness, ancestors, cwd, tier, version |
| `GET /v1/sessions/{key}/inbox?wait=30` | MCP server | long-poll for rings and messages |
| `POST /v1/sessions/{key}/events` | hook | `start`, `prompt`, `tool`, `waiting`, `stop`, `end` + title, session id |
| `GET /v1/sessions/{key}/pending` | hook | anything to inject right now? (fast path) |
| `GET /v1/sessions` | lobby, `callmaibe sessions` | snapshot for the briefing |
| `POST /v1/calls/{leg}/pickup` | `call_pickup` tool | claim a waiting leg (built in M2 as `POST /call/pickup`) |

- Anyone can write an adapter in any language: it only has to call these endpoints.
- The bus is versioned, so adapters and daemon can upgrade independently.
- **Built in M1**, simpler than the table:
  - `POST /v1/hooks/{harness}` takes the harness's raw hook payload. The daemon maps it with
    `harnesses/<harness>.json` and answers with the harness's own JSON, or an empty 200.
  - Claude Code posts there directly with an HTTP hook, so no process starts per tool call.
    Codex and Gemini CLI use `callmaibe hook --harness X`, which forwards stdin.
  - `GET /v1/sessions` is the snapshot (with the token).
  - `POST /v1/listen/{harness}` is the listener's long-poll (same localhost checks as the
    hook endpoint). It answers `{"text": ...}` when a message comes, or `{}` when a newer
    listener of the same session took over, the session ended, or 23 hours passed.
  - The rest of the table is for M2.

### Harness adapters

- **Hook mapping as data**: one small file per harness gives event names, the JSON output
  for "inject context" and "keep going", and install paths. A new harness usually needs only
  this file.
- **Wake adapter as code**, optional:

  ```python
  class Wake(Protocol):
      def detect(self, env: dict) -> bool: ...    # feature check, not a version pin
      def ring(self, note: str) -> bool: ...      # deliver the doorbell; False = could not
  ```

  First implementations:
  - `claude-inbox` (spike needed)
  - `claude-channel` (dev flag)
  - `opencode-http`
  - `pty` (opt-in)
- **Packaging per harness**: `callmaibe setup --harness codex|gemini|cursor|...` writes the
  MCP config (with `--harness X`), the hooks, and the instructions. The Claude Code plugin
  stays the richest package.
- Agent instructions live in the MCP tool descriptions, which every harness passes to the
  model. Skills and commands are extras where supported.

### When you pick session N

M1 takes messages only. **Claude Code** gets them **right away** through its listener (see
"Waking Claude Code with a background hook"), busy or idle. Otherwise, and for Codex and
Gemini CLI, a message is handed over at the agent's **end of turn** (the Stop hook makes it
continue with the message) or with **your next prompt** there. Not after a
tool call: a check with Claude Code (2026-11-02) showed the model reads text added there as
part of the tool's output, and it rightly ignored it as untrusted ("That came from the tool
output, not from you"). The same text at end of turn or with the prompt was followed. The
doorbell in M2 has the same problem, so steps 1-2 below will need the end-of-turn hook or a
`call_*` tool result instead.

1. **Tier A**: ring now. The phone says "putting you through" and plays the thinking cue.
2. **Tier B, busy**: the next PostToolUse-style hook injects the doorbell. The end-of-turn
   hook does the same if the turn ends first.
3. **Tier B, idle, or tier C**: "It can't be woken from the phone. Leave a message?" The
   message is injected with the next prompt you type there (prompt-submit hook), or with the
   next `call_*` tool result.
4. After about 20 s without a pickup, the phone offers the message option anyway.
5. When the agent calls `call_pickup`, the leg is live. `call_say` / `call_end` work as today.
   Switching moves the line to a new leg; the old leg's next call returns `transferred`.

## Concurrency: one line, many agents

The daemon gets one **line state machine**. It is the only thing that dials, answers or
moves the line between agents, and it handles one event at a time, so two events never race.

The core rule: **while a physical call exists, nobody dials a second one.** Every new
request becomes a *leg* on the call you are already on.

- **Why**: in-band call waiting works with any softphone, needs no hold or resume
  signalling, and stays fully under our control.

| Line is | Event | What happens |
|---|---|---|
| idle | agent calls `call_start` | dial out, as today |
| idle | you call in | answer: PIN, then the briefing |
| **dialing you** (not answered yet) | **you call in at the same moment** | **your call wins**: cancel the outgoing call, answer yours, and put you straight through to that agent. Its `call_start` carries on as a leg, so the agent never notices |
| in a call | another agent calls `call_start` | **call waiting**: at the next pause (never while you talk) a short double beep, then "Thesis wants to talk to you. Say switch, or later." |
| in a call, waiting announced | you say "switch" | the current agent's next tool result is `transferred` ("the user moved to another agent and may come back"); the waiting agent's `call_start` continues as a live leg |
| in a call, waiting announced | you say "later" or ignore it | after `ring_timeout_s` the waiting agent gets `line_busy`, with "the user was told you want to talk". The lobby lists it first ("Thesis wanted to talk to you") |
| in a call | you hang up | waiting agents get `line_busy`. No automatic redial, and their wish shows in the next briefing for 30 minutes |
| in a call | a second inbound call (another device) | reject with 486 busy |
| any | two agents call at the same instant | the state machine orders them: the first dials, the second waits |

Details:

- **Several agents waiting**: first in, first announced: "Thesis wants to talk, and one more."
- **Outbound policy still applies**: a waiting agent needs `/call on` like any outbound
  call. When you connect to an agent from the lobby, you started it, so no switch is needed.
- **New agent-facing statuses**: `transferred`, and `line_busy` with a reason. Both say:
  keep working, and the user can connect you later.

## Telephony (any SIP provider)

- New interface members:
  - `Telephony.wait_incoming()`
  - `Call.answer()`
  - `Call.reject(code)`
  - `Call.read_dtmf()`
  - `Call.caller`
- **Caller allowlist** on the normalized `user@host`, checked before ringing. Unknown callers
  get 403 with no media.
- **PIN**: keypad digits (RFC 4733, or SIP INFO), with spoken digits as a fallback for
  softphones without a keypad.
- **Keep the line reachable**: re-register every 60-120 s, so NAT keeps the TLS flow open.
- **Fix TLS certificate checking** before inbound ships. Today `telephony/pjsua2.py:494`
  sets `verifyServer = False`.
  - Fix: verify against the OS CA bundle, with a config override and a loud opt-out
    (`account.tls_verify = false`) for private servers.
  - Checked 2026-11-02 from WSL: `sip.linphone.org:5061` presents a Let's Encrypt
    certificate for `sip.linphone.org` that validates against
    `/etc/ssl/certs/ca-certificates.crt`.
  - This is independent of inbound and worth doing now.
- **PIN on Linphone**: the in-call keypad sends RFC 4733 events by default, and SIP INFO is
  an option. pjsua2 decodes both. The S1 test call confirms it.
- The daemon's platform is unchanged: native on Linux and macOS, WSL on Windows. Adapters run
  next to the harness, so nothing else cares where the daemon runs.

### S1 results (2026-11-02, local robot caller)

Built in `telephony/base.py` and `telephony/pjsua2.py`. Tests are in `tests/test_pjsua2.py`
(a robot account in the same Endpoint calls ours on 127.0.0.1), and the end-to-end run is
`scripts/spike_inbound.py --robot`.

| Check | Result |
|---|---|
| Inbound off (default) | 486 busy, as before |
| Caller not on the allowlist | 403, and no 180 Ringing is ever sent |
| Allowed caller | rings (180), `wait_incoming()` returns it, `answer()` connects it |
| Hello audio | heard by the caller over SRTP + G.722. Whisper transcribed Kokoro's hello correctly |
| Keypad, RFC 4733 | `1234#` arrives once per key, in order |
| Keypad, SIP INFO | same |
| Caller gives up before we answer | `REMOTE_HANGUP`, and a late `answer()` is a no-op |
| `reject(603)` / `reject(486)` | the caller sees declined / busy |
| `RTP/SAVP` and `RTP/SAVPF` offers | accepted |
| Best-effort SRTP (`RTP/AVP` + `a=crypto`) and plain RTP | refused with 488 by pjsua, before `onIncomingCall` |

Found on the way:

- **The committed code aborts the process on any inbound call.** A final answer sent inside
  `onIncomingCall` frees the INVITE that pjsua still holds
  (`pjsip_rx_data_free_cloned: Assertion 'rdata' failed`). The fix is to send the answer
  from the next loop pass.
- **Encryption depends on the softphone's setting.** The Linphone app answers our offers with
  `RTP/SAVP`, which says nothing about what it offers when it calls us. If it offers
  best-effort SRTP, ZRTP or plain RTP, inbound gets 488. The real test call shows which one.
  Supporting best-effort SDES would need `srtpUse = OPTIONAL`, which also changes our
  outbound offers, plus a hang-up when the negotiated media is not SRTP.

Real call (2026-11-02, `scripts/spike_inbound.py`, the Linphone app on mobile, LinphoneSDK 5.5):

| Check | Result |
|---|---|
| Proxy to our contact | the INVITE arrived over TLS from sip.linphone.org, through WSL's NAT |
| Allowlist | the caller was `odinite@sip.linphone.org`, matching `callee.uri` |
| Offer | `RTP/SAVPF` with SDES crypto (AES-GCM and AES-CM suites), so it was accepted |
| Media | SRTP. ICE completed, and a re-INVITE afterwards was handled |
| Keypad | `4829#`, every key once, by RFC 4733 (no SIP INFO sent) |
| Timing | 180 and 200 sent 7 ms apart. The whole call took 14 s |

- **Codec**: the app offers opus, speex/16000, speex/8000, PCMU, PCMA and G.729, but not
  G.722. So the call ran on PCMU at 8 kHz. The wheel has speex/16000, so listing it after
  G.722 in `media.codecs` would give wideband audio, and better speech-to-text, for this app.
  Done (2026-12-17): `speex/16000` is now in the default `media.codecs`, after G.722. It
  applies to outbound calls too.

### M1 results (2026-11-02)

Built:

| Piece | Where |
|---|---|
| Hook mappings for Claude Code, Codex CLI, Gemini CLI | `harnesses/*.json`, payload fixtures in `tests/fixtures/hooks/` |
| Hook installer (merges, never clobbers, backups) | `hook_install.py`, `callmaibe hooks install` |
| Session list, stable numbers, message inbox | `agents.py` (saved in `<home>/agents.json`) |
| Hook endpoint, session list | `daemon.py` |
| The lobby: PIN, briefing, commands, messages | `lobby.py`, words in `voice_commands.py` |
| Answering through the call engine | `CallManager.accept()`: no thinking fillers, the menu always speaks |
| PIN (salted scrypt hash in the keyring) | `pin.py`, `callmaibe pin set` |
| Inbound switch and lockout | `policy.py`, `callmaibe inbound on/off/status/unlock` |
| Inbound in the test line | `telephony/fake.py`: `ring()`, `press()` |

Checked:

- Unit and flow tests on the fake line: PIN right, wrong 3 times (lockout, then 403), no
  keys, no agents, one agent, several, pick then message, busy line (486), strangers (403).
- One headless Claude Code run against a test daemon with HTTP hooks: events arrive as
  `prompt, tool, stop, end`, and the end-of-turn and next-prompt deliveries were followed.
- The real stack in WSL (pjsua2 on 127.0.0.1, Kokoro, Whisper): a robot caller keyed the
  PIN, heard the briefing, said "Message for one. Run the tests again", heard the read-back
  and said bye. The message landed in session 1 ("Run the test again": Whisper dropped one
  letter).

Real call (2026-12-17, the Linphone app, real Claude Code sessions): PIN, briefing, a message
left, and an idle session woken within seconds by the listener all worked.

Notes:

- Codex has no notification hook. Its `PermissionRequest` hook stands in for "needs you".
  New hooks must be trusted once in Codex with `/hooks`.
- The Gemini CLI docs now say Gemini CLI was replaced by Antigravity CLI (2026-06-18). The
  mapping is for Gemini CLI.
- Command hooks start a process per event. On this Windows machine that is 0.7-1.7 s each
  (Python start-up), so the HTTP hook matters for Claude Code. Codex and Gemini still pay it
  on every tool call.

### Waking Claude Code with a background hook (experiments, 2026-11-02)

Claude Code documents async command hooks with `"asyncRewake": true`. The hook runs in the
background, and when it exits with code 2 its stderr reaches Claude at once, even when the
session is idle. Checked with headless sessions (`claude -p`, stream-json input), haiku and
sonnet:

| Check | Result |
|---|---|
| Message mid-turn, during a 15 s command | taken as "your latest message" and followed |
| Message to an idle session | it woke up by itself and followed it |
| Time limit | enforced (a 15 s limit kills a 30 s wait); `"timeout": 86400` is accepted |
| Re-arming | a woken turn fires UserPromptSubmit, then Stop, so a new listener starts |
| Wording | 9 of 9 woken sessions followed a harmless request, with any of three wordings |
| Real actions (prototype) | idle: woke and wrote `idle.txt`. Busy in `sleep 20`: wrote `busy.txt` mid-turn |
| Framing | Claude sees it as "Stop hook" feedback. Asked who sent it, it once said "the harness's stop hook, not you" |

The prototype: a listener hook on SessionStart and Stop reads its `session_id`, long-polls
the daemon, and exits 2 with the message.

- **Listeners pile up**: one per turn, each waiting up to its timeout. The daemon must keep
  only the newest waiter per session and answer the older ones with nothing (exit 0).
- **Checked in the real call (2026-12-17)**: the interactive terminal shows the wake as
  "Stop hook feedback". Still not checked: what happens while a permission dialog is open.
- **This gives Claude Code tier A with documented hooks only**: messages within seconds,
  idle sessions woken, and so the M2 doorbell for idle sessions too. Codex and Gemini keep
  end-of-turn delivery until an equivalent shows up.

Built (2026-12-17):

- `callmaibe hooks install` adds `callmaibe hook --harness claude --listen` on SessionStart
  and Stop (`"async": true, "asyncRewake": true, "timeout": 86400`) next to the HTTP hooks.
  Run it again to add the listener to an older install.
- The listener posts its hook payload to `POST /v1/listen/claude` and waits. The daemon
  keeps only the newest listener per session; older ones get `{}` and exit 0.
- When the daemon is away (a restart, or it isn't up yet), the listener tries again after
  1, 2, 4 and 8 s, then every 10 s, instead of exiting, so messages arrive at once again
  after a restart. It gives up only on an HTTP error or after the hook's 24 h.
- A session that ends with messages it hasn't got keeps them for an hour: when it comes back
  with the same session id (`claude --resume`), they go to its first listener or hook.
- A message goes to the waiting listener at once. With no listener it waits in the inbox
  for the next listener, the Stop hook or the next prompt, whichever comes first. The inbox
  is emptied under one lock, so a message goes out once. If the listener's connection is
  already closed (its process died), the message stays in the inbox.
- The listener prints the message on stderr and exits 2. The text starts by saying it is a
  message the user left by phone through callmaibe, not hook feedback.
- The woken turn's UserPromptSubmit prompt is the harness's `<task-notification>` text.
  Prompts that start with a tag like that don't replace the session's topic.
- Headless check (`claude -p`, haiku, a test daemon): an idle session woke 7-9 s after the
  message, wrote `idle.txt`, and when asked who sent it said "You sent this request by phone
  through callmaibe".
- The SessionStart hook starts the daemon when it is down, so the HTTP hooks don't fail on
  every tool call.
- The real call (2026-12-17) showed the wake in the terminal as "Stop hook feedback". Still
  not checked: a message while a permission dialog is open (the lobby still says "after you
  answer there" for that case).

## M2 results: live talk (2026-12-17)

```
Phone: One agent is running. One, garden, Claude Code. It's idle. Want to talk to it?
You:   Yes.
Phone: Putting you through to garden.       (thinking sound until it picks up)
Agent: Hello, I'm in the garden project. What's up?
You:   ...
You:   Reception.                          (or press star)
Phone: You're back at reception. ...
```

How it works:

- **Who can be put through**: a Claude Code session with the listener hook that isn't waiting
  for you in the terminal. When it is busy (its listener was used up by a message, or its
  turn hasn't ended yet), the phone says "It's busy, so it may take a moment", plays the
  thinking sound and rings it as soon as its listener comes back at the end of its turn,
  within the 60 s pickup limit. Others (Codex, Gemini CLI, no listener hook, waiting in a
  terminal dialog) get "Want to leave it a message?", as before.
- **Doorbell**: the lobby rings the listener with a content-free note and a one-time code:
  "The user is on the phone right now and wants to talk with you. Pick up with the
  call_pickup tool, code a4179a, ...". The code links the MCP server to the call, so no
  process join is needed.
- **`call_pickup(code, message)`** (MCP tool, `POST /call/pickup`): speaks `message`, then
  returns the reply like `call_start`. From then on `call_say` works as on outbound calls; the
  daemon routes those turns through the lobby (`Lobby.turn`).
- **While waiting**: the thinking cue until it picks up; after that the cue and the usual
  "still on it" fillers between turns. What you say meanwhile goes to the agent first, as on
  outbound calls. The outbound idle hang-up is off on these calls.
- **Back to reception**, without the PIN again:

  | How | Notes |
  |---|---|
  | say "reception", "back to the menu", "another agent", "someone else", "take me back", ... | short phrases only (`voice_commands.escape`); "go back to the previous version" still reaches the agent. In the menu they are never taken as a message |
  | say "switch to three" / "talk to thesis" / "I want to talk to two" | straight on to that agent |
  | press star | always, in the menu too; it cuts off whatever plays, the agent mid-sentence too |
  | press an agent's number | in the menu, at once; ignored while an agent talks |
  | the agent calls `call_end` | on these calls it hands you back instead of hanging up |
  | no pickup within 60 s | "It didn't pick up. It may be busy, or waiting for you in the terminal. Want to leave it a message?" |
  | the agent silent for 5 minutes | "It is still busy. You're back at reception." |

- **What the agent hears**: its next `call_say` returns `transferred` ("the user went back to
  the phone menu and may come back. Keep working."). A late `call_pickup` gets the same.
  After `call_end` it gets `ended` with "the user is back at the phone menu". If you hang up,
  it gets `ended_by_user` as on outbound calls.
- **Permissions**: Claude Code asks before a new MCP tool runs. Allow `call_pickup` (with
  `call_say` and `call_end`) once, or the pickup waits on that prompt until the 60 s run out.

Checked:

- Fake-line tests (`tests/test_lobby.py`): pick and talk, back by voice, star while the agent
  works and while it talks, `call_end` hand-back, no pickup then a message, the 5-minute
  limit (the outbound idle hang-up doesn't fire), "switch to two", hang-up mid-talk.
- Headless Claude Code (`claude -p`, haiku, a test daemon on the fake line, the listener and
  the MCP server from this checkout): the idle session woke, called `call_pickup` 6 s after
  the caller said yes, answered with `call_say`, then handed back with `call_end`.

Not checked yet: live talk on a real call (the first one never got put through, see below),
and a pickup while a permission dialog is open.

### Fixed after the first real call (2026-12-17)

| What happened | Root cause | Fix |
|---|---|---|
| "Two" got "Sorry, I didn't get that" | Whisper heard "Cool." (the call ran on 8 kHz PCMU). A lone "To."/"Too." already counted as two | more ways to pick ("I want to talk to two", "talk to too"). The mis-hearing itself is not fixed: wideband audio (speex/16000 in `media.codecs`) would help Whisper most |
| "Talk to two" offered a message instead | each delivered message uses up the listener; a new one starts only at the agent's Stop hook, a second or two after it (Python start-up) | busy sessions with a listener hook are rung when the listener comes back |
| Star did nothing | star was read only during a live leg | a keypad thread reads star for the whole call |
| "Take me back" became a message | escape phrases were checked only during a leg; any 3+ word reply to "Want to leave it a message?" was the message | the menu and the message prompt check escape phrases first |
| "Just ... another test." became two messages | a dictated message ended at the usual 0.9 s pause | 2 s for dictation |
| Star mid-sentence let the agent finish | `cut()` was undone by `live()` before the running turn saw it | `cut()` waits for that turn to end |
| Two sessions both "callmaibe" | the name is the folder | same names also say their topic |
| After the two daemon restarts that day, messages waited for the next turn instead of arriving at once | a listener exited 0 when the daemon went away, so the session had none until its next Stop hook | the listener retries until the daemon is back |
| A message was lost when a session was restarted with `claude --resume` | SessionEnd dropped the session and its inbox | undelivered messages wait an hour for the same session id |

To see what the phone heard on a call, turn on `conversation.log_transcripts` (off by
default): each line said and heard, and how the menu read it, goes to `daemon.log`.

### Robot call test (2026-12-17)

`tests/test_robot_call.py` replays that call without the user: a robot caller (a second
pjsua2 account on 127.0.0.1, PCMU 8 kHz like the Linphone app) keys a test PIN, speaks with
Kokoro so Whisper mis-hears like on a real call, and presses star. The phone side is the real
lobby, call engine and HTTP API on a temp home and another port; the agent is a scripted
Claude Code session using the hook, listener and `call_pickup` endpoints. It never touches
the user's daemon or SIP account and places no outside call. Run it in WSL:

```
wsl -e bash -lc 'cd /mnt/c/.../callmaibe && CALLMAIBE_HOME=/mnt/c/Users/<you>/AppData/Local/callmaibe \
    ~/.venvs/callmaibe/bin/python -m pytest tests/test_robot_call.py -m slow -s'
```

(`CALLMAIBE_HOME` only points at the speech models.) It is marked slow, sip and network, so
the required CI jobs skip it; the weekly external job runs it. First run, 93 s (before reception could be interrupted; the
steps below changed after, see "Interrupting reception"):

| Robot | Whisper heard | Phone |
|---|---|---|
| (PIN keys) | | Two agents are running. One, api, is idle. Two, garden, is idle. ... |
| Two. | Two. | Putting you through to garden. / (agent) Hi, it's garden. What's up? |
| Please run the tests. | Please run the test. | (agent) Sure, running them now. Anything else? |
| star | | You're back at reception. ... Two, garden, is working. ... |
| Talk to two. | Talk to two. | Putting you through to garden. It's busy, so it may take a moment. / (agent, 4 s later, after its Stop hook) Hello again. The tests pass. |
| Take me back. | Take me back. | You're back at reception. ... |
| Message for two: hello there. | Message for 2. Hello there. | Got it, for garden: Hello there. It gets it right away. ... |
| Bye. | Bye! | Bye. |

Kokoro's "two" was heard right over PCMU, so the robot doesn't reproduce the "Cool." from the
real call; a human voice on the Linphone app is harder.

### Interrupting reception (2026-12-17)

From the second real call: a lone "two" (about 0.5 s) never reached the 700 ms barge-in
threshold, so everything the user said landed after the briefing finished, and every return
to reception replayed it (about 15 s with four agents).

- Reception's barge-in needs 300 ms (`reception_barge_in_min_ms`); the first 0.4 s of each
  prompt is still ignored (line echo), and the PIN prompt keeps `first_turn_grace_s`.
- Keypad digits pick an agent and cut the speech (`Lobby._keypad`, `Lobby._keyed`).
- Returning says `BACK` plus `REPRISE`; "list" and friends read the briefing. One agent only:
  the one-agent sentence is short already, so it is still read.
- The robot scenario now interrupts the briefing with a spoken "Two." and with keypad 2
  (over the briefing read for "List."), and checks the short line twice.

### Third real call: speex/16000 (2026-12-17, 17:35)

- **Talking over the briefing did nothing.** Earlier calls that day on PCMU did cut it off by
  voice (10:55 and 12:11, right after the PIN), and the robot still does. Every turn's noise
  floor read -90.3 dBFS, the detector's minimum: between words the app sends digital
  silence. So the likely cause is the app's echo canceller muting the mic while it plays our
  voice, which may be stronger on wideband speex. Not proven. Each prompt now logs what came
  in while it played (`while speaking: ... digital silence, level peak/mean, voiced, barge-in
  armed`, INFO with `log_transcripts`). All digital silence during the briefing means the app
  muted you. A high peak with few voiced frames means our side heard you but didn't count it
  as speech. `debug_audio` records the same audio. Unverified idea for the app: in its audio
  settings, try with echo cancellation off, or with speex disabled so the call uses PCMU.
- **"Two" was heard as "Okay."** Menu replies now pass Whisper a short `initial_prompt`
  (`lobby.MENU_HINT`: one to five, list, bye, take me back). Messages and live talk don't
  get it. Kokoro bench, 10 voices (5 with non-English accents) x 2 speeds x 16k and
  8k->16k, base.en: picks 316 -> 356 of 400, non-numbers (okay, bye, list, yes, no, take me
  back) 192 -> 203 of 240. No new mis-reads of "okay" or "bye" as numbers, and nothing heard
  from silence or noise. One prompt echo: "Two." -> "Two. Three." (2 of 40). Whisper's
  `hotwords` scored the same as `initial_prompt`. small.en was worse on 5 voices (144/200
  vs base.en's 79% overall) and about 1.9 s slower per short reply on this CPU, so base.en
  stays.
- "Lista" and "List up/it/them" now count as "list". Not added: "Do it." (an accented
  "two"), because in the menu it also reads as a yes.

### Call waiting (built 2026-12-17)

- While you are on a call you made, an agent's `call_start` doesn't dial: it waits (up to
  `ring_timeout_s`). The phone says "Thesis wants to talk to you. Say switch, or later." at
  the next menu prompt, or between turns while you talk with another agent (never while
  someone speaks).
- **Switch**: the current agent's next call gets `transferred`; you hear "Putting you
  through to thesis." and then the waiting agent's `call_start` message. Its `call_start`
  returns your reply, and it goes on with `call_say` as on any call.
- **Later**, anything else, no answer in time, or a hang-up: its `call_start` returns
  `line_busy` with "the user ... was told you want to talk". The briefing then starts with
  "Thesis wanted to talk to you." for 30 minutes.
- The name: the MCP server sends its folder with `call_start`; the phone uses the name of the
  session in that folder, else the folder name.
- Several waiting: first in, first asked ("..., and one more").
- Not built: the race where an agent dials you at the moment you call in (both calls go
  ahead; yours gets 486 busy, as before).

## Compatibility and testing

- **Feature detection over version pins**: check the hook payload fields, env vars and API
  responses at runtime.
- **Recorded hook payloads per harness version** become test fixtures, so a format change
  shows up as a failing test.
- **`callmaibe doctor`** reports each live session's tier and tests its wake adapter.
- **MCP**: work with the 2025-11-25 and 2026-07-28 revisions. Never depend on protocol
  sessions, roots or sampling.

## Security

- Calling in is voice remote control of agents that can run commands. Treat it like SSH.
- Inbound is **off by default**.
- **Caller allowlist** and **keypad PIN**: 3 tries, then a lockout.
- The bus uses the same localhost token as today. The hook endpoint also takes requests
  without it, because harness HTTP hooks can't read the token file. It then needs a JSON
  body, no `Origin` header and a localhost `Host`, which a web page can't send. The reply
  only holds messages for the session id in the request.
- **Nothing from the phone approves a permission prompt**. Each harness's own permission
  rules still apply.
- The doorbell carries no instructions, so a forged ring can only make an agent call
  `call_pickup`, which the daemon checks.

## Making today's code harness-neutral

The Claude-only spots to generalize:

- `session.py:80-102`: looks for a `claude` ancestor. Becomes the ancestor chain + join.
- `cli.py:66-92`: the hook speaks only Claude's `UserPromptSubmit` format. Becomes
  `--harness` with mapping files.
- `setup.py:68, 276-318, 380-389`: installs for Claude Code only. Becomes per-harness
  installers.
- Packaging and docs: plugin manifest, skill, README and usage say Claude Code only.
  Becomes "integrations".

## Plan

| Step | What | Who | Needs you |
|---|---|---|---|
| S1 spike | answer an inbound SIP call, play a hello, read keypad digits. **Local part done**, see S1 results | me | **one test call** |
| S2 spike | wake adapters: Claude inbox format, OpenCode `prompt_async`. **Deferred**: documented interfaces only | me | none |
| M1 | hook mapping (Claude Code, Codex, Gemini) + sessions + lobby + inbound + PIN + messages. **Built**, see M1 results | subagents: hook mappings, installer and fixtures; command parser; fake telephony. Me: the rest | a test call |
| M2 | live connect: `call_pickup`, legs, back to reception, call waiting. **Built for Claude Code**, see M2 results | me + a subagent for tests | a test call |
| M3 | Copilot, Cursor, OpenCode, Kiro packages; `callmaibe doctor` | subagents | none |
| Later | operator mode, `pty` wake, SIP trunk / WebRTC backends | | decisions |

## Decisions

Decided (2026-11-02):

- **Voice style**: Briefing.
- **First harnesses after Claude Code**: Codex, Gemini CLI, OpenCode.
- **Keypad PIN**: on by default.
- **Kill switch**: `callmaibe off` blocks outbound only; inbound has its own switch.

- **Documented interfaces only** (decided after S1): no Claude inbox message format and no
  transcript titles. Claude Code was tier B until the listener (documented async hooks)
  made it tier A for messages. S2 is deferred. A wake adapter can come back later
  as an opt-in, off by default.
