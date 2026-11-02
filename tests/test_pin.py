import pytest

from callmaibe import pin
from callmaibe.config import Config
from callmaibe.policy import Policy


@pytest.mark.parametrize("p,ok", [
    ("482915", True), ("90210487", True), ("135792", True),
    ("12345", False), ("1234567890123", False), ("48a915", False), ("４８２９１５", False),
    ("000000", False), ("123456", False), ("654321", False), ("890123", False),
    ("121212", False), ("123123", False), ("246802", False),
])
def test_weak_pins_are_refused(p, ok):
    assert (pin.weakness(p) is None) is ok


def test_hash_and_verify():
    h = pin.hash_pin("482915")
    assert h.startswith("scrypt$") and "482915" not in h
    assert pin.verify("482915", h)
    assert not pin.verify("482916", h)
    assert pin.hash_pin("482915") != h                 # salted
    for bad in ("", "nonsense", "md5$1$2$3$4$5", "scrypt$x$8$1$AA==$AA=="):
        assert not pin.verify("482915", bad)


def test_stored_prefers_the_env_var(monkeypatch):
    cfg = Config()
    cfg.account.uri = "sip:agent@example.org"
    monkeypatch.setattr(pin.credentials, "get", lambda key: "from-keyring" if key ==
                        "pin:sip:agent@example.org" else "")
    monkeypatch.delenv(cfg.inbound.pin_env, raising=False)
    assert pin.stored(cfg) == "from-keyring"
    monkeypatch.setenv(cfg.inbound.pin_env, "from-env")
    assert pin.stored(cfg) == "from-env"


def test_inbound_switch_and_lockout(tmp_path):
    from datetime import datetime, timedelta

    p = Policy(Config().policy, tmp_path / "policy.json")
    assert not p.inbound_on()
    p.set_inbound(True)
    assert p.inbound_on()
    now = datetime(2026, 11, 2, 20, 0)
    p.lock_inbound(15, now)
    assert p.inbound_locked_until(now + timedelta(minutes=14)) == now + timedelta(minutes=15)
    assert p.inbound_locked_until(now + timedelta(minutes=16)) is None
    p.unlock_inbound()
    assert p.inbound_locked_until(now) is None
    assert p.check("any")[0] is False                  # outbound switches are untouched
