# Configuration reference

The file is `config.toml` in the callmaibe home directory (see [Where things live](../README.md#where-things-live)). `callmaibe setup` writes the keys it manages and keeps the rest. Every key is optional; below is the full set with defaults. Unknown keys are an error.

```toml
[account]                      # the account the agent calls FROM
uri = ""                       # "sip:agent@sip.linphone.org"
username = ""                  # auth user; empty = the user part of uri
password_env = "CALLMAIBE_SIP_PASSWORD"   # optional env var; overrides the keyring entry
transport = "tls"              # tls | tcp | udp
tls_verify = true              # check the server's TLS certificate; false only for a private server
tls_ca_file = ""               # trusted CA bundle (PEM); empty = the system bundle
stun = ["stun.linphone.org"]
turn_server = ""               # "host:port"; empty = no TURN
turn_username = ""
turn_password_env = "CALLMAIBE_TURN_PASSWORD"

[callee]
uri = ""                       # YOU: "sip:me@sip.linphone.org". The only address the agent can ever call.

[media]
backend = "pjsua2"             # pjsua2 (real SIP) | local (mic/speaker) | fake (tests)
encryption = "srtp"            # srtp | none ("none" only for debugging; Linphone rejects it with 488)
ice = true
codecs = ["G722/16000", "speex/16000", "PCMU/8000", "PCMA/8000"]

[tts]
engine = "kokoro"
voice = "af_heart"
speed = 1.0
variant = "int8"               # kokoro model: int8 (88 MB) | fp32 (310 MB)

[stt]
engine = "faster-whisper"
model = "base.en"              # tiny.en | base.en | small.en ...; non-English needs a multilingual model: base | small
language = "en"
device = "auto"                # auto | cpu | cuda
compute_type = "int8"
prompt = ""                    # words to expect, e.g. project names (Whisper may echo them)

[conversation]
ring_timeout_s = 45            # give up if nobody answers
listen_timeout_s = 20          # no speech at all in a turn -> status no_reply
end_silence_ms = 900           # silence that ends your turn
max_turn_s = 60
idle_hangup_s = 120            # agent silent this long between turns -> hang up
max_call_min = 20
thinking_cue = true            # soft sound while the agent thinks
fillers = true                 # spoken "yeah", "got it", "let me check"; answers "can you hear me?" itself
keep_transcripts = true
barge_in = true                # you can interrupt the agent by talking over it
barge_in_min_ms = 700          # sustained speech needed to interrupt (short noises are ignored)
reception_barge_in_min_ms = 300  # the same while the call-in menu (reception) speaks, so a lone "two" cuts it off
first_turn_grace_s = 2.5       # no interrupting the opening message ("hello?" at pickup)
vad_aggressiveness = 3         # 0-3; higher rejects more line noise
debug_audio = false            # save incoming audio to <home>/logs/audio/<call_id>-in.wav
log_transcripts = false        # for debugging: log each line said and heard, and how the phone menu read it

[policy]
enabled = true                 # global kill switch default; sessions still need /call on
decline_snooze_min = 30
once_permit_min = 10           # how long /call now stays valid
quiet_hours = []               # none; e.g. [{ days = "mon-fri", from = "09:00", to = "17:00" }]

[inbound]                      # calling in; switch it on with `callmaibe inbound on`
allow = []                     # who may call in; empty = callee.uri
require_pin = true             # keypad PIN after answering (`callmaibe pin set`)
pin_env = "CALLMAIBE_PIN_HASH"  # env var with the PIN hash (WSL has no keyring)
pin_tries = 3                  # wrong PINs per call before the lockout
lockout_min = 15               # minutes nobody can call in after that

[daemon]
host = "127.0.0.1"
port = 47823
runner = "auto"                # auto | native | wsl (wsl only matters on Windows)
wsl_distro = ""                # empty = WSL default distro
wsl_python = "~/.venvs/callmaibe/bin/python"
```

`conversation.log_transcripts` is for debugging calls: with it on, the daemon writes each line said and heard (what speech-to-text made of your words) to `<home>/logs/daemon.log`, plus how the phone menu read it (`menu: 'Talk to two.' -> Command(kind='pick', number=2, text='')`). That puts your words in the log, so it is off by default; turn it off again when you are done.

It also logs, after each thing the phone says, what came in from you meanwhile: `while speaking: 1040 frames in (1012 digital silence), level peak -88.1 / mean -90.2 dBFS, voiced 0 (most in a window 0 of 15 needed), barge-in armed`. That answers "why didn't talking over it work?": all digital silence means the phone sent us nothing while it played our voice (its echo canceller muted you); a high peak with few voiced frames means we heard you but didn't count it as speech. Without `log_transcripts` the line is logged at DEBUG. To hear it yourself, `debug_audio` records the same incoming audio to a WAV.

The phone menu (reception) gives speech-to-text its own short list of expected words (the numbers one to five, "list", "bye", "take me back"), so a short "two" is heard right more often. Only menu replies get it; messages and live talk with an agent use `stt.prompt`.
