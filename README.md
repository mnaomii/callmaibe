<p align="center">
  <img src="docs/img/hero.svg" width="900" alt="callmaibe: your coding agent phones you when it's done or stuck. You talk; it gets your words as text.">
</p>

callmaibe lets a coding agent (Claude Code or any other MCP client) phone you over a real SIP call. When it finishes a long task or needs a decision, your phone rings, the agent tells you what it did and asks what it needs to know, and you answer out loud. What you say goes back to the agent as text, so it can act on it.

You can also call in: phone the agent's address, type a PIN, hear what each running agent session is doing, talk to one live or leave it a message.

Calls only happen while you have switched them on, and speech recognition and the voice run on your own computer.

```
Agent: Hi, it's Claude. I finished migrating the billing tests to pytest. Forty-one pass,
       two fail. I think both are real bugs, not test problems. Want me to fix them now?
You:   Yes, but don't touch the invoice module.
Agent: Understood, fix the two failing tests and leave the invoice module alone. Is that right?
You:   Yes.
Agent: Great. I'll start now and write the result in the terminal. Bye.
```

> [!NOTE]
> Early, but real calls work. Tested over Wi-Fi and mobile data. See [Project status](#project-status-and-roadmap).

**Contents:** [How it works](#how-it-works) · [Quick start](#quick-start) · [Features](#features) · [Installation](#installation) · [Setup](#setup) · [Usage](#usage) · [Calling in](#calling-in) · [Troubleshooting](#troubleshooting) · [Privacy and security](#privacy-and-security)

## How it works

<p align="center">
  <img src="docs/img/how-it-works.svg" width="820" alt="Your agent talks to callmaibe through MCP. The callmaibe daemon places a SIP call over TLS through a SIP provider to the Linphone app on your phone. Your words go back to the agent as text.">
</p>

- The agent gets five MCP tools: `call_start`, `call_say`, `call_end`, `call_status` and `call_pickup` (answering when you call in). None of them takes a phone number.
- A separate daemon holds the SIP registration, the single phone line and the loaded speech models. The MCP server starts it for you.
- Speech is local by default: Kokoro speaks, faster-whisper listens, and a voice activity detector hears when you have finished talking.
- The daemon decides whether a call is allowed, not the agent. You switch calling on per chat session with `/call on`.
- The Linphone app gets a push notification for each call, so it rings even when the app is closed.
- On Windows the phone part runs inside WSL2, because the SIP library's Windows build can't make encrypted (TLS) connections. Everything else stays on Windows.

## Quick start

You need two free SIP accounts (one for the agent, one for you), the Linphone app, and Python 3.12 (`uv` installs it).

1. **Create two accounts** at <https://subscribe.linphone.org>, each with its own email address.
2. **Log the Linphone app into your account** with the "Linphone account" login, and allow notifications.
3. **Install callmaibe.** The installer ends by running the setup wizard, which asks for both addresses and the agent's password.

   ```bash
   # Linux and macOS
   git clone https://github.com/mnaomii/callmaibe && cd callmaibe
   ./scripts/install.sh
   ```

   ```powershell
   # Windows (needs WSL2 for real calls)
   git clone https://github.com/mnaomii/callmaibe; cd callmaibe
   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install.ps1
   ```

4. **Place a test call.** Your phone rings, the agent speaks, you say something and it repeats it back.

   ```bash
   callmaibe test-call
   ```

5. **Let the agent call.** In Claude Code, type `/call on`. From then on, that session may phone you when it judges it useful.

No SIP account yet? Try the conversation on your laptop's mic and speaker with `callmaibe setup --backend local --yes`, then `callmaibe test-call`.

## Features

| Feature | Details |
|---|---|
| **Spoken back-and-forth** | Silence ends your turn. You hear a short "yeah" in your pauses, "got it" when you stop, fillers like "let me check" and a soft sound while the agent works. |
| **Listening while it works** | What you say while the agent is busy reaches it before its next message. "Can you hear me?" on its own gets an answer right away. |
| **Interrupting** | Talk over the agent to cut it off (barge-in). |
| **You decide when** | A per-session switch, a global kill switch, snooze, and weekly quiet hours. Declining a call snoozes calling (30 minutes by default). |
| **Calling in** | Call the agent's address, type a PIN, hear what each agent is doing, talk to one live (Claude Code) or leave messages. |
| **Claude Code plugin** | The `/call` command and a skill that teaches the agent when and how to phone. |
| **Other MCP clients** | The wizard sets up Codex CLI, Claude Desktop, Cursor and Gemini CLI. Anything else works with a manual config. |
| **Private by default** | Local speech, local transcripts, no audio stored. |
| **Secure transport** | SIP over TLS with SRTP audio, ICE and STUN, optional TURN. |
| **Local mode** | Use your mic and speaker to try it without any SIP account. |

## Requirements

- Two free SIP accounts: one for the agent, one for you. sip.linphone.org works.
- The [Linphone](https://linphone.org) app, logged into your account, with notifications allowed.
- Python 3.12 (`uv` installs it for you).
- For real calls on Windows: WSL2 with a Linux distro (Debian recommended).
- About 150 to 500 MB of disk for the speech models, downloaded on first use.

## Installation

### Linux and macOS

```bash
git clone https://github.com/mnaomii/callmaibe && cd callmaibe
./scripts/install.sh
```

<details>
<summary>What the script does, and its options</summary>

The script checks for `uv` (and asks before installing it), runs `uv tool install --python 3.12 --force "callmaibe[sip,speech,local] @ <source>"`, runs `uv tool update-shell`, and finishes by running `callmaibe setup` (skipped with `--yes`). It needs no sudo.

The default source is the GitHub archive of `main`. Override it with `CALLMAIBE_SOURCE=/path/to/checkout ./scripts/install.sh` or `--source`. Add `--yes` to skip the questions.

</details>

> [!NOTE]
> Real calls on macOS are untested: the SIP library's macOS build has not been tried yet. Use `--backend local` or Docker until that is verified.

### Windows

```powershell
git clone https://github.com/mnaomii/callmaibe; cd callmaibe
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install.ps1
```

The Windows build of the SIP library (pjsua2) can't make encrypted (TLS) connections and lacks the Opus audio codec, so it can't sign in to linphone.org. The phone part (the SIP daemon) therefore runs in WSL2, while the `callmaibe` command, the MCP server and the hooks stay on Windows.

<details>
<summary>What the script does, and its options</summary>

1. Installs `uv` if needed (it asks first: winget or the official script).
2. Installs the Windows side, `callmaibe[speech,local]`.
3. Checks for WSL and a distro. If either is missing, it tells you to run `wsl --install -d Debian` (admin PowerShell, then reboot) and stops. The Windows side is installed at that point, so local mode already works.
4. Inside WSL, without sudo: fetches the `uv` binary into `~/.local/bin`, creates a Python environment at `~/.venvs/callmaibe` and installs `callmaibe[sip,speech]` into it.
5. Offers to set `networkingMode=mirrored` in `%USERPROFILE%\.wslconfig` (it asks first and makes a backup). Run `wsl --shutdown` afterwards.
6. Runs `callmaibe setup` (see [Setup](#setup)), so installing and configuring is one step. With `-Yes` or `-DryRun` it only records `runner = "wsl"` and tells you to run the wizard yourself.

Options: `-Distro Debian`, `-Source <url-or-folder>` (or the `CALLMAIBE_SOURCE` environment variable), `-Yes`, and `-DryRun` to print every command without running it.

More on how the WSL daemon runs: [docs/usage.md](docs/usage.md#windows-with-wsl).

</details>

### Manual install

```bash
uv tool install --python 3.12 "callmaibe[sip,speech,local] @ https://github.com/mnaomii/callmaibe/archive/refs/heads/main.zip"
uv tool update-shell
```

On Windows, use `callmaibe[speech,local]` and set up the WSL side yourself: a Python 3.12 environment (venv) at `~/.venvs/callmaibe` with `callmaibe[sip,speech]` installed, then `callmaibe setup --runner wsl`.

The names in brackets pick optional parts to install:

| Part | Contains |
|---|---|
| `speech` | Kokoro, faster-whisper, voice activity detection, resampler |
| `sip` | pjsua2 (Linux and Python 3.12 only) |
| `local` | mic and speaker through sounddevice |

### Claude Code plugin

`callmaibe setup` installs the plugin for you. To do it by hand, inside Claude Code:

```
/plugin marketplace add mnaomii/callmaibe
/plugin install callmaibe@callmaibe-marketplace
```

The plugin adds the MCP server (`callmaibe mcp`), the `/call` command, the hook that handles it, and the phone-call skill. It needs the `callmaibe` command on your `PATH`, so install the package first.

> [!IMPORTANT]
> A call blocks while it rings and listens, so raise Claude Code's MCP tool timeout. Set `MCP_TOOL_TIMEOUT` (in milliseconds, for example `600000`) in the environment that launches Claude Code. The wizard offers to set it under `env` in `~/.claude/settings.json`.

### Other MCP clients

`callmaibe setup` writes the config for Codex CLI, Claude Desktop, Cursor and Gemini CLI (see [Setup](#setup)).

<details>
<summary>Any other MCP client</summary>

Add a stdio server to the client's MCP config. Use the absolute path of `callmaibe` if it is not on the client's `PATH`, and pick a session name:

```json
{ "mcpServers": { "callmaibe": { "command": "callmaibe", "args": ["mcp"],
                                 "env": { "CALLMAIBE_SESSION": "NAME" } } } }
```

Then paste instructions like these into its instructions file (AGENTS.md or similar):

```
You can phone the user with call_start, call_say and call_end, but only if call_status says
calling is available; the user switches that on. Call when a long task finishes, when you are
blocked on a decision, or when you need approval for a risky step. Speak in short plain sentences,
one question at a time, no code or URLs. Read back any destructive action and get a clear yes
before doing it. If calling is unavailable, write the summary in the terminal instead.
```

Other clients have no `/call` hook. Switch calling on from a terminal with `callmaibe session on --session NAME`, using the same name as `CALLMAIBE_SESSION` in the client's MCP config. `callmaibe setup --clients other` prints the snippet and these instructions for you.

</details>

## Setup

1. **Create two accounts** at <https://subscribe.linphone.org>: one for you (the one that rings) and one for the agent. Each needs its own email address. You can also create yours inside the Linphone app, but the app asks for a phone number.
2. **Log the Linphone app into your account.** Choose the **Linphone account** login (not "third-party SIP account") and allow notifications. That login turns on push, so the app rings even when it is closed. Do not log the app into the agent's account.
3. **Run the wizard.** The installer starts it for you. To run it again at any time:

   ```bash
   callmaibe setup
   ```

4. **Test it**, if the wizard did not already:

   ```bash
   callmaibe test-call
   ```

<details>
<summary>What the wizard asks, step by step</summary>

1. **Agent SIP address.** `my-agent`, `my-agent@host` or `sip:my-agent@host`. A bare name gets `@sip.linphone.org`.
2. **Your SIP address** (the one that rings), in the same forms. It must differ from the agent's.
3. **Agent password**, typed hidden, twice. It goes into the OS keyring (Windows Credential Manager, macOS Keychain, Linux Secret Service), never into a file and never onto the screen. If one is already stored, you choose keep (the default) or replace. With no keyring (headless, WSL) nothing is stored, and the wizard explains the `CALLMAIBE_SIP_PASSWORD` environment variable instead. That variable takes precedence over the keyring. Avoid `setx` on Windows: it stores the value in plaintext in the registry.
4. **Backend.** `pjsua2` for real phone calls, `local` for your laptop's mic and speaker. On Windows with `pjsua2`, it sets the runner to `wsl`, checks that the WSL Python from `scripts\install.ps1` exists, and prints how the daemon will run.
5. **Clients to install into.** Numbers separated by commas. Enter keeps the ones it found on this machine.

   | Client | Found when | What it does |
   |---|---|---|
   | Claude Code | `claude` is on `PATH` | Installs the plugin (`claude plugin marketplace add`, then `claude plugin install callmaibe@callmaibe-marketplace`, user scope). If that fails, it falls back to `claude mcp add --scope user callmaibe`, and `/call` then needs the plugin. Offers to set `MCP_TOOL_TIMEOUT` to `600000` under `env` in `~/.claude/settings.json`. |
   | Codex CLI | `codex` on `PATH` or `~/.codex` | `codex mcp add callmaibe` (or appends `[mcp_servers.callmaibe]` to `~/.codex/config.toml`), and adds the agent instructions to `~/.codex/AGENTS.md` between `<!-- callmaibe:start -->` and `<!-- callmaibe:end -->`. |
   | Claude Desktop | its config folder exists | `mcpServers.callmaibe` in `claude_desktop_config.json`. |
   | Cursor | `~/.cursor` exists | `mcpServers.callmaibe` in `~/.cursor/mcp.json`. |
   | Gemini CLI | `gemini` on `PATH` or `~/.gemini` | `mcpServers.callmaibe` (with a 10 minute timeout) in `~/.gemini/settings.json`. |
   | Other | never preselected | Prints the JSON snippet and the instructions. |

   The MCP entries use the absolute path of `callmaibe`. Each file is backed up first as `<file>.bak-YYYYmmdd-HHMMSS`, and only the callmaibe entry changes. Running the wizard again changes nothing, and it prints exactly what it changed. Clients other than Claude Code have no `/call`, so it prints the command that turns calling on for each, such as `callmaibe session on --session codex`.
6. It writes `config.toml` (keeping any keys it does not manage) and prints a summary. For `pjsua2` with a password available, it asks `Place a test call now? Your phone will ring [y/N]` (default no).

On Windows the WSL daemon has no keyring, so `callmaibe` reads the password on the Windows side and hands it only to the daemon process (through `WSLENV`), not to your whole environment. `callmaibe password set|status|delete` still works for changing the password later.

</details>

<details>
<summary>Scripted setup (no prompts)</summary>

Every question has a flag, and `--yes` or `--password-stdin` turn off all prompts. Clients are only touched when you pass `--clients`.

```bash
echo "$AGENT_PASSWORD" | callmaibe setup --agent-uri my-agent --callee-uri me@sip.linphone.org \
    --backend pjsua2 --clients claude-code,codex --password-stdin
callmaibe setup --yes --agent-uri sip:a@sip.linphone.org --callee-uri sip:me@sip.linphone.org --runner wsl --wsl-distro Debian
callmaibe setup --dry-run --clients claude-code,cursor     # print every action, write nothing
```

Flags: `--agent-uri --callee-uri --transport --backend --runner --wsl-distro --clients --password-stdin --dry-run --yes`. `--clients` takes `claude-code,codex,claude-desktop,cursor,gemini,other` or `none`.

</details>

## Usage

Calling is off until you switch it on, one chat session at a time. In Claude Code:

| Command | What it does |
|---|---|
| `/call on` | This session's agent may phone you when it judges it useful. |
| `/call off` | This session stops calling. |
| `/call now` | One call right now about the current work, valid for 10 minutes, even if the session is off. |
| `/call status` | Shows whether calling is allowed here, and why not. |

Global controls work from any terminal, with no agent and no daemon running:

```bash
callmaibe off          # kill switch: block every session
callmaibe on           # lift the kill switch (sessions still need /call on)
callmaibe snooze 2h    # block calls for a while (30m, 2h, 90s)
callmaibe unsnooze
callmaibe status       # policy, session key, how the daemon runs, daemon health
```

**Quiet hours** block calls even in a session where calling is on, including `/call now`:

```toml
[policy]
quiet_hours = [
  { days = "mon-fri", from = "09:00", to = "17:00" },   # work hours
  { days = "mon-sun", from = "23:00", to = "07:00" },   # overnight, ranges may wrap midnight
]
```

**Decline to snooze.** If you decline the call on your phone, calling is snoozed for `decline_snooze_min` minutes (default 30). That is your remote off switch.

**Local mode** uses your own mic and speaker, with no SIP and no accounts:

```bash
callmaibe setup --backend local --yes
callmaibe test-call
```

All commands, the `/call` internals and the order of policy checks are in [docs/usage.md](docs/usage.md).

### Session behaviour

Claude Code gives hooks a session id but gives MCP servers none. So callmaibe identifies a session by the **Claude Code process**: both the `/call` hook and the MCP server look for the nearest ancestor process named `claude` (falling back to `node`) and use `claude-<pid>` as the key. In a plain terminal the key is `local`. That has a few effects:

- `claude --resume` and `claude --continue` start a new process, so calling is off again. Type `/call on` again.
- Two Claude Code windows are two sessions, each with its own switch.
- Process ids can be reused after a reboot. "On" entries older than 7 days are pruned, and the global switch and quiet hours still apply.
- **Antigravity CLI** (which replaced Gemini CLI) is not set up by the wizard. Add the server by hand, `agy mcp add --env CALLMAIBE_SESSION=antigravity callmaibe <path to callmaibe> mcp`, then run `callmaibe session on --session antigravity`. It asks permission once for each MCP tool, so the first call is a little slow. Calling in to Antigravity sessions isn't supported yet (no hooks).
- Set `CALLMAIBE_SESSION=name` to override the key, for a client that is not Claude Code or to share one switch across processes. `callmaibe status` prints the current session key.

## Calling in

Phone the agent's SIP address to hear what your agent sessions are doing, talk to one live, or leave it a message. Messages work with Claude Code, Codex CLI and Gemini CLI. Talking live works with Claude Code only. Calling in is off until you turn it on. This part is new (a preview).

<p align="center">
  <img src="docs/img/calling-in.svg" width="820" alt="Calling in: call the agent's address from the Linphone app, type your PIN and hash, hear the briefing, then say a number or leave a message. Claude Code gets messages within seconds; Codex CLI and Gemini CLI at the end of the agent's turn or with your next prompt.">
</p>

1. `callmaibe pin set`: choose a 6 to 12 digit keypad PIN. Only a hash is stored.
2. `callmaibe hooks install` (add `--harness codex` or `--harness gemini` for those), then restart the agent sessions so they load the hooks.
3. `callmaibe inbound on`.
4. Call the agent's address from the Linphone app (only your own address, `callee.uri`, may call), type the PIN and `#`, and listen to the briefing.

On the call you can say:

| Say | What happens |
|---|---|
| a number, like "two" | Details about that agent. |
| "message for two: run the tests again" | Leaves that agent a message. |
| "repeat" or "list" | The full briefing again. |
| "bye" | Hangs up. |

You can also press an agent's number instead of saying it, and you can interrupt the list at any point, by key or by speaking over it.

**Talking live.** Say or key a number, and if that Claude Code session can be reached, the phone puts you through and the agent picks up with `call_pickup`. A busy agent is rung when its turn ends, and if it doesn't pick up within 60 seconds you're offered a message instead. Then you talk as on a call the agent made. To get back to reception without the PIN:

- Say something like "take me back", "reception" or "another agent", or "switch to three" to go straight to another agent.
- Press `*`. It works at any time and cuts off whatever is playing.
- The agent can hand you back by calling `call_end`.

Back at reception you hear a short line. Say "list" for the whole briefing. If another agent wants to talk while you're on a call, the phone says "Thesis wants to talk to you. Say switch, or later."

Claude Code asks before a new MCP tool runs, so allow `call_pickup`, `call_say` and `call_end` once. Until then the agent waits on that prompt and never picks up.

**When the message arrives.** Claude Code sessions get it within seconds, even when they are idle, because the hooks include a listener that wakes the session. Codex CLI and Gemini CLI get it when the agent finishes what it's doing, or with your next prompt there. The phone tells you which applies.

- `callmaibe sessions` shows the same list in the terminal.
- After 3 wrong PINs, nobody can call in for 15 minutes. `callmaibe inbound unlock` ends that early.
- `callmaibe inbound off` switches calling in off again, and `callmaibe hooks status` shows which agents have the hooks.

The design, with the research behind it, is in [docs/INBOUND.md](docs/INBOUND.md).

## Configuration

Settings live in `config.toml` in the callmaibe home directory (see [Where things live](#where-things-live)). The wizard writes the important ones, and every key is optional. The keys you are most likely to change:

| Key | Default | What it does |
|---|---|---|
| `callee.uri` | `""` | Your address, and the only one the agent can ever call. |
| `media.backend` | `"pjsua2"` | `pjsua2` for real calls, `local` for mic and speaker. |
| `tts.voice` | `"af_heart"` | Kokoro voice. |
| `stt.model` | `"base.en"` | Whisper model. Non-English needs a multilingual one, such as `base` or `small`. |
| `stt.prompt` | `""` | Words to expect, such as project names. |
| `conversation.ring_timeout_s` | `45` | Give up if nobody answers. |
| `conversation.keep_transcripts` | `true` | Save call transcripts locally. |
| `policy.decline_snooze_min` | `30` | Snooze after you decline a call. |
| `policy.quiet_hours` | `[]` | Weekly times with no calls. |
| `account.turn_server` | `""` | TURN relay for difficult networks. |

The full list with every default is in [docs/configuration.md](docs/configuration.md).

## Troubleshooting

<details>
<summary><b>The call rings but there is no audio (NAT)</b></summary>

Signalling worked, media did not. The free Linphone accounts come with STUN only. If your PC is behind a home router and the phone is on mobile data (often symmetric carrier NAT), STUN alone can fail. Options, cheapest first:

- Put the phone on the same Wi-Fi to confirm that NAT is the cause.
- Use a TURN relay on the PC side (one relayed side is enough): set `turn_server`, `turn_username` and the `CALLMAIBE_TURN_PASSWORD` environment variable in `[account]`. Cloudflare Realtime TURN has a free tier; coturn on a VPS also works.
- Use Tailscale on both devices, or any VPN that gives them a direct path.
- On Windows, turn on WSL mirrored networking (`networkingMode=mirrored` in `.wslconfig`, then `wsl --shutdown`). The default NAT inside WSL is an extra hop.

</details>

<details>
<summary><b>488 Not Acceptable Here</b></summary>

Encryption mismatch. The Linphone apps require SRTP on sip.linphone.org accounts. Keep `media.encryption = "srtp"` and `account.transport = "tls"`. `"none"` is for other providers.

</details>

<details>
<summary><b>Registration fails with <code>SSL certificate verification error</code></b></summary>

The SIP server's certificate did not check out against the CA bundle. Install your distro's CA certificates (`ca-certificates` on Debian and Ubuntu), or point `account.tls_ca_file` at a PEM bundle. If no bundle is found at all, the daemon refuses to start and says so. For a private server with a self-signed certificate, put that certificate in `tls_ca_file`. `tls_verify = false` turns the check off entirely (not recommended).

</details>

<details>
<summary><b>The daemon does not start</b></summary>

Run it in the foreground to see the error: `callmaibe daemon`. Check `callmaibe status`, which shows how the daemon runs (native or WSL). On Windows with `runner = "wsl"`, test the WSL side directly:

```powershell
wsl.exe --exec sh -c '$HOME/.venvs/callmaibe/bin/python -m callmaibe status'
```

Common causes: the Python environment inside WSL is missing (run `scripts\install.ps1` again), `wsl_distro` names a distro that does not exist, or port 47823 is taken (change `daemon.port`). Also look in the logs directory below.

</details>

### Where things live

Everything is under one home directory: `CALLMAIBE_HOME` if set, otherwise `%LOCALAPPDATA%\callmaibe` (Windows), `~/.local/share/callmaibe` (Linux) or `~/Library/Application Support/callmaibe` (macOS).

| What | Path |
|---|---|
| Config | `<home>/config.toml` |
| Policy state (switches, snooze) | `<home>/policy.json` |
| Logs | `<home>/logs/` |
| Transcripts | `<home>/transcripts/` |
| Speech models | `<home>/models/` |
| Daemon token and lock | `<home>/daemon.token`, `<home>/daemon.lock` |

On Windows with the WSL daemon, both sides use the same Windows folder (the daemon sees it as `/mnt/c/...`).

## Privacy and security

- **No tool takes a number.** No MCP tool accepts a phone number or SIP address. The callee comes from `config.toml` only, so a prompt injection cannot make the agent call someone else.
- **Only you switch calling on.** No tool turns it on. `/call` is handled by a hook or a shell step that runs on your input, and the daemon enforces the result.
- **Speech stays local.** Kokoro and faster-whisper run on your machine. Nothing goes to a speech cloud unless you configure one.
- **Transcripts, not audio.** Transcripts are stored in `<home>/transcripts/`; turn them off with `keep_transcripts = false`. Audio is not stored unless you turn on `debug_audio`, which writes everything you say on a call to `<home>/logs/audio/<call_id>-in.wav` for tuning. That file has your voice and background sound in it, so leave the setting off normally and delete the files afterwards.
- **Local daemon.** It listens on 127.0.0.1 only and needs a random token from a user-only file.
- **Calling in is locked down.** It is off by default. Only allowlisted addresses get an answer (your own by default), a keypad PIN is required, and only its hash is stored. 3 wrong PINs lock calling in for 15 minutes.
- **The password stays out of files.** The SIP password lives in the OS keyring (`callmaibe password set`), or in an environment variable on headless machines. It is never written to the config.
- **Treat the phone like a keyboard.** Whoever answers your phone can steer the agent, and a spoken yes can approve actions, including destructive ones. The skill makes the agent read the exact action back and hear a clear yes first.

## Project status and roadmap

- **Verified on real calls** (the Linphone app, daemon in WSL2): SIP over TLS with SRTP audio, push wake-up with the app closed, Wi-Fi and mobile data with audio relayed by sip.linphone.org on free accounts, multi-turn conversation with barge-in. Calling in from the Linphone app: the PIN, the briefing with real Claude Code sessions, leaving a message, that message waking an idle Claude Code session within seconds, and live talk with a Claude Code session (talking, `*`, "take me back", the agent handing you back, a message, bye).
- **Built and unit-tested** with mocks, in CI on Linux, Windows and macOS: policy (switches, snooze, quiet hours), the daemon API, the conversation engine against a fake telephony backend, the local mic and speaker backend, the speech pipeline, the CLI, the `/call` hook and the setup wizard. The pjsua2 backend is also tested with local loopback calls on Linux. Calling in is also tested on the fake line and with a robot caller over the real SIP stack. Interrupting the briefing (keypad numbers, quicker barge-in) and call waiting have only been tested that way, not on a real call.
- **Not tested:** the SIP library's macOS build. The installers have only been dry-run (`install.ps1 -DryRun`, `bash -n` on `install.sh`).
- **Known limits:** the Linux build of the SIP library comes with an old OpenSSL (1.0.2, no longer updated) and without the Opus audio codec, and real calls need Python 3.12.

**Not built yet:** calling in to Antigravity CLI sessions, and the case where an agent dials you at the moment you call in (your call gets a busy signal).

Later: smoother interrupting, a voice that starts speaking at the first sentence, installing by name from PyPI, our own builds of the SIP library (with OpenSSL 3 and Opus), PSTN through a SIP trunk, SIP MESSAGE commands, and more agents. See [docs/PLAN.md](docs/PLAN.md).

## Technologies used

<details>
<summary>Components and their licenses</summary>

Licenses are the ones the upstream projects state; check them before redistributing.

| Component | Used for | License |
|---|---|---|
| [PJSIP / pjsua2](https://www.pjsip.org) | SIP stack, calls, SRTP, ICE (through the community `pjsua2-python` package) | GPL-2.0-or-later (or commercial) |
| [Linphone](https://linphone.org) app | The phone side (push, CallKit) | GPL-3.0 |
| sip.linphone.org (Flexisip) | Free SIP accounts, proxy and push gateway | Flexisip: AGPL-3.0; service run by Belledonne |
| [Kokoro](https://huggingface.co/hexgrad/Kokoro-82M) via [kokoro-onnx](https://github.com/thewh1teagle/kokoro-onnx) | Text-to-speech | model Apache-2.0, kokoro-onnx MIT |
| [onnxruntime](https://onnxruntime.ai) | Runs Kokoro on CPU | MIT |
| [faster-whisper](https://github.com/SYSTRAN/faster-whisper) and CTranslate2 | Speech-to-text | MIT |
| [webrtcvad](https://github.com/wiseman/py-webrtcvad) (`webrtcvad-wheels`) | Voice activity detection | MIT (WebRTC code: BSD) |
| [soxr](https://github.com/dofuuz/python-soxr) | Resampling between 8, 16 and 24 kHz | LGPL-2.1-or-later |
| [sounddevice](https://github.com/spatialaudio/python-sounddevice) / PortAudio | Local mic and speaker mode | MIT |
| [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) | MCP server for the agent | MIT |
| [uv](https://docs.astral.sh/uv/) | Python and tool installs | MIT or Apache-2.0 |
| [WSL2](https://learn.microsoft.com/windows/wsl/) | Linux runtime for the SIP daemon on Windows | part of Windows (Linux kernel: GPL-2.0) |

</details>

## Contributing

```bash
uv sync --extra speech          # Linux: add --extra sip for the sip tests
uv run pytest                   # default run skips the markers below
uv run pytest -m slow           # downloads models, runs real speech engines
uv run pytest -m sip            # needs pjsua2 (Linux); local loopback calls only
uv run pytest -m network        # registers against sip.linphone.org
uv run ruff check
```

Telephony is mocked in the default tests. CI (`.github/workflows/ci.yml`) runs lint and the default tests on Linux, Windows and macOS, and the sip tests on Linux, for every push and pull request. The slow and network tests run every Monday and on demand. Do not put credentials in the repo.

More reading: architecture and decisions in [docs/PLAN.md](docs/PLAN.md), the daemon API in [docs/API.md](docs/API.md), calling in in [docs/INBOUND.md](docs/INBOUND.md).

## License

GPL-3.0-or-later, chosen to fit pjsua2 (GPLv2+) and liblinphone (AGPLv3). See [LICENSE](LICENSE).
