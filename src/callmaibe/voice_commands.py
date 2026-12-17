"""Parse short spoken commands (Whisper transcripts) from a caller phoning in.

Rules:
- Precedence: message > bye > repeat > pick > yes/no > unknown.
- A message is "message" or "tell" followed by a resolvable target; everything after the target
  is the message, whatever its length. "message" may follow only filler words ("another message
  for two", "I want to leave a message for two"), "tell" must start the sentence or follow a
  request ("can you tell two that ..."), so "I read the message for two hours" is not one.
- Every other command must match a whole short utterance (at most ``MAX_WORDS`` words). Whole
  phrases, not substrings, so "I think the second test failed" is unknown, not a pick.
- Homophones ("to", "too", "for", "won", "tree", "free") only count as numbers when they are
  the entire utterance, or the target right after a message verb ("to" and "for" never there).
- Names are compared on letters and digits only, with difflib. The best score must reach
  ``NAME_THRESHOLD``; an exact match always wins; otherwise a runner-up within ``AMBIGUITY``
  of the best (and itself over the threshold) makes the name ambiguous, so no match.
- "no thanks" is "no" (not bye); the lobby treats a top-level "no" as bye anyway.

While the caller talks to an agent, only `escape()` is checked: "reception", "another agent",
"take me back" and the like, or "switch to three" (an explicit switch word, then a target).
Whole short utterances only, so "go back to the previous version" and a plain "two" reach the
agent.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher

MAX_WORDS = 6
NAME_THRESHOLD = 0.75
AMBIGUITY = 0.08
MIN_NAME_LETTERS = 3

_UNITS = (  # noqa: SIM905
    "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen twenty"
).split()
_ORDINALS = (  # noqa: SIM905
    "first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth "
    "thirteenth fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth twentieth"
).split()
_NUMBERS = {w: i for i, w in enumerate(_UNITS, 1)} | {w: i for i, w in enumerate(_ORDINALS, 1)}
_HOMOPHONES = {"to": 2, "too": 2, "for": 4, "won": 1, "tree": 3, "free": 3}

_TOKEN = re.compile(r"[A-Za-z0-9'’]+")
# Words that may come before "message" ("another message for two", "I want to leave a message
# for two"); anything else before it means the word is just part of a sentence.
_FILLER = frozenset((  # noqa: SIM905
    "can could would will you please i want wanna need like id lets let me to another one more a "
    "an new other second next quick short also and okay ok so hey now yes yeah leave send drop "
    "give take just"
).split())
# What may come before a "tell" that is not the first word ("can you tell two that ...").
_ASK = re.compile(
    r"(?:(?:okay|ok|so|hey|now|and|please) )*(?:(?:can|could|would|will) you(?: please)?|please"
    r"|i (?:want|wanna|need|would like)(?: you)? to|id like to|lets|let me)"
)
_PICK_PREFIXES = (
    ("go", "to"),
    ("switch", "to"),
    ("talk", "to"),
    ("connect", "me", "to"),
    ("take", "me", "to"),
    ("pick",),
    ("select",),
)
_PICK_NOISE = {"the", "session", "number", "agent"}
_PICK_SUFFIX = {"one", "please", "session", "thanks"}

_BYE = re.compile(
    r"(?:thanks |thank you )?(?:bye(?: bye)?|goodbye|good bye|hang up|thats all|thats it"
    r"|nothing(?: else)?|im done|i am done|all done|done|see you)(?: thanks| thank you)?"
)
_REPEAT = re.compile(
    r"(?:can you )?repeat(?: that)?|say (?:that )?again|again|who else|whats running"
    r"|what is running|list|the list(?: again)?|sorry|what|pardon"
)
_YES = re.compile(
    r"yes(?: please)?|yeah|yep|yup|sure(?: thing)?|please|okay|ok|alright|go ahead|correct"
)
_NO = re.compile(r"no(?: thanks| thank you)?|nope|nah|not now|not really")


@dataclass(frozen=True)
class Command:
    kind: str
    number: int | None = None
    text: str = ""


def _words(text: str) -> list[str]:
    return [w.lower().replace("'", "").replace("’", "") for w in _TOKEN.findall(text)]


def _number(word: str, homophones: bool = False) -> int | None:
    if word.isdigit():
        return int(word) if 1 <= int(word) <= len(_UNITS) else None
    if word in _NUMBERS:
        return _NUMBERS[word]
    return _HOMOPHONES.get(word) if homophones else None


def _match_name(spoken: str, sessions: Sequence[tuple[int, str]]) -> int | None:
    want = re.sub(r"[^a-z0-9]", "", spoken.lower())
    if len(want) < MIN_NAME_LETTERS:
        return None
    scored = sorted(
        (
            (SequenceMatcher(None, want, re.sub(r"[^a-z0-9]", "", name.lower())).ratio(), num)
            for num, name in sessions
        ),
        reverse=True,
    )
    if not scored or scored[0][0] < NAME_THRESHOLD:
        return None
    if scored[0][0] == 1.0 and (len(scored) == 1 or scored[1][0] < 1.0):
        return scored[0][1]
    if len(scored) > 1 and scored[1][0] >= NAME_THRESHOLD and scored[0][0] - scored[1][0] < AMBIGUITY:
        return None
    return scored[0][1]


def _resolve(words: list[str], sessions: Sequence[tuple[int, str]]) -> int | None:
    if len(words) == 1 and words[0] not in ("to", "for"):
        number = _number(words[0], homophones=True)
        if number is not None:
            return number
    return _match_name("".join(words), sessions)


def _clean_message(rest: str) -> str:
    rest = re.sub(r"^[\s:,.;\-]+", "", rest)
    rest = re.sub(r"^(?:that|to|saying|again)\b[\s:,.;\-]*", "", rest, flags=re.IGNORECASE)
    rest = rest.rstrip(" \t\n,.;!?")
    while (m := re.search(r"(?:^|[\s,;])(?:please|thanks|thank you)$", rest, re.IGNORECASE)):
        rest = rest[: m.start()].rstrip(" \t\n,.;!?")
    return rest


def _message(text: str, sessions: Sequence[tuple[int, str]]) -> Command | None:
    tokens = list(_TOKEN.finditer(text))
    words = [t.group().lower().replace("'", "").replace("’", "") for t in tokens]
    for i, verb in enumerate(words):
        before = words[:i]
        if verb == "message" and set(before) <= _FILLER:
            start = i + 1 + (words[i + 1 : i + 2] in (["for"], ["to"]))
        elif verb == "tell" and (not before or _ASK.fullmatch(" ".join(before))):
            start = i + 1
        else:
            continue
        while words[start : start + 1] and words[start] in _PICK_NOISE:
            start += 1
        for end in range(start + 1, min(start + 4, len(words)) + 1):
            number = _resolve(words[start:end], sessions)
            if number is not None:
                if words[end : end + 1] == ["one"]:
                    end += 1
                rest = text[tokens[end - 1].end() :]
                return Command("message", number, _clean_message(rest))
    return None


def _pick(words: list[str], sessions: Sequence[tuple[int, str]]) -> int | None:
    i = 1 if words[:1] == ["please"] else 0
    for prefix in _PICK_PREFIXES:
        if tuple(words[i : i + len(prefix)]) == prefix:
            i += len(prefix)
            break
    while i < len(words) and words[i] in _PICK_NOISE:
        i += 1
    rest = words[i:]
    while len(rest) > 1 and rest[-1] in _PICK_SUFFIX:
        rest.pop()
    if not rest:
        return None
    if len(rest) == 1:
        number = _number(rest[0], homophones=words == rest)
        if number is not None:
            return number
    return _match_name("".join(rest), sessions)


_BACK = re.compile(
    r"(?:(?:okay|ok|um|uh|so|hey|actually|now|please|can you|could you|can i|could i"
    r"|i want to|i wanna|id like to|let me|lets) )*"
    r"(?:(?:(?:go|take me|bring me|put me|get me) )?back(?: to)?(?: the)?"
    r" (?:reception|main menu|menu|list|lobby|start|agents|operator)"
    r"|(?:the )?(?:reception|main menu|menu|lobby|operator)"
    r"|(?:take|bring|get) me back"
    r"|(?:(?:talk|speak) to |switch to |connect me to |go to )?"
    r"(?:another|a different|the other|other|a new) (?:agent|agents|session|sessions|one)"
    r"|(?:(?:talk|speak) to )?(?:someone|somebody) else|who else(?: is there)?"
    r"|(?:switch|change) (?:agents?|sessions?)|check (?:on )?the others"
    r")(?: please| now| thanks| thank you)?"
)
_SWITCH_PREFIXES = (("switch", "to"), ("talk", "to"), ("speak", "to"), ("connect", "me", "to"),
                    ("put", "me", "through", "to"), ("take", "me", "to"))
ESCAPE_MAX_WORDS = 8


def escape(text: str, sessions: Sequence[tuple[int, str]]) -> Command | None:
    """While on a call with an agent: Command("reception"), Command("pick", n), or None (the
    words are for the agent)."""
    words = _words(text)
    if not words or len(words) > ESCAPE_MAX_WORDS:
        return None
    if _BACK.fullmatch(" ".join(words)):
        return Command("reception")
    i = 1 if words[:1] == ["please"] else 0
    if any(tuple(words[i : i + len(p)]) == p for p in _SWITCH_PREFIXES) and (
            number := _pick(words, sessions)) is not None:
        return Command("pick", number)
    return None


_TAKE = re.compile(
    r"(?:(?:yes|yeah|ok|okay|sure)(?: please)? )?(?:switch(?: over| to (?:it|them|him|her))?"
    r"|take it|put (?:it|them|him|her) through|go ahead|yes|yeah|yep|sure|okay|ok)"
    r"(?: please| thanks)?"
)


def takes_it(text: str) -> bool:
    """The caller's answer to "<name> wants to talk to you. Say switch, or later." is yes."""
    return bool(_TAKE.fullmatch(" ".join(_words(text))))


def parse(text: str, sessions: Sequence[tuple[int, str]]) -> Command:
    """Turn one transcript into a Command; see the module docstring for the rules."""
    if (message := _message(text, sessions)) is not None:
        return message
    words = _words(text)
    if not words or len(words) > MAX_WORDS:
        return Command("unknown")
    phrase = " ".join(words)
    if _BYE.fullmatch(phrase):
        return Command("bye")
    if _REPEAT.fullmatch(phrase):
        return Command("repeat")
    if (number := _pick(words, sessions)) is not None:
        return Command("pick", number)
    if _YES.fullmatch(phrase):
        return Command("yes")
    if _NO.fullmatch(phrase):
        return Command("no")
    return Command("unknown")
