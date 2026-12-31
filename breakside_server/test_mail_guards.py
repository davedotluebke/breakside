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
import base64
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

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


# What the receiving service says of a message from a domain that publishes
# nothing and that nothing vouches for.
GRAY = {"spam": "PASS", "virus": "PASS", "spf": "GRAY", "dkim": "GRAY", "dmarc": "GRAY"}

PARENTS = f"parents-teama@{DOMAIN}"
# Who Team A's parents list reaches: its coach and the two parents.
PARENTS_OF_A = ["coach.a@example.test", "nora@example.test", "omar@example.test"]


def flat(text):
    """Text with every run of white space as one space: a notice wraps its lines."""
    return " ".join(text.split())


def hold_one(world, to=PARENTS, from_="Stranger <stranger@example.test>", **kwargs):
    """A message from an address nobody knows, held for Team A's coaches.
    Returns the held message's id."""
    (result,) = deliver(message(from_, to, **kwargs), to)
    assert result.action == "quarantine", result
    return result.quarantine_id


def release_url(world, item):
    return f"/api/teams/{world.team_a}/mail/quarantine/{item}/release"


class Clock:
    """The time the limits and the notices go by, moved by hand."""

    def __init__(self, now):
        self.now = now

    def time(self):
        return self.now

    def pass_(self, seconds):
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    from mail import limits, relay
    clock = Clock(time.time())
    monkeypatch.setattr(limits, "time", clock)
    monkeypatch.setattr(relay, "time", clock)
    return clock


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

    def test_a_new_name_may_not_make_a_players_address_an_event_lists(self, world):
        """Team B is ``alice`` and has an event list ``teamc``, so
        ``alice-teamc@`` is that list's address. Team A has a player
        ``alice``: named ``teamc``, her address would be the same one."""
        from storage import mail_storage as ms
        ms.create_mail_directory(world.team_b, "alice", "Team B")
        ms.add_mail_event(world.team_b, {"slug": "teamc", "name": "Scrimmage with Team C"})
        with pytest.raises(ValueError, match="another team's event list"):
            ms.update_mail_settings(world.team_a, slug="teamc")
        assert ms.get_mail_slug_for_team(world.team_a) == "teama" and ms.resolve_mail_slug("teamc") is None
        assert ms.list_mail_event_locals() == {"alice-teamc": ("alice", "teamc")}
        # a name that makes no such address is the team's to take
        ms.update_mail_settings(world.team_a, slug="teamd")
        assert ms.get_mail_slug_for_team(world.team_a) == "teamd"

    def test_nor_an_event_list_of_its_own(self, world):
        """``a-b`` of ``a-b-a`` and ``a-b-a``'s list ``b-a`` are one address."""
        from storage import mail_storage as ms
        alice = next(c for c in ms.get_mail_directory(world.team_a)["contacts"] if c.get("alias") == "alice")
        ms.update_mail_contact(world.team_a, alice["id"], {"alias": "a-b"})
        ms.add_mail_event(world.team_a, {"slug": "b-a", "name": "Regionals"})
        with pytest.raises(ValueError, match="this team's Regionals event list"):
            ms.update_mail_settings(world.team_a, slug="a-b-a")
        assert ms.get_mail_slug_for_team(world.team_a) == "teama"
        assert ms.list_mail_event_locals() == {"teama-b-a": ("teama", "b-a")}

    @pytest.mark.parametrize("name, event", [("team-c-states", None), ("team", "c-states")])
    def test_a_new_name_may_not_make_an_event_lists_address_another_teams(self, world, name, event):
        """Team A has an event list ``states``. Named ``team-c``, it would
        have ``team-c-states@`` for it, and that is Team B already: its name,
        or its own event list."""
        from storage import mail_storage as ms
        ms.add_mail_event(world.team_a, {"slug": "states", "name": "States"})
        ms.create_mail_directory(world.team_b, name, "Team B")
        if event:
            ms.add_mail_event(world.team_b, {"slug": event, "name": "Team C States"})
        slugs, events = ms.list_mail_slugs(), ms.list_mail_event_locals()
        with pytest.raises(ValueError, match="team-c-states"):
            ms.update_mail_settings(world.team_a, slug="team-c")
        assert ms.get_mail_directory(world.team_a)["slug"] == "teama"
        assert (ms.list_mail_slugs(), ms.list_mail_event_locals()) == (slugs, events)
        ms.update_mail_settings(world.team_a, slug="team-d")
        assert ms.list_mail_event_locals()["team-d-states"] == ("team-d", "states")

    def test_a_player_is_not_given_an_address_that_an_event_list_has(self, world):
        """Team B is ``alice`` with an event list ``teamc``. A new Team C
        takes ``teamc`` and has an Alice: she gets the next free name, and
        the other players get theirs."""
        from mail import directory as directory_mod
        from storage import index_storage, mail_storage as ms, team_storage
        ms.create_mail_directory(world.team_b, "alice", "Team B")
        ms.add_mail_event(world.team_b, {"slug": "teamc", "name": "Scrimmage with Team C"})
        team_c = team_storage.save_team({"name": "Team C", "playerIds": [world.alice, world.bob]})
        index_storage.rebuild_index()
        ms.create_mail_directory(team_c, "teamc", "Team C")
        added = directory_mod.ensure_player_aliases(team_c)
        assert sorted(c["alias"] for c in added) == ["alice2", "bob"]

    def test_nor_when_a_coach_sets_the_lists_up(self, world, client):
        """The same through the screen's own requests: the lists are set
        up, every player has an address, and asking again changes nothing."""
        from storage import index_storage, mail_storage as ms, membership_storage, team_storage
        ms.create_mail_directory(world.team_b, "alice", "Team B")
        ms.add_mail_event(world.team_b, {"slug": "teamc", "name": "Scrimmage with Team C"})
        team_c = team_storage.save_team({"name": "Team C", "playerIds": [world.alice, world.bob]})
        membership_storage.create_membership(team_c, COACH_A["id"], "coach")
        index_storage.rebuild_index()
        act_as(COACH_A)
        r = client.post(f"/api/teams/{team_c}/mail", json={"slug": "teamc"})
        assert r.status_code == 200, r.text
        assert sorted(p["alias"] for p in r.json()["roster"]) == ["alice2", "bob"]
        r = client.post(f"/api/teams/{team_c}/mail/aliases/sync")
        assert r.status_code == 200, r.text
        # and what is sent to the address still reaches the event list
        ms.add_mail_contact(world.team_b, {"kind": "manager", "name": "Wes", "email": "wes@example.test"})
        to = f"alice-teamc@{DOMAIN}"
        (result,) = deliver(message("Wes <wes@example.test>", to), to)
        assert (result.action, result.team_id) == ("relay", world.team_b)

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
        assert ms.DISPLAY_NAME_MAX == 60

    @pytest.mark.parametrize("breaks", ["\r\n", "\n", "\r", "\t", "\x00", "\x0b", "\x0c", "\x1f", "\x7f", "\x80", "\x85", "\x9f",
                                        "\u2028", "\u2029", " \r\n\t ", "\u202a", "\u202e", "\u2066", "\u2069"])
    def test_what_counts_as_a_line_break(self, breaks):
        from mail.addresses import one_line
        assert one_line(f"{breaks}Morgan{breaks}Vale{breaks}") == "Morgan Vale"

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

    def test_an_event_lists_name_and_its_subject_tag_are_one_line(self, world):
        from storage import mail_storage as ms
        event = ms.add_mail_event(world.team_a, {"slug": "regionals", "name": "Regionals\r\n2026"})
        assert event["name"] == "Regionals 2026"
        event = ms.update_mail_event(world.team_a, event["id"], {"subjectTag": "[Team A\r\nRegionals]"})
        assert event["subjectTag"] == "[Team A Regionals]"

    @pytest.mark.parametrize("where, shown", [
        ({"author": ("Nora\r\nVale", "nora@example.test")}, "From: Nora Vale via "),
        ({"list_display": "Parents\r\nof Team A"}, "via Parents of Team A"),
        ({"subject_tag": "[Team\r\nB]"}, "Subject: [Team B] Practice"),
        ({"reply_to_lists": [("Alice\r\n(Team A)", f"alice-teama@{DOMAIN}")]}, '"Alice (Team A)" <alice-teama@'),
        ({"also_reply_to": ("Nora\r\nVale", "nora@example.test")}, "Nora Vale <nora@example.test>"),
        ({"reply_to_mode": "coaches", "coaches_display": "Coaches\r\nof Team A"}, "Reply-To: Coaches of Team A <"),
    ], ids=["the sender's name", "the list's name", "the subject tag", "a player's name", "a second reply address",
            "the coaches' name"])
    def test_a_name_from_before_the_rule_is_one_line_in_a_message(self, where, shown):
        """What was stored before names were made one line still goes into a
        header as one."""
        from mail import rewrite
        given = {"list_address": PARENTS, "list_display": "Parents Team A", "subject_tag": "[Team A]",
                 "reply_to_mode": "list", "coaches_address": f"coaches-teama@{DOMAIN}", **where}
        head = rewrite.rewrite_message(message("Nora <nora@example.test>", PARENTS), **given).split(b"\n\n")[0].decode()
        names = [line.split(":", 1)[0] for line in head.splitlines() if line[:1] not in (" ", "\t")]
        assert len(names) == len(set(names)) and {"From", "Subject", "Reply-To", "List-Id"} <= set(names)
        assert shown in flat(head)

    @pytest.mark.parametrize("name", ['Team "A"', "Team A\\", '\\"Team\\" A', "Team A <tara@example.test>", "Team A, Tara"])
    def test_the_address_beside_a_team_name_can_be_read(self, name):
        """Whatever signs the name has in it."""
        from email import message_from_bytes, policy
        from mail import rewrite
        out = message_from_bytes(rewrite.rewrite_message(message("Nora <nora@example.test>", PARENTS), list_address=PARENTS,
                                                         list_display=name, subject_tag="", reply_to_mode="list"), policy=policy.default)
        for header in ("From", "Reply-To"):
            assert [a.addr_spec for a in out[header].addresses] == [PARENTS]
        assert re.fullmatch(r'"[^"\\]*" <parents-teama\.team\.breakside\.test>', out["List-Id"])

    @pytest.mark.parametrize("where", [{"from_display": "Breakside\r\n(Team A)"}, {"subject": "[Held] Practice\r\nnow"}],
                             ids=["the sender's name", "the subject"])
    def test_and_in_a_notice(self, where):
        from mail import rewrite
        given = {"from_address": PARENTS, "from_display": "Breakside (Team A)", "to_address": PARENTS,
                 "subject": "[Held] Practice", "body": "Held.\n", "list_local": "coaches-teama", **where}
        head = rewrite.build_notice(**given).split(b"\n\n")[0].decode()
        assert "Breakside (Team A)" in head and "\nSubject: [Held] Practice" in head

    def test_a_senders_name_is_one_line_in_the_log(self, world):
        deliver(message("=?utf-8?q?Nora=C2=85Vale?= <nora@example.test>", PARENTS), PARENTS)
        assert world.log(world.team_a)[0]["fromName"] == "Nora Vale"

    def test_the_log_keeps_the_beginning_of_a_senders_name(self, world):
        deliver(message(f"{'N' * 500} <nora@example.test>", PARENTS), PARENTS)
        assert world.log(world.team_a)[0]["fromName"] == "N" * 200


# =============================================================================
# Where a held message can be delivered
# =============================================================================

class TestWhereAHeldMessageCanGo:
    """A coach delivers a held message to the list it was sent to, in the
    team that holds it: never to a list of another team, whatever names the
    teams have taken since. A message that cannot be delivered as things
    stand stays held, and the coach is told why."""

    def test_it_goes_to_the_list_it_was_held_for(self, world):
        from mail import relay
        item = hold_one(world)
        before = len(world.sent())                                   # the notice to the coach
        (result,) = relay.release_quarantine(world.team_a, item)
        assert (result.action, result.team_id, result.recipients) == ("relay", world.team_a, 3)
        assert world.sent()[before:] == [PARENTS_OF_A]
        assert world.held(world.team_a) == []
        assert [e["action"] for e in world.log(world.team_a)] == ["released", "quarantined"]

    def test_two_requests_at_once_deliver_it_once(self, world):
        """A button pressed twice, two coaches at the same moment: the
        second request waits for the first, and then finds the message gone."""
        import threading
        from mail import relay, transport

        class Slow(transport.FileTransport):
            """Keeps a send waiting until a second one has begun, or half a
            second is over: as long as another request needs to get as far
            as it can."""
            together = threading.Barrier(2)

            def send(self, **kwargs):
                try:
                    self.together.wait(timeout=0.5)
                except threading.BrokenBarrierError:
                    pass
                return super().send(**kwargs)

        item = hold_one(world)
        before = len(world.sent())
        transport.set_transport(Slow(world.outbox.outbox_dir))
        outcomes = []

        def ask():
            try:
                relay.release_quarantine(world.team_a, item)
                outcomes.append("delivered")
            except KeyError:
                outcomes.append("gone")

        requests = [threading.Thread(target=ask) for _ in range(2)]
        for request in requests:
            request.start()
        for request in requests:
            request.join(timeout=10)
        assert sorted(outcomes) == ["delivered", "gone"]
        assert world.sent()[before:] == [PARENTS_OF_A]
        assert [e["action"] for e in world.log(world.team_a)] == ["released", "quarantined"]

    def test_a_name_that_changed_hands_leads_to_no_other_team(self, world, client):
        """Team A holds a message, gives up its address name, and Team B
        takes that name. A's coach delivers the message: it goes to A's own
        parents, under A's new name, and B hears nothing of it."""
        from storage import mail_storage as ms
        item = hold_one(world)
        ms.update_mail_settings(world.team_a, slug="squad")
        ms.create_mail_directory(world.team_b, "teama", "Team B")
        ms.add_mail_contact(world.team_b, {"kind": "other", "name": "Tara", "email": "tara@example.test"})
        before = len(world.sent())
        act_as(COACH_A)
        r = client.post(release_url(world, item))
        assert r.status_code == 200, r.text
        (result,) = r.json()["results"]
        assert (result["action"], result["team_id"], result["address"]) == \
            ("relay", world.team_a, f"parents-squad@{DOMAIN}")
        assert world.sent()[before:] == [PARENTS_OF_A]
        assert world.log(world.team_b) == [] and world.held(world.team_b) == []
        assert world.log(world.team_a)[0]["list"] == "parents-squad"

    def test_an_event_list_that_is_gone_keeps_its_message_held(self, world, client):
        from storage import mail_storage as ms
        event = ms.add_mail_event(world.team_a, {"slug": "regionals", "name": "Regionals",
                                                 "playerIds": [world.alice]})
        item = hold_one(world, to=f"teama-regionals@{DOMAIN}")
        ms.remove_mail_event(world.team_a, event["id"])
        before = world.sent()
        act_as(COACH_A)
        r = client.post(release_url(world, item))
        assert r.status_code == 409 and "not one of this team's lists" in r.json()["detail"]
        assert world.sent() == before and [i["id"] for i in world.held(world.team_a)] == [item]

    def test_a_players_address_that_is_gone_keeps_its_message_held(self, world, client):
        from storage import mail_storage as ms
        item = hold_one(world, to=f"alice-teama@{DOMAIN}")
        (alice,) = [c for c in ms.get_mail_directory(world.team_a)["contacts"] if c.get("alias") == "alice"]
        ms.remove_mail_contact(world.team_a, alice["id"])
        before = world.sent()
        act_as(COACH_A)
        r = client.post(release_url(world, item))
        assert r.status_code == 409 and "No player has this address" in r.json()["detail"]
        assert world.sent() == before and [i["id"] for i in world.held(world.team_a)] == [item]

    def test_a_list_that_is_off_keeps_its_message_until_it_is_on_again(self, world, client):
        from storage import mail_storage as ms
        item = hold_one(world)
        ms.update_mail_list(world.team_a, "parents", {"enabled": False})
        before = world.sent()
        act_as(COACH_A)
        r = client.post(release_url(world, item))
        assert r.status_code == 409 and "turned off" in r.json()["detail"]
        # still the one held message, with no second notice and no new line
        assert [i["id"] for i in world.held(world.team_a)] == [item] and world.sent() == before
        assert [e["action"] for e in world.log(world.team_a)] == ["quarantined"]
        ms.update_mail_list(world.team_a, "parents", {"enabled": True})
        assert client.post(release_url(world, item)).status_code == 200
        assert world.held(world.team_a) == [] and world.sent()[len(before):] == [PARENTS_OF_A]

    def test_only_the_senders_own_address_is_added(self, world, client):
        """"Deliver and add sender" adds the address the held message came
        from. An address the request names is not looked at."""
        from storage import mail_storage as ms
        item = hold_one(world, from_="Tara <tara@example.test>")
        act_as(COACH_A)
        r = client.post(release_url(world, item), json={"addSender": {
            "kind": "guardian", "name": "Tara", "playerIds": [world.alice],
            "email": "someone.else@example.test",
            "emails": ["someone.else@example.test", "a.third@example.test"]}})
        assert r.status_code == 200, r.text
        (tara,) = [c for c in ms.get_mail_directory(world.team_a)["contacts"] if c["name"] == "Tara"]
        assert tara["emails"] == ["tara@example.test"] and tara["kind"] == "guardian"
        everything = json.dumps(ms.get_mail_directory(world.team_a))
        assert "someone.else@example.test" not in everything and "a.third@example.test" not in everything
        # the new contact is on the list the message was delivered to
        assert world.sent()[-1] == sorted(PARENTS_OF_A + ["tara@example.test"])

    def test_the_sender_is_judged_as_when_the_message_arrived(self, world, client):
        """The server that handed the message in could speak for the
        sender's domain. Which server that was is known only on arrival; what
        followed from it is kept with the message."""
        from storage import mail_storage as ms
        (held,) = deliver(message("Tara <tara@example.test>", PARENTS), PARENTS, verdicts={**GRAY, "spf": "PASS"},
                          envelope_from="tara@example.test")
        assert held.reason == "unknown-sender"
        act_as(COACH_A)
        r = client.post(release_url(world, held.quarantine_id),
                        json={"addSender": {"kind": "guardian", "name": "Tara", "playerIds": [world.alice]}})
        assert r.status_code == 200, r.text
        assert "Tara" in [c["name"] for c in ms.get_mail_directory(world.team_a)["contacts"]]

    def test_a_sender_is_added_only_if_the_message_then_goes(self, world, client, monkeypatch):
        """The parents list reaches three addresses, and the team may send
        to three this hour. With the sender on the list it would be four:
        the message stays held, and the sender is not in the directory."""
        import config
        from storage import mail_storage as ms
        item = hold_one(world, from_="Tara <tara@example.test>")
        monkeypatch.setattr(config, "MAIL_TEAM_HOURLY_RECIPIENTS", 3)
        contacts, before = ms.get_mail_directory(world.team_a)["contacts"], world.sent()
        act_as(COACH_A)
        add = {"addSender": {"kind": "guardian", "name": "Tara", "playerIds": [world.alice]}}
        r = client.post(release_url(world, item), json=add)
        assert r.status_code == 409 and "one hour" in r.json()["detail"]
        assert ms.get_mail_directory(world.team_a)["contacts"] == contacts
        assert world.sent() == before and len(world.held(world.team_a)) == 1
        # with room for four, both happen
        monkeypatch.setattr(config, "MAIL_TEAM_HOURLY_RECIPIENTS", 4)
        assert client.post(release_url(world, item), json=add).status_code == 200
        assert world.sent()[len(before):] == [sorted(PARENTS_OF_A + ["tara@example.test"])]
        assert world.held(world.team_a) == []

    def test_nor_when_the_provider_fails_the_send(self, world, client, ses):
        from storage import mail_storage as ms
        item = hold_one(world, from_="Tara <tara@example.test>")      # the notice is the first call
        ses.fail_on = {2}
        act_as(COACH_A)
        add = {"addSender": {"kind": "guardian", "name": "Tara", "playerIds": [world.alice]}}
        assert client.post(release_url(world, item), json=add).status_code == 502
        assert "Tara" not in [c["name"] for c in ms.get_mail_directory(world.team_a)["contacts"]]
        assert len(world.held(world.team_a)) == 1
        assert client.post(release_url(world, item), json=add).status_code == 200
        assert ses.calls[-1] == sorted(PARENTS_OF_A + ["tara@example.test"]) and world.held(world.team_a) == []

    def test_nor_when_anything_else_stops_the_delivery(self, world, monkeypatch):
        """Whatever stops it, the message is still held and the sender is
        not in the directory; asked for again, the sender is added once."""
        from mail import relay
        from storage import mail_storage as ms
        item = hold_one(world, from_="Tara <tara@example.test>")
        add = {"kind": "guardian", "name": "Tara", "playerIds": [world.alice]}

        def names():
            return [c["name"] for c in ms.get_mail_directory(world.team_a)["contacts"]]

        def no_room(*args, **kwargs):
            raise OSError("no space left on device")

        with monkeypatch.context() as patch:
            patch.setattr(relay.rewrite, "rewrite_message", no_room)
            with pytest.raises(OSError):
                relay.release_quarantine(world.team_a, item, add_sender=add)
        assert "Tara" not in names() and len(world.held(world.team_a)) == 1
        relay.release_quarantine(world.team_a, item, add_sender=add)
        assert names().count("Tara") == 1 and world.held(world.team_a) == []

    @pytest.mark.parametrize("verdicts, reason", [
        ({**PASS, "dmarc": "FAIL"}, "dmarc-fail"),
        ({**GRAY, "spf": "FAIL", "dkim": "FAIL"}, "auth-fail"),
        (GRAY, "unknown-sender"),
    ], ids=["the senders domain disowns it", "both checks failed", "nothing vouches for it"])
    def test_a_sender_the_checks_do_not_vouch_for_is_not_added(self, world, client, verdicts, reason):
        from storage import mail_storage as ms
        (held,) = deliver(message("Tara <tara@example.test>", PARENTS), PARENTS, verdicts=verdicts)
        assert (held.action, held.reason) == ("quarantine", reason)
        contacts = ms.get_mail_directory(world.team_a)["contacts"]
        before = world.sent()
        act_as(COACH_A)
        url = release_url(world, held.quarantine_id)
        r = client.post(url, json={"addSender": {"kind": "guardian", "name": "Tara", "playerIds": [world.alice]}})
        assert r.status_code == 409 and "was not added" in r.json()["detail"]
        assert ms.get_mail_directory(world.team_a)["contacts"] == contacts
        assert world.sent() == before and len(world.held(world.team_a)) == 1
        # delivering the message on its own is still the coach's call
        assert client.post(url).status_code == 200
        assert world.sent()[len(before):] == [PARENTS_OF_A] and world.held(world.team_a) == []

    def test_a_deployment_can_keep_a_possible_spoof_from_being_delivered(self, world, client, monkeypatch):
        import config
        monkeypatch.setattr(config, "MAIL_RELEASE_FAILED_CHECKS", "refuse")
        (held,) = deliver(message("Nora <nora@example.test>", PARENTS), PARENTS, verdicts={**PASS, "dmarc": "FAIL"})
        assert held.reason == "dmarc-fail"
        before = world.sent()
        act_as(COACH_A)
        r = client.post(release_url(world, held.quarantine_id))
        assert r.status_code == 409 and "Discard it" in r.json()["detail"]
        assert world.sent() == before and len(world.held(world.team_a)) == 1

    def test_a_record_without_its_kind_is_read_against_this_teams_name_alone(self, world):
        """Held mail from before the kind of list was kept with it."""
        from mail import relay
        from storage import mail_storage as ms
        ms.create_mail_directory(world.team_b, "teamb", "Team B")
        ms.add_mail_contact(world.team_b, {"kind": "other", "name": "Tara", "email": "tara@example.test"})
        raw = message("Stranger <stranger@example.test>", PARENTS)
        about = {"from": "stranger@example.test", "subject": "Practice on Saturday", "reason": "unknown-sender"}
        theirs = ms.add_mail_quarantine(world.team_a, {**about, "list": "parents-teamb"}, raw)
        mine = ms.add_mail_quarantine(world.team_a, {**about, "list": "parents-teama"}, raw)
        with pytest.raises(relay.ReleaseRefused):
            relay.release_quarantine(world.team_a, theirs["id"])
        assert world.sent() == [] and world.log(world.team_b) == []
        (result,) = relay.release_quarantine(world.team_a, mine["id"])
        assert (result.action, result.team_id) == ("relay", world.team_a) and world.sent() == [PARENTS_OF_A]

    @pytest.mark.parametrize("verdicts, added", [
        ({**PASS, "dmarc": "FAIL"}, False),
        ({**GRAY, "spf": "PASS"}, False),          # which server sent it is not kept, so this cannot be judged again
        (PASS, True),
        ({}, True),
    ], ids=["its domain disowns it", "only the sending server vouched", "its domain's policy passes", "no checks"])
    def test_a_record_without_the_senders_check_is_judged_from_what_was_kept(self, world, client, verdicts, added):
        """Held mail from before the check was kept with it."""
        from storage import mail_storage as ms
        raw = message("Tara <tara@example.test>", PARENTS)
        item = ms.add_mail_quarantine(world.team_a, {
            "list": "parents-teama", "kind": "parents", "alias": None, "from": "tara@example.test",
            "subject": "Practice on Saturday", "reason": "unknown-sender", "verdicts": verdicts}, raw)
        act_as(COACH_A)
        r = client.post(release_url(world, item["id"]),
                        json={"addSender": {"kind": "guardian", "name": "Tara", "playerIds": [world.alice]}})
        assert r.status_code == (200 if added else 409), r.text
        names = [c["name"] for c in ms.get_mail_directory(world.team_a)["contacts"]]
        assert ("Tara" in names) is added

    def test_a_message_that_names_no_sender_adds_none(self, world, client):
        """There is no address in its From line, and the server that handed
        it in is not its sender."""
        from storage import mail_storage as ms
        (held,) = deliver(message("Tara", PARENTS), PARENTS, verdicts={}, envelope_from="tara@example.test")
        assert held.reason == "unknown-sender"
        contacts, before = ms.get_mail_directory(world.team_a)["contacts"], world.sent()
        act_as(COACH_A)
        r = client.post(release_url(world, held.quarantine_id),
                        json={"addSender": {"kind": "guardian", "name": "Tara", "playerIds": [world.alice]}})
        assert r.status_code == 409 and "gives no address as its sender" in r.json()["detail"]
        assert ms.get_mail_directory(world.team_a)["contacts"] == contacts and world.sent() == before
        assert client.post(release_url(world, held.quarantine_id)).status_code == 200

    def test_a_record_for_no_kind_of_list_leads_nowhere(self, world):
        from mail import relay
        from storage import mail_storage as ms
        item = ms.add_mail_quarantine(world.team_a, {"list": "parents-teama", "kind": "everybody", "reason": "x"},
                                      message("Stranger <stranger@example.test>", PARENTS))
        with pytest.raises(relay.ReleaseRefused, match="not one of this team's lists any more"):
            relay.release_quarantine(world.team_a, item["id"])
        assert world.sent() == [] and len(world.held(world.team_a)) == 1

    def test_a_message_the_list_has_already_only_stops_being_held(self, world, monkeypatch):
        """An earlier release delivered it and wrote the line, and the
        server stopped before it took the held copy away."""
        from mail import relay
        import storage
        item = hold_one(world)
        with monkeypatch.context() as patch:
            patch.setattr(storage, "remove_mail_quarantine", lambda *a: None)
            relay.release_quarantine(world.team_a, item)
        sent, log = world.sent(), world.log(world.team_a)
        assert len(world.held(world.team_a)) == 1
        (result,) = relay.release_quarantine(world.team_a, item)
        assert (result.action, result.recipients) == ("relay", 3) and world.held(world.team_a) == []
        assert world.sent() == sent and world.log(world.team_a) == log        # nothing sent, no second line

    def test_a_message_that_is_not_there_is_not_found(self, world, client):
        act_as(COACH_A)
        assert client.post(release_url(world, "mq_nothing")).status_code == 404


# =============================================================================
# Which senders are taken at their word
# =============================================================================

# Header blocks as the mail programs and services in use write them, below the
# lines the receiving service puts on top. Every name, address, id and key in
# them is made up.
RECEIVED = """\
Return-Path: <nora@example.test>
Received: from out-f53.example.test (out-f53.example.test [192.0.2.53])
 by inbound.service.test with SMTP id 3k2j1h4g5f6d7s8a9q0w1e2r3t4y5u6i7o8p9a0s
 for parents-teama@team.breakside.test;
 Tue, 01 Sep 2026 14:00:02 +0000 (UTC)
X-SES-Spam-Verdict: PASS
X-SES-Virus-Verdict: PASS
Received-SPF: pass (spfCheck: domain of example.test designates 192.0.2.53 as permitted sender) \
client-ip=192.0.2.53; envelope-from=nora@example.test; helo=out-f53.example.test;
Authentication-Results: service.test;
 spf=pass (spfCheck: domain of example.test designates 192.0.2.53 as permitted sender) client-ip=192.0.2.53;
 dkim=pass header.i=@example.test;
 dmarc=pass header.from=example.test;
X-SES-RECEIPT: AEFBQUFBQUFBQUFHYWJjZGVmZ2hpamtsbW5vcA==
X-SES-DKIM-SIGNATURE: a=rsa-sha256; q=dns/txt; b=YWJjZA==; c=relaxed/simple; s=k1; d=service.test; t=1788271202; v=1;
"""

AS_PROGRAMS_WRITE_THEM = {
    "a web mail service": """\
Received: by out-f53.example.test with SMTP id a640c23a62f3a-b7c31so123456a12.1
        for <parents-teama@team.breakside.test>; Tue, 01 Sep 2026 07:00:01 -0700 (PDT)
ARC-Seal: i=1; a=rsa-sha256; t=1788271201; cv=none;
        d=example.test; s=arc-1;
        b=YWJjZGVmZ2hpamtsbW5vcHFyc3R1dnd4eXphYmNkZWZnaGlqa2xtbm9wcXJzdHV2d3h5
         emFiY2RlZmdoaWprbG1ub3BxcnN0dXZ3eHl6
ARC-Message-Signature: i=1; a=rsa-sha256; c=relaxed/relaxed; d=example.test; s=arc-1;
        h=to:subject:message-id:date:from:in-reply-to:references:mime-version
         :dkim-signature;
        bh=YWJjZA==;
        b=ZWZnaA==
ARC-Authentication-Results: i=1; mx.example.test; arc=none
DKIM-Signature: v=1; a=rsa-sha256; c=relaxed/relaxed;
        d=example.test; s=k1; t=1788271201; x=1788876001;
        h=to:subject:message-id:date:from:in-reply-to:references:mime-version
         :from:to:cc:subject:date:message-id:reply-to;
        bh=YWJjZA==;
        b=ZWZnaGlqa2xtbm9wcXJzdHV2d3h5emFiY2RlZmdoaWprbG1ub3BxcnN0dXZ3eHl6YWJj
         ZGVmZw==
X-Gm-Message-State: AOJu0YabcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789abcdefghijklmnopqrstuvwxyz
X-Received: by 2001:db8:907:1b05:b0:b73:5f5d:48a7 with SMTP id a640c23a62f3a.7.1788271201;
 Tue, 01 Sep 2026 07:00:01 -0700 (PDT)
MIME-Version: 1.0
References: <CAFab+c=d1@mail.example.test> <CAFab+c=d2@mail.example.test>
In-Reply-To: <CAFab+c=d2@mail.example.test>
From: Nora Vale <nora@example.test>
Date: Tue, 1 Sep 2026 10:00:00 -0400
Message-ID: <CAFab+c=d3@mail.example.test>
Subject: Re: Practice on Saturday
To: Parents Team A <parents-teama@team.breakside.test>
Content-Type: text/plain; charset="UTF-8"
""",
    "a phone": """\
From: Nora Vale <nora@example.test>
Content-Type: text/plain; charset=us-ascii
Content-Transfer-Encoding: 7bit
Mime-Version: 1.0 (1.0)
Date: Tue, 1 Sep 2026 10:00:00 -0400
Subject: Practice on Saturday
Message-Id: <4B1C2D3E-5F60-7182-93A4-B5C6D7E8F901@example.test>
To: parents-teama@team.breakside.test
X-Mailer: iPhone Mail (22G100)
""",
    "an office's server": """\
Received: from AB1PR01MB1234.prod.example.test
 ([fe80::1234:5678:9abc:def0]) by AB1PR01MB1234.prod.example.test
 ([fe80::1234:5678:9abc:def0%6]) with mapi id 15.20.9115.015; Tue, 1 Sep 2026
 14:00:01 +0000
From: "Vale, Nora (Office)" <nora@example.test>
To: "parents-teama@team.breakside.test" <parents-teama@team.breakside.test>
Subject: Practice on Saturday
Thread-Topic: Practice on Saturday
Thread-Index: AQHcQ1YWJjZGVmZ2hpamtsbW5vcA==
Date: Tue, 1 Sep 2026 14:00:00 +0000
Message-ID:
 <AB1PR01MB1234ABCDEF0123456789@AB1PR01MB1234.prod.example.test>
Accept-Language: en-US
Content-Language: en-US
X-MS-Has-Attach:
X-MS-TNEF-Correlator:
msip_labels:
authentication-results: dkim=none (message not signed)
 header.d=none;dmarc=none action=none header.from=example.test;
x-ms-publictraffictype: Email
x-microsoft-antispam:
 BCL:0;ARA:13230040|366016|1800799024|38070700021;
x-microsoft-antispam-message-info:
 =?us-ascii?Q?YWJjZGVmZ2hpamtsbW5vcHFyc3R1dnd4eXphYmNkZWZnaGlqa2xtbm9wcXJz?=
 =?us-ascii?Q?dHV2d3h5emFiY2RlZmdoaWprbG1ub3BxcnN0dXZ3eHl6YWJjZGVmZ2hpams=?=
x-forefront-antispam-report:
 CIP:255.255.255.255;CTRY:;LANG:en;SCL:1;SRV:;IPV:NLI;SFV:NSPM;H:AB1PR01MB1234.prod.example.test;PTR:;CAT:NONE;
Content-Type: text/plain; charset="us-ascii"
Content-Transfer-Encoding: quoted-printable
MIME-Version: 1.0
X-OriginatorOrg: example.test
""",
    "another web mail service": """\
DKIM-Signature: v=1; a=rsa-sha256; c=relaxed/relaxed; d=example.test; s=k2; t=1788271201; bh=YWJjZA==; \
h=Date:From:To:Subject:References:From:Subject:Reply-To; b=ZWZnaGlqa2xtbm9wcXJzdHV2d3h5eg==
X-YMail-OSG: YWJjZGVmZ2hpamtsbW5vcHFyc3R1dnd4eXo-
X-Sonic-MF: <nora@example.test>
Received: from sonic.example.test by sonic316.example.test with HTTP; Tue, 1 Sep 2026 14:00:00 +0000
Date: Tue, 1 Sep 2026 14:00:00 +0000 (UTC)
From: Nora Vale <nora@example.test>
To: "parents-teama@team.breakside.test" <parents-teama@team.breakside.test>
Message-ID: <1234567890.123456.1788271200000@mail.example.test>
Subject: Practice on Saturday
MIME-Version: 1.0
Content-Type: text/plain;\x20
\tcharset=UTF-8
References: <1234567890.123456.1788271200000.ref@mail.example.test>
X-Mailer: WebService/1.1.24425 YMailNovation
Content-Length: 27
""",
    "a desktop program": """\
Message-ID: <4b1c2d3e-5f60-7182-93a4-b5c6d7e8f901@example.test>
Date: Tue, 1 Sep 2026 10:00:00 -0400
MIME-Version: 1.0
User-Agent: Mozilla Thunderbird
Subject: Practice on Saturday
To: parents-teama@team.breakside.test
Content-Language: en-US
From: Nora Vale <nora@example.test>
Autocrypt: addr=nora@example.test; keydata=
 YWJjZGVmZ2hpamtsbW5vcHFyc3R1dnd4eXphYmNkZWZnaGlqa2xtbm9wcXJzdHV2d3h5emFi
 Y2RlZmc=
Content-Type: text/plain; charset=UTF-8; format=flowed
Content-Transfer-Encoding: 8bit
""",
    "names and a subject in letters outside ASCII": """\
MIME-Version: 1.0
From: =?UTF-8?B?Tm9yYSBWYWzDqSAoQWxpY2UncyBwYXJlbnQp?=
 <nora@example.test>
Date: Tue, 1 Sep 2026 10:00:00 -0400
Message-ID: <a1.b2.c3@example.test>
Subject: =?UTF-8?B?UHJhY3RpY2UgbW92ZWQgdG8gdGhlIENhZsOpIG9uIFNhdHVy?=
 =?UTF-8?B?ZGF5IPCfmIA=?=
To: =?UTF-8?Q?Parents_Team_A?= <parents-teama@team.breakside.test>
Content-Type: text/plain; charset="UTF-8"
Content-Transfer-Encoding: base64
""",
}


class TestWhoIsTakenAtTheirWord:
    """The From line is what a message says about itself. A list post goes
    out in its sender's name when the receiving service's checks tie the
    message to that address; a known sender's message that they tie to
    nothing waits for a coach."""

    @pytest.mark.parametrize("verdicts, envelope, signed_by, expected", [
        ({"dmarc": "PASS"}, None, [], "pass"),
        ({"spf": "PASS", "dmarc": "GRAY"}, "nora@example.test", [], "pass"),
        ({"spf": "PASS", "dmarc": "GRAY"}, "bounces@mail.example.test", [], "pass"),
        ({"spf": "PASS", "dmarc": "GRAY"}, "nora@elsewhere.test", [], "unverified"),
        ({"spf": "PASS", "dmarc": "GRAY"}, None, [], "unverified"),
        ({"dkim": "PASS", "dmarc": "GRAY"}, None, ["example.test"], "pass"),
        ({"dkim": "PASS", "dmarc": "GRAY"}, None, ["elsewhere.test"], "unverified"),
        ({"dkim": "PASS", "dmarc": "GRAY"}, None, ["example.test", "elsewhere.test"], "unverified"),
        ({"dkim": "PASS", "dmarc": "GRAY"}, None, ["example.test", ""], "unverified"),   # one it cannot read
        ({"dkim": "PASS", "dmarc": "GRAY"}, None, [""], "unverified"),
        ({"spf": "GRAY", "dkim": "GRAY", "dmarc": "GRAY"}, "nora@example.test", [], "unverified"),
        ({"dmarc": "PROCESSING_FAILED"}, "nora@example.test", [], "unverified"),
        ({"dmarc": "FAIL", "spf": "PASS"}, "nora@example.test", [], "fail"),
        ({"spf": "FAIL", "dkim": "FAIL"}, None, [], "fail"),
        ({"spam": "PASS", "virus": "PASS", "spf": "", "dkim": "", "dmarc": ""}, "nora@example.test", [],
         "unverified"),
        ({"spam": "PASS", "virus": "PASS"}, None, [], None),
        ({}, None, [], None),
        (None, None, [], None),
    ])
    def test_the_check(self, verdicts, envelope, signed_by, expected):
        from mail import policy
        assert policy.sender_check(verdicts, from_address="nora@example.test", envelope_from=envelope,
                                   dkim_domains=signed_by) == expected

    @pytest.mark.parametrize("a, b, same", [
        ("example.test", "example.test", True),
        ("Example.TEST.", "example.test", True),
        ("mail.example.test", "example.test", True),
        ("example.test", "mail.example.test", True),
        ("example.test", "elsewhere.test", False),
        ("notexample.test", "example.test", False),
        ("test", "example.test", False),
        ("", "example.test", False),
    ])
    def test_which_domains_count_as_one_sender(self, a, b, same):
        from mail import policy
        assert policy.domains_align(a, b) is same

    def test_a_known_senders_message_that_nothing_vouches_for_waits_for_a_coach(self, world):
        (result,) = deliver(message("Nora <nora@example.test>", PARENTS), PARENTS, verdicts=GRAY,
                            envelope_from="nora@example.test")
        assert (result.action, result.reason) == ("quarantine", "unverified-sender")
        (item,) = world.held(world.team_a)
        assert item["senderCheck"] == "unverified" and item["from"] == "nora@example.test"
        assert world.log(world.team_a)[0]["senderCheck"] == "unverified"
        assert world.sent() == [["coach.a@example.test"]]             # the notice, and no relay
        notice = flat(world.outbox.sent()[0]["raw"].decode())
        assert "nothing ties the message to the address it gives as its sender" in notice

    @pytest.mark.parametrize("verdicts, reason", [
        ({**PASS, "dmarc": "FAIL"}, "dmarc-fail"),
        ({**GRAY, "spf": "FAIL", "dkim": "FAIL"}, "auth-fail"),
        (PASS, "list-disabled"),
        (GRAY, "list-disabled"),
    ], ids=["its domain disowns it", "both checks failed", "it is what it says", "nothing vouches for it"])
    def test_checks_that_speak_against_a_message_are_the_reason_whatever_else_there_is(self, world, verdicts, reason):
        """The players' list is off. A coach who reads only that turns it on."""
        to = f"players-teama@{DOMAIN}"
        (result,) = deliver(message("Nora <nora@example.test>", to), to, verdicts=verdicts)
        assert (result.action, result.reason) == ("quarantine", reason)

    @pytest.mark.parametrize("verdicts", [PASS, GRAY, {**PASS, "dmarc": "FAIL"}],
                             ids=["it is what it says", "nothing vouches for it", "its domain disowns it"])
    def test_a_message_that_nobody_is_there_to_read_is_not_held(self, world, verdicts, monkeypatch):
        """A team whose coaches have all left: the coaches' list is empty."""
        from mail import directory as directory_mod
        monkeypatch.setattr(directory_mod, "derived_coach_contacts", lambda team_id: [])
        to = f"coaches-teama@{DOMAIN}"
        (result,) = deliver(message("Nora <nora@example.test>", to), to, verdicts=verdicts)
        assert (result.action, result.reason) == ("drop", "no-recipients") and world.held(world.team_a) == []

    def test_a_deployment_can_have_such_a_message_relayed(self, world, monkeypatch):
        import config
        monkeypatch.setattr(config, "MAIL_UNVERIFIED_SENDERS", "relay")
        (result,) = deliver(message("Nora <nora@example.test>", PARENTS), PARENTS, verdicts=GRAY)
        assert result.action == "relay" and world.sent() == [PARENTS_OF_A]
        assert world.log(world.team_a)[0]["senderCheck"] == "unverified"

    @pytest.mark.parametrize("verdicts, envelope, extra, action", [
        (PASS, None, (), "relay"),
        ({**GRAY, "spf": "PASS"}, "nora@example.test", (), "relay"),
        ({**GRAY, "spf": "PASS"}, "nora@elsewhere.test", (), "quarantine"),
        ({**GRAY, "dkim": "PASS"}, None, ("DKIM-Signature: v=1; a=rsa-sha256; d=example.test; s=k1; b=abc",), "relay"),
        ({**GRAY, "dkim": "PASS"}, None, ("DKIM-Signature: v=1; a=rsa-sha256; d=elsewhere.test; s=k1; b=abc",),
         "quarantine"),
        ({**GRAY, "dkim": "PASS"}, None, ("DKIM-Signature: v=1; d=example.test; s=k1; b=abc",
                                          "DKIM-Signature: v=1; d=elsewhere.test; s=k2; b=def"), "quarantine"),
    ], ids=["its domain's own policy", "the sending server may send for its domain",
            "the sending server spoke for another domain", "signed by its domain",
            "signed by another domain", "two signatures"])
    def test_what_ties_a_message_to_its_sender(self, world, verdicts, envelope, extra, action):
        (result,) = deliver(message("Nora <nora@example.test>", PARENTS, extra=extra), PARENTS,
                            verdicts=verdicts, envelope_from=envelope)
        assert result.action == action
        assert world.log(world.team_a)[0]["senderCheck"] == ("pass" if action == "relay" else "unverified")

    @pytest.mark.parametrize("head, address", [
        ("From: Nora <nora@example.test>", "nora@example.test"),
        ("From:nora@example.test", "nora@example.test"),
        ('From: "Vale, Morgan (parent)" <morgan.vale@example.test>', "morgan.vale@example.test"),
        ("From: =?utf-8?q?Nora?= <Nora@Example.Test>", "nora@example.test"),
        ("From: Zo\u00eb <zoe@example.test>", "zoe@example.test"),
        ("From: M. Vale\r\n <morgan.vale@example.test>", "morgan.vale@example.test"),  # folded
        ("X-Note: 1\r\nFrom: Nora < nora@example.test >", "nora@example.test"),
        # not how the standard wants it, but there is only one address to read
        ("From: Nora@example.test <nora@Example.test>", "nora@example.test"),
        ("From: nora@example.test (Nora)", "nora@example.test"),
        ("From: (Nora) nora@example.test", "nora@example.test"),
        ("From: Nora (parent) <nora@example.test>", "nora@example.test"),
        ("From: =?utf-8?Q?Vale,_Morgan_(parent)?= <morgan.vale@example.test>", "morgan.vale@example.test"),
        ("From: Nora <nora@example.test> (Alice's parent)", "nora@example.test"),
        ('From: "stranger@elsewhere.test" <nora@example.test>', "nora@example.test"),    # a name, in quotes
        # a second address beside the one in brackets or in a comment, a group, two addresses
        ("From: nora@example.test <stranger@elsewhere.test>", ""),
        ("From: <nora@example.test> stranger@elsewhere.test", ""),
        ("From: <nora@example.test> <stranger@elsewhere.test>", ""),
        ("From: nora@example.test (x) <stranger@elsewhere.test>", ""),
        ("From: Nora (stranger@elsewhere.test) <nora@example.test>", ""),
        ("From: Nora @ Team A <nora@example.test>", ""),
        ("From: friends: stranger@elsewhere.test;", ""),
        ("From: nora@example.test, stranger@elsewhere.test", ""),
        ("From: <@elsewhere.test:nora@example.test>", ""),
        ('From: "morgan vale"@example.test', ""),
        ('From: "x"nora@example.test', ""),
        # a word after the address, which some readers take for more of its domain
        ("From: nora@example.test .elsewhere.test", ""),
        ("From: nora@example.test Nora", ""),
        ("From: <nora@example.test> .elsewhere.test", ""),
        # a list and a group, though one address is all there is in them
        ("From: Vale, Nora <nora@example.test>", ""),
        ("From: Team A: Nora <nora@example.test>;", ""),
        # quotes, brackets and parentheses that do not close, or close around the address
        ("From: Nora (parent <nora@example.test>", ""),
        ("From: Nora) <nora@example.test>", ""),
        ("From: (nora@example.test)", ""),
        ("From: (<nora@example.test>)", ""),
        ("From: Nora <nora@example.test", ""),
        ("From: Nora nora@example.test>", ""),
        ('From: "Nora <nora@example.test>', ""),
        ("From: Nora < x nora@example.test >", ""),
        ("From: nora@[127.0.0.1]", ""),
        # two From lines, and one that only some readers take for a From line
        ("From: nora@example.test\r\nFrom: stranger@elsewhere.test", ""),
        ("From: nora@example.test\r\nFrom : stranger@elsewhere.test", ""),
        ("From : nora@example.test", ""),
        # header lines that are not "Name: value", wherever they stand
        ("From: nora@example.test\r\nX-Note : 1", ""),
        # a carriage return alone: the end of a line to some readers only
        ("X-Note: 1\rFrom: nora@example.test", ""),
        ("X-Note: 1\rFrom: stranger@elsewhere.test\r\nFrom: nora@example.test", ""),
        ("From: Nora\r <nora@example.test>", ""),
        ("From: Nora\x0b <nora@example.test>", ""),                                   # nor any other control character
        ("From: nora@example.test\r\nX-Note: a\x00b", ""),
        (" X-Note: 1\r\nFrom: nora@example.test", ""),
        ("X-Note: 1", ""),                                                           # no From line at all
        ("From: " + "x" * 1200 + " <nora@example.test>", ""),                        # an endless one
        ("From: Nora" + ("\r\n " + "x" * 60) * 20 + " <nora@example.test>", ""),      # and one over many lines
        ("From: Nora" + ("\r\n " + "x" * 60) * 10 + " <nora@example.test>", "nora@example.test"),
    ])
    def test_the_from_line_read_plainly(self, head, address):
        from mail import rewrite
        raw = (head + f"\r\nTo: {PARENTS}\r\nSubject: Practice\r\n\r\nSee you at eight.\r\n").encode()
        assert rewrite.plain_author(raw) == address

    @pytest.mark.parametrize("program", list(AS_PROGRAMS_WRITE_THEM))
    def test_mail_as_the_programs_in_use_write_it_is_relayed(self, world, program):
        """Ordinary mail has plain headers: it is taken at its word, goes
        out, and says in its headers what it said when it came."""
        from email import message_from_bytes, policy
        from mail import rewrite
        raw = (RECEIVED + AS_PROGRAMS_WRITE_THEM[program] + "\nSee you at eight on Saturday.\n") \
            .replace("\n", "\r\n").encode()
        assert rewrite.plain_author(raw) == "nora@example.test"
        (result,) = deliver(raw, PARENTS, verdicts=PASS, envelope_from="nora@example.test")
        assert (result.action, world.sent()) == ("relay", [PARENTS_OF_A])
        came, went = [message_from_bytes(m, policy=policy.default) for m in (raw, world.outbox.sent()[0]["raw"])]
        written_anew = {"from", "subject", "reply-to", *(name.lower() for name in rewrite.STRIP_HEADERS)}
        kept = [name for name in came.keys() if name.lower() not in written_anew]
        assert len(kept) >= 7
        for name in kept:
            assert flat(str(went[name])) == flat(str(came[name])), name
        assert went.get_payload(decode=True).split() == came.get_payload(decode=True).split()

    @pytest.mark.parametrize("program, action", [
        ("a web mail service", "relay"), ("another web mail service", "relay"), ("a phone", "quarantine")])
    def test_a_signature_as_the_programs_in_use_write_it_is_read(self, world, program, action):
        """With nothing but a good signature to go by: whose it is stands in
        a header of many lines. The phone's message has none."""
        raw = (RECEIVED + AS_PROGRAMS_WRITE_THEM[program] + "\nSee you at eight.\n").replace("\n", "\r\n").encode()
        (result,) = deliver(raw, PARENTS, verdicts={**GRAY, "dkim": "PASS"}, envelope_from="bounces@elsewhere.test")
        assert result.action == action

    @pytest.mark.parametrize("raw, address", [
        ("From: nora@example.test\r\nTo: a@example.test\r\n\r\nbody\r\n", "nora@example.test"),
        ("From: nora@example.test\r\nTo: a@example.test\r\n", "nora@example.test"),      # no body at all
        ("From: nora@example.test\r\nTo: a@example.test\r\n\r\na\nb\rc", "nora@example.test"),
        ("From: nora@example.test\nTo: a@example.test\n\nFrom: x@elsewhere.test\r\n\r\nbody", ""),
        ("From: nora@example.test\r\nTo: a@example.test\r\n\nFrom: x@elsewhere.test\r\n\r\nbody", ""),
        ("From: nora@example.test\r\nTo: a@example.test\nX-Note: 1\r\n\r\nbody", ""),
        ("From: nora@example.test\r\nTo: a@example.test\r\n \r\nFrom: x@elsewhere.test\r\n\r\nbody", ""),
        ("From: nora@example.test\r\nTo: a@example.test\r\n\t \r\nX-Note: 1\r\n\r\nbody", ""),
        ("From: nora@example.test\r\nTo: a@example.test", ""),
        ("From: nora@example.test\nTo: a@example.test\n\nbody\n", "nora@example.test"),
        ("From: nora@example.test\nTo: a@example.test\n\nbody\r\n", ""),
    ], ids=["mail as it arrives", "headers and nothing else", "a body that keeps to nothing",
            "headers with bare line feeds, then something else", "an empty line that ends differently",
            "one line that ends differently", "a line of blanks, then another From line", "a line of blanks",
            "headers cut off in a line", "stored with other line ends throughout",
            "headers with bare line feeds, then a body without"])
    def test_where_the_headers_end_is_not_in_doubt(self, raw, address):
        """The end of the headers is read off the line ends and the first
        empty line. A reader that takes a bare line feed for the end of a
        line and one that does not, or one that takes a line of blanks for an
        empty one, stop at different places."""
        from mail import rewrite
        assert rewrite.plain_author(raw.encode()) == address

    def test_reading_it_plainly_is_work_in_proportion(self):
        from mail import rewrite
        tail = f"\r\nTo: {PARENTS}\r\n\r\nbody\r\n"
        for head in ("From: a\r\n" + " b\r\n" * 200000, "From: " + '"' * 900 + " " * 90,
                     "\r\n".join(f"X-{n}: {n}" for n in range(100000)) + "\r\nFrom: nora@example.test"):
            start = time.perf_counter()
            rewrite.plain_author((head + tail).encode())
            assert time.perf_counter() - start < 2

    def test_the_check_is_only_as_good_as_the_reading(self):
        from mail import policy
        about = dict(from_address="nora@example.test", envelope_from="nora@example.test",
                     dkim_domains=["example.test"])
        assert policy.sender_check(PASS, **about) == "pass"
        assert policy.sender_check(PASS, **about, plain=False) == "unverified"
        assert policy.sender_check({**PASS, "dmarc": "FAIL"}, **about, plain=False) == "fail"
        assert policy.sender_check(PASS, **{**about, "from_address": ""}) == "unverified"      # no author at all

    @pytest.mark.parametrize("change, verdicts", [
        (("From: Nora <nora@example.test>", "From: nora@example.test <stranger@elsewhere.test>"), PASS),
        (("From: Nora <nora@example.test>", "From: nora@example.test (n) <stranger@elsewhere.test>"), PASS),
        (("Date: ", "From : Stranger <stranger@elsewhere.test>\r\nDate: "), PASS),
        (("From: Nora <nora@example.test>", "X-Note: 1\rFrom: Nora <nora@example.test>"), PASS),
        (("Date: ", "DKIM-Signature: v=1; d=example.test; s=k1; b=abc\r\n"
                    "DKIM-Signature : v=1; d=elsewhere.test; s=k2; b=def\r\nDate: "), {**GRAY, "dkim": "PASS"}),
    ], ids=["an address beside the bracketed one", "a comment between two addresses",
            "a From line with a space before its colon", "a line break that is no line break",
            "a signature only some readers see"])
    def test_a_message_that_can_be_read_two_ways_waits_for_a_coach(self, world, change, verdicts):
        """Every check passed, and the mail library reads the message as
        Nora's. Another reader could read another sender out of it, or
        another signature, so the checks may be about that one."""
        from mail import rewrite
        raw = message("Nora <nora@example.test>", PARENTS)
        assert raw.count(change[0].encode()) == 1
        raw = raw.replace(change[0].encode(), change[1].encode())
        assert rewrite.sender_of(rewrite.parse_message(raw))[1] == "nora@example.test"
        (result,) = deliver(raw, PARENTS, verdicts=verdicts)
        assert (result.action, result.reason) == ("quarantine", "unverified-sender")
        assert world.log(world.team_a)[0]["senderCheck"] == "unverified"

    @pytest.mark.parametrize("from_", ['"Nora (Alice\'s parent)" <nora@example.test>', "Nora\r\n <nora@example.test>",
                                       "nora@example.test", "=?utf-8?q?Nora?= <NORA@example.test>"])
    def test_a_from_line_as_mail_programs_write_it_is_read_as_ever(self, world, from_):
        (result,) = deliver(message(from_, PARENTS), PARENTS, verdicts=PASS)
        assert result.action == "relay" and world.log(world.team_a)[0]["senderCheck"] == "pass"

    def test_a_message_that_names_two_senders_waits_for_a_coach(self, world):
        raw = message("Nora <nora@example.test>, Morgan Vale <morgan.vale@elsewhere.test>", PARENTS)
        (result,) = deliver(raw, PARENTS, verdicts=PASS)
        assert (result.action, result.reason) == ("quarantine", "unverified-sender")

    def test_a_message_the_checks_speak_against_says_so_whoever_sent_it(self, world):
        """Held as a possible spoof, not as an unknown sender: the notice a
        coach reads should not invite adding the address."""
        (result,) = deliver(message("Stranger <stranger@example.test>", PARENTS), PARENTS,
                            verdicts={**PASS, "dmarc": "FAIL"})
        assert (result.action, result.reason) == ("quarantine", "dmarc-fail")
        assert "possible spoof" in flat(world.outbox.sent()[0]["raw"].decode())

    def test_checks_that_came_back_without_an_answer_vouch_for_nothing(self, world):
        """The queue names the three checks for every message. One whose
        checks carry no answer has nothing in its sender's favour."""
        from mail import inbound
        verdicts = inbound.verdicts_from_receipt({"spamVerdict": {"status": "PASS"},
                                                  "virusVerdict": {"status": "PASS"}})
        (result,) = deliver(message("Nora <nora@example.test>", PARENTS), PARENTS, verdicts=verdicts,
                            envelope_from="nora@example.test")
        assert (result.action, result.reason) == ("quarantine", "unverified-sender")

    def test_a_message_with_no_checks_at_all_is_judged_as_before(self, world):
        """Fed in by hand, or on a deployment that does not scan: with
        nothing checked there is nothing to hold a known sender for."""
        (result,) = deliver(message("Nora <nora@example.test>", PARENTS), PARENTS, verdicts=None)
        assert result.action == "relay" and world.log(world.team_a)[0]["senderCheck"] is None

    @pytest.mark.parametrize("signature, domain", [
        ("v=1; a=rsa-sha256; d=example.test; s=sel; bh=x; b=y", "example.test"),
        ("v=1;d=Example.TEST;s=sel", "example.test"),
        ("d = example.test ; s=sel", "example.test"),
        ("v=1; a=rsa-sha256;\r\n\td=example.test;\r\n\ts=sel", "example.test"),
        ("v=1; s=sel; b=y", ""),
        ("v=1; d=; s=sel", ""),
        ("v=1; d=example.test; s=sel; d=elsewhere.test", ""),
        ("v=1; D=elsewhere.test; d=example.test; s=sel", ""),
        ("v=1; d=example.test .elsewhere.test; s=sel", ""),
        ("v=1; d=example.test\r\n .elsewhere.test; s=sel", ""),
        ("v=1;\x1fd=example.test; d=elsewhere.test; s=sel", "elsewhere.test"),
        ("v=1; d=\u00a0example.test; s=sel", ""),
        ("v=1; d=\"example.test\"; s=sel", ""),
        ("v=1; d=localhost; s=sel", ""),
        ("v=1; bd=example.test; d=elsewhere.test; s=sel", "elsewhere.test"),
    ], ids=["as it is written", "without blanks", "blanks around it", "folded", "no domain", "an empty one", "two",
            "two, one with a capital", "a blank inside", "a fold inside", "a control character before the name",
            "another kind of blank", "quoted", "one label", "another tag that ends in d"])
    def test_the_domain_a_signature_names(self, signature, domain):
        """One domain, or none: whatever leaves room for two readings is none."""
        from mail import rewrite
        raw = message("Nora <nora@example.test>", PARENTS, extra=(f"DKIM-Signature: {signature}",))
        assert rewrite.dkim_domains(rewrite.parse_message(raw)) == [domain]

    def test_a_known_sender_whose_name_hides_a_line_break_is_still_known(self, world):
        """The mail library does not read such a From line. The line itself
        is plain, and the address in it is found."""
        raw = message("=?utf-8?q?Nora=0D=0AVale?= <nora@example.test>", PARENTS)
        (result,) = deliver(raw, PARENTS)
        assert result.action == "relay" and world.sent() == [PARENTS_OF_A]
        assert world.log(world.team_a)[0]["fromName"] == "Nora Vale"

    @pytest.mark.parametrize("hidden, address", [
        ("nora=40example.test=0D=0A", "stranger@elsewhere.test"),
        ("stranger=40elsewhere.test=0D=0A", "nora@example.test"),
    ], ids=["a parent's address in a stranger's name", "a stranger's address in a parent's name"])
    def test_an_address_hidden_with_the_line_break_is_nobodys_word(self, world, hidden, address):
        """Read after decoding, the line names one author; read as it
        stands, another."""
        raw = message(f"=?utf-8?q?{hidden}?= <{address}>", PARENTS)
        (result,) = deliver(raw, PARENTS)
        assert result.action == "quarantine" and PARENTS_OF_A not in world.sent()

    def test_an_address_put_together_from_an_encoded_word_is_nobodys_word(self, world):
        """The mail library decodes the word and finds a parent's address;
        read as it stands, the line gives another."""
        from mail import rewrite
        raw = message("=?utf-8?q?no?=ra@example.test", PARENTS)
        assert rewrite.sender_of(rewrite.parse_message(raw))[1] == "nora@example.test" != rewrite.plain_author(raw)
        (result,) = deliver(raw, PARENTS)
        assert (result.action, result.reason) == ("quarantine", "unverified-sender")

    def test_a_forward_keeps_its_own_rule(self, world, monkeypatch):
        """Nobody reviews held mail for a forward, so it is not held for
        this; what the checks speak against is dropped, as before."""
        import config
        monkeypatch.setattr(config, "MAIL_BASE_DOMAIN", "breakside.test")
        monkeypatch.setattr(config, "MAIL_FORWARDS", "help=morgan.vale@example.test")
        to = "help@breakside.test"
        (result,) = deliver(message("Stranger <stranger@example.test>", to), to, verdicts=GRAY)
        assert result.action == "relay" and world.sent() == [["morgan.vale@example.test"]]


# =============================================================================
# A sender whose mail is never verified
# =============================================================================

class TestASenderWhoseMailIsNeverVerified:
    """Some domains have none of the checks, so nothing ever ties a message
    to an address there. Once three such messages in a row from one address
    have gone out on a team's lists, the next is no surprise and goes out as
    well."""

    def delivered(self, world, *numbers, verdicts=GRAY):
        """Nora's messages of these numbers are held, and a coach delivers
        each."""
        from mail import relay
        for n in numbers:
            held = parent(n, verdicts)
            assert held.action == "quarantine", held
            relay.release_quarantine(world.team_a, held.quarantine_id)

    def test_after_three_in_a_row_the_next_go_straight_through(self, world):
        import config
        assert config.MAIL_UNVERIFIED_IN_A_ROW == 3
        self.delivered(world, 1, 2, 3)
        assert [parent(n).action for n in (4, 5)] == ["relay", "relay"]
        assert [(row["action"], row["senderCheck"]) for row in world.log(world.team_a)[:2]] == [("relayed", "unverified")] * 2
        assert world.sent().count(PARENTS_OF_A) == 5 and world.held(world.team_a) == []

    def by(self, n, service):
        """Nora's message number ``n``, sent with a mail service that has
        nothing to do with her address."""
        (result,) = deliver(message("Nora <nora@example.test>", PARENTS, subject=f"Question {n}", message_id=f"<q{n}@example.test>"),
                            PARENTS, verdicts={**GRAY, "spf": "PASS"}, envelope_from=f"bounces@{service}")
        return result

    def test_the_next_one_has_to_come_the_same_way(self, world):
        """With the mail service that sent the last three."""
        from mail import relay
        for n in (1, 2, 3):
            held = self.by(n, "out.service.test")
            assert held.reason == "unverified-sender"
            relay.release_quarantine(world.team_a, held.quarantine_id)
        assert self.by(4, "service.test").action == "relay"
        assert self.by(5, "elsewhere.test").reason == "unverified-sender"
        assert parent(6).reason == "unverified-sender"                 # nobody answers for this one
        assert self.by(7, "service.test").action == "relay"
        assert [(row["action"], row["sentBy"]) for row in reversed(world.log(world.team_a)) if row["action"] != "quarantined"] == [
            ("released", "service.test")] * 3 + [("relayed", "service.test")] * 2

    def test_nor_is_one_a_service_answers_for_like_three_that_nobody_did(self, world):
        self.delivered(world, 1, 2, 3)
        assert self.by(4, "service.test").reason == "unverified-sender"
        assert parent(5).action == "relay"

    def test_only_what_went_out_counts(self, world):
        """One is discarded, and the others wait."""
        from storage import mail_storage as ms
        self.delivered(world, 1, 2)
        ms.remove_mail_quarantine(world.team_a, parent(3).quarantine_id)
        assert [parent(n).reason for n in (4, 5, 6)] == ["unverified-sender"] * 3

    def test_one_message_to_three_lists_is_one_message(self, world):
        from mail import relay
        lists = [f"{name}@{DOMAIN}" for name in ("teama", "parents-teama", "coaches-teama")]
        results = deliver(message("Nora <nora@example.test>", ", ".join(lists)), lists, verdicts=GRAY)
        for held in results:
            relay.release_quarantine(world.team_a, held.quarantine_id)
        assert [row["action"] for row in world.log(world.team_a)].count("released") == 3
        assert parent(2).reason == "unverified-sender"

    def test_a_message_that_is_tied_to_its_sender_ends_the_row(self, world):
        self.delivered(world, 1, 2)
        assert parent(3, PASS).action == "relay"
        self.delivered(world, 4, 5, 6)
        assert parent(7).action == "relay"
        assert parent(8, PASS).action == "relay"
        assert parent(9).reason == "unverified-sender"

    @pytest.mark.parametrize("verdicts, reason", [({**PASS, "dmarc": "FAIL"}, "dmarc-fail"),
                                                  ({**GRAY, "spf": "FAIL", "dkim": "FAIL"}, "auth-fail")])
    def test_a_message_the_checks_speak_against_is_held_as_ever(self, world, verdicts, reason):
        """And if a coach delivers it, it ends the row."""
        self.delivered(world, 1, 2, 3)
        assert parent(4, verdicts).reason == reason
        self.delivered(world, 5, verdicts=verdicts)
        assert parent(6).reason == "unverified-sender"

    def test_and_so_is_one_that_can_be_read_more_than_one_way(self, world):
        from mail import relay
        self.delivered(world, 1, 2, 3)
        odd = message("Nora <nora@example.test>", PARENTS, message_id="<q4@example.test>", extra=("X-Note : 1",))
        (held,) = deliver(odd, PARENTS, verdicts=GRAY)
        assert held.reason == "unverified-sender"
        relay.release_quarantine(world.team_a, held.quarantine_id)
        released, waited = world.log(world.team_a)[:2]
        assert (released["action"], released["oddHeaders"]) == ("released", True)
        assert (waited["action"], waited["oddHeaders"]) == ("quarantined", True)
        assert parent(5).reason == "unverified-sender"
        assert "oddHeaders" not in world.log(world.team_a)[0]

    def test_a_stranger_stays_one(self, world):
        from mail import relay
        for n in (1, 2, 3, 4):
            raw = message("Stranger <stranger@example.test>", PARENTS, message_id=f"<n{n}@example.test>")
            (held,) = deliver(raw, PARENTS, verdicts=GRAY)
            assert (held.action, held.reason) == ("quarantine", "unknown-sender")
            relay.release_quarantine(world.team_a, held.quarantine_id)

    def test_each_team_goes_by_its_own_log(self, world):
        from storage import mail_storage as ms
        self.delivered(world, 1, 2, 3)
        ms.create_mail_directory(world.team_b, "teamb", "Team B")
        ms.add_mail_contact(world.team_b, {"kind": "manager", "name": "Nora", "email": "nora@example.test"})
        to = f"teamb@{DOMAIN}"
        (result,) = deliver(message("Nora <nora@example.test>", to, message_id="<b@example.test>"), to, verdicts=GRAY)
        assert result.reason == "unverified-sender"
        assert parent(4).action == "relay"

    def test_the_sending_limits_hold_for_such_mail_too(self, world, monkeypatch):
        import config
        self.delivered(world, 1, 2, 3)
        monkeypatch.setattr(config, "MAIL_TEAM_HOURLY_RECIPIENTS", 10)
        assert parent(4).reason == "team-hourly-limit"

    @pytest.mark.parametrize("before, action", [
        ([GRAY, GRAY, GRAY], "relay"),
        ([PASS, GRAY, GRAY, GRAY], "relay"),
        ([{**GRAY, "spf": "FAIL"}, GRAY, {}, GRAY], "quarantine"),
        ([{**GRAY, "spf": "FAIL"}, GRAY, {**GRAY, "dmarc": "PROCESSING_FAILED"}], "relay"),
        ([GRAY, GRAY], "quarantine"),
        ([GRAY, GRAY, GRAY, PASS], "quarantine"),
        ([GRAY, GRAY, {**GRAY, "spf": "PASS"}], "quarantine"),       # passed, and it is not on record for whom
        ([GRAY, {**GRAY, "dkim": "PASS"}, GRAY], "quarantine"),
        ([None, GRAY, GRAY], "quarantine"),                          # nothing was checked
        ([{**GRAY, "spf": "FAIL", "dkim": "FAIL"}, GRAY, GRAY], "quarantine"),
    ])
    def test_messages_from_before_the_check_was_kept_with_them(self, world, before, action):
        """Such a line of the log has what the provider answered, and not
        what the relay made of it."""
        from storage import mail_storage as ms
        for n, verdicts in enumerate(before):
            ms.append_mail_log(world.team_a, {"action": "relayed", "list": "parents-teama", "from": "nora@example.test",
                                              "messageId": f"<old{n}@example.test>", "verdicts": verdicts})
        assert parent(1).action == action

    def test_a_deployment_can_have_every_such_message_held(self, world, monkeypatch):
        import config
        monkeypatch.setattr(config, "MAIL_UNVERIFIED_IN_A_ROW", 0)
        self.delivered(world, 1, 2, 3, 4)
        assert parent(5).reason == "unverified-sender"
        assert "straight through" not in flat(world.outbox.sent()[-1]["raw"].decode())

    def test_or_only_the_first(self, world, monkeypatch):
        import config
        monkeypatch.setattr(config, "MAIL_UNVERIFIED_IN_A_ROW", 1)
        self.delivered(world, 1)
        assert ("Once one such message from this address has been delivered, the next ones go straight through."
                in flat(world.outbox.sent()[0]["raw"].decode()))
        assert parent(2).action == "relay"

    def test_the_last_messages_of_one_sender(self, world):
        """Newest first, one line for each message, from the newest twelve
        months with a log, and none that only mentions the address."""
        from storage import mail_storage as ms
        assert ms.last_mail_from(world.team_a, "nora@example.test", 3) == []       # no log yet
        log = world.tmp / "mail" / world.team_a / "log"
        log.mkdir()

        def month(name, *entries):
            (log / f"{name}.jsonl").write_text("".join(f"{json.dumps(e) if isinstance(e, dict) else e}\n" for e in entries))

        nora = {"action": "relayed", "from": "nora@example.test"}
        for n in range(1, 13):
            month(f"2025-{n:02}", {**nora, "n": n, "messageId": f"<{n}@example.test>"})
        month("2026-01",
              {**nora, "n": 13, "messageKey": "k13"},
              {**nora, "n": 14, "messageKey": "k14", "action": "released"},
              {**nora, "n": 15, "messageKey": "k14"},
              {**nora, "n": 16, "id": "ml_1"},
              {**nora, "n": 17, "id": "ml_2"},
              {**nora, "action": "quarantined", "messageKey": "k18"},
              {**nora, "from": "omar@example.test", "subject": "nora@example.test", "messageKey": "k19"},
              '{"action": "relayed", "from": "nora@example.test", "mess')

        def numbers(count):
            return [row["n"] for row in ms.last_mail_from(world.team_a, "nora@example.test", count)]

        assert numbers(3) == [17, 16, 15] and numbers(5) == [17, 16, 15, 13, 12]
        assert numbers(99) == [17, 16, 15, 13, 12, 11, 10, 9, 8, 7, 6, 5, 4, 3, 2]
        assert numbers(0) == [] and ms.last_mail_from(world.team_a, "", 3) == []


# =============================================================================
# A message with odd headers
# =============================================================================

class TestAMessageWithOddHeaders:
    """Whatever a message's headers hold, it is relayed or held like any
    other, and what goes out has one line to a header."""

    @staticmethod
    def head(send):
        raw = send["raw"]
        return raw.split(b"\r\n\r\n")[0].split(b"\n\n")[0].decode()

    @pytest.mark.parametrize("header, value", [
        ("Subject", "=?utf-8?q?Practice=0D=0ABcc:_x@elsewhere.test?="),
        ("Reply-To", "=?utf-8?q?Nora=0D=0ABcc:_x@elsewhere.test?= <nora@example.test>"),
        ("Subject", "=?utf-8?b?UHJhY3RpY2UNCkJjYzogeEBlbHNld2hlcmUudGVzdA==?="),
    ], ids=["the subject", "the reply address", "the subject, another encoding"])
    def test_a_line_break_hidden_in_a_header_is_relayed_as_a_space(self, world, header, value):
        (result,) = deliver(self.odd(header, value), PARENTS)
        assert result.action == "relay" and world.sent() == [PARENTS_OF_A]
        self.one_line_to_a_header(world)

    def test_a_sender_whose_name_hides_a_line_break_is_nobody_the_team_knows(self, world):
        """The From line cannot be read, so the message has no sender to
        take at their word: it waits for a coach like any stranger's."""
        raw = self.odd("From", "=?utf-8?q?Nora=0D=0ABcc:_x@elsewhere.test?= <nora@example.test>")
        (result,) = deliver(raw, PARENTS, envelope_from="nora@example.test")
        assert (result.action, result.reason) == ("quarantine", "unknown-sender")
        assert world.sent() == [["coach.a@example.test"]]             # the notice
        self.one_line_to_a_header(world)

    def test_a_name_that_nothing_can_decode_is_shown_as_it_stands(self, world):
        """One that hides a line break, and holds what is no base64."""
        from mail import relay, rewrite
        name = "=?utf-8?q?Nora=0D=0ABcc:_x@elsewhere.test?= =?utf-8?b?a?="
        raw = self.odd("From", f"{name} <nora@example.test>")
        assert rewrite.header_text(rewrite.parse_message(raw), "From") == f"{name} <nora@example.test>"
        (result,) = deliver(raw, PARENTS)
        assert (result.action, result.reason) == ("quarantine", "unknown-sender")
        relay.release_quarantine(world.team_a, result.quarantine_id)
        assert world.sent()[-1] == PARENTS_OF_A
        self.one_line_to_a_header(world)

    @pytest.mark.parametrize("parameter, shown", [
        ("(" * 3000, True), ("a*0=b;" * 500, False), ("a*0*=utf-8''%C3;" * 200, True), ('"' * 3000, True), ("=?utf-8?b?" * 300, True),
    ], ids=["brackets", "pieces", "encoded pieces", "quotes", "words cut short"])
    def test_a_content_type_that_cannot_be_taken_apart(self, world, parameter, shown):
        """Its beginning says what the message is, and that is enough to
        relay it, or to hold it. It is shown when its character set can be
        told."""
        for sender, action in (("nora@example.test", "relay"), ("tara@example.test", "quarantine")):
            raw = message(f"X <{sender}>", PARENTS, message_id=f"<{sender}>", body="Can Kris come?")
            (result,) = deliver(raw.replace(b"text/plain; charset=utf-8", f"text/plain; {parameter}".encode()), PARENTS)
            assert result.action == action
        relayed, notice = world.outbox.sent()
        assert relayed["raw"].endswith(b"\n\nCan Kris come?\n") and b"\nContent-Type: text/plain" in relayed["raw"]
        assert (b"Can Kris come?" in notice["raw"]) == shown

    @pytest.mark.parametrize("length", [255, 5000])
    def test_an_address_longer_than_any_mailbox_has_is_nobodys(self, world, length):
        """What a message gives as its sender goes on the team's log and
        into the notice to its coaches. A From line can be as long as the
        message; an address cannot."""
        endless = "@example.test".rjust(length, "n")
        (result,) = deliver(message(f"Nora <{endless}>", PARENTS), PARENTS, envelope_from="bounces@elsewhere.test")
        assert (result.action, result.reason) == ("quarantine", "unknown-sender")
        (item,), row = world.held(world.team_a), world.log(world.team_a)[0]
        assert item["from"] == row["from"] == "bounces@elsewhere.test"
        assert len(json.dumps(item)) < 2000 and len(json.dumps(row)) < 2000
        assert len(world.outbox.sent()[0]["raw"]) < 4000              # the notice
        # with no envelope sender either, the message is from nobody
        (other,) = deliver(message(f"Nora <{endless}>", PARENTS, message_id="<m2@example.test>"), PARENTS)
        assert other.action == "quarantine" and world.log(world.team_a)[0]["from"] is None

    def test_one_as_long_as_a_mailbox_may_be_is_an_address(self, world):
        longest = "@example.test".rjust(254, "n")
        (result,) = deliver(message(f"Nora <{longest}>", PARENTS), PARENTS, envelope_from="bounces@elsewhere.test")
        assert result.action == "quarantine" and world.log(world.team_a)[0]["from"] == longest

    def test_headers_without_end_are_not_read(self, world, monkeypatch):
        """There is a limit to how much of a message's headers is read. One
        that has more is dropped, and the team's log says so."""
        import config
        from mail import rewrite
        monkeypatch.setattr(config, "MAIL_BASE_DOMAIN", "breakside.test")
        monkeypatch.setattr(config, "MAIL_FORWARDS", "help=morgan.vale@example.test")
        assert rewrite.HEADERS_MAX == 100 * 1024
        line = "X-Note: " + "a" * 60
        most = rewrite.HEADERS_MAX // len(line + "\r\n")
        both = ["help@breakside.test", PARENTS]
        results = deliver(message("Nora <nora@example.test>", ", ".join(both), extra=[line] * most), both)
        assert [(r.action, r.reason) for r in results] == [("drop", "headers-too-long")] * 2
        assert world.sent() == [] and world.held(world.team_a) == []
        (row,) = world.log(world.team_a)
        assert (row["action"], row["reason"], row["from"]) == ("dropped", "headers-too-long", "nora@example.test")
        # just under the limit it is a message like any other
        fine = deliver(message("Nora <nora@example.test>", PARENTS, extra=[line] * (most - 5)), PARENTS)
        assert fine[0].action == "relay"

    @pytest.mark.parametrize("end", ["\r\n", "\n", "\r"])
    def test_only_the_headers_count_not_what_follows_them(self, end):
        from mail import rewrite
        head = end.join(["From: Nora <nora@example.test>", "Subject: Practice"])
        body = "x" * (2 * rewrite.HEADERS_MAX)                        # one line, and no empty one after it
        assert not rewrite.headers_too_long((head + end + end + body).encode())
        assert rewrite.headers_too_long((head + end + body).encode())
        assert not rewrite.headers_too_long((head + end).encode())

    def test_a_held_message_from_before_the_limit_stays_held(self, world):
        from mail import relay, rewrite
        from storage import mail_storage as ms
        raw = message("Tara <tara@example.test>", PARENTS, extra=["X-Note: " + "a" * 60] * 2000)
        assert rewrite.headers_too_long(raw)
        item = ms.add_mail_quarantine(world.team_a, {"list": "parents-teama", "kind": "parents", "reason": "x"}, raw)
        with pytest.raises(relay.ReleaseRefused, match="more header lines"):
            relay.release_quarantine(world.team_a, item["id"])
        assert world.sent() == [] and len(world.held(world.team_a)) == 1

    @pytest.mark.parametrize("depth", [900, 3000])
    def test_comments_in_comments_in_the_from_line(self, world, depth):
        """Deeper than can be followed: the message has no sender anybody
        could be taken for, and waits for a coach."""
        deep = "(" * depth + ")" * depth + " nora@example.test"
        (result,) = deliver(message(deep, PARENTS), PARENTS)
        assert (result.action, result.reason) == ("quarantine", "unknown-sender")

    @pytest.mark.parametrize("value", ["(" * 3000 + ")" * 3000, '"' * 3001, "\u00eb<" * 1200],
                             ids=["comments in comments", "quotes", "letters outside ASCII"])
    def test_a_header_with_a_word_longer_than_a_line_is_left_out(self, world, value):
        """No mail server need take such a line. The message goes without."""
        raw = message("Nora <nora@example.test>", value, extra=("X-Note: kept",))
        (result,) = deliver(raw, PARENTS)
        assert result.action == "relay" and world.sent() == [PARENTS_OF_A]
        head = self.head(world.outbox.sent()[0])
        assert "\nX-Note: kept\n" in head and "\nTo:" not in f"\n{head}"
        assert "From: Nora via Parents Team A" in head.replace('"', "")
        assert max(len(line) for line in head.split("\n")) <= 998

    @pytest.mark.parametrize("value, reads", [
        ("=?utf-8?q?Nora=0D=0ABcc:_x@elsewhere.test?= \u00eb <nora@example.test>", "<nora@example.test>"),
        ('Zo\u00eb:Bcc:"Vale, Morgan"<x@elsewhere.test>\u00eb', "<x@elsewhere.test>"),
        ('nora,<nora@example.test>\u00eb"Vale, Morgan"x@elsewhere.test', "nora,<nora@example.test>"),
    ], ids=["a hidden line break", "a header's name in it", "quotes in the middle"])
    def test_a_header_with_letters_outside_ascii_goes_as_one_line(self, world, value, reads):
        """However the mail library would break it."""
        (result,) = deliver(message("Nora <nora@example.test>", PARENTS, extra=(f"Cc: {value}", "X-Note: kept")), PARENTS)
        assert result.action == "relay" and world.sent() == [PARENTS_OF_A]
        self.one_line_to_a_header(world)
        head = self.head(world.outbox.sent()[0])
        assert "X-Note: kept" in head and f"To: {PARENTS}" in head and "Subject: " in head
        (line,) = [x for x in head.replace("\n ", " ").split("\n") if x.startswith("Cc: ")]
        assert reads in line and line.isascii()

    def test_the_message_goes_out_as_it_came_below_its_headers(self, world):
        """Its parts and their headers, whatever they hold: nothing of it is
        taken apart to be relayed. Only the line ends are the server's own."""
        body = (b"A line for readers that know no parts.  \r\n--b\r\nContent-Type: text/plain;\r\n\tcharset=utf-8\r\n"
                b"X-Long: " + b"x" * 1500 + b"\r\nResent-From: =?utf-8?q?a=0D=0ABcc:_x@elsewhere.test?= \xc3\xab <n@x>\r\n"
                b"no header at all\r\n\r\nSee you at eight. \r\n.\r\nFrom here on: \xe9\xff\x00\r\n"
                b"--b\r\nContent-Type: application/octet-stream\r\nContent-Transfer-Encoding: base64\r\n\r\n"
                b"QUJD\r\n  REVG\r\n--b--\r\nand after it\r\n\r\n")
        head = "\r\n".join(["From: Nora <nora@example.test>", f"To: {PARENTS}", "Subject: Practice",
                             "Message-ID: <m1@example.test>", "MIME-Version: 1.0",
                             "Content-Type: multipart/mixed;", ' boundary="b"', "", ""]).encode()
        (result,) = deliver(head + body, PARENTS)
        assert result.action == "relay"
        out = world.outbox.sent()[0]["raw"]
        assert out.split(b"\n\n", 1)[1] == body.replace(b"\r\n", b"\n")
        assert b'\nContent-Type: multipart/mixed;\n boundary="b"\n' in out

    def test_the_ids_that_keep_a_thread_together_go_out_as_they_came(self, world):
        """Some are longer than a line is meant to be."""
        ids = [f"<{'CAJ' * 30}{n}+{'x' * n}@mail.example.test>" for n in range(12)]
        lines = [f"Message-ID: {ids[0]}", f"In-Reply-To: {ids[1]}", f"References: {ids[2]} {ids[3]}\n\t{ids[4]}\n {ids[5]}"]
        raw = message("Nora <nora@example.test>", PARENTS, message_id=ids[0],
                      extra=[line.replace("\n", "\r\n") for line in lines[1:]])
        deliver(raw, PARENTS)
        head = self.head(world.outbox.sent()[0])
        for line in lines:
            assert f"\n{line}\n" in head
        # all on one line, which is longer than any may be: it is broken between them
        raw = message("Nora <nora@example.test>", PARENTS, extra=("References: " + " ".join(ids),))
        deliver(raw, PARENTS)
        (line,) = [x for x in self.head(world.outbox.sent()[1]).replace("\n ", " ").split("\n") if x.startswith("Ref")]
        assert line.split() == ["References:", *ids]

    def test_the_addresses_a_mail_program_offers_for_the_list_are_in_one_piece(self, world):
        from storage import mail_storage as ms
        ms.update_mail_settings(world.team_a, slug="under15-spring-big-teama")
        to = f"parents-under15-spring-big-teama@{DOMAIN}"
        deliver(message("Nora <nora@example.test>", to), to)
        head = self.head(world.outbox.sent()[0])
        coaches = f"mailto:coaches-under15-spring-big-teama@{DOMAIN}"
        for line in (f"List-Post: <mailto:{to}>", f"List-Owner: <{coaches}>",
                     f"List-Unsubscribe: <{coaches}?subject=unsubscribe%20parents-under15-spring-big-teama>",
                     f"List-Help: <{coaches}?subject=help%20parents-under15-spring-big-teama>"):
            assert f"\n{line}\n" in head

    def test_a_word_longer_than_a_line_does_not_end_the_headers(self, world):
        """The mail library can leave an empty line beside one. The team's
        name was saved before names had a limit."""
        from storage import mail_storage as ms
        long = "x" * 90 + " A" + "x" * 90
        directory = ms.get_mail_directory(world.team_a)
        directory["displayName"] = long
        ms._save_directory(directory)
        (result,) = deliver(message(f"Nora {long} <nora@example.test>", PARENTS), PARENTS)
        assert result.action == "relay"
        hold_one(world, message_id="<m2@example.test>")
        relayed, notice = world.outbox.sent()
        for send in (relayed, notice):
            head = self.head(send)
            assert long in flat(head) and "\nSubject: " in head and "\nX-Breakside-List: " in head
        self.one_line_to_a_header(world)

    @pytest.mark.parametrize("value, goes_out", [
        ("a\n b", "X-Note: a\n b\n"),
        ("a\r\n\tb", "X-Note: a\n\tb\n"),
        ("a\n \n b\n", "X-Note: a\n b\n"),
        ("", "X-Note: \n"),
        ("a\nBcc: x@elsewhere.test", "X-Note: a Bcc: x@elsewhere.test\n"),
        ("a\rBcc: x@elsewhere.test", "X-Note: a Bcc: x@elsewhere.test\n"),
        ("a\x00b\x1bc", "X-Note: a b c\n"),
        ("Zo\u00eb", "X-Note: =?utf-8?b?Wm/Dqw==?=\n"),
        ("Zo\udcc3\udcab", "X-Note: =?utf-8?b?Wm/Dqw==?=\n"),
        ("a" * 990 + " b", "X-Note: " + "a" * 990 + "\n b\n"),
        ("a" * 997, "X-Note:\n " + "a" * 997 + "\n"),
        ("a" * 998, ""),
    ], ids=["as it should be", "with carriage returns", "a blank line", "nothing", "a header of its own",
            "a carriage return alone", "control characters", "a letter outside ASCII", "the same as bytes",
            "a line as long as may be, and a word", "a word as long as a line may be", "one that is longer"])
    def test_a_header_goes_out_as_it_came_if_it_can(self, value, goes_out):
        from mail import rewrite
        assert rewrite._as_it_came("X-Note", value) == goes_out.encode()

    @pytest.mark.parametrize("raw", [
        b"", b"\r\n", b"\r\nbody", b"no header\r\n\r\nbody", b"From: a\r\nTo: b\r\n\r\nbody\r\n", b"From: a\nTo: b\n\nbody\n",
        b"From: a\rTo: b\r\rbody\r", b"From: a\r\n\r\n\r\nbody", b"From: a", b"From: a\r\n", b"From: a\r\n\r\n",
        b"From: a\r\nno header\r\nTo: b\r\n\r\nbody", b"From: a\r\nTo : b\r\n\r\nbody", b" x\r\nFrom: a\r\n\r\nbody",
        b"From: a\r\n b\r\n \r\n\tc\r\n\r\nbody", b"From: a\r\n: b\r\nTo: c\r\n\r\nbody", b"From: a\x0bb\r\n\r\nbody",
        b"From x@example.test Tue Sep  1\r\nFrom: a\r\n\r\nbody", b"From: a\r\nFrom here on\r\n\r\nbody",
        b"From: a\r\nFrom here on", b"From: a\r\nFrom here on\r\nTo: b\r\n\r\nbody", b"From: a\r\n\r\nFrom here on",
        b"From: \xeb\r\nTo: \xc3\xab\r\n\r\n\xeb\xff\x00",
    ], ids=ascii)
    def test_headers_and_body_are_divided_where_the_mail_library_divides_them(self, raw):
        """The headers that are read, and the body that goes out as it came."""
        from email import policy
        from email.parser import BytesParser
        from mail import rewrite
        whole = BytesParser(policy=policy.default).parsebytes(raw, headersonly=True)
        head, body = rewrite._head_and_body(raw)
        assert list(rewrite.parse_message(raw).raw_items()) == list(whole.raw_items())
        assert body.split() == whole.get_payload(decode=True).split()
        assert raw in [head + end + body for end in (b"", b"\r\n", b"\n", b"\r")]

    @pytest.mark.parametrize("name, address, written", [
        ("Nora", "nora@example.test", "Nora <nora@example.test>"),
        ("Morgan Vale", "m.vale+a=b@mail.example.test", "Morgan Vale <m.vale+a=b@mail.example.test>"),
        ("", "nora@example.test", "nora@example.test"),
        ("Vale, Nora", "nora@example.test", '"Vale, Nora" <nora@example.test>'),
        ("M. Vale", "nora@example.test", '"M. Vale" <nora@example.test>'),
        ('Nora "N" \\', "nora@example.test", '"Nora \\"N\\" \\\\" <nora@example.test>'),
        ("Nora\r\nBcc: x@elsewhere.test", "nora@example.test", '"Nora Bcc: x@elsewhere.test" <nora@example.test>'),
        ("Zo\u00eb", "zoe@example.test", "=?utf-8?b?Wm/Dqw==?= <zoe@example.test>"),
        ("=?utf-8?q?Nora?=", "nora@example.test", "=?utf-8?b?PT91dGYtOD9xP05vcmE/PQ==?= <nora@example.test>"),
        ("Nora", "nora", ""), ("Nora", "@example.test", ""), ("Nora", "nora@", ""), ("Nora", "", ""),
        ("Nora", "nora@@example.test", ""), ("Nora", "nora vale@example.test", ""), ("Nora", "a@b, c@d", ""),
        ("Nora", "zo\u00eb@example.test", ""), ("Nora", '"nora"@example.test', ""), ("Nora", "nora@example.test>", ""),
        ("Nora", "nora@example.test\nBcc: x@elsewhere.test", ""),
        ("Nora", "n" * 241 + "@example.test", "Nora <" + "n" * 241 + "@example.test>"),
        ("Nora", "n" * 242 + "@example.test", ""),
        ("\\" * 450, "nora@example.test", '"' + "\\" * 900 + '" <nora@example.test>'),
        ("\\" * 451, "nora@example.test", " ".join(["=?utf-8?b?" + "XFxc" * 13 + "?="] * 11 + ["=?utf-8?b?" + "XFxc" * 7 + "XA==?="])
         + " <nora@example.test>"),
    ], ids=lambda value: ascii(value)[:30])
    def test_how_a_name_and_an_address_are_written(self, name, address, written):
        from mail import rewrite
        assert rewrite._mailbox(name, address) == written

    @pytest.mark.parametrize("text", [
        "Zo\u00eb", "\u00eb" * 200, "\U0001f94f" * 50, "Practice moves to Zo\u00eb's field, " * 20, "a" * 60 + "\u00eb" * 60,
        "\u6469" * 13 + "a" + "\u6469" * 13, " \u00eb ", "x" * 451,
    ], ids=ascii)
    def test_how_text_outside_ascii_is_written(self, text):
        """In words short enough for a line, none of which ends inside a
        character, and which make the text again."""
        from mail import rewrite
        words = rewrite._encoded_words(text).split(" ")
        read = [base64.b64decode(re.fullmatch(r"=\?utf-8\?b\?([A-Za-z0-9+/=]+)\?=", word)[1]).decode() for word in words]
        assert "".join(read) == text and max(map(len, words)) <= 64
        assert " " not in text.strip() or all(part.endswith(" ") for part in read[:-1])

    @pytest.mark.parametrize("line, addresses", [
        ("Zo\u00eb <zoe@example.test>, Nora <nora@example.test>", [("Zo\u00eb", "zoe@example.test"), ("Nora", "nora@example.test")]),
        ('"V\u00e2le, Morgan" <morgan@example.test>', [("V\u00e2le, Morgan", "morgan@example.test")]),
        ('"Zo\u00eb \\"Z\\"" <zoe@example.test>', [('Zo\u00eb "Z"', "zoe@example.test")]),
        ("Zo\u00eb V\u00e2le <zoe@example.test>, wes@example.test", [("Zo\u00eb V\u00e2le", "zoe@example.test"), ("", "wes@example.test")]),
        ("Wes Vale <wes@example.test>, Zo\u00eb\r\n <zoe@example.test>", [("Wes Vale", "wes@example.test"), ("Zo\u00eb", "zoe@example.test")]),
    ])
    def test_names_written_as_they_are_beside_the_addresses_of_others(self, world, line, addresses):
        """In a header that is passed on: the names become encoded words,
        and every address stays what it was."""
        from email import message_from_bytes, policy
        deliver(message("Nora <nora@example.test>", PARENTS, extra=(f"Cc: {line}",)), PARENTS)
        raw = world.outbox.sent()[0]["raw"]
        assert raw.split(b"\n\n")[0].isascii()
        cc = message_from_bytes(raw, policy=policy.default)["Cc"].addresses
        assert [(a.display_name, a.addr_spec) for a in cc] == addresses

    @pytest.mark.parametrize("parameter, reads", [
        ('filename="\u00dcbung am Samstag.pdf"', "\u00dcbung am Samstag.pdf"),
        ("filename = \u00dcbung.pdf ; size=12", "\u00dcbung.pdf"),
        ('filename="\u00dcbung \\"eins\\"; zwei.pdf"', '\u00dcbung "eins"; zwei.pdf'),
        ('filename="\u00dcbung.pdf', "\u00dcbung.pdf"),
        ("filename*=UTF-8''\u00dcbung%20eins.pdf", "\u00dcbung eins.pdf"),
        ("filename=\"\u00dcbung.pdf\"; filename*=UTF-8''%C3%9Cbung.pdf", "\u00dcbung.pdf"),
        ("filename*=UTF-8''%C3%9Cbung.pdf; FILENAME=\"\u00dcbung.pdf\"", "\u00dcbung.pdf"),
        ('filename="' + "\u6469" * 85 + '.pdf"', "\u6469" * 85 + ".pdf"),
        ('note="' + "x" * 1200 + '"; filename="a\r\n b.pdf"', "a b.pdf"),
        ('filename="\u00dcbung \u202efdp.exe"', "\u00dcbung fdp.exe"),
        ('filename="' + "\u6469" * 400 + '"', None),
    ], ids=["in quotes", "without", "with quotes in it", "with one of its quotes", "half in the form for it", "in both forms",
            "in both, the other first", "a long one",
            "beside a parameter longer than a line", "with a mark that turns the text", "itself longer than a line"])
    def test_what_a_file_is_called(self, world, parameter, reads):
        """A message that is one file and nothing else. Its name goes out in
        the form that mail has for letters outside ASCII, in the header it
        came in; and what kind of file it is goes out whatever its name."""
        from email import message_from_bytes, policy
        raw = message("Nora <nora@example.test>", PARENTS, extra=(f"Content-Disposition: attachment; {parameter}",))
        raw = raw.replace(b"text/plain; charset=utf-8", f"application/pdf; {re.sub('(?i)filename', 'name', parameter)}".encode())
        deliver(raw, PARENTS)
        head = world.outbox.sent()[0]["raw"].split(b"\n\n")[0]
        assert head.isascii() and max(map(len, head.split(b"\n"))) <= 998
        assert len(re.findall(rb"(?i)filename", head)) == (reads is not None)
        out = message_from_bytes(world.outbox.sent()[0]["raw"], policy=policy.default)
        assert (out.get_content_type(), out.is_attachment()) == ("application/pdf", True)
        assert (out.get_filename(), out["Content-Type"].params.get("name")) == (reads, reads)

    @pytest.mark.parametrize("before", ['name="\u00dcbung"; ', "x=" + "y" * 1200 + "; ", "x=" + "y" * 995 + "; ", "\x0b", '\r\n\tname="\u00dcbung"; '],
                             ids=["a name", "a word longer than a line", "one longer by a letter", "a control character", "a tab and a name"])
    def test_the_parts_of_a_message_stay_apart(self, world, before):
        """Whatever else its Content-Type says."""
        from email import message_from_bytes, policy
        body = "--a  b\r\nContent-Type: text/plain\r\n\r\nSee you.\r\n--a  b\r\nContent-Type: image/png\r\n\r\nx\r\n--a  b--"
        raw = message("Nora <nora@example.test>", PARENTS, body=body)
        deliver(raw.replace(b"text/plain; charset=utf-8", f'multipart/mixed; {before}boundary="a  b"'.encode()), PARENTS)
        out = message_from_bytes(world.outbox.sent()[0]["raw"], policy=policy.default)
        assert [part.get_content_type() for part in out.iter_parts()] == ["text/plain", "image/png"]

    def test_what_a_message_has_once_goes_out_once(self, world):
        """The first, which is the one that was read; To and Cc with the
        addresses of all of them. What a message can have several times goes
        out each time."""
        from mail import rewrite
        once = ("Date", "To", "Cc", "Message-ID", "In-Reply-To", "References", "MIME-Version", "Content-Type",
                "Content-Transfer-Encoding", "Content-Disposition", "Content-ID", "Content-Description")
        assert {name.lower() for name in once} == rewrite._ONCE
        lines = [f"{name}: {n}" for n in ("first", "second") for name in (*once, "Received", "X-Note")]
        raw = "\r\n".join(["From: Nora <nora@example.test>", *lines, "", "See you.", ""]).encode()
        deliver(raw.replace(b"Date: second", b"DATE: second").replace(b"To: second", b"TO: second"), PARENTS)
        head = self.head(world.outbox.sent()[0]).replace("\n ", " ").split("\n")
        assert [line for line in head if line.endswith((": first", " second"))] == [
            *(f"{line}, second" if line[:2] in ("To", "Cc") else line for line in lines[:len(once) + 2]),
            "Received: second", "X-Note: second"]

    @pytest.mark.parametrize("given, out", [
        (["a@x.test"], "Cc: a@x.test"), ([" a@x.test,\r\n\tb@x.test"], "Cc: a@x.test,\n\tb@x.test"),
        (["a@x.test", "", "Dana <b@x.test>"], "Cc: a@x.test,\n Dana <b@x.test>"),
        (["Zo\u00eb <a@x.test>", "b@x.test"], "Cc: =?utf-8?b?Wm/Dqw==?= <a@x.test>, b@x.test"),
    ], ids=["one", "one on two lines", "three, one of them empty", "one that cannot go as it came"])
    def test_the_addresses_of_several_headers(self, world, given, out):
        deliver(message("Nora <nora@example.test>", PARENTS, extra=[f"Cc: {value}" for value in given]), PARENTS)
        head = self.head(world.outbox.sent()[0])
        assert f"\n{out}\n" in head and head.lower().count("\ncc:") == 1

    def test_a_line_of_blanks_among_the_headers_does_not_go_out(self, world):
        """Some readers take it for the end of the headers."""
        from mail import relay
        extra = ("X-Note: one", " ", "\t two", "  \t", "X-More: three")
        relay.release_quarantine(world.team_a, hold_one(world, extra=extra))
        head = world.outbox.sent()[-1]["raw"].decode().split("\n\n")[0]
        assert "X-Note: one\n\t two\nX-More: three\n" in head
        assert all(line.strip() for line in head.split("\n"))

    @pytest.mark.parametrize("from_, reply_to", [
        ("Tara <.tara@example.test>", None),
        ("Tara <tara@example..test>", None),
        ("Tara Vale <tara@example.test>", "Tara Vale"),
        # a name that is an encoded word once it has been decoded
        ("=?utf-8?b?PT91dGYtOD9xP1RhcmE9MEQ9MEFCY2M9M0E/PQ==?= <tara@example.test>", "tara@example.test"),
    ], ids=["no mailbox", "no domain", "an address", "a name that cannot be written"])
    def test_an_author_no_reply_can_reach_is_left_out_of_the_reply_address(self, world, from_, reply_to):
        """A coach delivers the message all the same; replies go to the list."""
        from mail import relay
        relay.release_quarantine(world.team_a, hold_one(world, from_=from_))
        assert world.sent()[-1] == PARENTS_OF_A
        self.one_line_to_a_header(world)
        (line,) = [x for x in flat(self.head(world.outbox.sent()[-1]).replace("\n", " \n")).split(" List-Id:")[0]
                   .split(" Reply-To: ")[1:]]
        assert PARENTS in line and ("tara" in line.split("Subject:")[0].lower()) is bool(reply_to)
        assert reply_to is None or reply_to in line

    @pytest.mark.parametrize("from_, reply_to", [
        ("Nora <nora@example.test>", "Nora <nora@example.test>"),
        ("Tara <tara..vale@example.test>", f"Coaches Team A <coaches-teama@{DOMAIN}>"),
        ("Zo\u00eb <zo\u00eb@example.test>", f"Coaches Team A <coaches-teama@{DOMAIN}>"),
    ])
    def test_an_answer_meant_for_one_person_does_not_go_to_the_list(self, world, from_, reply_to):
        """On a list whose answers go to the author: where the author's
        address is none that can be written, they go to the coaches. Without
        a Reply-To, mail programs answer to the list."""
        from mail import relay
        from storage import mail_storage as ms
        ms.update_mail_list(world.team_a, "parents", {"replyTo": "author"})
        (result,) = deliver(message(from_, PARENTS), PARENTS)
        if result.action == "quarantine":
            relay.release_quarantine(world.team_a, result.quarantine_id)
        assert world.sent()[-1] == PARENTS_OF_A
        assert f"\nReply-To: {reply_to}\n" in self.head(world.outbox.sent()[-1]).replace("\n ", " ")

    @pytest.fixture
    def forwarded(self, world, monkeypatch):
        """A message to ``help@``, where replies go to its author: what goes out."""
        import config
        monkeypatch.setattr(config, "MAIL_BASE_DOMAIN", "breakside.test")
        monkeypatch.setattr(config, "MAIL_FORWARDS", "help=morgan.vale@example.test")

        def forwarded(from_, *extra):
            to = "help@breakside.test"
            (result,) = deliver(message(from_, to, extra=extra), to)
            assert result.action == "relay" and world.sent()[-1] == ["morgan.vale@example.test"]
            return self.head(world.outbox.sent()[-1])

        return forwarded

    @pytest.mark.parametrize("value", ['"', "friends:\\ ;friends:.a@example.test", "(" * 3000,
                                       "Tara <tara@elsewhere.test>, " + "x" * 2000])
    def test_a_reply_address_of_its_own_that_cannot_be_written(self, forwarded, value):
        """Replies then go to the address in the From line."""
        assert "\nReply-To: Tara <tara@example.test>\n" in forwarded("Tara <tara@example.test>", f"Reply-To: {value}")

    def test_a_forward_has_no_coaches_to_answer_to(self, forwarded):
        assert "\nReply-To:" not in forwarded("Tara <tara..vale@example.test>")

    def test_a_reply_address_of_its_own_that_can(self, forwarded):
        head = forwarded("Tara <tara@example.test>", 'Reply-To: "Vale, Morgan" <morgan@example.test>, wes@example.test')
        assert '\nReply-To: "Vale, Morgan" <morgan@example.test>, wes@example.test\n' in head

    def test_a_name_that_looks_like_an_encoded_word_reads_as_what_it_is(self, forwarded):
        """It is one once it has been decoded. Written as it reads, it would
        be decoded a second time."""
        from email import message_from_string, policy
        head = forwarded("=?utf-8?b?PT91dGYtOD9xP1RhcmE9MEQ9MEFCY2M9M0E/PQ==?= <tara@example.test>")
        (reply_to,) = message_from_string(head + "\n\n", policy=policy.default)["Reply-To"].addresses
        assert (reply_to.display_name, reply_to.addr_spec) == ("=?utf-8?q?Tara=0D=0ABcc=3A?=", "tara@example.test")

    NAMES = ["Zo\u00eb V\u00e2le", "Vale, Zo\u00eb", "Zo\u00eb (\u00e9quipe A)", "\u00dcnal \u015ea\u011flar",
             "\u041c\u043e\u0440\u0433\u0430\u043d \u0412\u0435\u0439\u043b",
             "\u30e2\u30fc\u30ac\u30f3\u30fb\u30f4\u30a7\u30a4\u30eb", "\u6469\u6839\u00b7\u7ef4\u5c14",
             "\u0645\u0648\u0631\u063a\u0627\u0646 \u0641\u064a\u0644", "\u05de\u05d5\u05e8\u05d2\u05df \u05d5\u05d9\u05d9\u05dc",
             "Morgan \U0001f94f Vale", 'Morgan "Mo" Vale', "Morgan \\ Vale", "M. Vale", "\\" * 200]

    @pytest.mark.parametrize("name", NAMES, ids=[ascii(name)[1:-1][:40] for name in NAMES])
    @pytest.mark.parametrize("written", [
        lambda name: f"=?utf-8?b?{base64.b64encode(name.encode()).decode()}?=",
        lambda name: "=?utf-8?q?" + "".join(f"={byte:02X}" for byte in name.encode()) + "?=",
        lambda name: '"' + re.sub(r'(["\\])', r"\\\1", name) + '"',
    ], ids=["base64", "quoted-printable", "as it is"])
    def test_names_in_any_language(self, world, forwarded, name, written):
        """The author's name is read, and goes out in the From line, in
        Reply-To and in the notice of a held message, beside the one address
        that belongs there. (Python's reader leaves the blanks between
        encoded words in, so names are compared without regard to those.)"""
        from email import message_from_bytes, message_from_string, policy
        reads = message_from_string(forwarded(f"{written(name)} <tara@example.test>") + "\n\n", policy=policy.default)
        for header, shown, address in (("From", f"{name} via Breakside Help", "help@breakside.test"),
                                       ("Reply-To", name, "tara@example.test")):
            (found,) = reads[header].addresses
            assert (flat(found.display_name), found.addr_spec) == (shown, address)
        hold_one(world, from_=f"{written(name)} <tara@example.test>")
        assert world.log(world.team_a)[0]["fromName"] == world.held(world.team_a)[0]["fromName"] == name
        notice = message_from_bytes(world.outbox.sent()[-1]["raw"], policy=policy.default).get_content()
        assert "".join(f"From: {name} <tara@example.test>".split()) in "".join(notice.split())

    @pytest.mark.parametrize("message_id", [f"<{'m.' * 600}@example.test>", "=?utf-8?q?mm?= " * 100, "", " \t "],
                             ids=["one word", "words", "nothing", "blanks"])
    def test_a_message_id_that_is_none_or_longer_than_a_line_is_replaced(self, world, message_id):
        deliver(message("Nora <nora@example.test>", PARENTS, message_id=message_id), PARENTS)
        (line,) = [x for x in self.head(world.outbox.sent()[0]).splitlines() if x.lower().startswith("message-id:")]
        assert len(line) < 200 and "m.m." not in line and "?mm" not in line and line.endswith(f"@{DOMAIN}>")

    @pytest.mark.parametrize("header", ["Cc", "X-Original-To"])
    def test_addresses_that_cannot_be_read_name_no_list(self, header):
        """The one the mail library reads as addresses, the other as text."""
        from mail import relay, rewrite
        deep = rewrite.parse_message(message("Nora <nora@example.test>", PARENTS, extra=(f"{header}: {'(' * 3000}",)))
        found = relay.target_addresses(deep, None)
        assert found in ([], [("parents-teama", DOMAIN)])

    def test_a_subject_of_one_word_longer_than_a_line(self, world):
        from email import message_from_bytes, policy
        deliver(message("Nora <nora@example.test>", PARENTS, subject="x" * 1500), PARENTS)
        out = message_from_bytes(world.outbox.sent()[0]["raw"], policy=policy.default)
        assert flat(out["Subject"]) == "[Team A Parents] " + "x" * 1500

    @pytest.mark.parametrize("reply_to", ["author", "list", "coaches"])
    def test_a_header_that_the_relay_sets_is_there_once(self, world, reply_to):
        """Whatever the message brought of it, in whatever spelling."""
        from mail import rewrite
        names = [*rewrite.STRIP_HEADERS, "Reply-To", "From", "Subject"]
        own = [f"{name.upper()}: tara@elsewhere.test" for name in names if name not in ("From", "Subject")]
        raw = message("Nora <nora@example.test>", PARENTS, extra=own).replace(b"Subject:", b"SUBJECT:").replace(b"From:", b"FROM:")
        out = rewrite.rewrite_message(raw, list_address=PARENTS, list_display="Parents Team A", subject_tag="[Team A]",
                                      reply_to_mode=reply_to, coaches_address=f"coaches-teama@{DOMAIN}")
        lines = [line for line in out.split(b"\n\n")[0].decode().split("\n") if line[:1] not in (" ", "\t")]
        there = [line.split(":")[0].lower() for line in lines]
        assert [name for name in {n.lower() for n in names} if there.count(name) > 1] == []
        assert {"from", "subject", "reply-to", "sender", "x-original-from", "list-id", "precedence"} <= set(there)
        assert ["tara@elsewhere.test" in line for line in lines].count(True) == (reply_to == "author")     # where replies go

    def test_a_notice_can_be_made_of_any_text(self):
        """Also of halves of characters, which can be written into nothing."""
        from email import message_from_bytes, policy
        from mail import rewrite
        given = {"from_display": "Zo\udcc3\udcab", "subject": "[Held] \ud800?", "body": "Zo\udcc3\udcab: \udcff\n"}
        raw = rewrite.build_notice(from_address=PARENTS, to_address=PARENTS, list_local="coaches-teama", **given)
        out = message_from_bytes(raw, policy=policy.default)
        assert out["From"].addresses[0].display_name == "Zo\u00eb" and out["Subject"] == "[Held] \ufffd?"
        assert out.get_content() == "Zo\u00eb: \ufffd\n"

    def test_a_header_given_twice_is_read_as_the_first(self):
        from mail import rewrite
        raw = message("Nora <nora@example.test>", PARENTS, extra=("X-Note: first", "X-Note: second"))
        assert rewrite.header_map(rewrite.parse_message(raw))["x-note"] == "first"

    @staticmethod
    def odd(header, value):
        lines = {"From": "Nora <nora@example.test>", "Subject": "Practice on Saturday"}
        lines[header] = value
        return "\r\n".join([*(f"{k}: {v}" for k, v in lines.items()), f"To: {PARENTS}",
                             "Message-ID: <odd@example.test>", "Date: Tue, 1 Sep 2026 10:00:00 -0400",
                             "Content-Type: text/plain; charset=utf-8", "", "See you at eight.", ""]).encode()

    def one_line_to_a_header(self, world):
        """Nothing that was sent has a header the hidden line would have
        made, or a line that is no header at all."""
        for send in world.outbox.sent():
            starts = [line for line in self.head(send).split("\n") if line[:1] not in (" ", "\t")]
            assert all(re.match(r"[!-9;-~]+:", line) for line in starts)
            assert "bcc" not in [line.split(":", 1)[0].lower() for line in starts]
            assert "x@elsewhere.test" not in send["recipients"]


# =============================================================================
# Text that is not what it says it is
# =============================================================================

class TestTextThatCannotBeDecoded:
    """A name in one encoding that says it is another, letters written as
    bare bytes, half of a character. What can be read is read, the rest
    shows as \ufffd, and nothing that is shown or stored fails for it."""

    # As it stands in the From line, and as it reads.
    NAMES = {
        "another encoding than it says": (b"=?utf-8?Q?Zo=EB?=", "Zo\ufffd"),
        "bytes of one encoding": (b"Zo\xeb", "Zo\ufffd"),
        "bytes of the usual one": (b"Zo\xc3\xab", "Zo\u00eb"),
        "a character cut in two": (b"=?utf-8?B?" + base64.b64encode(b"Zo\xc3") + b"?=", "Zo\ufffd"),
        "a character cut in two between words": (b"=?utf-8?Q?Zo=C3?= =?utf-8?Q?=AB?=", None),
        "half a character, written out": (b"=?utf-7?Q?Zo_+2AA-?=", None),
        "an encoding nobody knows": (b"=?x-none?Q?Zo=EB?=", None),
    }
    # The body, with the encoding it says it is in.
    BODIES = {
        "utf-7": b"Half of one: +2AA- and on",
        "utf-8": b"Half of one: \xf0\x9f and on",
        "us-ascii": b"Half of one: \xeb and on",
        "x-none": b"Half of one: \xeb and on",
        "utf-16": b"Half of one",
    }

    def raw(self, name, address, body=b"See you at eight.", charset="utf-8", number=1):
        raw = message("@@ <" + address + ">", PARENTS, subject="Subject @@", body="BODY",
                      message_id=f"<m{number}@example.test>")
        return raw.replace(b"@@", name).replace(b"BODY", body).replace(b"charset=utf-8", f"charset={charset}".encode())

    def look(self, world, client):
        """Everything a coach's app asks for, as it would show it."""
        act_as(COACH_A)
        base = f"/api/teams/{world.team_a}/mail"
        answers = [client.get(f"{base}/{what}") for what in ("quarantine", "log")]
        answers += [client.get(f"{base}/quarantine/{item['id']}") for item in answers[0].json()["items"]]
        assert [r.status_code for r in answers] == [200] * len(answers)
        answers = [r.json() for r in answers]
        assert json.dumps(answers, ensure_ascii=False).encode()          # which half a character would stop
        return answers

    @pytest.mark.parametrize("name, reads", NAMES.values(), ids=list(NAMES))
    def test_a_name(self, world, client, name, reads):
        """A stranger with it is held and the coaches are told; a parent
        with it is relayed; and both are there to be looked at."""
        (held,) = deliver(self.raw(name, "tara@example.test"), PARENTS)
        (sent,) = deliver(self.raw(name, "nora@example.test", number=2), PARENTS)
        assert (held.action, sent.action) == ("quarantine", "relay")
        assert world.sent() == [["coach.a@example.test"], PARENTS_OF_A]
        for send in world.outbox.sent():
            head, _, _ = send["raw"].partition(b"\n\n")
            assert head.isascii() and send["raw"].decode()            # and the rest is text like any other
        quarantine, log, item = self.look(world, client)
        assert [row["action"] for row in log["entries"]] == ["relayed", "quarantined"]
        for entry in (*log["entries"], *quarantine["items"], item):
            assert entry["fromName"].startswith("Zo") or "Zo" in entry["fromName"]
            assert reads is None or (entry["fromName"], entry["subject"]) == (reads, f"Subject {reads}")

    @pytest.mark.parametrize("charset, body", BODIES.items(), ids=list(BODIES))
    def test_a_body(self, world, client, charset, body):
        (held,) = deliver(self.raw(b"Tara", "tara@example.test", body=body, charset=charset), PARENTS)
        assert held.action == "quarantine"
        notice = world.outbox.sent()[0]["raw"].decode()
        _quarantine, _log, item = self.look(world, client)
        known = charset not in ("x-none", "utf-16")
        assert ("Half of one" in notice) is ("Half of one" in item["preview"]) is known
        assert known or "It has no readable text" in notice or charset == "utf-16"

    def test_the_character_set_in_pieces(self, world):
        """As some programs give a parameter that is long or not in ASCII."""
        raw = self.raw(b"Tara", "tara@example.test", body=b"Can Zo\xeb come?")
        raw = raw.replace(b"text/plain; charset=utf-8", b"text/plain;\r\n charset*0*=us-ascii'en'iso-8;\r\n charset*1=859-1")
        deliver(raw, PARENTS)
        assert "Can Zo\u00eb come?" in world.outbox.sent()[0]["raw"].decode()

    def test_lines_stored_before_this_are_mended_as_they_are_read(self, world, client):
        """The log, the held messages, the record of deliveries and the
        directory itself can each have half a character in them."""
        from storage import mail_storage as ms
        (sent,) = deliver(self.raw(b"Nora", "nora@example.test"), PARENTS)
        (held,) = deliver(self.raw(b"Tara", "tara@example.test", number=2), PARENTS)
        folder = world.tmp / "mail" / world.team_a
        half = "Zo\\ud800 \\udcc3\\udcab \\ud83e\\udd4f"            # as JSON has them; the last two are one character
        changed = 0
        for path in (*folder.rglob("*.json"), *folder.rglob("*.jsonl")):
            text = path.read_text()
            new = re.sub(r'("(?:fromName|subject|name|displayName|detail)": ?")', rf"\g<1>{half} ".replace("\\u", "\\\\u"), text)
            changed += new != text
            path.write_text(new)
        assert changed >= 3 and "\\ud800" in (folder / "quarantine" / f"{held.quarantine_id}.json").read_text()
        quarantine, log, _item = self.look(world, client)
        for entry in (*quarantine["items"], *log["entries"]):
            assert entry["fromName"].startswith("Zo\ufffd \u00eb \U0001f94f ")
        r = client.get(f"/api/teams/{world.team_a}/mail")
        assert r.status_code == 200 and "Zo\ufffd \u00eb \U0001f94f Nora" in r.text
        assert client.get(f"/api/teams/{world.team_a}/mail/log/{sent.log_id}/delivery").status_code == 200
        assert client.post(release_url(world, held.quarantine_id), json={}).status_code == 200

    def test_what_a_coach_types_is_stored_as_text(self, world, client):
        act_as(COACH_A)
        r = client.post(f"/api/teams/{world.team_a}/mail/contacts", content=(
            '{"kind": "manager", "name": "Tara \\ud800", "email": "tara@example.test", "notes": "Zo\\ud800"}'),
            headers={"Content-Type": "application/json"})
        assert r.status_code == 200, r.text
        assert (r.json()["contact"]["name"], r.json()["contact"]["notes"]) == ("Tara \ufffd", "Zo\ufffd")
        assert client.get(f"/api/teams/{world.team_a}/mail").status_code == 200


# =============================================================================
# What a message costs
# =============================================================================

def _nested(depth):
    """A part in a part in a part."""
    opened = "".join(f"--b{n}\r\nContent-Type: multipart/mixed; boundary=b{n + 1}\r\n\r\n" for n in range(depth))
    return "Content-Type: multipart/mixed; boundary=b0", opened + "x\r\n" * 20000


class TestWhatAMessageCosts:
    """One program handles all teams' mail, one message at a time. What it
    does for one stays in proportion to the size of the message, whatever is
    in it."""

    @pytest.mark.parametrize("header", [
        "Content-Type: text/plain" + ";" * 90000,
        "Content-Type: text/plain; " + "a=b; " * 18000,
        "Content-Disposition: attachment" + "; filename*0*=x" * 6000,
        "Cc: " + "\u00eb" * 45000,
        "Cc: " + "\u00eb \u00eb " * 15000,
        "Cc: " + ", ".join(["Zo\u00eb <zoe@example.test>"] * 3000),
        "To: " + '"' * 90000,
        "Reply-To: " + "(" * 45000 + ")" * 45000,
        "Reply-To: " + "<" * 90000,
        "References: " + "<a@example.test> " * 5000,
        "X-Note: " + "a " * 45000,
        "X-Note: " + "=?utf-8?q?a?= " * 6000,
        "\r\n".join(["Received: from a by b; Tue, 1 Sep 2026 10:00:00 -0400"] * 1600),
        "DKIM-Signature: " + "d=;" * 30000,
    ], ids=lambda header: header[:28].strip())
    def test_a_header_as_long_as_all_of_them_may_be(self, world, header):
        start = time.perf_counter()
        for address in ("nora@example.test", "tara@example.test"):        # relayed, and held with a notice
            (result,) = deliver(message(f"X <{address}>", PARENTS, extra=(header,), message_id=f"<{address}>"), PARENTS)
            assert result.reason in (None, "unknown-sender")
        assert time.perf_counter() - start < 3
        assert world.sent() == [PARENTS_OF_A, ["coach.a@example.test"]]

    @pytest.mark.parametrize("value", ['"' * 90000, "\u00eb" * 45000, "(" * 90000, "=?utf-8?q?a?= " * 6000, "a, " * 30000],
                             ids=["quotes", "letters outside ASCII", "comments", "encoded words", "commas"])
    @pytest.mark.parametrize("header", ["From", "Subject", "Message-ID"])
    def test_one_of_those_that_are_read(self, world, header, value):
        """Whatever becomes of it: what is stored and sent of it is short."""
        lines = {"From": "Nora <nora@example.test>", "Subject": "Practice", "Message-ID": "<m1@example.test>", header: value}
        raw = "\r\n".join([*(f"{k}: {v}" for k, v in lines.items()), f"To: {PARENTS}", "", "See you.", ""]).encode()
        start = time.perf_counter()
        deliver(raw, PARENTS)
        assert time.perf_counter() - start < 3
        assert len(json.dumps(world.log(world.team_a)[0])) < 5000
        assert all(len(send["raw"]) < 25000 for send in world.outbox.sent())

    @pytest.mark.parametrize("header, body", [
        ("Content-Type: text/html", "<" * 3_000_000),
        ("Content-Type: text/html", "<style>" * 400_000),
        ("Content-Type: text/html", "<script>x</" * 300_000),
        ("Content-Type: text/html", "&" * 3_000_000),
        ("Content-Type: text/plain; charset=punycode", "a" * 3_000_000),
        ("Content-Type: text/plain; charset=idna", "a" * 3_000_000),
        ("Content-Type: text/plain", "\r\n" * 1_500_000),
        ("Content-Type: text/plain", "On a " * 600_000),
        ("Content-Type: multipart/mixed; boundary=b", "--b\r\n\r\n" * 300_000),
        ("Content-Type: multipart/mixed; boundary=b", "--b\r\nX: " + "y" * 3_000_000),
        ("Content-Type: multipart/mixed; boundary=b", ("--b\r\nContent-Type: text/plain" + ";" * 1900 + "\r\n\r\nx\r\n") * 1500),
        ("Content-Type: multipart/mixed; boundary=b", "--b\r\nContent-Type: image/x\r\n" * 100_000),
        ("Content-Type: multipart/mixed; boundary=b", "--b\r\nContent-Type: image/x\r\n\r\n" * 100_000),
        ("Content-Type: message/rfc822", "Content-Type: message/rfc822\r\n\r\n" * 90_000),
        ("Content-Type: multipart/mixed; boundary=b", "--" + "-" * 3_000_000),
        _nested(2000),
    ], ids=["open brackets", "style sheets", "scripts", "ampersands", "host names", "host names, the other way",
            "empty lines", "a quote that does not start", "parts", "a header in a part", "a header in every part",
            "pictures that never begin", "pictures with nothing in them",
            "messages in messages", "a line of hyphens", "parts in parts"])
    def test_a_large_body(self, world, client, header, body):
        """Relayed as it came, and shown to a coach by its beginning."""
        start = time.perf_counter()
        for address in ("nora@example.test", "tara@example.test"):
            raw = message(f"X <{address}>", PARENTS, message_id=f"<{address}>", body=body)
            deliver(raw.replace(b"Content-Type: text/plain; charset=utf-8", header.encode()), PARENTS)
        act_as(COACH_A)
        (item,) = world.held(world.team_a)
        assert client.get(f"/api/teams/{world.team_a}/mail/quarantine/{item['id']}").status_code == 200
        assert time.perf_counter() - start < 5
        relayed, notice = world.outbox.sent()
        assert relayed["raw"].split(b"\n\n", 1)[1] == body.replace("\r\n", "\n").encode() + b"\n"
        assert len(notice["raw"]) < 5000

    TEXT = "--b\r\nContent-Type: text/plain\r\n\r\nCan Kris come?\r\n"
    HTML = "--b\r\nContent-Type: text/html\r\n\r\n<p>Can Kris come?</p>\r\n"
    PICTURE = "--b\r\nContent-Type: image/png\r\nContent-Transfer-Encoding: base64\r\n\r\n" + ("A" * 76 + "\r\n") * 9000

    @pytest.mark.parametrize("parts", [
        (TEXT, PICTURE, PICTURE),
        (PICTURE, PICTURE, TEXT),
        ("--b\r\nContent-Type: text/plain\r\n\r\n\r\n", PICTURE, TEXT),                      # as some phones write it
        (PICTURE, "--b\r\nContent-Type: multipart/alternative; boundary=c\r\n\r\n" + (TEXT + HTML).replace("--b", "--c") + "--c--\r\n"),
        ("--b\r\nContent-Type: multipart/related; boundary=c\r\n\r\n" + (PICTURE + HTML).replace("--b", "--c") + "--c--\r\n",),
        (PICTURE.replace("Content-Type: ", "X-Part: 1\r\nCONTENT-TYPE:\r\n\t"), TEXT),
        ("--b\r\nContent-Type: text/plain\r\nContent-Disposition: attachment; filename=log.txt\r\n\r\n" + "a line\r\n" * 40000, TEXT),
        ("--b\r\nContent-Type: message/rfc822\r\n\r\nSubject: Old\r\n\r\n" + "a line\r\n" * 40000, TEXT),
        ("--b\r\nContent-Type: text/plain; charset=x-none\r\n\r\n?\r\n", HTML),
        (TEXT.replace("text/plain", "text"),),
        (PICTURE, "--b\r\nContent-Type: text/plain\r\nContent-transfer-encoding: BASE64 \r\n\r\nQ2FuIEtyaXMgY29tZT8=\r\n"),
        ("--b\r\nContent-Type: text/plain; charset=zlib\r\n\r\n?\r\n", HTML),
        ("--b\r\nContent-Type: text/html\r\n\r\n&#" + "9" * 5000 + ";\r\n", TEXT),
        ("--b\r\nContent-Type: multipart/ALTERNATIVE; boundary=c\r\n\r\n"
         + (HTML.replace("Can Kris", "Can nobody") + TEXT).replace("--b", "--c") + "--c--\r\n",),
        (HTML, PICTURE, TEXT.replace("Can Kris come?", "Sent from a phone")),
        (TEXT, PICTURE, HTML.replace("Can Kris come?", "Sent from a phone")),
        (PICTURE[:PICTURE.index("AAAA")], TEXT),
        ("--b\r\nContent-Type: text/csv\r\nContent-Disposition: attachment\r\n\r\na line --b\r\n\r\nNot this.\r\n", TEXT),
        (PICTURE.replace("--b", "--b \t"), TEXT),
        ("--b\r\nContent-Type: multipart/mixed; boundary=c\r\n\r\n--c\r\n\r\n\r\n--c--\r\n" + PICTURE, TEXT),
    ], ids=["above two", "below two", "below an empty text and one", "in two forms, below one", "beside one", "headers in another form",
            "below a file of text", "below a message", "beside one in no known character set", "a type cut short", "in base64",
            "beside one in what is no character set", "beside one that cannot be read", "in two forms, the plain one last",
            "in HTML above one, with a plain line below", "above one, with some HTML below",
            "below one with nothing in it", "below a file that has the dividing line in it",
            "a dividing line that ends in blanks", "two dividing lines together"])
    def test_the_text_of_a_message_with_pictures(self, parts):
        """It is found wherever it stands."""
        from mail import rewrite
        raw = message("X <x@example.test>", PARENTS, body="".join(parts) + "--b--")
        for header in (b"multipart/mixed; boundary=b", b'multipart/mixed;\r\n\tBOUNDARY = "b"; x=y'):
            crlf = raw.replace(b"text/plain; charset=utf-8", header, 1)
            for lines in (crlf, crlf.replace(b"\r\n", b"\n")):
                assert rewrite.excerpt(lines) == rewrite.text_preview(lines) == "Can Kris come?"

    def test_what_a_message_inside_says_is_not_what_the_message_says(self):
        from mail import rewrite
        inside = "Subject: Old\r\n\r\nThe old text\r\n"
        raw = message("X <x@example.test>", PARENTS, body=inside)
        assert rewrite.body_text(raw.replace(b"text/plain; charset=utf-8", b"message/rfc822")) == ""
        raw = message("X <x@example.test>", PARENTS, body=f"--b\r\n\r\n{inside}--b--")
        assert rewrite.body_text(raw.replace(b"text/plain; charset=utf-8", b"multipart/digest; boundary=b")) == ""

    @pytest.mark.parametrize("header", ["text/plain", "multipart/mixed; boundary=b"], ids=["alone", "in a part"])
    def test_the_source_of_a_mail_in_a_text_is_text(self, header):
        """What stands below it is shown as well."""
        from mail import rewrite
        text = "It says:\r\n\r\n--x\r\nContent-Type: image/png\r\n\r\nCan Kris come?"
        body = f"--b\r\nContent-Type: text/plain\r\n\r\n{text}\r\n--b--" if "boundary" in header else text
        raw = message("X <x@example.test>", PARENTS, body=body).replace(b"text/plain; charset=utf-8", header.encode(), 1)
        assert rewrite.excerpt(raw) == "It says: --x Content-Type: image/png Can Kris come?"

    def test_a_message_that_is_one_file_of_text(self):
        """There is nothing else in it to be shown."""
        from mail import rewrite
        raw = message("X <x@example.test>", PARENTS, body="Kris, Mia", extra=("Content-Disposition: attachment; filename=roster.txt",))
        assert rewrite.excerpt(raw) == "Kris, Mia"

    def test_the_text_is_looked_for_in_the_beginning_of_a_message(self, world):
        """What is in its pictures not counted."""
        from mail import rewrite

        def raw(before):
            return message("X <x@example.test>", PARENTS, body=before + self.PICTURE + self.TEXT + "--b--").replace(
                b"text/plain; charset=utf-8", b"multipart/mixed; boundary=b", 1)

        long = "--b\r\nContent-Type: text/css\r\n\r\n"
        assert rewrite.excerpt(raw(long + ("a" * 98 + "\r\n") * 2500)) == "Can Kris come?"
        assert rewrite.excerpt(raw(long + ("a" * 98 + "\r\n") * 2700)) == ""
        # and not past so many lines, however short they are
        after = [rewrite.excerpt(message("X <x@example.test>", PARENTS, body="\r\n" * n + "Can Kris come?")) for n in (4999, 5000)]
        assert after == ["Can Kris come?", ""]

    def test_a_text_that_begins_like_a_header_is_text(self):
        from mail import rewrite
        for body in ("Practice: at eight.\r\nSee you.", " Practice at eight.\r\nSee you."):
            assert rewrite.excerpt(message("X <x@example.test>", PARENTS, body=body)) == " ".join(body.split())

    def test_a_content_header_on_two_lines(self):
        """The line is broken at a blank of the boundary itself."""
        from mail import rewrite
        raw = message("X <x@example.test>", PARENTS, body="--a b\r\nContent-Type: text/plain\r\n\r\nCan Kris come?\r\n--a b--")
        raw = raw.replace(b"text/plain; charset=utf-8", b'multipart/mixed;\r\n boundary="a\r\n b"', 1)
        assert rewrite.excerpt(raw) == "Can Kris come?"

    @pytest.mark.parametrize("before, text", [(1900, "Can Kris come?"), (2000, "")])
    def test_as_much_of_a_content_header_is_read_as_of_any(self, before, text):
        from mail import rewrite
        raw = message("X <x@example.test>", PARENTS, body="--b\r\nContent-Type: text/plain\r\n\r\nCan Kris come?\r\n--b--")
        raw = raw.replace(b"text/plain; charset=utf-8", b"multipart/mixed; x=" + b"y" * before + b"; boundary=b", 1)
        assert rewrite.excerpt(raw) == text

    TYPE, PARTS = "Content-Type: multipart/mixed; boundary=b", "--b\r\n\r\n" * 2500

    @pytest.mark.parametrize("header, body", [
        ("a:\r\n" * 24_000 + TYPE, PARTS),
        (TYPE + ";\r\n x" * 16_000, PARTS),
        (TYPE, "--b\r\nContent-Type: multipart/mixed; boundary=c" + ";" * 128_000 + "\r\n\r\n" + "--c\r\n\r\n" * 2400),
        (TYPE, '--b\r\nContent-Type: text/plain; a="' + ";" * 250_000 + "\r\n\r\nCan Kris come?\r\n"),
    ], ids=["many", "one on many lines", "a long one in a part", "a quote that does not end"])
    def test_the_headers_of_a_message_with_parts(self, header, body):
        """They are asked for again for every part."""
        from mail import rewrite
        raw = message("X <x@example.test>", PARENTS, body=body).replace(b"Content-Type: text/plain; charset=utf-8", header.encode(), 1)
        start = time.process_time()
        assert rewrite.excerpt(raw) == ("Can Kris come?" if "Kris" in body else "")
        assert time.process_time() - start < 0.5

    @pytest.mark.parametrize("charset, text", [("punycode", ""), ("IDNA", ""), ("no-such-set", ""), ("utf-8", "Can Kris come?")])
    def test_the_names_of_hosts_are_no_character_set(self, charset, text):
        from mail import rewrite
        raw = message("X <x@example.test>", PARENTS, body="Can Kris come?").replace(b"charset=utf-8", f"charset={charset}".encode())
        assert rewrite.body_text(raw) == text

    @pytest.mark.parametrize("markup, text", [
        ("<p>Can Kris come?</p>", "Can Kris come?"),
        ("Can<br>Kris <b>come</b>?", "Can Kris come ?"),
        ("<STYLE type='x'>p { color: red }</style ><p>Can Kris come?", "Can Kris come?"),
        ("Can Kris <script>if (a > b) { x() }</script>come?", "Can Kris come?"),
        ("<styles>Can Kris come?</styles>", "Can Kris come?"),
        ("Can Kris come?<script>x()", "Can Kris come?"),
        ("Can Kris come?<style>x</style", "Can Kris come?"),
        ("Zo&euml; &lt;3 &amp; 2 < 3", "Zo\u00eb <3 & 2 < 3"),
        ("Can Kris come? <img src=x", "Can Kris come? <img src=x"),
        ("", ""),
    ])
    def test_the_text_of_a_web_page(self, markup, text):
        from mail import rewrite
        raw = message("X <x@example.test>", PARENTS, body=markup).replace(b"text/plain", b"text/html")
        assert rewrite.body_text(raw) == text

    def test_an_address_in_a_notice_reads_from_left_to_right(self, world):
        """Whatever the name in front of it ends in."""
        hold_one(world, from_="=?utf-8?q?Morgan_=E2=80=AE?= <tset.elpmaxe@aron.example.test>")
        assert "From: Morgan <tset.elpmaxe@aron.example.test> Subject:" in flat(world.outbox.sent()[0]["raw"].decode())

    def test_a_mark_in_an_address_makes_it_nobodys(self, world):
        (result,) = deliver(message("Nora <no\u202era@example.test>", PARENTS), PARENTS)
        assert (result.action, result.reason) == ("quarantine", "unknown-sender")

    def test_a_notice_holds_text_and_nothing_else(self, world):
        hold_one(world, subject="Off\x1b[31mer\x07", body="Can\x00 Kris\x1b[2J come?\x0b\x0c Yes\u2028no")
        notice = world.outbox.sent()[0]["raw"].decode()
        assert "Can Kris [2J come? Yes no" in flat(notice)
        assert not re.search(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029]", notice)

    def test_a_subject_is_relayed_to_as_far_as_it_is_read(self, world):
        from email import message_from_bytes, policy
        subject = "Practice on Saturday " * 200
        deliver(message("Nora <nora@example.test>", PARENTS, subject=subject), PARENTS)
        out = message_from_bytes(world.outbox.sent()[0]["raw"], policy=policy.default)
        assert flat(out["Subject"]) == flat("[Team A Parents] " + subject[:2000])
        assert len(world.log(world.team_a)[0]["subject"]) == 200

    def test_a_message_with_thousands_of_headers_is_read_in_proportion(self):
        """Reading the headers costs in proportion to how many there are:
        four times the headers, about four times the work, not sixteen."""
        from mail import rewrite

        def cost(count):
            raw = (b"From: Nora <nora@example.test>\r\n"
                   + b"".join(b"X-Header-%d: value\r\n" % i for i in range(count))
                   + b"Subject: Practice\r\n\r\nSee you at eight.\r\n")
            msg = rewrite.parse_message(raw)
            best = None
            for _ in range(3):
                started = time.perf_counter()
                found = rewrite.header_map(msg)
                taken = time.perf_counter() - started
                best = taken if best is None else min(best, taken)
            assert found["subject"] == "Practice" and len(found) == count + 2
            return best

        small, large = cost(4000), cost(16000)
        assert large < small * 9


# =============================================================================
# How much a team may send
# =============================================================================

def post(n, from_="Nora <nora@example.test>", to=PARENTS, **kwargs):
    """Message number ``n`` from a parent of Team A: a message of its own,
    not a second copy of another."""
    (result,) = deliver(message(from_, to, subject=f"Message {n}", message_id=f"<m{n}@example.test>", **kwargs), to)
    return result


class TestHowMuchATeamMaySend:
    """Each limit is one setting. A message that would pass one is held for
    the coaches with the limit as the reason, and can be delivered once
    there is room again."""

    def test_addresses_in_an_hour(self, world, client, clock, monkeypatch):
        import config
        monkeypatch.setattr(config, "MAIL_TEAM_HOURLY_RECIPIENTS", 5)
        assert post(1).action == "relay"                              # three addresses
        held = post(2)                                                # three more would make six
        assert (held.action, held.reason) == ("quarantine", "team-hourly-limit")
        assert world.sent() == [PARENTS_OF_A, ["coach.a@example.test"]]
        assert "as many addresses as they may in one hour" in flat(world.outbox.sent()[-1]["raw"].decode())
        act_as(COACH_A)
        r = client.post(release_url(world, held.quarantine_id))
        assert r.status_code == 409 and "deliver it later" in r.json()["detail"]
        assert len(world.held(world.team_a)) == 1 and len(world.sent()) == 2
        clock.pass_(3601)
        assert client.post(release_url(world, held.quarantine_id)).status_code == 200
        assert world.sent()[2:] == [PARENTS_OF_A] and world.held(world.team_a) == []

    def test_a_test_message_is_one_of_the_teams(self, world, monkeypatch):
        import config
        from mail import relay
        monkeypatch.setattr(config, "MAIL_TEAM_HOURLY_RECIPIENTS", 6)
        assert post(1).action == "relay"                              # three addresses, and room for three more
        relay.send_test_message(world.team_a, "coach.a@example.test", "Morgan Vale")
        assert post(2).reason == "team-hourly-limit"

    def test_addresses_in_a_day(self, world, clock, monkeypatch):
        import config
        monkeypatch.setattr(config, "MAIL_TEAM_DAILY_RECIPIENTS", 5)
        assert post(1).action == "relay"
        clock.pass_(2 * 3600)                                         # the hour's count is long empty
        assert post(2).reason == "team-daily-limit"
        clock.pass_(22 * 3600 + 1)
        assert post(3).action == "relay"

    def test_addresses_in_a_day_for_all_teams_together(self, world, monkeypatch):
        import config
        from storage import mail_storage as ms
        monkeypatch.setattr(config, "MAIL_SERVER_DAILY_RECIPIENTS", 5)
        ms.create_mail_directory(world.team_b, "teamb", "Team B")
        for name in ("Tara", "Wes"):
            ms.add_mail_contact(world.team_b, {"kind": "other", "name": name, "email": f"{name.lower()}@example.test"})
        assert post(1).action == "relay"                              # Team A: three
        theirs = post(2, from_="Coach B <coach.b@example.test>", to=f"teamb@{DOMAIN}")   # Team B: three more
        assert (theirs.action, theirs.reason, theirs.team_id) == ("quarantine", "server-daily-limit", world.team_b)

    @staticmethod
    def set_up(team_id, days_ago):
        """As if the team had set its lists up that many days ago."""
        from datetime import datetime, timedelta, timezone
        from storage import mail_storage as ms
        directory = ms.get_mail_directory(team_id)
        directory["createdAt"] = (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()
        ms._save_directory(directory)

    def test_a_team_has_a_share_of_the_day_of_its_own(self, world, monkeypatch):
        """All teams together have sent what they may. A team that has had
        its lists for a while still sends its own share; past that share it
        waits like the others."""
        import config
        from mail import limits
        assert config.MAIL_TEAM_RESERVED_DAILY == 1000 and config.MAIL_TEAM_RESERVED_AFTER_DAYS == 7
        monkeypatch.setattr(config, "MAIL_SERVER_DAILY_RECIPIENTS", 5)
        monkeypatch.setattr(config, "MAIL_TEAM_RESERVED_DAILY", 6)
        self.set_up(world.team_a, days_ago=8)
        limits.note(world.team_b, None, "theirs", 5)                  # the whole day of all teams, in one team
        assert [post(n).action for n in (1, 2)] == ["relay", "relay"]          # three addresses each
        assert post(3).reason == "server-daily-limit"                 # these three would make nine

    @pytest.mark.parametrize("days_ago, share", [(6, 6), (8, 0)], ids=["lists set up last week", "no share set"])
    def test_and_a_team_without_one_waits_with_the_others(self, world, monkeypatch, days_ago, share):
        import config
        from mail import limits
        monkeypatch.setattr(config, "MAIL_SERVER_DAILY_RECIPIENTS", 5)
        monkeypatch.setattr(config, "MAIL_TEAM_RESERVED_DAILY", share)
        self.set_up(world.team_a, days_ago)
        limits.note(world.team_b, None, "theirs", 5)
        assert post(1).reason == "server-daily-limit"

    def test_its_share_is_that_many_addresses_and_no_more(self, monkeypatch):
        import config
        from mail import limits
        monkeypatch.setattr(config, "MAIL_SERVER_DAILY_RECIPIENTS", 5)
        limits.note("team-of-others", None, "theirs", 5)
        limits.note("team-mine", None, "earlier", 4)
        assert limits.over("team-mine", None, "now", 2, reserved=6) is None
        assert limits.over("team-mine", None, "now", 3, reserved=6) == limits.SERVER_DAILY

    def test_a_directory_that_does_not_say_when_it_was_set_up_has_no_share(self):
        from mail import relay
        assert [relay._reserved(d) for d in ({}, {"createdAt": None}, {"createdAt": "last year"},
                                             {"createdAt": "2020-01-01T00:00:00"})] == [0] * 4

    def test_the_addresses_of_one_message_are_counted_together(self, world, monkeypatch):
        """A message to two players' addresses reaches two people behind
        each. There is room for one of them and not for both."""
        import config
        monkeypatch.setattr(config, "MAIL_TEAM_HOURLY_RECIPIENTS", 3)
        both = [f"alice-teama@{DOMAIN}", f"bob-teama@{DOMAIN}"]
        results = deliver(message("Nora <nora@example.test>", ", ".join(both)), both)
        assert [(r.action, r.reason) for r in results] == [("relay", None), ("quarantine", "team-hourly-limit")]

    def test_a_second_attempt_counts_only_what_it_still_has_to_send(self, world, ses, monkeypatch):
        """Fifty of the sixty-three had the message when the provider failed.
        The next attempt has thirteen to go, and the same sender's one
        message."""
        import config
        from mail import transport
        from storage import mail_storage as ms
        for n in range(60):
            ms.add_mail_contact(world.team_a, {"kind": "other", "name": f"Friend {n}", "email": f"friend{n}@example.test"})
        monkeypatch.setattr(config, "MAIL_TEAM_HOURLY_RECIPIENTS", 63)
        monkeypatch.setattr(config, "MAIL_SENDER_HOURLY_MESSAGES", 1)
        to = f"teama@{DOMAIN}"
        raw = message("Nora <nora@example.test>", to)
        ses.fail_on = {2}
        with pytest.raises(transport.TransportError):
            deliver(raw, to)
        (again,) = deliver(raw, to)
        assert (again.action, again.recipients) == ("relay", 63) and len(ses.everyone()) == 63

    def test_messages_from_one_sender_in_an_hour(self, world, clock, monkeypatch):
        import config
        monkeypatch.setattr(config, "MAIL_SENDER_HOURLY_MESSAGES", 2)
        both = [PARENTS, f"coaches-teama@{DOMAIN}"]
        first = deliver(message("Nora <nora@example.test>", ", ".join(both), message_id="<m1@example.test>"), both)
        assert [r.action for r in first] == ["relay", "relay"]        # one message, to two lists: counted once
        from mail import limits
        assert len(limits._posted[(world.team_a, "nora@example.test")]) == 1
        assert post(2).action == "relay"
        assert post(3).reason == "sender-hourly-limit"
        assert post(4, from_="Omar <omar@example.test>").action == "relay"      # the limit is each sender's own
        clock.pass_(3601)
        assert post(5).action == "relay"

    def test_a_senders_count_is_not_kept_for_good(self, world, clock, monkeypatch):
        """A list anyone may post to has as many senders as there are
        people who write to it; a count with nothing in the last hour goes."""
        from mail import limits
        monkeypatch.setattr(limits, "POSTED_SENDERS", 3)
        for n in range(4):
            limits.note(world.team_a, f"sender{n}@example.test", f"key{n}", 1)
        assert len(limits._posted) == 4
        clock.pass_(3601)
        limits.note(world.team_a, "nora@example.test", "key-n", 1)
        assert list(limits._posted) == [(world.team_a, "nora@example.test")]
        limits.note(world.team_a, "omar@example.test", "key-o", 1)             # within the hour: both stay
        assert len(limits._posted) == 2

    def test_the_counts_outlast_a_restart(self, world, monkeypatch):
        """They are kept in memory and started again from the sends on record."""
        import config
        from mail import limits
        monkeypatch.setattr(config, "MAIL_TEAM_HOURLY_RECIPIENTS", 5)
        assert post(1).action == "relay"
        limits.reset()                                                # a new process
        assert post(2).reason == "team-hourly-limit"

    def test_what_they_are_started_from(self, world):
        """Every team's sends since a moment: older ones are not read, what
        the provider reported of a send is not one, and a line that cannot
        be read is passed over."""
        from datetime import datetime, timedelta, timezone
        from pathlib import Path
        from storage import mail_storage as ms
        now = datetime.now(timezone.utc)
        times = {name: now - timedelta(hours=hours) for name, hours in (("old", 25), ("new", 23), ("newer", 1))}

        def write(team_id, *lines):
            for when, text in lines:
                path = Path(ms.MAIL_DIR) / team_id / "delivery" / f"{when:%Y-%m}.jsonl"
                path.parent.mkdir(parents=True, exist_ok=True)
                with open(path, "a") as f:
                    f.write(text + "\n")

        def sent(name, count):
            return times[name], json.dumps({"event": "sent", "at": times[name].isoformat(), "providerId": name,
                                            "to": [f"friend{n}@example.test" for n in range(count)]})

        reported = json.dumps({"event": "delivered", "at": times["new"].isoformat(), "email": "sent",
                               "note": "sent", "to": ["friend0@example.test"]})
        write(world.team_a, sent("old", 7), sent("new", 2), (times["new"], reported), (times["new"], '{"event": "sent"'),
              (times["new"], '{"event": "sent"}'))
        write(world.team_b, sent("newer", 3))
        found = ms.mail_sends_since(now - timedelta(hours=24))
        assert sorted(found) == sorted([(world.team_a, times["new"], 2), (world.team_b, times["newer"], 3)])

    def test_a_limit_of_nought_is_no_limit(self, world, monkeypatch):
        import config
        for name in ("MAIL_TEAM_HOURLY_RECIPIENTS", "MAIL_TEAM_DAILY_RECIPIENTS", "MAIL_SERVER_DAILY_RECIPIENTS",
                     "MAIL_SENDER_HOURLY_MESSAGES"):
            monkeypatch.setattr(config, name, 0)
        assert [post(n).action for n in range(1, 6)] == ["relay"] * 5

    @pytest.mark.parametrize("value, setting", [(None, "hold"), ("", "hold"), (" ", "hold"), ("hold", "hold"), (" Relay ", "relay"),
                                                ("rely", None), ("0", None)])
    def test_a_setting_that_is_a_word_is_one_of_those_there_are(self, monkeypatch, value, setting):
        import config
        name = "BREAKSIDE_MAIL_UNVERIFIED_SENDERS"
        monkeypatch.delenv(name, raising=False)
        if value is not None:
            monkeypatch.setenv(name, value)
        if setting:
            assert config._choice_setting(name, "hold", "relay") == setting
            return
        with pytest.raises(RuntimeError) as refused:
            config._choice_setting(name, "hold", "relay")
        assert str(refused.value) == f"{name} must be hold or relay"

    @pytest.mark.parametrize("name, value", [("BREAKSIDE_MAIL_UNVERIFIED_SENDERS", "rely"), ("BREAKSIDE_MAIL_RELEASE_FAILED_CHECKS", "no"),
                                             ("BREAKSIDE_MAIL_TEAM_HOURLY_RECIPIENTS", "plenty"), ("BREAKSIDE_MAIL_MAX_HELD_MB", "-1")])
    def test_a_server_with_a_mistyped_setting_does_not_start(self, name, value):
        """And says which setting it is, not what was typed."""
        import config
        done = subprocess.run([sys.executable, "-c", "import config"], cwd=Path(config.__file__).parent, capture_output=True,
                              text=True, env={**os.environ, name: value})
        said = done.stderr.strip().splitlines()[-1]
        assert done.returncode != 0 and said.startswith(f"RuntimeError: {name} must be ") and value not in said

    def test_the_settings_are_the_ones_the_note_lists(self):
        """ARCHITECTURE.md has the name and the default of each."""
        import config
        note = (Path(config.__file__).parent.parent / "ARCHITECTURE.md").read_text(encoding="utf-8")
        table = note.split("The rules above have these settings", 1)[1].split("\n\n", 2)[1]
        listed = dict(re.findall(r"^\| `([A-Z_]+)` \| `?(\w+)`? \|", table, re.M))
        source = Path(config.__file__).read_text(encoding="utf-8")
        read = re.findall(r'^MAIL_([A-Z_]+) = _(?:int|choice)_setting\("BREAKSIDE_MAIL_([A-Z_]+)", "?(\w+)"?', source, re.M)
        assert all(ours == theirs for ours, theirs, _default in read)
        assert {name: default for name, _same, default in read} == listed and len(listed) == 21


class TestHowMuchADirectoryMayHold:
    """How many addresses a team can write to is bounded by what its
    directory may hold."""

    def test_contacts(self, world, client, monkeypatch):
        import config
        from storage import mail_storage as ms
        have = len(ms.get_mail_directory(world.team_a)["contacts"])   # two players, two parents
        monkeypatch.setattr(config, "MAIL_MAX_CONTACTS", have + 1)
        act_as(COACH_A)
        url = f"/api/teams/{world.team_a}/mail/contacts"
        assert client.post(url, json={"kind": "other", "name": "Tara", "email": "tara@example.test"}).status_code == 200
        r = client.post(url, json={"kind": "other", "name": "Wes", "email": "wes@example.test"})
        assert r.status_code == 403 and f"is full: it can hold {have + 1} contacts" in r.json()["detail"]
        assert len(ms.get_mail_directory(world.team_a)["contacts"]) == have + 1

    def test_addresses_on_one_contact(self, world, client, monkeypatch):
        import config
        monkeypatch.setattr(config, "MAIL_MAX_ADDRESSES_PER_CONTACT", 2)
        act_as(COACH_A)
        url = f"/api/teams/{world.team_a}/mail/contacts"
        r = client.post(url, json={"kind": "other", "name": "Tara",
                                   "emails": "tara@example.test, t2@example.test, t3@example.test"})
        assert r.status_code == 400 and "2 email addresses at most" in r.json()["detail"]
        r = client.post(url, json={"kind": "other", "name": "Tara", "emails": "tara@example.test, t2@example.test"})
        assert r.status_code == 200
        r = client.patch(f"{url}/{r.json()['contact']['id']}", json={"emails": ["a@example.test", "b@example.test",
                                                                               "c@example.test"]})
        assert r.status_code == 400

    def test_event_lists_and_their_own_contacts(self, world, monkeypatch):
        import config
        from storage import mail_storage as ms
        monkeypatch.setattr(config, "MAIL_MAX_EVENTS", 1)
        monkeypatch.setattr(config, "MAIL_MAX_EVENT_CONTACTS", 1)
        event = ms.add_mail_event(world.team_a, {"slug": "regionals", "name": "Regionals"})
        with pytest.raises(ValueError, match="is full"):
            ms.add_mail_event(world.team_a, {"slug": "nationals", "name": "Nationals"})
        ms.add_mail_event_contact(world.team_a, event["id"], {"kind": "player", "name": "Kris"})
        with pytest.raises(ValueError, match="is full"):
            ms.add_mail_event_contact(world.team_a, event["id"], {"kind": "player", "name": "Mia"})
        directory = ms.get_mail_directory(world.team_a)
        assert len(directory["events"]) == 1 and len(directory["events"][0]["contacts"]) == 1

    def test_an_address_as_long_as_a_mailbox_has(self, world, client):
        act_as(COACH_A)
        url = f"/api/teams/{world.team_a}/mail/contacts"
        for length, status in ((254, 200), (255, 400), (100_000, 400)):
            address = "t" * (length - len("@example.test")) + "@example.test"
            r = client.post(url, json={"kind": "other", "name": "Tara", "email": address})
            assert r.status_code == status
        assert "not a valid email address" in r.json()["detail"] and len(r.json()["detail"]) < 200

    @pytest.mark.parametrize("ids", [["../x"], ["a b"], ["x" * 201], [""], [None], "Alice-7f3a", {"a": 1}])
    def test_players_are_named_by_an_id(self, world, client, ids):
        from storage import mail_storage as ms
        act_as(COACH_A)
        url = f"/api/teams/{world.team_a}/mail"
        event = ms.add_mail_event(world.team_a, {"slug": "regionals", "name": "Regionals"})["id"]
        for path, body in (("contacts", {"kind": "guardian", "name": "Tara", "email": "tara@example.test"}), (f"events/{event}", {})):
            r = client.request("PATCH" if "/" in path else "POST", f"{url}/{path}", json={**body, "playerIds": ids})
            assert r.status_code == 400 and r.json()["detail"] == "playerIds must be a list of player ids."

    @pytest.mark.parametrize("event_id", ["x" * 300, "../teams/x", "_index", "", "  ", 7, ["States-1a2b"]], ids=ascii)
    def test_an_event_is_linked_by_an_id(self, world, client, event_id):
        from storage import mail_storage as ms
        act_as(COACH_A)
        url = f"/api/teams/{world.team_a}/mail/events"
        event = ms.add_mail_event(world.team_a, {"slug": "regionals", "name": "Regionals", "eventId": " Regionals-1a2b "})
        assert event["eventId"] == "Regionals-1a2b"
        for r in (client.post(url, json={"slug": "states", "name": "States", "eventId": event_id}),
                  client.patch(f"{url}/{event['id']}", json={"eventId": event_id})):
            assert r.status_code == 400 and r.json()["detail"] == "eventId must be an event id or null."
        assert [e["eventId"] for e in ms.get_mail_directory(world.team_a)["events"]] == ["Regionals-1a2b"]
        assert client.patch(f"{url}/{event['id']}", json={"eventId": None}).json()["event"]["eventId"] is None

    def test_a_directory_as_a_whole(self, world, client, monkeypatch):
        """What is entered may take it to so many kilobytes. A mark, and an
        edit that makes it smaller, are written at any size."""
        import config
        from storage import mail_storage as ms
        act_as(COACH_A)
        url = f"/api/teams/{world.team_a}/mail"
        many = [f"Alice-{n:0190}" for n in range(300)]                 # 60 KB of players
        event = client.post(f"{url}/events", json={"slug": "regionals", "name": "Regionals", "playerIds": many}).json()["event"]["id"]
        kris = client.post(f"{url}/events/{event}/contacts", json={"kind": "player", "name": "Kris"}).json()["contact"]["id"]
        nora = next(c["id"] for c in ms.get_mail_directory(world.team_a)["contacts"] if c["name"] == "Nora")
        assert post(1).action == "relay"
        sent = world.log(world.team_a)[0]["providerId"]
        monkeypatch.setattr(config, "MAIL_MAX_DIRECTORY_KB", 1)
        for method, path, body in (
                ("POST", "contacts", {"kind": "other", "name": "Tara", "email": "tara@example.test"}),
                ("PATCH", f"contacts/{nora}", {"notes": "x" * 300}),
                ("POST", "events", {"slug": "nationals", "name": "Nationals"}),
                ("PATCH", f"events/{event}", {"slug": "regionals-2026", "name": "Regionals 2026"}),
                ("POST", f"events/{event}/contacts", {"kind": "player", "name": "Mia"}),
                ("PATCH", f"events/{event}/contacts/{kris}", {"notes": "x" * 300})):
            before = ms.get_mail_directory(world.team_a), ms.list_mail_event_locals()
            r = client.request(method, f"{url}/{path}", json=body)
            assert r.status_code == 403 and "it can hold 1 KB" in r.json()["detail"], (method, path)
            assert (ms.get_mail_directory(world.team_a), ms.list_mail_event_locals()) == before
        ms.record_mail_bounce("nora@example.test", "hard", provider_id=sent)
        assert ms.get_mail_contact(world.team_a, nora)["bounces"]
        assert client.patch(f"{url}/events/{event}", json={"playerIds": many[:5]}).status_code == 200
        monkeypatch.setattr(config, "MAIL_MAX_DIRECTORY_KB", 0)
        assert client.post(f"{url}/contacts", json={"kind": "other", "name": "Tara", "email": "tara@example.test"}).status_code == 200

    def test_who_may_post_is_named_once(self, world, client):
        from storage import mail_storage as ms
        act_as(COACH_A)
        url = f"/api/teams/{world.team_a}/mail"
        event = ms.add_mail_event(world.team_a, {"slug": "regionals", "name": "Regionals"})["id"]
        for path in ("lists/parents", f"events/{event}"):
            assert client.patch(f"{url}/{path}", json={"postPolicy": ["coach", "guardian"] * 10_000}).status_code == 200
        directory = ms.get_mail_directory(world.team_a)
        assert directory["lists"]["parents"]["postPolicy"] == directory["events"][0]["postPolicy"] == ["coach", "guardian"]

    def test_a_directory_full_to_the_other_limits_has_room(self, world):
        import config
        from storage import mail_storage as ms
        contact = ms.add_mail_contact(world.team_a, {"kind": "guardian", "name": "Morgan Vale-Morgan", "playerIds": ["Alice-7f3a", "Bob-7f3a"],
                                                     "emails": ["morgan.vale.morgan@example.test", "morgan.vale@elsewhere.test"]})
        one = len(json.dumps(contact, separators=(",", ":"))) + 1
        full = one * (config.MAIL_MAX_CONTACTS + config.MAIL_MAX_EVENTS * config.MAIL_MAX_EVENT_CONTACTS)
        assert full < config.MAIL_MAX_DIRECTORY_KB * 1024 / 2

    @pytest.mark.parametrize("odd", ["[" * 40 + "]" * 40, "12", '{"a": NaN}', '"Zo\\ud83d"', '["Zo\\ud83d", null, 1]'],
                             ids=["nested", "a number", "an object", "half a character", "a list with one"])
    def test_a_field_of_another_shape(self, world, client, odd):
        """Every field of every document a coach can send: taken or refused,
        and the lists can be read afterwards."""
        from storage import mail_storage as ms
        act_as(COACH_A)
        url = f"/api/teams/{world.team_a}/mail"
        event = ms.add_mail_event(world.team_a, {"slug": "regionals", "name": "Regionals"})["id"]
        pickup = ms.add_mail_event_contact(world.team_a, event, {"kind": "player", "name": "Kris"})["id"]
        contact = ms.get_mail_directory(world.team_a)["contacts"][-1]["id"]
        person, listed = (*ms.CONTACT_FIELDS, "bounces", "x"), (*ms.EVENT_FIELDS, "x")
        tara, nationals = {"kind": "other", "name": "Tara", "email": "tara@example.test"}, {"slug": "nationals", "name": "Nationals"}
        asked = 0
        for method, path, whole, fields in (
                ("PATCH", "lists/parents", {}, (*ms.LIST_FIELDS, "x")),
                ("POST", "contacts", tara, person), ("PATCH", f"contacts/{contact}", {}, person),
                ("POST", "events", nationals, listed), ("PATCH", f"events/{event}", {}, listed),
                ("POST", f"events/{event}/contacts", {**tara, "kind": "player"}, (*person, "guardianEmails")),
                ("PATCH", f"events/{event}/contacts/{pickup}", {}, person)):
            for field in fields:
                rest = json.dumps({k: v for k, v in whole.items() if k != field})[1:-1]
                body = f'{{{rest}{", " if rest else ""}"{field}": {odd}}}'
                r = client.request(method, f"{url}/{path}", content=body, headers={"Content-Type": "application/json"})
                assert r.status_code in (200, 400), (method, path, field, r.text)
                assert r.status_code == 200 or r.json()["detail"], (method, path, field)
                assert not odd.startswith("[[") or "nested too deeply" in r.json()["detail"]
                asked += 1
        assert asked > 60
        # And of the one that names the sender of a held message.
        tara, number = {"kind": "other", "name": "Tara"}, 0
        for field in ("kind", "name", "playerIds", "x"):
            number += 1
            item = hold_one(world, from_=f"Tara <tara{number}@example.test>", message_id=f"<tara{number}@example.test>")
            rest = json.dumps({k: v for k, v in tara.items() if k != field})[1:-1]
            r = client.post(release_url(world, item), content=f'{{"addSender": {{{rest}, "{field}": {odd}}}}}',
                            headers={"Content-Type": "application/json"})
            assert r.status_code in (200, 400) and (r.status_code == 200 or r.json()["detail"]), (field, r.text)
            assert not odd.startswith("[[") or "nested too deeply" in r.json()["detail"]
            assert (item in [held["id"] for held in world.held(world.team_a)]) is (r.status_code == 400)
        assert client.get(url).status_code == 200 and "\\ud83d" not in json.dumps(ms.get_mail_directory(world.team_a))

    def test_players_given_addresses_in_one_go_stop_at_the_limit(self, world, monkeypatch):
        import config
        from storage import mail_storage as ms
        have = len(ms.get_mail_directory(world.team_a)["contacts"])
        monkeypatch.setattr(config, "MAIL_MAX_CONTACTS", have + 1)
        added = ms.add_player_contacts(world.team_a, [("p-kris", "Kris", "kris"), ("p-mia", "Mia", "mia")])
        assert [c["name"] for c in added] == ["Kris"]
        assert len(ms.get_mail_directory(world.team_a)["contacts"]) == have + 1


# =============================================================================
# Test messages
# =============================================================================

class TestTestMessages:
    """The Send Test button mails the coach who presses it. A coach may ask
    for so many in an hour, and so may all coaches together."""

    def test_so_many_for_one_coach(self, world, client, clock, monkeypatch):
        import config
        monkeypatch.setattr(config, "MAIL_TEST_PER_USER_HOURLY", 2)
        act_as(COACH_A)
        url = f"/api/teams/{world.team_a}/mail/test"
        assert [client.post(url).status_code for _ in range(2)] == [200, 200]
        r = client.post(url)
        assert r.status_code == 429 and "one coach may in an hour" in r.json()["detail"]
        assert world.sent() == [["coach.a@example.test"]] * 2
        clock.pass_(3601)
        assert client.post(url).status_code == 200

    def test_0_is_no_limit(self, world, client, monkeypatch):
        import config
        monkeypatch.setattr(config, "MAIL_TEST_PER_USER_HOURLY", 0)
        monkeypatch.setattr(config, "MAIL_TEST_SERVER_HOURLY", 0)
        act_as(COACH_A)
        assert {client.post(f"/api/teams/{world.team_a}/mail/test").status_code for _ in range(40)} == {200}

    def test_the_answer_says_when_there_is_room(self, world, client, clock, monkeypatch):
        """When the first of as many as are allowed is an hour old. The
        limit may have been lowered since they were sent."""
        import config
        act_as(COACH_A)
        url = f"/api/teams/{world.team_a}/mail/test"
        for _ in range(3):
            assert client.post(url).status_code == 200
            clock.pass_(600)
        for limit, seconds in ((3, 1800), (2, 2400), (1, 3000)):
            monkeypatch.setattr(config, "MAIL_TEST_PER_USER_HOURLY", limit)
            r = client.post(url)
            assert r.status_code == 429 and abs(int(r.headers["Retry-After"]) - seconds) <= 1
        clock.pass_(int(r.headers["Retry-After"]))
        assert client.post(url).status_code == 200

    def test_so_many_for_all_coaches_together(self, world, client, monkeypatch):
        import config
        from storage import mail_storage as ms
        monkeypatch.setattr(config, "MAIL_TEST_SERVER_HOURLY", 2)
        ms.create_mail_directory(world.team_b, "teamb", "Team B")
        act_as(COACH_A)
        assert [client.post(f"/api/teams/{world.team_a}/mail/test").status_code for _ in range(2)] == [200, 200]
        act_as(COACH_B)
        r = client.post(f"/api/teams/{world.team_b}/mail/test")
        assert r.status_code == 429 and "Too many test messages" in r.json()["detail"]
        assert world.sent() == [["coach.a@example.test"]] * 2

    def test_one_the_provider_refused_is_not_counted(self, world, client, ses, monkeypatch):
        import config
        monkeypatch.setattr(config, "MAIL_TEST_PER_USER_HOURLY", 1)
        act_as(COACH_A)
        url = f"/api/teams/{world.team_a}/mail/test"
        ses.fail_on = {1, 2, 3}
        assert [client.post(url).status_code for _ in range(3)] == [502] * 3
        assert client.post(url).status_code == 200 and ses.calls == [["coach.a@example.test"]]
        assert client.post(url).status_code == 429

    def test_one_counts_as_mail_the_team_has_sent(self, world, client, monkeypatch):
        import config
        from mail import limits
        monkeypatch.setattr(config, "MAIL_TEAM_HOURLY_RECIPIENTS", 3)
        act_as(COACH_A)
        assert client.post(f"/api/teams/{world.team_a}/mail/test").status_code == 200
        assert post(1).reason == "team-hourly-limit"                  # three more would make four
        limits.reset()                                                # and after a restart as well
        assert post(2).reason == "team-hourly-limit"

    def test_the_name_in_it_is_one_line_of_limited_length(self, world):
        from mail import relay
        relay.send_test_message(world.team_a, "coach.a@example.test", "Morgan\r\nVale " + "x" * 500)
        raw = world.outbox.sent()[0]["raw"].decode()
        assert "Requested by Morgan Vale x" in raw and "x" * 81 not in raw
        assert len(world.log(world.team_a)[0]["fromName"]) == 80

    def test_a_refused_one_is_not_counted(self, world, client, clock, monkeypatch):
        import config
        monkeypatch.setattr(config, "MAIL_TEST_PER_USER_HOURLY", 1)
        act_as(COACH_A)
        url = f"/api/teams/{world.team_a}/mail/test"
        assert client.post(url).status_code == 200
        clock.pass_(1800)
        assert [client.post(url).status_code for _ in range(5)] == [429] * 5
        clock.pass_(1801)                                             # an hour after the one that was sent
        assert client.post(url).status_code == 200


# =============================================================================
# The same message a second time
# =============================================================================

class FakeSes:
    """Stands in for the mail provider: remembers who each call was for, and
    fails the calls it is told to."""

    def __init__(self, fail_on=()):
        self.fail_on = set(fail_on)
        self.count = 0
        self.calls = []

    def send_email(self, **kwargs):
        self.count += 1
        if self.count in self.fail_on:
            raise RuntimeError("Throttling: maximum sending rate exceeded")
        self.calls.append(sorted(kwargs["Destination"]["ToAddresses"]))
        return self.answer()

    def answer(self):
        return {"MessageId": f"provider-{self.count:03d}"}

    def everyone(self):
        return sorted(address for call in self.calls for address in call)


@pytest.fixture
def ses(world):
    from mail import transport
    client = FakeSes()
    transport.set_transport(transport.SesTransport("us-east-1", client=client))
    return client


class TestTheSameMessageASecondTime:
    """The queue hands a message over again when an attempt failed, and now
    and then for no reason. Nobody is sent a message twice, and a message is
    not held twice."""

    def test_a_list_that_has_the_message_is_left_alone(self, world):
        raw = message("Nora <nora@example.test>", PARENTS)
        (first,) = deliver(raw, PARENTS)
        (second,) = deliver(raw, PARENTS)
        assert first.action == "relay" and (second.action, second.reason) == ("drop", "duplicate")
        assert world.sent() == [PARENTS_OF_A]
        assert [e["action"] for e in world.log(world.team_a)] == ["relayed"]

    def test_another_stored_copy_of_the_message_is_the_same_message(self, world):
        """A sender's server may hand one message over in two deliveries;
        the copies differ in the lines each delivery added on top."""
        deliver(message("Nora <nora@example.test>", PARENTS), PARENTS)
        copy = message("Nora <nora@example.test>", PARENTS,
                       extra=("Received: from a.example.test by b.example.test; Tue, 1 Sep 2026 10:00:01 -0400",))
        (second,) = deliver(copy, PARENTS)
        assert (second.action, second.reason) == ("drop", "duplicate") and world.sent() == [PARENTS_OF_A]

    def test_another_message_is_another_message(self, world):
        deliver(message("Nora <nora@example.test>", PARENTS), PARENTS)
        for raw in (message("Nora <nora@example.test>", PARENTS, message_id="<m2@example.test>"),
                    message("Nora <nora@example.test>", PARENTS, subject="And another thing"),
                    message("Omar <omar@example.test>", PARENTS)):
            (result,) = deliver(raw, PARENTS)
            assert result.action == "relay"
        assert world.sent() == [PARENTS_OF_A] * 4

    def test_a_message_with_no_id_is_known_by_its_bytes(self, world):
        def bare(body):
            return "\r\n".join(["From: Nora <nora@example.test>", f"To: {PARENTS}", "Subject: Practice",
                                 "Content-Type: text/plain; charset=utf-8", "", body, ""]).encode()
        assert [deliver(bare("See you at eight."), PARENTS)[0].action for _ in range(2)] == ["relay", "drop"]
        assert deliver(bare("See you at nine."), PARENTS)[0].action == "relay"
        assert world.sent() == [PARENTS_OF_A] * 2

    def test_a_send_that_failed_part_way_goes_on_where_it_stopped(self, world, ses):
        """A list of more than fifty goes out in several calls to the
        provider. The second call fails; the next attempt sends to those the
        first attempt did not reach, and to nobody else."""
        from mail import transport
        from storage import mail_storage as ms
        for n in range(60):
            ms.add_mail_contact(world.team_a, {"kind": "other", "name": f"Friend {n}", "email": f"friend{n}@example.test"})
        to = f"teama@{DOMAIN}"
        raw = message("Nora <nora@example.test>", to)
        ses.fail_on = {2}
        with pytest.raises(transport.TransportError):
            deliver(raw, to)
        assert len(ses.calls) == 1 and len(ses.calls[0]) == 50
        (again,) = deliver(raw, to)
        assert (again.action, again.recipients) == ("relay", 63)
        everyone = sorted(PARENTS_OF_A + [f"friend{n}@example.test" for n in range(60)])
        assert ses.everyone() == everyone                             # each address once
        failed, relayed = [e for e in reversed(world.log(world.team_a))]
        assert (failed["action"], relayed["action"], relayed["recipients"]) == ("failed", "relayed", 63)
        assert relayed["providerIds"] == ["provider-001", "provider-003"]
        # and the row shows every address, whichever attempt reached it
        status = ms.mail_delivery_status(world.team_a, relayed)
        assert sorted(r["email"] for r in status["recipients"]) == everyone

    def test_a_message_for_two_lists_is_not_sent_again_to_the_one_that_has_it(self, world, ses):
        from mail import transport
        both = [PARENTS, f"coaches-teama@{DOMAIN}"]
        raw = message("Nora <nora@example.test>", ", ".join(both))
        ses.fail_on = {2}
        with pytest.raises(transport.TransportError):
            deliver(raw, both)
        again = deliver(raw, both)
        assert [(r.action, r.reason) for r in again] == [("drop", "duplicate"), ("relay", None)]
        assert ses.calls == [PARENTS_OF_A, ["coach.a@example.test"]]

    def test_a_message_whose_log_line_was_never_written_is_not_sent_again(self, world, monkeypatch):
        """The sends went out and the server stopped before it wrote the
        line. The next attempt finds who has the message and only writes the line."""
        from mail import relay
        real, stopped = relay._log, []

        def stops_once(team_id, entry):
            if entry.get("action") == "relayed" and not stopped:
                stopped.append(True)
                raise RuntimeError("the server stopped here")
            return real(team_id, entry)

        monkeypatch.setattr(relay, "_log", stops_once)
        raw = message("Nora <nora@example.test>", PARENTS)
        with pytest.raises(RuntimeError):
            deliver(raw, PARENTS)
        assert world.sent() == [PARENTS_OF_A] and world.log(world.team_a) == []
        (again,) = deliver(raw, PARENTS)
        assert (again.action, again.recipients) == ("relay", 3) and world.sent() == [PARENTS_OF_A]
        (row,) = world.log(world.team_a)
        assert row["action"] == "relayed" and row["providerIds"] == [world.outbox.sent()[0]["name"]]

    def test_a_send_whose_record_could_not_be_written_is_a_send_all_the_same(self, world, monkeypatch):
        """The provider took the message, and the disk then refused the
        record of who it went to. The message is relayed, once."""
        import storage
        real, disk_full = storage.record_mail_sends, [True]

        def record(*args, **kwargs):
            if disk_full:
                raise OSError(28, "No space left on device")
            return real(*args, **kwargs)

        monkeypatch.setattr(storage, "record_mail_sends", record)
        raw = message("Nora <nora@example.test>", PARENTS)
        (first,) = deliver(raw, PARENTS)
        assert (first.action, first.recipients) == ("relay", 3) and world.sent() == [PARENTS_OF_A]
        disk_full.clear()
        (second,) = deliver(raw, PARENTS)
        assert (second.action, second.reason) == ("drop", "duplicate") and world.sent() == [PARENTS_OF_A]

    def test_nor_is_it_sent_again_when_the_log_line_could_not_be_written_either(self, world, monkeypatch):
        """Nothing on disk says the message went out. The server remembers
        who has it for as long as it runs, so the next attempt only writes
        the line."""
        import storage
        from mail import relay
        real_record, real_log, disk_full = storage.record_mail_sends, relay._log, [True]

        def record(*args, **kwargs):
            if disk_full:
                raise OSError(28, "No space left on device")
            return real_record(*args, **kwargs)

        def log(team_id, entry):
            if disk_full:
                raise OSError(28, "No space left on device")
            return real_log(team_id, entry)

        monkeypatch.setattr(storage, "record_mail_sends", record)
        monkeypatch.setattr(relay, "_log", log)
        raw = message("Nora <nora@example.test>", PARENTS)
        with pytest.raises(OSError):
            deliver(raw, PARENTS)
        assert world.sent() == [PARENTS_OF_A] and world.log(world.team_a) == []
        disk_full.clear()
        (again,) = deliver(raw, PARENTS)
        assert (again.action, again.recipients) == ("relay", 3) and world.sent() == [PARENTS_OF_A]
        (row,) = world.log(world.team_a)
        assert row["action"] == "relayed" and row["providerIds"] == [world.outbox.sent()[0]["name"]]

    def test_a_record_that_was_written_and_failed_all_the_same_is_one_send(self, world, monkeypatch):
        """The line of who the message went to is on disk, and what follows
        the line failed. The next attempt finds the send on disk and in
        memory, and the row it writes names it once."""
        from mail import relay
        from storage import mail_storage as ms
        real_purge, real_log, disk_full = ms.purge_mail_delivery, relay._log, [True]

        def purge(*args, **kwargs):
            if disk_full:
                raise OSError(28, "No space left on device")
            return real_purge(*args, **kwargs)

        def log(team_id, entry):
            if disk_full:
                raise OSError(28, "No space left on device")
            return real_log(team_id, entry)

        monkeypatch.setattr(ms, "purge_mail_delivery", purge)
        monkeypatch.setattr(relay, "_log", log)
        raw = message("Nora <nora@example.test>", PARENTS)
        with pytest.raises(OSError):
            deliver(raw, PARENTS)
        assert world.sent() == [PARENTS_OF_A] and world.log(world.team_a) == []
        disk_full.clear()
        (again,) = deliver(raw, PARENTS)
        assert (again.action, again.recipients) == ("relay", 3) and world.sent() == [PARENTS_OF_A]
        (row,) = world.log(world.team_a)
        assert row["providerIds"] == [world.outbox.sent()[0]["name"]]

    def test_a_send_the_provider_gave_no_id_for_is_remembered(self, world, ses, monkeypatch):
        """There is nothing to look its deliveries up by, so it is not on
        disk; who has the message is known all the same."""
        from mail import transport
        monkeypatch.setattr(ses, "answer", lambda: {}, raising=False)
        both = [PARENTS, f"coaches-teama@{DOMAIN}"]
        raw = message("Nora <nora@example.test>", ", ".join(both))
        from mail import relay
        real, stopped = relay._log, []

        def stops_once(team_id, entry):
            if not stopped:
                stopped.append(True)
                raise RuntimeError("the server stopped here")
            return real(team_id, entry)

        monkeypatch.setattr(relay, "_log", stops_once)
        with pytest.raises(RuntimeError):
            deliver(raw, both)
        again = deliver(raw, both)
        assert [r.action for r in again] == ["relay", "relay"]
        assert ses.calls == [PARENTS_OF_A, ["coach.a@example.test"]]
        (parents,) = [row for row in world.log(world.team_a) if row["list"] == "parents-teama"]
        assert parents["recipients"] == 3
        from storage import mail_storage as ms
        assert ms.mail_delivery_status(world.team_a, parents) is None          # there is nothing to say of it

    def test_it_is_found_behind_any_number_of_newer_lines(self, world):
        from storage import mail_storage as ms
        raw = message("Nora <nora@example.test>", PARENTS)
        deliver(raw, PARENTS)
        for n in range(700):
            ms.append_mail_log(world.team_a, {"action": "dropped", "list": "parents-teama", "messageKey": f"k{n}"})
        (again,) = deliver(raw, PARENTS)
        assert (again.action, again.reason) == ("drop", "duplicate") and world.sent() == [PARENTS_OF_A]

    def test_it_is_looked_for_in_the_newest_months_alone(self, world):
        """What a message met before is asked for every message that
        arrives; a message comes round again within days."""
        from storage import mail_storage as ms
        log, sends = world.tmp / "mail" / world.team_a / "log", world.tmp / "mail" / world.team_a / "delivery"
        for folder in (log, sends):
            folder.mkdir(exist_ok=True)
        for month, key in (("2026-07", "key-old"), ("2026-08", "key-new"), ("2026-09", "key-newer")):
            (log / f"{month}.jsonl").write_text(json.dumps(
                {"action": "relayed", "list": "parents-teama", "messageKey": key}) + "\n")
            (sends / f"{month}.jsonl").write_text(json.dumps(
                {"event": "sent", "providerId": key, "to": ["nora@example.test"], "lists": ["parents-teama"],
                 "message": key}) + "\n")
        keys = ("key-old", "key-new", "key-newer")
        assert [ms.mail_log_shows(world.team_a, k, "parents-teama", ["relayed"]) for k in keys] == [False, True, True]
        assert [len(ms.mail_sends_of(world.team_a, k, ["parents-teama"])) for k in keys] == [0, 1, 1]
        # by its name, its list and what became of it
        assert not ms.mail_log_shows(world.team_a, "key-new", "coaches-teama", ["relayed"])
        assert not ms.mail_log_shows(world.team_a, "key-new", "parents-teama", ["released"])
        assert not ms.mail_log_shows(world.team_a, "", "parents-teama", ["relayed"])
        assert not ms.mail_log_shows(world.team_b, "key-new", "parents-teama", ["relayed"])

    def test_a_forward_is_made_once(self, world, ses, monkeypatch):
        """A message for the help address and for a list. The list's send
        fails; when the message comes round again, the forward it already
        had is not made a second time."""
        import config
        from mail import transport
        monkeypatch.setattr(config, "MAIL_BASE_DOMAIN", "breakside.test")
        monkeypatch.setattr(config, "MAIL_FORWARDS", "help=morgan.vale@example.test")
        both = ["help@breakside.test", PARENTS]
        raw = message("Nora <nora@example.test>", ", ".join(both))
        ses.fail_on = {2}
        with pytest.raises(transport.TransportError):
            deliver(raw, both)
        again = deliver(raw, both)
        assert [(r.action, r.reason) for r in again] == [("drop", "duplicate"), ("relay", None)]
        assert ses.calls == [["morgan.vale@example.test"], PARENTS_OF_A]
        # another message to the help address is forwarded as ever
        (other,) = deliver(message("Nora <nora@example.test>", both[0], message_id="<m2@example.test>"), both[0])
        assert other.action == "relay" and ses.calls[-1] == ["morgan.vale@example.test"]

    def test_a_forward_is_known_by_its_address_and_for_a_day(self, world, ses, clock, monkeypatch):
        import config
        monkeypatch.setattr(config, "MAIL_BASE_DOMAIN", "breakside.test")
        monkeypatch.setattr(config, "MAIL_FORWARDS", "help=morgan.vale@example.test, privacy=wes@example.test")
        both = ["help@breakside.test", "privacy@breakside.test"]
        raw = message("Nora <nora@example.test>", ", ".join(both))
        assert [r.action for r in deliver(raw, both)] == ["relay", "relay"]
        assert ses.calls == [["morgan.vale@example.test"], ["wes@example.test"]]
        clock.pass_(86000)
        assert [r.reason for r in deliver(raw, both)] == ["duplicate", "duplicate"]
        clock.pass_(401)
        assert [r.action for r in deliver(raw, both)] == ["relay", "relay"]

    def test_what_is_kept_in_memory_has_an_end(self, clock, monkeypatch):
        """A day, and so many: the oldest goes first."""
        from mail import relay
        assert relay._REMEMBER_SECONDS == 86400 and relay._REMEMBER_MOST == 500
        monkeypatch.setattr(relay, "_REMEMBER_MOST", 2)
        send = {"id": "ses", "recipients": ["nora@example.test"], "lists": ["parents-teama"]}
        for key in ("k1", "k2", "k3"):
            relay._forwarded[(key, "help")] = clock.time()
            relay._unrecorded[("team", key)] = {"at": clock.time(), "sends": [send]}
            clock.pass_(100)

        def known():
            relay._forget_old(clock.time())
            return [key for key, _ in relay._forwarded], [key for _, key in relay._unrecorded]

        assert known() == (["k2", "k3"], ["k2", "k3"])
        clock.pass_(86400 - 200)                                      # k2 is a day old to the second
        assert known() == (["k3"], ["k3"])
        clock.pass_(100)
        assert known() == ([], [])

    def test_players_addresses_together(self, world):
        both = [f"alice-teama@{DOMAIN}", f"bob-teama@{DOMAIN}"]
        raw = message("Nora <nora@example.test>", ", ".join(both))
        first = deliver(raw, both)
        sent = world.sent()
        assert [r.action for r in first] == ["relay", "relay"]
        assert sorted(a for send in sent for a in send) == PARENTS_OF_A       # the coach once, each parent once
        again = deliver(raw, both)
        assert [(r.action, r.reason) for r in again] == [("drop", "duplicate")] * 2 and world.sent() == sent

    def test_a_held_message_is_not_held_twice(self, world):
        raw = message("Stranger <stranger@example.test>", PARENTS)
        (first,) = deliver(raw, PARENTS)
        (second,) = deliver(raw, PARENTS)
        assert first.action == second.action == "quarantine" and first.quarantine_id == second.quarantine_id
        assert len(world.held(world.team_a)) == 1
        assert world.sent() == [["coach.a@example.test"]]             # one notice
        assert [e["action"] for e in world.log(world.team_a)] == ["quarantined"]

    def test_a_message_for_two_lists_is_held_for_each(self, world):
        both = [PARENTS, f"coaches-teama@{DOMAIN}"]
        results = deliver(message("Stranger <stranger@example.test>", ", ".join(both)), both)
        assert [r.action for r in results] == ["quarantine", "quarantine"]
        assert sorted(i["list"] for i in world.held(world.team_a)) == ["coaches-teama", "parents-teama"]

    def test_a_message_a_coach_delivered_is_not_held_again(self, world):
        from mail import relay
        raw = message("Stranger <stranger@example.test>", PARENTS)
        (held,) = deliver(raw, PARENTS)
        relay.release_quarantine(world.team_a, held.quarantine_id)
        sent = world.sent()
        (again,) = deliver(raw, PARENTS)
        assert (again.action, again.reason) == ("drop", "duplicate")
        assert world.held(world.team_a) == [] and world.sent() == sent


# =============================================================================
# How much held mail and how much of a log is kept
# =============================================================================

def stranger(n, to=PARENTS, **kwargs):
    """Message number ``n`` from an address nobody knows."""
    (result,) = deliver(message(f"Stranger {n} <stranger{n}@example.test>", to, subject=f"Offer {n}",
                                message_id=f"<s{n}@example.test>", **kwargs), to)
    return result


def parent(n, verdicts=GRAY, **kwargs):
    """Message number ``n`` from a parent of Team A, one the checks do not
    tie to the parent's address unless told otherwise."""
    (result,) = deliver(message("Nora <nora@example.test>", PARENTS, subject=f"Question {n}",
                                message_id=f"<q{n}@example.test>", **kwargs), PARENTS, verdicts=verdicts)
    return result


def junk(n, domain="bulk.test", to=PARENTS, verdicts=PASS, name="Offers", **kwargs):
    """Message number ``n`` of somebody who sends many, each from another
    address of the same domain."""
    (result,) = deliver(message(f"{name} {n} <offers{n}@{domain}>", to, subject=f"Junk {n}",
                                message_id=f"<j{n}@{domain}>", **kwargs), to, verdicts=verdicts)
    return result


class TestHeldMailHasAnEnd:
    """A held message is kept whole, as large as the mail provider accepts.
    So held mail has a limit. Past it, whoever fills the room makes the
    room: a new message takes the place of the oldest from the sender, or
    the sender's domain, that takes up most of it, and of somebody in the
    directory last of all. The log names what was discarded, and the coaches
    are told once a day."""

    BIG = "x" * 70 + "\r\n"

    def subjects(self, world):
        """What Team A holds, oldest first."""
        return [i["subject"] for i in reversed(world.held(world.team_a))]

    @pytest.fixture
    def room_for(self, monkeypatch):
        import config
        return lambda count: monkeypatch.setattr(config, "MAIL_MAX_HELD_MESSAGES", count)

    def test_so_many_messages_for_a_team(self, world, room_for):
        import config
        assert config.MAIL_MAX_HELD_MESSAGES == 500
        room_for(2)
        first, *_ = [stranger(n) for n in (1, 2)]
        third = stranger(3)
        assert (third.action, third.reason) == ("quarantine", "unknown-sender")
        assert self.subjects(world) == ["Offer 2", "Offer 3"]
        discarded, held = world.log(world.team_a)[:2]
        assert (held["action"], held["subject"], held["quarantineId"]) == ("quarantined", "Offer 3", third.quarantine_id)
        assert discarded == {**discarded, "action": "dropped", "reason": "held-mail-full", "wouldHold": "unknown-sender",
                             "quarantineId": first.quarantine_id, "subject": "Offer 1", "list": "parents-teama",
                             "from": "stranger1@example.test", "senderCheck": "pass", "sentBy": "example.test",
                             "recipients": 0}

    def test_no_more_than_there_is_room_for_and_nobody_gives_way_before(self, world, room_for):
        room_for(3)
        for n in range(1, 4):
            stranger(n)
        assert self.subjects(world) == ["Offer 1", "Offer 2", "Offer 3"]
        assert [row["action"] for row in world.log(world.team_a)] == ["quarantined"] * 3

    def test_room_again_once_a_coach_has_dealt_with_one(self, world, room_for):
        from storage import mail_storage as ms
        room_for(2)
        first = stranger(1)
        stranger(2)
        ms.remove_mail_quarantine(world.team_a, first.quarantine_id)
        stranger(3)
        assert self.subjects(world) == ["Offer 2", "Offer 3"]

    def test_somebody_who_sends_many_takes_no_other_strangers_place(self, world, room_for):
        """Fifty messages from as many addresses of one domain, all of them
        sound. A new parent, whom no list knows yet, writes once, and the
        message is there for the coaches however many follow it."""
        room_for(5)
        for n in range(20):
            junk(n)
        assert deliver(message("Tara <tara@example.test>", PARENTS, subject="May Kris join?", message_id="<t@example.test>"),
                       PARENTS)[0].reason == "unknown-sender"
        for n in range(20, 50):
            assert junk(n).action == "quarantine"
        assert self.subjects(world) == ["May Kris join?", "Junk 46", "Junk 47", "Junk 48", "Junk 49"]

    def test_nor_does_mail_that_nobody_answers_for(self, world, room_for):
        """Each from another address of another domain, and no check passes
        for any of them: together they are one sender. Beside them stay a
        stranger's message that a domain does answer for, and a parent's own,
        which no check ties to the parent."""
        room_for(6)
        for n in range(10):
            junk(n, domain=f"bulk{n}.test", verdicts=GRAY)
        assert parent(1).reason == "unverified-sender"
        assert stranger(1).reason == "unknown-sender"
        for n in range(10, 30):
            junk(n, domain=f"bulk{n}.test", verdicts=GRAY)
        assert self.subjects(world) == ["Question 1", "Offer 1", "Junk 26", "Junk 27", "Junk 28", "Junk 29"]

    def test_nor_does_mail_under_one_parents_name(self, world, room_for):
        """The address is in the directory and anybody can write it. The
        other parents' messages, no better tied to them, stay; so does the
        latest under that name."""
        room_for(4)
        for n in range(1, 8):
            parent(n)
        deliver(message("Omar <omar@example.test>", PARENTS, subject="Bob is ill", message_id="<o@example.test>"), PARENTS,
                verdicts=GRAY)
        for n in range(8, 12):
            parent(n)
        assert self.subjects(world) == ["Bob is ill", "Question 9", "Question 10", "Question 11"]

    def test_of_one_domain_the_address_that_sends_most_goes_first(self, world, room_for):
        """Many people have their mail with the same provider."""
        room_for(4)
        def write(who, n):
            deliver(message(f"{who} <{who.lower()}@mail.test>", PARENTS, subject=f"{who} {n}",
                            message_id=f"<{who}{n}@mail.test>"), PARENTS)
        for who, n in (("Tara", 1), ("Wes", 1), ("Wes", 2), ("Zoe", 1), ("Wes", 3), ("Wes", 4), ("Sam", 1)):
            write(who, n)
        assert self.subjects(world) == ["Tara 1", "Zoe 1", "Wes 4", "Sam 1"]

    def test_a_members_message_goes_last_of_all(self, world, room_for, monkeypatch):
        """Three parents' messages that the checks tie to them, held for the
        hour's limit, and strangers who fill what is left. When there is
        nobody else's left to go, the parent with the most gives way."""
        import config
        room_for(4)
        monkeypatch.setattr(config, "MAIL_TEAM_HOURLY_RECIPIENTS", 1)
        for n in (1, 2):
            assert parent(n, PASS).reason == "team-hourly-limit"
        deliver(message("Omar <omar@example.test>", PARENTS, subject="Bob is ill", message_id="<o@example.test>"), PARENTS)
        for n in range(1, 5):
            stranger(n)
        assert self.subjects(world) == ["Question 1", "Question 2", "Bob is ill", "Offer 4"]
        parent(3, PASS)
        assert self.subjects(world) == ["Question 1", "Question 2", "Bob is ill", "Question 3"]
        refused = stranger(5)
        assert (refused.action, refused.reason, refused.quarantine_id) == ("drop", "held-mail-full", None)
        row = world.log(world.team_a)[0]
        assert (row["subject"], row["reason"], row["wouldHold"]) == ("Offer 5", "held-mail-full", "unknown-sender")
        parent(4, PASS)
        assert self.subjects(world) == ["Question 2", "Bob is ill", "Question 3", "Question 4"]

    def test_of_members_the_one_who_sends_most_gives_way(self, world, room_for, monkeypatch):
        """Most parents have their mail with the same provider. That does
        not make them one sender."""
        import config
        from storage import mail_storage as ms
        room_for(6)
        monkeypatch.setattr(config, "MAIL_TEAM_HOURLY_RECIPIENTS", 1)
        for name, address in (("Tara", "tara@elsewhere.test"), ("Wes", "wes@example.test"), ("Zoe", "zoe@example.test")):
            ms.add_mail_contact(world.team_a, {"kind": "manager", "name": name, "email": address})
        for who, address, n in (("Nora", "nora@example.test", 1), ("Omar", "omar@example.test", 1), ("Wes", "wes@example.test", 1),
                                ("Zoe", "zoe@example.test", 1), ("Tara", "tara@elsewhere.test", 1),
                                ("Tara", "tara@elsewhere.test", 2), ("Tara", "tara@elsewhere.test", 3)):
            (held,) = deliver(message(f"{who} <{address}>", PARENTS, subject=f"{who} {n}", message_id=f"<{n}{address}>"), PARENTS)
            assert held.reason == "team-hourly-limit"
        assert self.subjects(world) == ["Nora 1", "Omar 1", "Wes 1", "Zoe 1", "Tara 2", "Tara 3"]

    def test_a_message_the_checks_speak_against_is_no_members(self, world, room_for):
        """Its From line names a parent, and the parent's own domain says
        the message is not theirs."""
        room_for(1)
        parent(1, {**PASS, "dmarc": "FAIL"})
        assert self.subjects(world) == ["Question 1"]
        stranger(2)
        assert self.subjects(world) == ["Offer 2"]

    def test_so_many_megabytes_for_a_team(self, world, monkeypatch):
        import config
        assert config.MAIL_MAX_HELD_MB == 100
        monkeypatch.setattr(config, "MAIL_MAX_HELD_MB", 1)
        for n in (1, 2, 3):
            assert stranger(n, body=self.BIG * 4200).action == "quarantine"      # about 0.3 MB each
        stranger(4)                                                              # a small one still fits
        assert self.subjects(world) == ["Offer 1", "Offer 2", "Offer 3", "Offer 4"]
        # more than the team may hold at all: it is not kept, and nothing goes for it
        assert parent(5, body=self.BIG * 16000).reason == "held-mail-full"
        assert len(world.held(world.team_a)) == 4
        # as many go as it takes, and no more
        assert parent(6, body=self.BIG * 7000).action == "quarantine"            # about 0.5 MB
        assert self.subjects(world) == ["Offer 3", "Offer 4", "Question 6"]

    def test_one_large_message_takes_no_small_ones_places(self, world, monkeypatch):
        """It would take up more of the room than any of those it would
        have to replace."""
        import config
        monkeypatch.setattr(config, "MAIL_MAX_HELD_MB", 1)
        for n in range(4):
            junk(n, domain=f"some{n}.test", body=self.BIG * 2800)                # about 0.2 MB each
        assert junk(5, body=self.BIG * 11000).reason == "held-mail-full"         # about 0.8 MB
        assert self.subjects(world) == ["Junk 0", "Junk 1", "Junk 2", "Junk 3"]

    @pytest.mark.parametrize("full", [{"MAIL_MAX_HELD_MB": 1}, {"MAIL_MAX_HELD_MB_SERVER": 1, "MAIL_HELD_MB_RESERVED": 0}],
                             ids=["the team's megabytes", "those of all teams"])
    def test_a_large_message_is_one_message(self, world, room_for, monkeypatch, full):
        """There are as many as there may be, small ones, each from another
        sender. A new parent asks something and sends a photo along: that is
        held like any other, and the oldest goes. When it is their size
        there is no more room for, the large one goes first."""
        import config
        room_for(4)
        for n in range(4):
            junk(n, domain=f"some{n}.test")
        assert junk(4, domain="some4.test", body=self.BIG * 35000).action == "quarantine"      # about 2.5 MB
        junk(5, domain="some5.test")
        assert self.subjects(world) == ["Junk 2", "Junk 3", "Junk 4", "Junk 5"]
        room_for(0)
        for name, value in full.items():
            monkeypatch.setattr(config, name, value)
        junk(6, domain="some6.test")
        assert self.subjects(world) == ["Junk 2", "Junk 3", "Junk 5", "Junk 6"]

    def test_so_many_megabytes_for_all_teams_together(self, world, monkeypatch):
        """And each team has some of its own, whatever the others hold."""
        import config
        from storage import mail_storage as ms
        assert (config.MAIL_HELD_MB_RESERVED, config.MAIL_MAX_HELD_MB_SERVER) == (5, 2000)
        monkeypatch.setattr(config, "MAIL_MAX_HELD_MB_SERVER", 1)
        monkeypatch.setattr(config, "MAIL_HELD_MB_RESERVED", 0)
        ms.create_mail_directory(world.team_b, "teamb", "Team B")
        assert stranger(1, to=f"teamb@{DOMAIN}", body=self.BIG * 8500).action == "quarantine"
        assert stranger(2, body=self.BIG * 8500).reason == "held-mail-full"      # nothing of the team's own to go for it
        monkeypatch.setattr(config, "MAIL_HELD_MB_RESERVED", 1)
        assert stranger(3, body=self.BIG * 8500).action == "quarantine"
        assert stranger(4, body=self.BIG * 8500).action == "quarantine"          # past its own and past the total
        assert self.subjects(world) == ["Offer 4"] and len(world.held(world.team_b)) == 1

    def test_what_a_team_holds_is_counted_once(self, world, monkeypatch):
        """Two messages of 0.4 MB, and one megabyte for everybody."""
        import config
        monkeypatch.setattr(config, "MAIL_MAX_HELD_MB_SERVER", 1)
        monkeypatch.setattr(config, "MAIL_HELD_MB_RESERVED", 0)
        for n in (1, 2, 3):
            stranger(n, body="x" * 60 + "\r\n" + ("y" * 60 + "\r\n") * 6800)
        assert self.subjects(world) == ["Offer 2", "Offer 3"]

    def test_a_pickup_player_of_the_event_is_no_stranger_to_its_list(self, world, room_for):
        from storage import mail_storage as ms
        room_for(3)
        event = ms.add_mail_event(world.team_a, {"slug": "regionals", "name": "Regionals"})
        ms.add_mail_event_contact(world.team_a, event["id"], {"kind": "player", "name": "Kris",
                                                              "email": "kris@example.test"})
        to = f"teama-regionals@{DOMAIN}"
        for n in range(5):
            junk(n, domain=f"bulk{n}.test", verdicts=GRAY)
        (result,) = deliver(message("Kris <kris@example.test>", to, subject="I can play"), to, verdicts=GRAY)
        assert result.reason == "unverified-sender" and world.held(world.team_a)[0]["knownSender"] is True
        for n in range(5, 9):
            junk(n, domain=f"bulk{n}.test", verdicts=GRAY)
        assert self.subjects(world) == ["I can play", "Junk 7", "Junk 8"]

    @pytest.mark.parametrize("verdicts, check, envelope, signed, domain", [
        (PASS, "pass", "bounces@service.test", ["other.test"], "school.test"),            # as the From line has it
        ({"spf": "PASS"}, "unverified", "x@out.service.test", [], "service.test"),        # whose server sent it
        ({"spf": "PASS", "dkim": "PASS"}, "unverified", "", ["mx.signer.test"], "signer.test"),
        ({"dkim": "PASS"}, "unverified", "x@service.test", ["mx.signer.test"], "signer.test"),
        ({"dkim": "PASS"}, "unverified", None, ["a.test", "b.test"], ""),                 # one of them: which?
        ({"dkim": "PASS"}, "unverified", None, [], ""),
        ({"dkim": "PASS"}, "unverified", None, [""], ""),
        ({"spf": "FAIL", "dkim": "GRAY"}, "unverified", "x@service.test", ["a.test"], ""),
        ({"spf": "PASS", "dmarc": "FAIL"}, "fail", "x@service.test", [], "service.test"),
        (None, None, "x@service.test", ["a.test"], ""),
    ])
    def test_which_domain_answers_for_a_message(self, verdicts, check, envelope, signed, domain):
        from mail import policy
        assert policy.answering_domain(verdicts, check, from_address="nora@mail.school.test", envelope_from=envelope,
                                       dkim_domains=signed) == domain

    @pytest.mark.parametrize("domain, holder", [
        ("example.test", "example.test"), ("mx1.out.example.test", "example.test"), ("test", "test"),
        ("mx1.example.de", "example.de"), ("example.co.uk", "example.co.uk"), ("mx1.example.co.uk", "example.co.uk"),
        ("mail.example.k12.ma.us", "example.k12.ma.us"), ("mail.com.example", "com.example"), ("co.uk", "co.uk"),
        ("mail.example.ma.us", "example.ma.us"), ("mail.example.on.ca", "example.on.ca"), ("mail.example.k12.ma.de", "ma.de"),
        ("mx1.ab.cc", "ab.cc"), ("mx1.ab.co.uk", "ab.co.uk"), ("mx1.co.co.uk", "co.co.uk"), ("mx1.abc.us", "abc.us"),
        *((f"mail.example.{shared}.br", f"example.{shared}.br") for shared in
          ("ac", "ad", "co", "com", "ed", "edu", "go", "gob", "gov", "gv", "k12", "lg", "mil", "ne", "net", "nhs", "or", "org", "sch")),
    ])
    def test_whose_a_domain_is(self, domain, holder):
        """All the hosts of one school are one sender, and two schools under
        the same co.uk are two."""
        from mail import policy
        assert policy.answering_domain({"spf": "PASS"}, "unverified", from_address="", envelope_from=f"x@{domain}") == holder

    @pytest.mark.parametrize("held, standing", [
        ({"knownSender": True, "senderCheck": "pass"}, "member"),
        ({"knownSender": True, "senderCheck": None}, "member"),
        ({"knownSender": True, "senderCheck": "unverified"}, "named"),
        ({"knownSender": True, "senderCheck": "fail"}, "named"),
        ({"knownSender": False, "senderCheck": "pass"}, "stranger"),
        # held before it was kept whether the sender is known
        ({"reason": "unknown-sender", "senderCheck": "pass"}, "stranger"),
        ({"reason": "dmarc-fail"}, "stranger"),
        ({"reason": "not-allowed-to-post"}, "member"),
    ])
    def test_how_a_team_stands_to_the_sender_of_a_held_message(self, held, standing):
        from mail import policy
        assert policy.held_standing(held) == standing

    def test_a_message_from_before_all_this_gives_way_like_the_others(self, world, room_for):
        """Its record says neither whether the sender is known nor who
        answers for it, and one has no size."""
        from storage import mail_storage as ms
        room_for(3)
        for n in (1, 2, 3):
            ms.add_mail_quarantine(world.team_a, {"list": "parents-teama", "subject": f"Old {n}",
                                                  "from": "wes@example.test", "reason": "unknown-sender"}, b"x")
        path = ms._quarantine_dir(world.team_a) / f"{world.held(world.team_a)[-1]['id']}.json"
        path.write_text(json.dumps({k: v for k, v in json.loads(path.read_text()).items() if k != "size"}))
        stranger(4)
        assert self.subjects(world) == ["Old 2", "Old 3", "Offer 4"]

    def test_mail_past_its_time_goes_when_the_next_message_is_held(self, world):
        """Nothing runs on a clock, and no coach has opened the screen."""
        from datetime import datetime, timedelta, timezone
        from storage import mail_storage as ms
        old = stranger(1)
        path = ms._quarantine_dir(world.team_a) / f"{old.quarantine_id}.json"
        item = json.loads(path.read_text())
        item["at"] = (datetime.now(timezone.utc) - timedelta(days=ms.QUARANTINE_TTL_DAYS + 1)).isoformat()
        path.write_text(json.dumps(item))
        stranger(2)
        assert self.subjects(world) == ["Offer 2"]

    def test_a_message_is_held_as_two_files_or_not_at_all(self, world, monkeypatch):
        """The disk fills between the message and its record. What was
        written is taken away again, so it takes up none of the team's room."""
        from storage import mail_storage as ms

        def full(*args, **kwargs):
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(ms, "atomic_write_json", full)
        with pytest.raises(OSError):
            deliver(message("Stranger <stranger@example.test>", PARENTS), PARENTS)
        assert ms._held(world.team_a) == (0, 0)
        assert list(ms._quarantine_dir(world.team_a).glob("*")) == []

    def test_a_stored_message_without_its_record_goes_with_the_mail_past_its_time(self, world):
        """The server stopped between the two files. Such a message is on no
        list a coach sees, and it is cleared out by the date of its file."""
        import os
        from storage import mail_storage as ms
        kept = stranger(1)
        folder = ms._quarantine_dir(world.team_a)
        old, new = folder / "mq_0000000001.eml", folder / "mq_0000000002.eml"
        for path in (old, new):
            path.write_bytes(b"x" * 1000)
        long_ago = time.time() - (ms.QUARANTINE_TTL_DAYS + 1) * 86400
        os.utime(old, (long_ago, long_ago))
        assert ms._held(world.team_a)[0] == 3
        assert ms.purge_expired_quarantine(world.team_a) == 1
        assert not old.exists() and new.exists()                      # a new one may be a message just arriving
        assert [i["id"] for i in world.held(world.team_a)] == [kept.quarantine_id]

    def test_dropped_messages_take_only_so_many_lines_of_a_teams_log_in_a_day(self, world, clock, monkeypatch):
        import config
        assert config.MAIL_MAX_UNSENT_ROWS_DAILY == 500
        monkeypatch.setattr(config, "MAIL_MAX_UNSENT_ROWS_DAILY", 2)

        def automatic(n):
            return post(n, extra=("Auto-Submitted: auto-replied",))

        results = [automatic(n) for n in (1, 2, 3)]
        assert [(r.action, r.reason) for r in results] == [("drop", "loop-auto-submitted")] * 3
        assert [bool(r.log_id) for r in results] == [True, True, False]
        assert len(world.log(world.team_a)) == 2
        clock.pass_(86401)
        assert automatic(4).log_id and len(world.log(world.team_a)) == 3

    def test_held_messages_too_and_what_one_kind_of_sender_sends_takes_no_line_from_another(self, world, monkeypatch):
        """A message past the day's lines is held like the others."""
        import config
        monkeypatch.setattr(config, "MAIL_MAX_UNSENT_ROWS_DAILY", 2)
        monkeypatch.setattr(config, "MAIL_TEAM_HOURLY_RECIPIENTS", 1)
        held = [stranger(n) for n in (1, 2, 3)]
        assert [bool(r.log_id) for r in held] == [True, True, False]
        assert all(r.quarantine_id for r in held) and len(world.held(world.team_a)) == 3
        assert [bool(parent(n).log_id) for n in (1, 2, 3)] == [True, True, False]            # under a parent's name
        assert [bool(parent(n, PASS).log_id) for n in (4, 5, 6)] == [True, True, False]      # a parent's own
        dropped = junk(1, verdicts={**PASS, "spam": "FAIL"})
        assert (dropped.reason, dropped.log_id) == ("spam", None)
        rows = [(row["subject"], row["action"]) for row in reversed(world.log(world.team_a))]
        assert rows == [(f"{what} {n}", "quarantined") for what, n in (
            ("Offer", 1), ("Offer", 2), ("Question", 1), ("Question", 2), ("Question", 4), ("Question", 5))]

    def test_a_discarded_message_takes_a_line_of_its_own_kind_of_sender(self, world, room_for, monkeypatch):
        import config
        room_for(1)
        monkeypatch.setattr(config, "MAIL_TEAM_HOURLY_RECIPIENTS", 1)
        monkeypatch.setattr(config, "MAIL_MAX_UNSENT_ROWS_DAILY", 2)
        stranger(1)                                                    # held: the strangers' first line
        parent(2, PASS)                                                # held in its place: a line for each of the two
        assert stranger(3).reason == "held-mail-full"                  # the strangers have no third
        parent(4, PASS)                                                # the parents' second, and none for "Question 2"
        assert [(row["action"], row["subject"]) for row in reversed(world.log(world.team_a))] == [
            ("quarantined", "Offer 1"), ("quarantined", "Question 2"), ("dropped", "Offer 1"), ("quarantined", "Question 4")]

    def test_a_parents_message_that_is_dropped_is_on_the_log_whatever_strangers_send(self, world, monkeypatch):
        import config
        monkeypatch.setattr(config, "MAIL_MAX_UNSENT_ROWS_DAILY", 1)
        spam = {**PASS, "spam": "FAIL"}
        assert [bool(junk(n, verdicts=spam).log_id) for n in (1, 2)] == [True, False]
        assert parent(1, spam).log_id
        assert [row["subject"] for row in world.log(world.team_a)] == ["Question 1", "Junk 1"]

    def test_a_line_that_stopped_part_way_does_not_take_the_next_one_with_it(self, world):
        """The disk was full for a moment."""
        from storage import mail_storage as ms
        ms.append_mail_log(world.team_a, {"action": "relayed", "n": 1})
        log = max((world.tmp / "mail" / world.team_a / "log").glob("*.jsonl"))
        with open(log, "a") as f:
            f.write('{"action": "relayed", "n": 2, "subj')
        ms.append_mail_log(world.team_a, {"action": "relayed", "n": 3})
        ms.append_mail_log(world.team_a, {"action": "relayed", "n": 4})
        assert [e["n"] for e in ms.read_mail_log(world.team_a, 9)] == [4, 3, 1]
        assert log.read_bytes().count(b"\n") == 4 and b"\n\n" not in log.read_bytes()
        # and so with the record of who has been sent what
        send = {"id": "p1", "recipients": ["nora@example.test"]}
        ms.record_mail_sends(world.team_a, [send], message="k", lists=["parents-teama"])
        record = max((world.tmp / "mail" / world.team_a / "delivery").glob("*.jsonl"))
        with open(record, "a") as f:
            f.write('{"event": "se')
        ms.record_mail_sends(world.team_a, [{**send, "id": "p2"}], message="k", lists=["parents-teama"])
        assert [r["providerId"] for r in ms._read_delivery(world.team_a)] == ["p1", "p2"]

    def test_the_newest_lines_of_a_long_log_are_read_from_its_end(self, world):
        from storage import mail_storage as ms
        for n in range(2000):
            ms.append_mail_log(world.team_a, {"action": "relayed", "n": n, "padding": "x" * 100})
        log = max((world.tmp / "mail" / world.team_a / "log").glob("*.jsonl"))
        assert log.stat().st_size > 4 * (1 << 16)                      # several blocks of the reader
        assert [e["n"] for e in ms.read_mail_log(world.team_a, 5)] == [1999, 1998, 1997, 1996, 1995]
        assert [e["n"] for e in ms.read_mail_log(world.team_a, 5000)] == list(range(1999, -1, -1))
        with open(log, "a") as f:
            f.write('{"action": "relayed", "n": 20')                  # a line cut off as it was written
        assert [e["n"] for e in ms.read_mail_log(world.team_a, 2)] == [1999, 1998]

    @pytest.mark.parametrize("block", [1, 2, 7, 64, 1 << 16])
    def test_reading_from_the_end_whatever_the_size_of_a_block(self, tmp_path, block):
        from storage import mail_storage as ms
        lines = [b"first", b"", b"a much longer line than any small block holds", b"last"]
        for ending in (b"\n", b""):
            path = tmp_path / "lines.txt"
            path.write_bytes(b"\n".join(lines) + ending)
            found = [line for line in ms._lines_from_the_end(path, block) if line]
            assert found == [b"last", b"a much longer line than any small block holds", b"first"]
        path.write_bytes(b"")
        assert [line for line in ms._lines_from_the_end(path, block) if line] == []


# =============================================================================
# The notice of a held message
# =============================================================================

class TestTheNoticeOfAHeldMessage:
    """Coaches get a notice when a message is held, at most so many an hour.
    The notice says which of its words are the held message's own, and it
    says when notices stop and how many messages went without one."""

    FULL = "Subject: [Held] There is no room for more held messages"

    def full(self, world):
        """The notices that say that there is no room."""
        return [send for send in world.outbox.sent() if self.FULL in flat(send["raw"].decode())]

    def test_the_coaches_are_told_once_a_day_that_there_is_no_room(self, world, clock, monkeypatch):
        """And that once which message had to go for the new one."""
        import config
        monkeypatch.setattr(config, "MAIL_MAX_HELD_MESSAGES", 1)
        monkeypatch.setattr(config, "MAIL_MAX_UNSENT_ROWS_DAILY", 1)
        for n in (1, 2, 3):
            stranger(n, body=f"Can player {n} join?")
        (full,) = self.full(world)
        assert full["recipients"] == ["coach.a@example.test"]
        notice = flat(full["raw"].decode())
        assert (f"There is no room for more held messages. To hold a new one to {PARENTS}, this older one was "
                "discarded: From: Stranger 1 <stranger1@example.test> Subject: Offer 1 Reason: the sender's address "
                "is not in the team directory The sender's name and address and the subject are the message's own "
                "words. Breakside did not write them and has not checked them.") in notice
        assert "begins" not in notice and "no readable text" not in notice
        assert "each message that is held takes the place of an older one" in notice
        assert "No further notice says so for a day" in notice
        assert f"{config.MAIL_APP_URL}?open=mail&team={world.team_a}" in notice
        assert max(len(line) for line in full["raw"].decode().split("\n\n", 1)[1].splitlines()) <= 78
        clock.pass_(86000)
        stranger(4)
        assert len(self.full(world)) == 1
        clock.pass_(401)
        stranger(5)
        assert len(self.full(world)) == 2

    def test_and_how_many_when_it_was_more_than_one(self, world, monkeypatch):
        import config
        monkeypatch.setattr(config, "MAIL_MAX_HELD_MB", 1)
        for n in (1, 2, 3):
            stranger(n, body=("x" * 70 + "\r\n") * 4200)                 # about 0.3 MB each
        parent(4, body=("x" * 70 + "\r\n") * 7000)                      # about 0.5 MB
        (full,) = self.full(world)
        assert ("To hold a new one to parents-teama@team.breakside.test, 2 older ones were discarded, this one among "
                "them: From: Stranger 1 <stranger1@example.test>") in flat(full["raw"].decode())

    def test_and_what_a_message_said_that_is_not_kept(self, world, monkeypatch):
        import config
        monkeypatch.setattr(config, "MAIL_MAX_HELD_MB", 1)
        big = "Can Kris join?\r\n\r\n" + ("x" * 70 + "\r\n") * 16000
        assert stranger(1, body=big).reason == "held-mail-full"
        (full,) = self.full(world)
        notice = flat(full["raw"].decode())
        assert f"A message to {PARENTS} was to be held for your review" in notice
        assert "no room for more held messages, so this one was not kept, and its sender has not been told" in notice
        assert "Stranger 1 <stranger1@example.test>" in notice and "It begins: Can Kris join?" in notice
        assert "The sender's name and address, the subject and the opening are the message's own words" in notice

    def test_nobody_is_told_twice_because_nobody_could_be_told_once(self, world, monkeypatch):
        """No coach has an address that takes the team's mail; when one has,
        the next message for which there is no room tells them."""
        import config
        from storage import mail_storage as ms
        monkeypatch.setattr(config, "MAIL_MAX_HELD_MESSAGES", 1)
        entry = ms.add_mail_contact(world.team_a, {"kind": "guardian", "name": "Morgan Vale",
                                                   "email": "coach.a@example.test", "playerIds": [world.alice]})
        assert post(1).action == "relay"
        tell("complaint", world.log(world.team_a)[0]["providerId"], "coach.a@example.test")
        before = len(world.sent())
        for n in (1, 2):
            stranger(n)
        assert len(world.sent()) == before
        ms.update_mail_contact(world.team_a, entry["id"], {"bounces": None})
        stranger(3)
        assert len(self.full(world)) == 1

    def test_it_says_which_words_are_the_held_messages_own(self, world):
        stranger(1, body="Can Kris still join the team for the spring season?")
        notice = flat(world.outbox.sent()[0]["raw"].decode())
        assert "Can Kris still join the team" in notice
        assert ("The sender's name and address, the subject and the opening are the message's own words. "
                "Breakside did not write them and has not checked them.") in notice

    def test_it_says_when_notices_stop_and_how_many_went_without(self, world, clock):
        from mail import relay
        most = relay.NOTIFY_MAX_PER_HOUR
        assert most == 5
        for n in range(1, most + 4):                                  # three more than get a notice
            assert stranger(n).action == "quarantine"
        notices = [flat(send["raw"].decode()) for send in world.outbox.sent()]
        assert len(notices) == most and len(world.held(world.team_a)) == most + 3
        last = "This is the last notice for about an hour"
        assert [last in notice for notice in notices] == [False] * (most - 1) + [True]
        clock.pass_(3601)
        stranger(most + 4)
        newest = flat(world.outbox.sent()[-1]["raw"].decode())
        assert len(world.outbox.sent()) == most + 1
        assert "3 more messages were held since the last notice without a notice of its own" in newest
        stranger(most + 5)
        assert "more message" not in flat(world.outbox.sent()[-1]["raw"].decode())    # said once

    def test_a_notice_the_provider_refused_is_made_up_for(self, world, ses):
        """Nobody was told of the message, so the next notice counts it."""
        sent, real = [], ses.send_email

        def send_email(**kwargs):
            answer = real(**kwargs)
            sent.append(flat(kwargs["Content"]["Raw"]["Data"].decode()))
            return answer

        ses.send_email = send_email
        ses.fail_on = {1, 2}
        for n in (1, 2):
            assert stranger(n).action == "quarantine"
        assert sent == [] and len(world.held(world.team_a)) == 2
        stranger(3)
        assert "2 more messages were held since the last notice without a notice of its own" in sent[0]

    def test_and_so_is_the_one_that_says_there_is_no_room(self, world, ses, monkeypatch):
        import config
        monkeypatch.setattr(config, "MAIL_MAX_HELD_MESSAGES", 1)
        stranger(1)                                                   # one notice
        ses.fail_on = {3}
        stranger(2)                                                   # a second, and the one that there is no room fails
        assert len(ses.calls) == 2
        stranger(3)
        assert len(ses.calls) == 4                                    # told at the next one, and once
        stranger(4)
        assert len(ses.calls) == 5

    @pytest.mark.parametrize("fails", ["build_notice", "send"])
    def test_a_message_is_held_whatever_goes_wrong_with_its_notice(self, world, monkeypatch, fails):
        """And the next notice counts it."""
        from mail import rewrite

        def broken(*args, **kwargs):
            raise RuntimeError("not today")

        with monkeypatch.context() as patch:
            patch.setattr(*{"build_notice": (rewrite, "build_notice"), "send": (world.outbox, "send")}[fails], broken)
            held = stranger(1)
        assert held.action == "quarantine" and world.held(world.team_a)[0]["id"] == held.quarantine_id
        assert world.log(world.team_a)[0]["quarantineId"] == held.quarantine_id and world.sent() == []
        stranger(2)
        assert "1 more message was held since the last notice" in flat(world.outbox.sent()[0]["raw"].decode())

    def test_a_message_held_without_a_trace_gets_one_when_it_comes_round_again(self, world, monkeypatch):
        """The disk took the message and not the line in the log. The queue
        hands the message over again: it is not held twice, and now it is on
        the log and the coaches are told, once."""
        from storage import mail_storage as ms
        raw = message("Stranger <stranger@example.test>", PARENTS)
        real = ms._append_record

        def full(*args):
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(ms, "_append_record", full)
        with pytest.raises(OSError):
            deliver(raw, PARENTS)
        (held,) = world.held(world.team_a)
        assert world.log(world.team_a) == [] and world.sent() == []
        monkeypatch.setattr(ms, "_append_record", real)
        for _ in range(3):
            (again,) = deliver(raw, PARENTS)
            assert (again.action, again.quarantine_id) == ("quarantine", held["id"])
        (row,) = world.log(world.team_a)
        assert (row["action"], row["reason"], row["quarantineId"]) == ("quarantined", "unknown-sender", held["id"])
        assert world.sent() == [["coach.a@example.test"]] and len(world.held(world.team_a)) == 1

    def test_a_repeat_past_the_days_lines_is_not_told_of_again(self, world, monkeypatch):
        """The log does not show the message, since it had no line left."""
        import config
        monkeypatch.setattr(config, "MAIL_MAX_UNSENT_ROWS_DAILY", 1)
        stranger(1)
        raw = message("Stranger <stranger@example.test>", PARENTS)
        results = [deliver(raw, PARENTS)[0] for _ in range(3)]
        assert len({r.quarantine_id for r in results}) == 1 and not any(r.log_id for r in results)
        assert len(world.outbox.sent()) == 2                           # one notice for each message

    def test_a_notice_is_plain_lines_whatever_the_reason(self, world):
        """No line of it is long enough to be broken in transit, so the
        link to the app stays in one piece."""
        import config
        (result,) = deliver(message("Nora <nora@example.test>", PARENTS), PARENTS, verdicts=GRAY)
        assert result.reason == "unverified-sender"
        raw = world.outbox.sent()[0]["raw"].decode()
        assert f"{config.MAIL_APP_URL}?open=mail&team={world.team_a}" in raw
        assert ("Deliver the message if you are sure that it is theirs. Once 3 such messages in a row from this "
                "address have been delivered, the next ones go straight through.") in flat(raw)
        body = raw.split("\n\n", 1)[1]
        assert max(len(line) for line in body.splitlines()) <= 78

    def test_a_message_that_can_be_read_two_ways_is_not_said_to_go_through_next_time(self, world):
        """The coaches are told what to do about it instead."""
        raw = message("Nora <nora@example.test>", PARENTS).replace(b"Subject:", b"Subject :")
        (result,) = deliver(raw, PARENTS, verdicts=PASS)
        assert result.reason == "unverified-sender" and world.held(world.team_a)[0]["oddHeaders"] is True
        told = flat(world.outbox.sent()[0]["raw"].decode())
        assert "straight through" not in told and "ask the person it names before you deliver it" in told

    def test_nor_is_a_strangers(self, world):
        stranger(1)
        told = flat(world.outbox.sent()[0]["raw"].decode())
        assert "straight through" not in told and "ask the person it names" not in told
        assert "oddHeaders" not in world.held(world.team_a)[0]

    def test_an_address_in_a_notice_stays_in_one_piece(self, world):
        """The names of the lists have hyphens in them, and this one does
        not fit on the line it begins on."""
        from storage import mail_storage as ms
        ms.update_mail_settings(world.team_a, slug="under15-spring-big-teama")
        address = f"coaches-parents-under15-spring-big-teama@{DOMAIN}"
        assert stranger(1, to=address).action == "quarantine"
        assert f"A message to\n{address} was" in world.outbox.sent()[0]["raw"].decode()

    def test_a_long_name_and_a_long_subject_are_wrapped_like_the_rest(self, world):
        """They are the sender's to choose, and as long as the sender likes."""
        subject = "Offer: " + " ".join(["everything must go"] * 12)
        hold_one(world, from_=f"{'Stranger ' * 12}<stranger-of-the-long-name@example.test>", subject=subject)
        raw = world.outbox.sent()[0]["raw"].decode()
        head, body = raw.split("\n\n", 1)
        assert max(len(line) for line in body.splitlines()) <= 78
        assert "Content-Transfer-Encoding: 7bit" in head
        assert f"Subject: {subject[:200]}" in flat(body) and "<stranger-of-the-long-name@example.test>" in body


# =============================================================================
# The routes that feed a message in by hand
# =============================================================================

class TestTheRoutesThatFeedAMessageInByHand:
    """They exist on a server that asks nobody to sign in (a dev backend),
    and on no other, whatever else is set."""

    def test_a_server_that_asks_for_sign_in_does_not_have_them(self, world, client, monkeypatch):
        import config
        monkeypatch.setattr(config, "DEBUG", True)
        raw = message("Nora <nora@example.test>", PARENTS)
        assert client.post("/api/mail/dev/inbound", params={"to": PARENTS}, content=raw).status_code == 404
        event = json.dumps({"notificationType": "Bounce", "mail": {"messageId": "x"},
                            "bounce": {"bounceType": "Permanent", "bouncedRecipients": []}})
        assert client.post("/api/mail/dev/event", content=event).status_code == 404
        assert world.sent() == [] and world.log(world.team_a) == []

    def test_a_dev_backend_has_them(self, world, client, monkeypatch):
        monkeypatch.setenv("BREAKSIDE_AUTH_REQUIRED", "false")
        raw = message("Nora <nora@example.test>", PARENTS)
        r = client.post("/api/mail/dev/inbound", params={"to": PARENTS}, content=raw)
        assert r.status_code == 200 and r.json()["results"][0]["action"] == "relay"
        assert world.sent() == [PARENTS_OF_A]


# =============================================================================
# Whose contacts a failed address marks
# =============================================================================

def notice_of(kind, provider_id, address):
    """A failure or complaint notice as the mail provider publishes it."""
    if kind == "complaint":
        return json.dumps({"notificationType": "Complaint", "mail": {"messageId": provider_id},
                           "complaint": {"complaintFeedbackType": "abuse",
                                         "complainedRecipients": [{"emailAddress": address}]}})
    return json.dumps({"notificationType": "Bounce", "mail": {"messageId": provider_id},
                       "bounce": {"bounceType": "Permanent" if kind == "hard" else "Transient",
                                  "bounceSubType": "General",
                                  "bouncedRecipients": [{"emailAddress": address, "diagnosticCode": f"{kind} failure"}]}})


def tell(kind, provider_id, address):
    from mail import inbound
    inbound.InboundPoller("", region="").handle_body(notice_of(kind, provider_id, address))


def mark_of(team_id, address):
    """The kinds of mark each of a team's contacts has for an address."""
    from storage import mail_storage as ms
    directory = ms.get_mail_directory(team_id)
    everyone = list(directory["contacts"]) + [c for e in directory["events"] for c in e["contacts"]]
    return [(c.get("bounces") or {}).get(address, {}).get("kind") for c in everyone if address in c["emails"]]


class TestWhoseContactsAFailedAddressMarks:
    """A failure or a complaint is about one team's message. It marks that
    team's contacts and stops that team's mail to the address; another team
    that keeps the same address is not told and not touched."""

    @pytest.fixture
    def sent_to_parents(self, world):
        """Team A has relayed a message to its parents. Team B keeps Nora's
        address as well. Returns the provider's id for A's send."""
        from storage import mail_storage as ms
        ms.create_mail_directory(world.team_b, "teamb", "Team B")
        ms.add_mail_contact(world.team_b, {"kind": "other", "name": "Nora", "email": "nora@example.test"})
        assert post(1).action == "relay"
        return world.log(world.team_a)[0]["providerId"]

    @pytest.mark.parametrize("kind", ["hard", "soft", "complaint"])
    def test_only_the_team_whose_message_it_was(self, world, sent_to_parents, kind):
        from storage import mail_storage as ms
        before = ms.get_mail_directory(world.team_b)
        tell(kind, sent_to_parents, "nora@example.test")
        assert mark_of(world.team_a, "nora@example.test") == [kind]
        assert world.log(world.team_a)[0]["action"] == ("complaint" if kind == "complaint" else "bounce")
        assert ms.get_mail_directory(world.team_b) == before and world.log(world.team_b) == []
        # Team B's own mail still reaches her
        theirs = post(2, from_="Coach B <coach.b@example.test>", to=f"teamb@{DOMAIN}")
        assert theirs.action == "relay" and world.sent()[-1] == ["coach.b@example.test", "nora@example.test"]
        # and Team A's does not, unless the failure was a passing one
        post(3)
        assert world.sent()[-1] == (PARENTS_OF_A if kind == "soft" else ["coach.a@example.test", "omar@example.test"])

    def test_a_weaker_mark_does_not_take_the_place_of_a_stronger_one(self, world, sent_to_parents):
        steps = [("soft", "soft"), ("hard", "hard"), ("soft", "hard"), ("complaint", "complaint"),
                 ("hard", "complaint"), ("soft", "complaint"), ("complaint", "complaint")]
        for told, standing in steps:
            tell(told, sent_to_parents, "nora@example.test")
            assert mark_of(world.team_a, "nora@example.test") == [standing], (told, standing)
        # every notice has its line in the log, whether or not it changed the mark
        lines = [e["reason"] for e in world.log(world.team_a) if e["action"] in ("bounce", "complaint")]
        assert list(reversed(lines)) == [told for told, _ in steps]

    def test_a_marked_address_gets_none_of_the_teams_mail_whichever_entry_it_stands_on(self, world):
        """The coach is also a parent in the directory. The mark is kept on
        the parent's entry; the coach's own entry, taken from the team's
        members, carries the same address and is left out with it."""
        from mail import directory as directory_mod
        from storage import mail_storage as ms
        parent = ms.add_mail_contact(world.team_a, {"kind": "guardian", "name": "Morgan Vale",
                                                    "email": "coach.a@example.test", "playerIds": [world.alice]})
        assert post(1).action == "relay" and world.sent()[-1] == PARENTS_OF_A
        tell("hard", world.log(world.team_a)[0]["providerId"], "coach.a@example.test")
        assert mark_of(world.team_a, "coach.a@example.test") == ["hard"]
        post(2)
        assert world.sent()[-1] == ["nora@example.test", "omar@example.test"]
        # it was the only one on the coaches' list: what is sent there waits in the app
        waits = post(3, to=f"coaches-teama@{DOMAIN}")
        assert (waits.action, waits.reason) == ("quarantine", "no-working-address")
        assert world.sent()[-1] == ["nora@example.test", "omar@example.test"]          # and no notice of it either
        # the screen says the same as the relay does
        view = directory_mod.directory_view(world.team_a)
        assert [r["email"] for r in view["lists"]["coaches"]["recipients"]] == []
        looked_up = directory_mod.lookup_address(world.team_a, "coach.a@example.test")
        assert looked_up["receives"] == [] and [c["deliverable"] for c in looked_up["contacts"]] == [False, False]
        from mail import relay
        with pytest.raises(relay.ReleaseRefused, match="clear its mark under Contacts"):
            relay.release_quarantine(world.team_a, waits.quarantine_id)
        # a coach clears the mark on the entry that has it, and the address is back on both
        ms.update_mail_contact(world.team_a, parent["id"], {"bounces": None})
        post(4)
        assert world.sent()[-1] == PARENTS_OF_A
        relay.release_quarantine(world.team_a, waits.quarantine_id)
        assert world.sent()[-1] == ["coach.a@example.test"] and world.held(world.team_a) == []

    def test_a_list_with_nobody_on_it_holds_nothing(self, world):
        """The coaches have opted out, or have left, or have no address: a
        mark that a coach could clear is not what keeps the message."""
        from mail import policy
        lists = {"coaches": {"enabled": True, "postPolicy": ["anyone"]}}
        sender = {"id": "c1", "kind": "guardian", "name": "Nora", "emails": ["nora@example.test"], "status": "active"}
        coach = {"id": "c2", "kind": "coach", "name": "Morgan Vale", "emails": ["coach.a@example.test"], "status": "active"}
        marked = {"bounces": {"coach.a@example.test": {"kind": "hard"}}}

        def outcome(**changes):
            decision = policy.decide({"slug": "teama", "lists": lists}, "coaches", None, "nora@example.test",
                                     [sender, {**coach, **changes}])
            return decision.action, decision.reason

        assert outcome() == ("relay", None) and outcome(**marked) == ("quarantine", "no-working-address")
        for nobody in ({"optOut": ["coaches"]}, {"status": "paused"}, {"status": "alumni"}, {"emails": []}):
            assert outcome(**nobody) == outcome(**nobody, **marked) == ("drop", "no-recipients")

    def test_a_newer_mark_of_the_same_weight_takes_the_older_ones_place(self, world, sent_to_parents):
        from storage import mail_storage as ms
        for detail in ("mailbox full", "no such user"):
            ms.record_mail_bounce("nora@example.test", "hard", detail, provider_id=sent_to_parents)
        (nora,) = [c for c in ms.get_mail_directory(world.team_a)["contacts"] if c["name"] == "Nora"]
        assert nora["bounces"]["nora@example.test"]["detail"] == "no such user"

    def test_a_mark_is_shown_and_cleared_on_every_entry_that_has_the_address(self, world):
        """Tara was in the directory last season, and the mark is on that
        entry. The coach adds her again and sees on the new entry why she
        gets nothing; clearing it there clears it."""
        from mail import directory as directory_mod
        from storage import mail_storage as ms
        old = ms.add_mail_contact(world.team_a, {"kind": "other", "name": "Tara", "email": "tara@example.test"})
        to = f"teama@{DOMAIN}"
        assert post(1, to=to).action == "relay"
        tell("hard", world.log(world.team_a)[0]["providerId"], "tara@example.test")
        ms.update_mail_contact(world.team_a, old["id"], {"status": "alumni"})
        new = ms.add_mail_contact(world.team_a, {"kind": "guardian", "name": "Tara", "playerIds": [world.alice],
                                                 "emails": ["tara@example.test", "tara.two@example.test"]})
        event = ms.add_mail_event(world.team_a, {"slug": "regionals", "name": "Regionals"})
        ms.add_mail_event_contact(world.team_a, event["id"], {"kind": "player", "name": "Tara",
                                                              "email": "tara@example.test"})

        def shown():
            view = directory_mod.directory_view(world.team_a)
            entries = [c for c in view["contacts"] if c["name"] == "Tara"] + view["events"][0]["contacts"]
            return [{address: mark["kind"] for address, mark in c["bounces"].items()} for c in entries]

        assert shown() == [{"tara@example.test": "hard"}] * 3
        assert mark_of(world.team_a, "tara@example.test") == ["hard", None, None]          # kept once
        post(2, to=to)
        assert "tara@example.test" not in world.sent()[-1] and "tara.two@example.test" in world.sent()[-1]
        ms.update_mail_contact(world.team_a, new["id"], {"bounces": None})
        assert shown() == [{}] * 3 and mark_of(world.team_a, "tara@example.test") == [None] * 3
        post(3, to=to)
        assert "tara@example.test" in world.sent()[-1]

    def test_a_mark_is_cleared_from_whichever_entry_has_the_address(self, world):
        """The marks came to be on a guardian, or on an event list's own
        entry. Clearing them from the other takes them off both, and leaves
        the mark of an address that the other does not have."""
        from storage import mail_storage as ms
        both = ["tara@example.test", "tara.two@example.test"]
        guardian = ms.add_mail_contact(world.team_a, {"kind": "guardian", "name": "Tara", "playerIds": [world.alice],
                                                      "emails": both})
        event = ms.add_mail_event(world.team_a, {"slug": "regionals", "name": "Regionals"})
        assert post(1).action == "relay"
        first = world.log(world.team_a)[0]["providerId"]
        for address in both:
            tell("hard", first, address)
        entry = ms.add_mail_event_contact(world.team_a, event["id"], {"kind": "player", "name": "Tara",
                                                                      "email": both[0]})
        assert mark_of(world.team_a, both[0]) == ["hard", None]
        ms.update_mail_event_contact(world.team_a, event["id"], entry["id"], {"notes": "called"})     # clears nothing
        assert mark_of(world.team_a, both[0]) == ["hard", None]
        ms.update_mail_event_contact(world.team_a, event["id"], entry["id"], {"bounces": None})
        assert mark_of(world.team_a, both[0]) == [None, None] and mark_of(world.team_a, both[1]) == ["hard"]

        tell("hard", first, both[0])                                  # both entries have it now
        assert mark_of(world.team_a, both[0]) == ["hard", "hard"]
        ms.update_mail_contact(world.team_a, guardian["id"], {"bounces": None})
        assert mark_of(world.team_a, both[0]) == [None, None] and mark_of(world.team_a, both[1]) == [None]

    def test_clearing_one_address_leaves_the_marks_of_others(self, world, sent_to_parents):
        from storage import mail_storage as ms
        for address in ("nora@example.test", "omar@example.test"):
            tell("hard", sent_to_parents, address)
        (nora,) = [c for c in ms.get_mail_directory(world.team_a)["contacts"] if c["name"] == "Nora"]
        ms.update_mail_contact(world.team_a, nora["id"], {"bounces": None})
        assert mark_of(world.team_a, "nora@example.test") == [None]
        assert mark_of(world.team_a, "omar@example.test") == ["hard"]
        ms.update_mail_contact(world.team_a, nora["id"], {"notes": "called"})              # clears nothing
        assert mark_of(world.team_a, "omar@example.test") == ["hard"]

    def test_a_coachs_own_entry_does_not_offer_to_clear_a_mark(self, world):
        """It comes from the team's members and is not in the directory; the
        entry that is, and has the mark, shows it."""
        from mail import directory as directory_mod
        from storage import mail_storage as ms
        ms.add_mail_contact(world.team_a, {"kind": "guardian", "name": "Morgan Vale",
                                           "email": "coach.a@example.test", "playerIds": [world.alice]})
        assert post(1).action == "relay"
        tell("hard", world.log(world.team_a)[0]["providerId"], "coach.a@example.test")
        view = directory_mod.directory_view(world.team_a)["contacts"]
        assert {c["kind"]: bool(c["bounces"]) for c in view if "coach.a@example.test" in c["emails"]} \
            == {"coach": False, "guardian": True}

    def test_the_notice_of_a_held_message_leaves_a_marked_address_out_as_well(self, world):
        """The coach's address has reported the team's mail. A message held
        afterwards waits in the app; no notice goes to that address."""
        from storage import mail_storage as ms
        ms.add_mail_contact(world.team_a, {"kind": "guardian", "name": "Morgan Vale",
                                           "email": "coach.a@example.test", "playerIds": [world.alice]})
        assert post(1).action == "relay"
        tell("complaint", world.log(world.team_a)[0]["providerId"], "coach.a@example.test")
        before = len(world.sent())
        hold_one(world)
        assert len(world.sent()) == before and len(world.held(world.team_a)) == 1

    def test_a_mark_on_an_event_lists_own_contact_counts_for_the_whole_team(self, world):
        from storage import mail_storage as ms
        event = ms.add_mail_event(world.team_a, {"slug": "regionals", "name": "Regionals", "playerIds": [world.alice]})
        ms.add_mail_event_contact(world.team_a, event["id"], {"kind": "player", "name": "Kris",
                                                              "email": "kris@example.test"})
        to = f"teama-regionals@{DOMAIN}"
        assert post(1, to=to).action == "relay"
        assert world.sent()[-1] == ["coach.a@example.test", "kris@example.test", "nora@example.test"]
        tell("complaint", world.log(world.team_a)[0]["providerId"], "kris@example.test")
        # the same address, written into the team's directory afterwards
        ms.add_mail_contact(world.team_a, {"kind": "other", "name": "Kris", "email": "kris@example.test"})
        nationals = ms.add_mail_event(world.team_a, {"slug": "nationals", "name": "Nationals"})
        ms.add_mail_event_contact(world.team_a, nationals["id"], {"kind": "player", "name": "Kris",
                                                                  "email": "kris@example.test"})
        # what the screen says of who gets what is what the relay does
        from mail import directory as directory_mod
        view = directory_mod.directory_view(world.team_a)
        shown = [view["lists"]["all"], *view["events"]]
        assert len(shown) == 3 and all(entry["recipients"] for entry in shown)
        assert "kris@example.test" not in [r["email"] for entry in shown for r in entry["recipients"]]
        ms.add_mail_contact(world.team_a, {"kind": "guardian", "name": "Kris", "email": "kris@example.test",
                                           "playerIds": [world.bob]})
        looked_up = directory_mod.lookup_address(world.team_a, "kris@example.test")
        assert looked_up["receives"] == [] and [c["deliverable"] for c in looked_up["contacts"]] == [False, False]
        assert looked_up["playerAddresses"] == []
        assert [(e["slug"], e["receives"]) for e in looked_up["events"]] == [("regionals", False), ("nationals", False)]
        post(4, to=f"bob-teama@{DOMAIN}")
        assert "kris@example.test" not in [address for send in world.sent()[-2:] for address in send]
        post(2, to=f"teama@{DOMAIN}")
        assert "kris@example.test" not in world.sent()[-1]
        post(3, to=to)
        assert world.sent()[-1] == ["coach.a@example.test", "nora@example.test"]


# =============================================================================
# The other spelling of the addresses
# =============================================================================

class TestTheOtherSpellingOfTheAddresses:
    """With a base domain set, every list has a second address
    (``parents@teama.<base>``). It is the same list, and the rules are the
    same for it."""

    @pytest.fixture
    def spelled(self, world, monkeypatch):
        import config
        monkeypatch.setattr(config, "MAIL_BASE_DOMAIN", "breakside.test")
        monkeypatch.setattr(config, "MAIL_ADDRESS_STYLE", "subdomain")
        return "parents@teama.breakside.test"

    def test_a_message_to_both_is_one_message_to_one_list(self, world, spelled):
        both = [PARENTS, spelled]
        raw = message("Nora <nora@example.test>", ", ".join(both))
        assert [r.action for r in deliver(raw, both)] == ["relay"]
        assert [(r.action, r.reason) for r in deliver(raw, spelled)] == [("drop", "duplicate")]
        assert world.sent() == [PARENTS_OF_A]

    def test_a_held_message_is_delivered_from_it(self, world, spelled):
        from mail import relay
        item = hold_one(world, to=spelled)
        notice = flat(world.outbox.sent()[0]["raw"].decode())
        assert f"A message to {spelled} was held" in notice and world.held(world.team_a)[0]["list"] == "parents-teama"
        (result,) = relay.release_quarantine(world.team_a, item)
        assert (result.action, result.address) == ("relay", spelled) and world.sent()[1:] == [PARENTS_OF_A]

    def test_the_limits_and_the_check_do_not_look_at_the_spelling(self, world, spelled, monkeypatch):
        import config
        monkeypatch.setattr(config, "MAIL_TEAM_HOURLY_RECIPIENTS", 5)
        assert post(1).action == "relay"
        assert post(2, to=spelled).reason == "team-hourly-limit"
        (result,) = deliver(message("Omar <omar@example.test>", spelled), spelled, verdicts=GRAY)
        assert result.reason == "unverified-sender"

    def test_a_players_address_stays_with_the_players_team(self, world, client, spelled):
        """``alice@teama.<base>`` is ``alice-teama@``, whatever another team
        would like to be called."""
        act_as(COACH_B)
        r = client.post(f"/api/teams/{world.team_b}/mail", json={"slug": "alice-teama"})
        assert r.status_code == 409
        to = "alice@teama.breakside.test"
        (result,) = deliver(message("Nora <nora@example.test>", to), to)
        assert (result.action, result.team_id) == ("relay", world.team_a)
