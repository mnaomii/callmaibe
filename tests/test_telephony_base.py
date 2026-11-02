import pytest

from callmaibe.telephony.base import address


@pytest.mark.parametrize("uri,want", [
    ("sip:naomi@sip.linphone.org", "naomi@sip.linphone.org"),
    ('"Naomi" <sip:naomi@Sip.Linphone.org:5061;transport=tls>;tag=x', "naomi@sip.linphone.org"),
    ("<sips:naomi@sip.linphone.org>", "naomi@sip.linphone.org"),
    ("sip:naomi@sip.linphone.org?subject=hi", "naomi@sip.linphone.org"),
    ("sip:robot@127.0.0.1:5060", "robot@127.0.0.1"),
    ("sip:robot@[::1]:5060", "robot@[::1]"),
    ("naomi@sip.linphone.org", "naomi@sip.linphone.org"),
    ("sip:sip.linphone.org", "sip.linphone.org"),
])
def test_address(uri, want):
    assert address(uri) == want


def test_address_keeps_the_user_part_case():
    # SIP user parts are case-sensitive, so an allowlist must not merge Naomi and naomi.
    assert address("sip:Naomi@sip.linphone.org") == "Naomi@sip.linphone.org"
