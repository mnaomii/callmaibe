import pytest

from callmaibe.voice_commands import Command, escape, parse

SESSIONS = [(1, "callmaibe"), (2, "thesis"), (3, "api tests")]

CASES = [
    # pick by number
    ("2", "pick", 2, ""),
    ("Two.", "pick", 2, ""),
    ("two please", "pick", 2, ""),
    ("Two, please.", "pick", 2, ""),
    ("number two", "pick", 2, ""),
    ("Number two!", "pick", 2, ""),
    ("Number 2.", "pick", 2, ""),
    ("the second one", "pick", 2, ""),
    ("second", "pick", 2, ""),
    ("session three", "pick", 3, ""),
    ("go to three", "pick", 3, ""),
    ("Go to 1.", "pick", 1, ""),
    ("first", "pick", 1, ""),
    ("twelve", "pick", 12, ""),
    ("20", "pick", 20, ""),
    ("seven", "pick", 7, ""),
    ("number 9", "pick", 9, ""),
    # whole-utterance homophones
    ("to", "pick", 2, ""),
    ("Too.", "pick", 2, ""),
    ("for", "pick", 4, ""),
    ("won", "pick", 1, ""),
    ("tree", "pick", 3, ""),
    ("Free.", "pick", 3, ""),
    ("Two.", "pick", 2, ""),
    ("To.", "pick", 2, ""),
    # natural phrasings
    ("I want to talk to two", "pick", 2, ""),
    ("Put me through to two.", "pick", 2, ""),
    ("Let me talk to two.", "pick", 2, ""),
    ("Can I talk to two?", "pick", 2, ""),
    ("Connect me with two.", "pick", 2, ""),
    ("Could I please talk to number two?", "pick", 2, ""),
    ("talk to too", "pick", 2, ""),
    ("Talk to to.", "pick", 2, ""),
    ("talk with thesis", "pick", 2, ""),
    ("I'd like to speak to the thesis one", "pick", 2, ""),
    # pick by name
    ("thesis", "pick", 2, ""),
    ("Thesis.", "pick", 2, ""),
    ("thesis please", "pick", 2, ""),
    ("the thesis one", "pick", 2, ""),
    ("callmaibe", "pick", 1, ""),
    ("Call Maybe.", "pick", 1, ""),
    ("call Mabe", "pick", 1, ""),
    ("Callmaybe", "pick", 1, ""),
    ("go to call maybe", "pick", 1, ""),
    ("API tests", "pick", 3, ""),
    ("the thesis", "pick", 2, ""),
    # message
    ("message for two: run the tests again", "message", 2, "run the tests again"),
    ("Message for two, run the tests.", "message", 2, "run the tests"),
    ("leave a message for thesis, use log scale", "message", 2, "use log scale"),
    ("tell two to run the tests again", "message", 2, "run the tests again"),
    (
        "tell thesis that the chart should use log scale",
        "message",
        2,
        "the chart should use log scale",
    ),
    ("Message to 3. Stop after the tests.", "message", 3, "Stop after the tests"),
    ("leave a message for two", "message", 2, ""),
    ("Leave a message for two.", "message", 2, ""),
    ("message for call maybe, hello there", "message", 1, "hello there"),
    ("message for seven: hi", "message", 7, "hi"),
    ("tell the thesis one to stop", "message", 2, "stop"),
    ("tell two to run the tests, please", "message", 2, "run the tests"),
    ("Message two run the tests thanks", "message", 2, "run the tests"),
    ("tell too to rerun", "message", 2, "rerun"),
    ("send a message to number 3: hold on", "message", 3, "hold on"),
    # message, phrased freely
    ("another message for two: run the tests", "message", 2, "run the tests"),
    ("Another message for two.", "message", 2, ""),
    ("I want to leave a message for two", "message", 2, ""),
    ("I'd like to leave another message for thesis, use log scale", "message", 2, "use log scale"),
    ("can you tell two that the build is broken", "message", 2, "the build is broken"),
    ("Could you please tell thesis to stop", "message", 2, "stop"),
    ("one more message to two, rerun the tests", "message", 2, "rerun the tests"),
    ("message two again", "message", 2, ""),
    ("Message two again: use the other data", "message", 2, "use the other data"),
    ("okay, leave a message for number three", "message", 3, ""),
    ("please send a message to callmaibe", "message", 1, ""),
    # repeat
    ("repeat", "repeat", None, ""),
    ("Say that again.", "repeat", None, ""),
    ("again", "repeat", None, ""),
    ("Who else?", "repeat", None, ""),
    ("what's running", "repeat", None, ""),
    ("What is running?", "repeat", None, ""),
    ("list", "repeat", None, ""),
    ("the list again", "repeat", None, ""),
    ("Lista.", "repeat", None, ""),          # Whisper on a short "List."
    ("List up.", "repeat", None, ""),
    ("Sorry?", "repeat", None, ""),
    ("Who's there?", "repeat", None, ""),
    ("the agents", "repeat", None, ""),
    ("the briefing", "repeat", None, ""),
    ("What?", "repeat", None, ""),
    # bye
    ("bye", "bye", None, ""),
    ("Goodbye.", "bye", None, ""),
    ("bye bye", "bye", None, ""),
    ("that's all", "bye", None, ""),
    ("That's it.", "bye", None, ""),
    ("nothing", "bye", None, ""),
    ("nothing else", "bye", None, ""),
    ("hang up", "bye", None, ""),
    ("I'm done", "bye", None, ""),
    ("Done.", "bye", None, ""),
    ("thanks, bye", "bye", None, ""),
    # yes / no ("no thanks" is "no")
    ("yes", "yes", None, ""),
    ("Yeah.", "yes", None, ""),
    ("yep", "yes", None, ""),
    ("sure", "yes", None, ""),
    ("please", "yes", None, ""),
    ("Okay.", "yes", None, ""),
    ("no", "no", None, ""),
    ("Nope.", "no", None, ""),
    ("not now", "no", None, ""),
    ("no thanks", "no", None, ""),
    ("No, thank you.", "no", None, ""),
    # unknown
    ("", "unknown", None, ""),
    ("   ", "unknown", None, ""),
    ("...", "unknown", None, ""),
    ("I think the second test failed", "unknown", None, ""),
    ("the second test failed because of the data", "unknown", None, ""),
    ("I want to go to the store for two hours", "unknown", None, ""),
    ("banana", "unknown", None, ""),
    ("tell me a joke", "unknown", None, ""),
    ("message for bob: hi", "unknown", None, ""),
    ("what for", "unknown", None, ""),
    ("switch the chart to log scale", "unknown", None, ""),
    ("I can tell two things are broken", "unknown", None, ""),
    ("I read the message for two hours", "unknown", None, ""),
    ("the message for two was wrong", "unknown", None, ""),
    ("did you get my message to two", "unknown", None, ""),
    ("I sent a message to bob", "unknown", None, ""),
    ("one more thing for two", "unknown", None, ""),
    ("Take me back.", "unknown", None, ""),            # escape() catches it in the menu
    ("I want to go for a walk", "unknown", None, ""),
    ("can I go to the store for two hours", "unknown", None, ""),
]


@pytest.mark.parametrize(("text", "kind", "number", "message"), CASES)
def test_parse(text: str, kind: str, number: int | None, message: str) -> None:
    assert parse(text, SESSIONS) == Command(kind, number, message)


def test_similar_names_are_ambiguous() -> None:
    sessions = [(1, "thesis a"), (2, "thesis b")]
    assert parse("thesis", sessions) == Command("unknown")
    assert parse("thesis a", sessions) == Command("pick", 1)
    assert parse("thesis b", sessions) == Command("pick", 2)


def test_exact_name_beats_close_name() -> None:
    sessions = [(1, "thesis"), (2, "thesis2")]
    assert parse("thesis", sessions) == Command("pick", 1)


def test_clear_winner_among_similar_names() -> None:
    sessions = [(1, "callmaibe"), (2, "callback")]
    assert parse("call maybe", sessions) == Command("pick", 1)


def test_no_sessions() -> None:
    assert parse("thesis", []) == Command("unknown")
    assert parse("two", []) == Command("pick", 2)
    assert parse("bye", []) == Command("bye")


@pytest.mark.parametrize(("text", "want"), [
    ("Reception.", Command("reception")),
    ("Back to reception, please.", Command("reception")),
    ("Take me back.", Command("reception")),
    ("Go back to the menu.", Command("reception")),
    ("back to the list", Command("reception")),
    ("Another agent.", Command("reception")),
    ("Let me talk to another agent.", Command("reception")),
    ("Someone else.", Command("reception")),
    ("Okay, switch agents.", Command("reception")),
    ("Switch to three.", Command("pick", 3)),
    ("Talk to thesis.", Command("pick", 2)),
    ("Please connect me to one.", Command("pick", 1)),
    ("I want to talk to two.", Command("pick", 2)),
    ("Can I talk to too?", Command("pick", 2)),
    ("Put me through to thesis.", Command("pick", 2)),
    ("No, take me back.", Command("reception")),
    ("Talk to someone else.", Command("reception")),
    ("Two.", None),
    ("Select two.", None),
    ("Go back to the previous version.", None),
    ("Go back.", None),
    ("Switch to log scale.", None),
    ("Can I see the log?", None),
    ("To.", None),
    ("Yes, and then send the reception email to another agent of ours.", None),
])
def test_escape(text: str, want: Command | None) -> None:
    assert escape(text, SESSIONS) == want
