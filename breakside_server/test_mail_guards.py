"""
The rules that keep one team's email lists out of another team's way, and
the limits on how much mail a team sends.

Each class is one rule: which address names a team may take, where a held
message can be delivered, which senders are taken at their word, how much a
team may send in an hour and a day, how much held mail is kept, what a
repeated queue delivery does, and whose contacts a failed address marks.

Against an empty data directory, a file outbox and two teams with one coach
each. Run: pytest breakside_server/test_mail_guards.py
"""
import json

import pytest
from fastapi.testclient import TestClient

from conftest import act_as

DOMAIN = "team.breakside.test"

COACH_A = {"id": "guard-coach-a", "email": "coach.a@example.test", "role": "authenticated"}
COACH_B = {"id": "guard-coach-b", "email": "coach.b@example.test", "role": "authenticated"}

PASS = {"spam": "PASS", "virus": "PASS", "spf": "PASS", "dkim": "PASS", "dmarc": "PASS"}


class World:
    """What a test starts from: Team A (coach A; Alice and Bob on the roster;
    Nora is Alice's parent, Omar is Bob's) with its lists at ``teama``, and
    Team B (coach B) with no lists yet."""

    def __init__(self, tmp, outbox, team_a, team_b, alice, bob):
        self.tmp, self.outbox = tmp, outbox
        self.team_a, self.team_b = team_a, team_b
        self.alice, self.bob = alice, bob

    def sent(self):
        """Who each message in the outbox went to, oldest first."""
        return [sorted(e["recipients"]) for e in self.outbox.sent()]

    def log(self, team_id, limit=50):
        from storage import mail_storage
        return mail_storage.read_mail_log(team_id, limit)

    def held(self, team_id):
        from storage import mail_storage
        return mail_storage.list_mail_quarantine(team_id)


@pytest.fixture
def world(isolated_data, monkeypatch):
    import config
    from mail import directory as directory_mod, transport
    from storage import (index_storage, mail_storage, membership_storage, player_storage,
                         team_storage, user_storage)

    monkeypatch.setattr(config, "MAIL_TRANSPORT", "file")
    monkeypatch.setattr(config, "MAIL_DOMAIN", DOMAIN)
    monkeypatch.setattr(config, "MAIL_BASE_DOMAIN", "")
    monkeypatch.setattr(config, "MAIL_ADDRESS_STYLE", "list")
    monkeypatch.setattr(config, "MAIL_FORWARDS", "")
    monkeypatch.setattr(config, "MAIL_OUTBOX_DIR", isolated_data / "outbox")
    monkeypatch.setenv("BREAKSIDE_AUTH_REQUIRED", "true")
    monkeypatch.delenv("BREAKSIDE_MAIL_QUEUE_URL", raising=False)

    for user in (COACH_A, COACH_B):
        user_storage.create_or_update_user(user["id"], user["email"], user["email"].split("@")[0])
    alice = player_storage.save_player({"name": "Alice"})
    bob = player_storage.save_player({"name": "Bob"})
    team_a = team_storage.save_team({"name": "Team A", "playerIds": [alice, bob]})
    team_b = team_storage.save_team({"name": "Team B", "playerIds": []})
    membership_storage.create_membership(team_a, COACH_A["id"], "coach")
    membership_storage.create_membership(team_b, COACH_B["id"], "coach")
    index_storage.rebuild_index()

    mail_storage.create_mail_directory(team_a, "teama", "Team A")
    directory_mod.ensure_player_aliases(team_a)
    mail_storage.add_mail_contact(team_a, {"kind": "guardian", "name": "Nora", "email": "nora@example.test",
                                           "playerIds": [alice]})
    mail_storage.add_mail_contact(team_a, {"kind": "guardian", "name": "Omar", "email": "omar@example.test",
                                           "playerIds": [bob]})

    outbox = transport.FileTransport(isolated_data / "outbox")
    transport.set_transport(outbox)
    yield World(isolated_data, outbox, team_a, team_b, alice, bob)
    transport.set_transport(None)


@pytest.fixture
def client(world):
    from main import app
    return TestClient(app)


def message(from_, to, subject="Practice on Saturday", body="See you at eight.", extra=(),
            message_id="<m1@example.test>"):
    lines = [f"From: {from_}", f"To: {to}", f"Subject: {subject}", f"Message-ID: {message_id}",
             "Date: Tue, 1 Sep 2026 10:00:00 -0400", *extra,
             "Content-Type: text/plain; charset=utf-8", "", body, ""]
    return "\r\n".join(lines).encode()


def deliver(raw, to, verdicts=PASS, envelope_from=None, **kwargs):
    """One message as the queue hands it over: stored copy, envelope, verdicts."""
    from mail import relay
    return relay.process_inbound(raw, envelope_recipients=[to] if isinstance(to, str) else list(to),
                                 envelope_from=envelope_from, verdicts=verdicts, **kwargs)


# =============================================================================
# Which address names a team may take
# =============================================================================

class TestAddressNames:
    """A team's address name ends every one of its addresses
    (``parents-teama@``, ``alice-teama@``), so no other team's name may end
    with it, and it may end with no other team's name."""

    @pytest.mark.parametrize("name", ["alice-teama", "a-teama", "under15-teama", "x-y-teama"])
    def test_a_name_that_ends_with_another_teams_name_is_refused(self, world, name):
        from storage import mail_storage as ms
        with pytest.raises(ValueError):
            ms.create_mail_directory(world.team_b, name, "Team B")
        assert ms.get_mail_directory(world.team_b) is None
        assert name not in ms.list_mail_slugs()
        # and by a change of name
        ms.create_mail_directory(world.team_b, "teamb", "Team B")
        with pytest.raises(ValueError):
            ms.update_mail_settings(world.team_b, slug=name)
        assert ms.get_mail_slug_for_team(world.team_b) == "teamb"

    def test_mail_for_a_players_address_stays_with_the_players_team(self, world, client):
        """Team B asks for ``alice-teama`` through the app and is refused;
        mail to Alice's address still reaches her parent and her coach."""
        act_as(COACH_B)
        r = client.post(f"/api/teams/{world.team_b}/mail", json={"slug": "alice-teama"})
        assert r.status_code == 409 and "another team" in r.json()["detail"]
        results = deliver(message("Nora <nora@example.test>", f"alice-teama@{DOMAIN}"), f"alice-teama@{DOMAIN}")
        assert [(r.action, r.team_id) for r in results] == [("relay", world.team_a)]
        assert sorted(a for sent in world.sent() for a in sent) == ["coach.a@example.test", "nora@example.test"]
        assert world.held(world.team_b) == [] and world.log(world.team_b) == []

    @pytest.mark.parametrize("longer", ["alice-teamc", "a-b-teamc"])
    def test_a_name_that_another_teams_name_ends_with_is_refused(self, world, longer):
        """The other order: the longer name is there first."""
        from storage import mail_storage as ms
        ms.create_mail_directory(world.team_b, longer, "Team B")
        with pytest.raises(ValueError):
            ms.update_mail_settings(world.team_a, slug="teamc")
        assert ms.get_mail_slug_for_team(world.team_a) == "teama"
        assert ms.resolve_mail_slug("teamc") is None

    def test_a_team_may_lengthen_and_shorten_its_own_name(self, world):
        from storage import mail_storage as ms
        ms.update_mail_settings(world.team_a, slug="under15-teama")
        assert ms.list_mail_slugs() == {"under15-teama": world.team_a}
        ms.update_mail_settings(world.team_a, slug="teama")
        assert ms.list_mail_slugs() == {"teama": world.team_a}

    @pytest.mark.parametrize("name", ["xteama", "teama2", "teama-x", "teamab", "ateama"])
    def test_names_that_only_look_alike_are_fine(self, world, name):
        """Only a whole name after a hyphen counts: ``xteama`` and
        ``teama-x`` end no address of ``teama``."""
        from storage import mail_storage as ms
        ms.create_mail_directory(world.team_b, name, "Team B")
        assert ms.list_mail_slugs() == {"teama": world.team_a, name: world.team_b}

    def test_the_rule_as_a_function(self):
        from mail import addresses as a
        assert a.slugs_clash("alice-teama", "teama") and a.slugs_clash("teama", "alice-teama")
        assert a.slugs_clash("a-b-teama", "b-teama")
        assert not a.slugs_clash("teama", "teama")            # the same name is "taken", a different refusal
        assert not a.slugs_clash("xteama", "teama") and not a.slugs_clash("teama-x", "teama")

    @pytest.mark.parametrize("name", [
        "billing", "teamc-billing", "billing-office", "breakside-support", "secure-login",
        "account-services", "verify", "password-reset", "the-coaches", "teamc-parents", "noreply-teamc",
    ])
    def test_words_no_team_name_may_carry(self, world, client, name):
        from mail import addresses as a
        with pytest.raises(a.AddressError):
            a.validate_slug(name)
        act_as(COACH_B)
        r = client.post(f"/api/teams/{world.team_b}/mail", json={"slug": name})
        assert r.status_code == 400

    @pytest.mark.parametrize("name", ["moralsupport", "billings", "accountants", "redalert", "all-stars",
                                      "secret-service", "u15-eagles"])
    def test_words_that_only_contain_one_are_fine(self, name):
        from mail import addresses as a
        assert a.validate_slug(name) == name

    def test_a_name_a_team_already_has_is_not_judged_again(self, world, client):
        """A team whose name an older rule allowed can still change how its
        name is shown; only a new name goes through the rules."""
        from storage import mail_storage as ms
        ms.create_mail_directory(world.team_b, "teamb-billing", "Team B")     # as stored before the rule
        act_as(COACH_B)
        url = f"/api/teams/{world.team_b}/mail"
        r = client.post(url, json={"slug": "teamb-billing", "displayName": "Team B Mixed"})
        assert r.status_code == 200 and r.json()["displayName"] == "Team B Mixed"
        assert client.post(url, json={"slug": " TeamB-Billing "}).status_code == 200
        assert client.post(url, json={"slug": "teamb-invoices"}).status_code == 400
        assert ms.get_mail_slug_for_team(world.team_b) == "teamb-billing"


class TestTheNameATeamIsShownUnder:
    """The display name goes into the From line of every message, a subject
    tag into every subject, a contact's name into the From line of mail to a
    player's address: each is one line."""

    def test_it_is_one_line_of_limited_length(self, world, client):
        from storage import mail_storage as ms
        act_as(COACH_A)
        url = f"/api/teams/{world.team_a}/mail"
        r = client.post(url, json={"slug": "teama", "displayName": "Team A\r\nBcc: x@example.test\tMixed"})
        assert r.status_code == 200 and r.json()["displayName"] == "Team A Bcc: x@example.test Mixed"
        r = client.post(url, json={"slug": "teama", "displayName": "A" * (ms.DISPLAY_NAME_MAX + 1)})
        assert r.status_code == 400 and "too long" in r.json()["detail"]
        assert client.post(url, json={"slug": "teama", "displayName": "A" * ms.DISPLAY_NAME_MAX}).status_code == 200

    def test_a_long_team_name_is_cut_when_it_becomes_the_default(self, world, client):
        from storage import mail_storage as ms, team_storage
        team = team_storage.get_team(world.team_b)
        team["name"] = "Team B " + "of the Long Name " * 10
        team_storage.save_team(team, world.team_b)
        act_as(COACH_B)
        r = client.post(f"/api/teams/{world.team_b}/mail", json={"slug": "teamb"})
        assert r.status_code == 200
        shown = r.json()["displayName"]
        assert shown.startswith("Team B of the Long Name") and len(shown) <= ms.DISPLAY_NAME_MAX

    @pytest.mark.parametrize("value", ["[A\r\nB]", "[A\x00B]", "[A\tB]"])
    def test_a_subject_tag_is_one_line(self, world, client, value):
        act_as(COACH_A)
        r = client.patch(f"/api/teams/{world.team_a}/mail/lists/parents", json={"subjectTag": value})
        assert r.status_code == 200
        assert r.json()["settings"]["subjectTag"] in ("[A B]", "[AB]")

    def test_a_contacts_name_is_one_line(self, world):
        from storage import mail_storage as ms
        contact = ms.add_mail_contact(world.team_a, {"kind": "other", "name": "Morgan\r\n Vale",
                                                      "email": "morgan.vale@example.test"})
        assert contact["name"] == "Morgan Vale"
