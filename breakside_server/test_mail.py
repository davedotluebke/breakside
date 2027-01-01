"""
Team mailing lists, end to end against an isolated data dir: storage, the
relay with a file outbox, the coach-only API, the queue poller with fake AWS
clients, and the erasure hooks. Run: python -m pytest test_mail.py -v
"""
import itertools
import json
import os

import pytest
from fastapi.testclient import TestClient

COACH = {"id": "mail-coach", "email": "coach@x.test", "role": "authenticated"}
COACH2 = {"id": "mail-coach-2", "email": "coach2@x.test", "role": "authenticated"}
VIEWER = {"id": "mail-viewer", "email": "parent-viewer@x.test", "role": "authenticated"}
OUTSIDER = {"id": "mail-outsider", "email": "out@x.test", "role": "authenticated"}
DOMAIN = "team.breakside.pro"


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Isolated data dir seeded with one team, two coaches, a viewer, three
    players; mail configured with slug ``cudo``, a file-outbox transport."""
    import config
    from storage import (team_storage, player_storage, user_storage, membership_storage,
                         index_storage, mail_storage, tombstones, event_storage)
    from mail import transport

    patches = [
        (config, "DATA_DIR", tmp_path),
        (config, "TEAMS_DIR", tmp_path / "teams"),
        (config, "PLAYERS_DIR", tmp_path / "players"),
        (config, "USERS_DIR", tmp_path / "users"),
        (config, "MEMBERSHIPS_DIR", tmp_path / "memberships"),
        (config, "INDEX_FILE", tmp_path / "index.json"),
        (config, "EVENTS_DIR", tmp_path / "events"),
        (event_storage, "EVENTS_DIR", tmp_path / "events"),
        (config, "MAIL_DIR", tmp_path / "mail"),
        (config, "MAIL_OUTBOX_DIR", tmp_path / "outbox"),
        (config, "MAIL_TRANSPORT", "file"),
        (config, "MAIL_DOMAIN", DOMAIN),
        (team_storage, "TEAMS_DIR", tmp_path / "teams"),
        (player_storage, "PLAYERS_DIR", tmp_path / "players"),
        (user_storage, "USERS_DIR", tmp_path / "users"),
        (membership_storage, "MEMBERSHIPS_DIR", tmp_path / "memberships"),
        (membership_storage, "INDEX_FILE", tmp_path / "memberships" / "_index.json"),
        (index_storage, "INDEX_FILE", tmp_path / "index.json"),
        (index_storage, "GAMES_DIR", tmp_path / "games"),
        (index_storage, "TEAMS_DIR", tmp_path / "teams"),
        (index_storage, "PLAYERS_DIR", tmp_path / "players"),
        (mail_storage, "MAIL_DIR", tmp_path / "mail"),
        # The erasure tests record tombstones; keep them out of the repo's data/.
        (tombstones, "ERASED_FILE", tmp_path / "erased.json"),
    ]
    saved = [(mod, name, getattr(mod, name)) for mod, name, _ in patches]
    for mod, name, value in patches:
        if name.endswith("_DIR") and hasattr(value, "mkdir"):
            value.mkdir(parents=True, exist_ok=True)
        setattr(mod, name, value)
    monkeypatch.setenv("BREAKSIDE_AUTH_REQUIRED", "true")
    monkeypatch.delenv("BREAKSIDE_MAIL_QUEUE_URL", raising=False)

    for u in (COACH, COACH2, VIEWER, OUTSIDER):
        user_storage.create_or_update_user(u["id"], u["email"], u["email"].split("@")[0])
    user_storage.update_user(COACH["id"], {"displayName": "Coach Dave"})
    alice = player_storage.save_player({"name": "Alice Smith"})
    bob = player_storage.save_player({"name": "Bob Jones"})
    alice2 = player_storage.save_player({"name": "Alice Wong"})
    team_id = team_storage.save_team({"name": "CUDO Mixed", "playerIds": [alice, bob, alice2]})
    other_team = team_storage.save_team({"name": "Other Team", "playerIds": []})
    membership_storage.create_membership(team_id, COACH["id"], "coach")
    membership_storage.create_membership(team_id, COACH2["id"], "coach")
    membership_storage.create_membership(team_id, VIEWER["id"], "viewer")
    membership_storage.create_membership(other_team, OUTSIDER["id"], "coach")
    index_storage.rebuild_index()

    outbox = transport.FileTransport(tmp_path / "outbox")
    transport.set_transport(outbox)

    yield {"team_id": team_id, "other_team": other_team, "alice": alice, "bob": bob,
           "alice2": alice2, "outbox": outbox, "tmp": tmp_path}

    from main import app
    app.dependency_overrides.clear()
    transport.set_transport(None)
    for mod, name, original in saved:
        setattr(mod, name, original)


@pytest.fixture
def configured(env):
    """env plus a directory: slug cudo, player aliases, two guardians for
    Alice Smith (mom, dad — dad also Bob's), Bob with his own email, a manager."""
    from storage import mail_storage
    from mail import directory as directory_mod
    mail_storage.create_mail_directory(env["team_id"], "cudo", "CUDO")
    directory_mod.ensure_player_aliases(env["team_id"])
    add = lambda c: mail_storage.add_mail_contact(env["team_id"], c)
    env["mom"] = add({"kind": "guardian", "name": "Mom Smith", "email": "mom@x.test", "playerIds": [env["alice"]]})
    env["dad"] = add({"kind": "guardian", "name": "Dad Smith", "email": "dad@x.test", "playerIds": [env["alice"], env["bob"]]})
    env["mgr"] = add({"kind": "manager", "name": "Carol Manager", "email": "carol@x.test"})
    d = mail_storage.get_mail_directory(env["team_id"])
    bob_contact = next(c for c in d["contacts"] if c["kind"] == "player" and c["playerIds"] == [env["bob"]])
    mail_storage.update_mail_contact(env["team_id"], bob_contact["id"], {"email": "bob@x.test"})
    env["directory"] = mail_storage.get_mail_directory(env["team_id"])
    return env


def raw_mail(from_, to, subject="Carpool Saturday", extra=(), body="See you at 8."):
    lines = [f"From: {from_}", f"To: {to}", f"Subject: {subject}", "Message-ID: <m1@x.test>",
             "Date: Mon, 1 Sep 2026 10:00:00 -0400", *extra, "Content-Type: text/plain; charset=utf-8", "", body, ""]
    return "\r\n".join(lines).encode()


def sent_to(outbox):
    return [sorted(e["recipients"]) for e in outbox.sent()]


_list_sends = itertools.count(1)


def fails_at(team_id, address, kind="hard", detail="", list_key="parents-cudo"):
    """A failure notice for ``address``, about a list message the team has on
    record as sent to it. Returns what ``record_mail_bounce`` answers: how
    many contacts were marked. A notice about any other mail marks nothing
    (TestANoticeAboutMailNotSentHere), so a test that wants a mark needs the
    send first."""
    from storage import mail_storage as ms
    provider_id = f"ses-list-{next(_list_sends)}"
    ms.record_mail_sends(team_id, [{"id": provider_id, "recipients": [address]}], lists=[list_key])
    return ms.record_mail_bounce(address, kind, detail, provider_id=provider_id)


# =============================================================================
# Storage
# =============================================================================

class TestStorage:
    def test_create_and_slug_uniqueness(self, env):
        from storage import mail_storage as ms
        ms.create_mail_directory(env["team_id"], "cudo", "CUDO")
        assert ms.resolve_mail_slug("cudo") == env["team_id"]
        with pytest.raises(ValueError):
            ms.create_mail_directory(env["other_team"], "cudo", "Other")
        with pytest.raises(ValueError):
            ms.create_mail_directory(env["team_id"], "again", "CUDO")
        ms.update_mail_settings(env["team_id"], slug="cudo-mixed", display_name="CUDO Mixed")
        assert ms.resolve_mail_slug("cudo") is None
        assert ms.resolve_mail_slug("cudo-mixed") == env["team_id"]
        assert ms.get_mail_slug_for_team(env["team_id"]) == "cudo-mixed"
        assert ms.delete_mail_directory(env["team_id"]) is True
        assert ms.resolve_mail_slug("cudo-mixed") is None and ms.get_mail_directory(env["team_id"]) is None

    def test_defaults(self, configured):
        lists = configured["directory"]["lists"]
        assert lists["all"]["postPolicy"] == ["coach", "manager", "guardian"] and lists["all"]["replyTo"] == "coaches"
        assert lists["players"]["enabled"] is False
        assert lists["coaches"]["postPolicy"] == ["anyone"]
        assert lists["parents"]["subjectTag"] == "[CUDO Parents]"

    def test_aliases_from_roster(self, configured):
        players = {c["name"]: c["alias"] for c in configured["directory"]["contacts"] if c["kind"] == "player"}
        assert players == {"Alice Smith": "alice", "Alice Wong": "alice-w", "Bob Jones": "bob"}
        from mail import directory as dm
        assert dm.ensure_player_aliases(configured["team_id"]) == []   # idempotent

    def test_contact_validation(self, configured):
        from storage import mail_storage as ms
        tid = configured["team_id"]
        for bad in (
            {"kind": "guardian", "name": "X", "email": "x@x.test"},                       # no player
            {"kind": "manager", "name": "X"},                                              # no email
            {"kind": "manager", "name": "X", "email": "not-an-email"},
            {"kind": "manager", "name": "X", "email": "y@x.test", "alias": "y"},           # alias on non-player
            {"kind": "player", "name": "Alice Smith", "playerIds": [configured["alice"]], "alias": "zz"},  # dup player
            {"kind": "player", "name": "New Kid", "playerIds": ["New-1"], "alias": "alice"},   # dup alias
            {"kind": "manager", "name": "Carol Again", "email": "carol@x.test"},            # dup email+kind
            {"kind": "wizard", "name": "X", "email": "w@x.test"},
        ):
            with pytest.raises(ValueError):
                ms.add_mail_contact(tid, bad)
        # same email, different kind is fine (a parent who also manages)
        ms.add_mail_contact(tid, {"kind": "guardian", "name": "Carol Manager", "email": "carol@x.test",
                                  "playerIds": [configured["bob"]]})
        with pytest.raises(ValueError):
            ms.update_mail_contact(tid, configured["mom"]["id"], {"status": "gone"})
        with pytest.raises(ValueError):
            ms.update_mail_contact(tid, configured["mom"]["id"], {"optOut": ["nope"]})
        assert ms.update_mail_contact(tid, "mc_missing", {"name": "x"}) is None
        assert ms.remove_mail_contact(tid, "mc_missing") is False

    def test_list_updates(self, configured):
        from storage import mail_storage as ms
        tid = configured["team_id"]
        s = ms.update_mail_list(tid, "players", {"enabled": True, "postPolicy": ["anyone", "coach"], "subjectTag": " [P] ", "replyTo": "author"})
        assert s == {"enabled": True, "postPolicy": ["anyone"], "subjectTag": "[P]", "replyTo": "author"}
        for bad in ({"postPolicy": []}, {"postPolicy": ["ghost"]}, {"replyTo": "me"}, {"subjectTag": "x" * 41}):
            with pytest.raises(ValueError):
                ms.update_mail_list(tid, "all", bad)
        with pytest.raises(ValueError):
            ms.update_mail_list(tid, "nope", {"enabled": True})

    def test_log_and_quarantine(self, configured):
        from storage import mail_storage as ms
        tid = configured["team_id"]
        for i in range(5):
            ms.append_mail_log(tid, {"action": "relayed", "list": "cudo", "subject": f"s{i}", "recipients": 1})
        entries = ms.read_mail_log(tid, limit=3)
        assert [e["subject"] for e in entries] == ["s4", "s3", "s2"]
        item = ms.add_mail_quarantine(tid, {"list": "parents-cudo", "from": "a@x.test", "subject": "held", "reason": "unknown-sender"}, b"raw bytes")
        assert ms.list_mail_quarantine(tid)[0]["id"] == item["id"] and item["size"] == 9
        meta, raw = ms.get_mail_quarantine(tid, item["id"])
        assert raw == b"raw bytes" and meta["reason"] == "unknown-sender"
        assert ms.purge_expired_quarantine(tid, days=14) == 0
        assert ms.purge_expired_quarantine(tid, days=-1) == 1
        assert ms.get_mail_quarantine(tid, item["id"]) is None

    def test_bounce_recording(self, configured):
        from storage import mail_storage as ms
        tid = configured["team_id"]
        assert fails_at(tid, "DAD@x.test", "hard", "550 no such user") == 1
        dad = ms.get_mail_contact(tid, configured["dad"]["id"])
        assert dad["bounces"]["dad@x.test"]["kind"] == "hard"
        assert ms.read_mail_log(tid, 1)[0]["action"] == "bounce"
        ms.update_mail_contact(tid, dad["id"], {"bounce": None})          # old clear form still accepted
        assert ms.get_mail_contact(tid, dad["id"])["bounces"] == {}
        assert fails_at(tid, "nobody@x.test") == 0                        # sent to, but nobody's contact

    def test_multiple_addresses(self, configured):
        from storage import mail_storage as ms
        tid = configured["team_id"]
        gran = ms.add_mail_contact(tid, {"kind": "guardian", "name": "Gran", "email": "Gran@x.test, gran2@x.test; gran3@x.test",
                                         "playerIds": [configured["alice"]]})
        assert gran["emails"] == ["gran@x.test", "gran2@x.test", "gran3@x.test"] and gran["email"] == "gran@x.test"
        with pytest.raises(ValueError):   # shares one address with an existing guardian
            ms.add_mail_contact(tid, {"kind": "guardian", "name": "Dup", "emails": ["new@x.test", "gran2@x.test"], "playerIds": [configured["bob"]]})
        with pytest.raises(ValueError):
            ms.add_mail_contact(tid, {"kind": "manager", "name": "Bad", "emails": "ok@x.test, not-an-address"})
        assert fails_at(tid, "gran2@x.test") == 1
        gran = ms.update_mail_contact(tid, gran["id"], {"emails": ["gran@x.test", "gran3@x.test"]})   # dropped address takes its bounce along
        assert gran["emails"] == ["gran@x.test", "gran3@x.test"] and gran["bounces"] == {}
        bob = next(c for c in ms.get_mail_directory(tid)["contacts"] if c["kind"] == "player" and c["playerIds"] == [configured["bob"]])
        bob = ms.update_mail_contact(tid, bob["id"], {"emails": "bob@x.test bob.school@x.test"})
        assert bob["emails"] == ["bob@x.test", "bob.school@x.test"]
        bob = ms.update_mail_contact(tid, bob["id"], {"emails": ""})
        assert bob["emails"] == [] and bob["email"] is None

    def test_lookup_address_explains_a_second_address(self, configured):
        """The directory search's "who is this address?" answer. A parent
        entered as the second address on their partner's card is found,
        with the position that explains why the list never showed a row
        under their own name."""
        from storage import mail_storage as ms
        from mail import directory as dm
        tid = configured["team_id"]
        ms.update_mail_contact(tid, configured["mom"]["id"], {"emails": "mom@x.test, mom.work@x.test"})
        r = dm.lookup_address(tid, " Mom.Work@x.test ")
        assert r["email"] == "mom.work@x.test" and r["configured"] is True
        assert [(c["name"], c["kind"], c["addressIndex"], c["addressCount"], c["playerNames"]) for c in r["contacts"]] \
            == [("Mom Smith", "guardian", 2, 2, ["Alice Smith"])]
        assert r["senderKinds"] == ["guardian"]
        assert r["mayPost"] == ["all", "parents", "coaches", "staff"]       # default policies; players list is off
        assert r["receives"] == ["all", "parents"]
        assert [p["playerName"] for p in r["playerAddresses"]] == ["Alice Smith"]
        assert r["mayPostToPlayerAddresses"] is True
        assert r["member"] is None
        # Dad is on two players' addresses; a coach is a member too.
        dad = dm.lookup_address(tid, "dad@x.test")
        assert sorted(p["playerName"] for p in dad["playerAddresses"]) == ["Alice Smith", "Bob Jones"]
        coach = dm.lookup_address(tid, "coach@x.test")
        assert coach["contacts"][0]["derived"] is True and coach["member"]["role"] == "coach"
        assert coach["receives"] == ["all", "parents", "coaches", "staff"]
        # A paused contact still carries the address but may not post and gets nothing.
        ms.update_mail_contact(tid, configured["mom"]["id"], {"status": "paused"})
        paused = dm.lookup_address(tid, "mom.work@x.test")
        assert paused["contacts"][0]["status"] == "paused" and paused["contacts"][0]["deliverable"] is False
        assert paused["mayPost"] == [] and paused["receives"] == [] and paused["playerAddresses"] == []
        # Unknown address: nothing, but a team member with that address is named.
        nobody = dm.lookup_address(tid, "parent-viewer@x.test")
        assert nobody["contacts"] == [] and nobody["mayPost"] == [] and nobody["receives"] == []
        assert nobody["member"]["role"] == "viewer"
        assert dm.lookup_address(configured["other_team"], "x@x.test") == {"email": "x@x.test", "configured": False}

    def test_legacy_single_email_directory_reads_cleanly(self, configured):
        """A directory written before multi-address support (one ``email``,
        one ``bounce``) needs no migration."""
        import json
        from storage import mail_storage as ms
        from mail import policy, relay
        tid = configured["team_id"]
        path = ms._directory_file(tid)
        raw = json.loads(path.read_text())
        for c in raw["contacts"]:
            c.pop("emails", None); c.pop("bounces", None)
            c["bounce"] = {"at": "x", "kind": "soft", "detail": "greylisted"} if c["name"] == "Mom Smith" else None
        path.write_text(json.dumps(raw))
        d = ms.get_mail_directory(tid)
        mom = next(c for c in d["contacts"] if c["name"] == "Mom Smith")
        assert mom["emails"] == ["mom@x.test"] and mom["email"] == "mom@x.test"
        assert mom["bounces"] == {"mom@x.test": {"at": "x", "kind": "soft", "detail": "greylisted"}} and "bounce" not in mom
        assert policy.find_contacts_by_email(d["contacts"], "mom@x.test")[0]["name"] == "Mom Smith"
        r = relay.process_inbound(raw_mail("dad@x.test", f"parents-cudo@{DOMAIN}"), envelope_recipients=[f"parents-cudo@{DOMAIN}"])
        assert r[0].action == "relay" and "mom@x.test" in configured["outbox"].sent()[-1]["recipients"]


# =============================================================================
# Relay
# =============================================================================

class TestRelay:
    def test_parent_post_to_parents(self, configured):
        from mail import relay
        from storage import mail_storage as ms
        results = relay.process_inbound(raw_mail("Mom Smith <mom@x.test>", f"parents-cudo@{DOMAIN}"),
                                        envelope_recipients=[f"parents-cudo@{DOMAIN}"], source="test")
        assert [r.action for r in results] == ["relay"]
        assert results[0].recipients == 5
        sends = configured["outbox"].sent()
        assert len(sends) == 1
        assert sends[0]["from"] == f"parents-cudo@{DOMAIN}"
        # the author is on the envelope too (Gmail merges it with her Sent copy)
        assert sorted(sends[0]["recipients"]) == ["carol@x.test", "coach2@x.test", "coach@x.test", "dad@x.test", "mom@x.test"]
        head = sends[0]["raw"].split(b"\r\n\r\n")[0].decode()
        assert f"From: Mom Smith via Parents CUDO <parents-cudo@{DOMAIN}>" in head
        assert "Subject: [CUDO Parents] Carpool Saturday" in head
        assert f"Reply-To: Parents CUDO <parents-cudo@{DOMAIN}>" in head
        assert f"To: parents-cudo@{DOMAIN}" in head
        entry = ms.read_mail_log(configured["team_id"], 1)[0]
        assert entry["action"] == "relayed" and entry["recipients"] == 5 and entry["senderKinds"] == ["guardian"]

    def test_all_list_reply_to_coaches_and_player_blocked(self, configured):
        from mail import relay
        results = relay.process_inbound(raw_mail("Dad <dad@x.test>", f"cudo@{DOMAIN}"), envelope_recipients=[f"cudo@{DOMAIN}"])
        assert results[0].action == "relay"
        head = configured["outbox"].sent()[-1]["raw"].split(b"\r\n\r\n")[0].decode()
        assert f"Reply-To: Coaches CUDO <coaches-cudo@{DOMAIN}>" in head
        assert sorted(configured["outbox"].sent()[-1]["recipients"]) == ["bob@x.test", "carol@x.test", "coach2@x.test", "coach@x.test", "dad@x.test", "mom@x.test"]
        results = relay.process_inbound(raw_mail("Bob <bob@x.test>", f"cudo@{DOMAIN}"), envelope_recipients=[f"cudo@{DOMAIN}"])
        assert (results[0].action, results[0].reason) == ("quarantine", "not-allowed-to-post")

    def test_unknown_sender_quarantined_and_coaches_notified(self, configured):
        import config
        from mail import relay
        from storage import mail_storage as ms
        body = ("Hi Coach Pat, can you call me about Saturday's carpool?\r\n\r\n"
                "On Mon, Sep 1, 2026 at 9:00 AM Coach Pat <coach@x.test> wrote:\r\n"
                "> Carpool list attached, please reply with your slot.\r\n")
        results = relay.process_inbound(raw_mail("Stranger <stranger@x.test>", f"parents-cudo@{DOMAIN}", subject="Buy stuff", body=body),
                                        envelope_recipients=[f"parents-cudo@{DOMAIN}"])
        assert (results[0].action, results[0].reason) == ("quarantine", "unknown-sender")
        held = ms.list_mail_quarantine(configured["team_id"])
        assert len(held) == 1 and held[0]["from"] == "stranger@x.test" and held[0]["subject"] == "Buy stuff"
        sends = configured["outbox"].sent()
        assert len(sends) == 1 and sorted(sends[0]["recipients"]) == ["coach2@x.test", "coach@x.test"]
        notice = sends[0]["raw"].decode()
        assert "Subject: [Held] Buy stuff" in notice and "not in the team directory" in notice
        assert 'From: "Breakside (CUDO)" <coaches-cudo@' in notice     # parentheses force a quoted display name
        assert "Auto-Submitted: auto-generated" in notice
        # The review link opens the team's Email Lists screen (utils/deepLink.js)
        # off the app root: /app/ is not a route on the S3 deployment
        # (tests/unit/noAppPathRedirect.test.mjs pins the frontend).
        assert f"{config.MAIL_APP_URL}?open=mail&team={configured['team_id']}" in notice and "/app/" not in notice
        # The opening of the author's own text, without the quoted thread, so
        # the coaches can tell from the notice alone whose question it is.
        assert "It begins:\n\n    Hi Coach Pat, can you call me about Saturday's carpool?\n" in notice
        assert "wrote:" not in notice and "Carpool list attached" not in notice
        # Feeding the notice back in must never relay it (loop guard).
        back = relay.process_inbound(sends[0]["raw"], envelope_recipients=[f"coaches-cudo@{DOMAIN}"])
        assert back[0].action == "drop" and back[0].reason.startswith("loop")

    def test_notice_without_readable_text(self, configured):
        from mail import relay
        raw = raw_mail("Stranger <stranger@x.test>", f"parents-cudo@{DOMAIN}", subject="Photo", body="")
        relay.process_inbound(raw, envelope_recipients=[f"parents-cudo@{DOMAIN}"])
        notice = configured["outbox"].sent()[-1]["raw"].decode()
        assert "It has no readable text" in notice and "It begins:" not in notice

    def test_review_url_appends_to_a_base_with_a_query(self, configured, monkeypatch):
        import config
        from mail import relay
        assert relay.review_url("Team-ab12") == "https://www.breakside.pro/?open=mail&team=Team-ab12"
        monkeypatch.setattr(config, "MAIL_APP_URL", "http://localhost:3000/?api=http://localhost:8000")
        assert relay.review_url("Team-ab12") == "http://localhost:3000/?api=http://localhost:8000&open=mail&team=Team-ab12"

    def test_notification_rate_limit(self, configured):
        from mail import relay
        relay._notify_times.clear()
        for i in range(relay.NOTIFY_MAX_PER_HOUR + 3):
            relay.process_inbound(raw_mail(f"s{i}@spam.test", f"parents-cudo@{DOMAIN}"), envelope_recipients=[f"parents-cudo@{DOMAIN}"])
        assert len(configured["outbox"].sent()) == relay.NOTIFY_MAX_PER_HOUR
        relay._notify_times.clear()

    def test_release_with_add_sender(self, configured):
        from mail import relay
        from storage import mail_storage as ms
        tid = configured["team_id"]
        relay.process_inbound(raw_mail("New Parent <newp@x.test>", f"parents-cudo@{DOMAIN}"), envelope_recipients=[f"parents-cudo@{DOMAIN}"])
        held = ms.list_mail_quarantine(tid)[0]
        before = len(configured["outbox"].sent())
        results = relay.release_quarantine(tid, held["id"], add_sender={"kind": "guardian", "name": "New Parent", "playerIds": [configured["bob"]]})
        assert results[0].action == "relay" and results[0].recipients == 6      # the newly added sender included
        assert ms.list_mail_quarantine(tid) == []
        assert any(c["email"] == "newp@x.test" for c in ms.get_mail_directory(tid)["contacts"])
        assert len(configured["outbox"].sent()) == before + 1
        newest = ms.read_mail_log(tid, 2)
        assert newest[0]["action"] == "released" and newest[1]["action"] == "quarantined"   # one row per release
        with pytest.raises(KeyError):
            relay.release_quarantine(tid, held["id"])
        # next message from them relays directly
        results = relay.process_inbound(raw_mail("New Parent <newp@x.test>", f"parents-cudo@{DOMAIN}", subject="Thanks"),
                                        envelope_recipients=[f"parents-cudo@{DOMAIN}"])
        assert results[0].action == "relay"

    def test_player_alias_copies_guardians_and_coaches(self, configured):
        from mail import relay
        results = relay.process_inbound(raw_mail("Coach Dave <coach@x.test>", f"alice-cudo@{DOMAIN}", subject="Practice"),
                                        envelope_recipients=[f"alice-cudo@{DOMAIN}"])
        assert results[0].action == "relay" and results[0].recipients == 4
        import email as email_lib
        from email import policy as email_policy
        # Alice has no email; guardians and coaches (the author among them) get SEPARATE copies,
        # each group's copy carrying its own marker.
        sends = configured["outbox"].sent()
        assert len(sends) == 2
        by_recipients = {tuple(sorted(s["recipients"])): email_lib.message_from_bytes(s["raw"], policy=email_policy.default) for s in sends}
        guardians = by_recipients[("dad@x.test", "mom@x.test")]
        coaches = by_recipients[("coach2@x.test", "coach@x.test")]
        assert guardians["Subject"] == "[CUDO] [Parent copy] Practice"
        assert coaches["Subject"] == "[CUDO] [Coach copy] Practice"
        for out in (guardians, coaches):
            assert out["From"].addresses[0].display_name == "Coach Dave via Alice Smith (CUDO)"
            assert out["From"].addresses[0].addr_spec == f"alice-cudo@{DOMAIN}"
            assert out["Message-ID"] == "<m1@x.test>"
        from storage import mail_storage as ms
        assert ms.read_mail_log(configured["team_id"], 1)[0]["copies"] == {"guardian": 2, "coach": 2}
        # A parent's reply carries the marker; the player's own copy must not.
        results = relay.process_inbound(raw_mail("Mom <mom@x.test>", f"bob-cudo@{DOMAIN}", subject="Re: [CUDO] [Parent copy] Practice"),
                                        envelope_recipients=[f"bob-cudo@{DOMAIN}"])
        assert results[0].recipients == 4
        sends = configured["outbox"].sent()[-3:]
        subjects = {tuple(sorted(s["recipients"])): email_lib.message_from_bytes(s["raw"], policy=email_policy.default)["Subject"] for s in sends}
        assert subjects[("bob@x.test",)] == "Re: [CUDO] Practice"
        assert subjects[("dad@x.test",)] == "Re: [CUDO] [Parent copy] Practice"
        assert subjects[("coach2@x.test", "coach@x.test")] == "Re: [CUDO] [Coach copy] Practice"
        results = relay.process_inbound(raw_mail("Mom <mom@x.test>", f"zed-cudo@{DOMAIN}"), envelope_recipients=[f"zed-cudo@{DOMAIN}"])
        assert (results[0].action, results[0].reason) == ("quarantine", "unknown-alias")

    def test_mail_to_several_aliases_sends_one_copy_per_address(self, configured):
        """One message to alice-cudo and bob-cudo: the coaches (behind both)
        and dad (guardian of both) each get ONE copy whose From names both
        players and whose Reply-To lists both aliases; mom and Bob, behind one
        alias each, get the ordinary single-alias copy."""
        import email as email_lib
        from email import policy as email_policy
        from mail import relay
        from storage import mail_storage as ms
        tid = configured["team_id"]
        both = [f"alice-cudo@{DOMAIN}", f"bob-cudo@{DOMAIN}"]
        results = relay.process_inbound(raw_mail("Coach Dave <coach@x.test>", ", ".join(both), subject="Practice"),
                                        envelope_recipients=both)
        assert [(r.address, r.action, r.recipients) for r in results] == [(both[0], "relay", 4), (both[1], "relay", 4)]
        sends = configured["outbox"].sent()
        assert len(sends) == 4            # was 5: the coaches' copy went out once per alias
        by_recipients = {tuple(sorted(s["recipients"])): email_lib.message_from_bytes(s["raw"], policy=email_policy.default) for s in sends}
        assert set(by_recipients) == {("mom@x.test",), ("dad@x.test",), ("coach2@x.test", "coach@x.test"), ("bob@x.test",)}
        coaches = by_recipients[("coach2@x.test", "coach@x.test")]
        assert coaches["Subject"] == "[CUDO] [Coach copy] Practice"
        assert coaches["From"].addresses[0].display_name == "Coach Dave via Alice Smith, Bob Jones (CUDO)"
        assert coaches["From"].addresses[0].addr_spec == both[0]
        assert [a.addr_spec for a in coaches["Reply-To"].addresses] == both
        assert [a.display_name for a in coaches["Reply-To"].addresses] == ["Alice Smith (CUDO)", "Bob Jones (CUDO)"]
        assert coaches["X-Breakside-List"] == "alice-cudo"
        dad = by_recipients[("dad@x.test",)]
        assert dad["Subject"] == "[CUDO] [Parent copy] Practice"
        assert [a.addr_spec for a in dad["Reply-To"].addresses] == both
        mom = by_recipients[("mom@x.test",)]
        assert mom["From"].addresses[0].display_name == "Coach Dave via Alice Smith (CUDO)"
        assert [a.addr_spec for a in mom["Reply-To"].addresses] == [both[0]]
        bob = by_recipients[("bob@x.test",)]
        assert bob["Subject"] == "[CUDO] Practice"
        assert bob["From"].addresses[0].addr_spec == both[1] and [a.addr_spec for a in bob["Reply-To"].addresses] == [both[1]]
        # One activity row per alias, each describing who that alias reached.
        rows = ms.read_mail_log(tid, 2)
        by_list = {row["list"]: row for row in rows}
        assert by_list["alice-cudo"]["copies"] == {"guardian": 2, "coach": 2}
        assert by_list["bob-cudo"]["copies"] == {"guardian": 1, "coach": 2, "player": 1}
        assert by_list["alice-cudo"]["sharedWith"] == ["bob-cudo"] and by_list["bob-cudo"]["sharedWith"] == ["alice-cudo"]
        # A coach replying to the single coach copy writes to both aliases and
        # comes back through the same path: one coach copy again.
        results = relay.process_inbound(raw_mail("Coach Two <coach2@x.test>", ", ".join(both), subject="Re: [CUDO] [Coach copy] Practice"),
                                        envelope_recipients=both)
        assert [r.action for r in results] == ["relay", "relay"]
        sends = configured["outbox"].sent()[4:]
        subjects = {tuple(sorted(s["recipients"])): email_lib.message_from_bytes(s["raw"], policy=email_policy.default)["Subject"] for s in sends}
        assert subjects == {("mom@x.test",): "Re: [CUDO] [Parent copy] Practice",
                            ("dad@x.test",): "Re: [CUDO] [Parent copy] Practice",
                            ("coach2@x.test", "coach@x.test"): "Re: [CUDO] [Coach copy] Practice",
                            ("bob@x.test",): "Re: [CUDO] Practice"}
        # An author behind neither alias (the manager) is added to Reply-To on
        # every copy, as on a single-alias send.
        relay.process_inbound(raw_mail("Carol Manager <carol@x.test>", ", ".join(both)), envelope_recipients=both)
        for s in configured["outbox"].sent()[8:]:
            out = email_lib.message_from_bytes(s["raw"], policy=email_policy.default)
            assert out["Reply-To"].addresses[-1].addr_spec == "carol@x.test"

    def test_aliases_of_two_teams_are_grouped_per_team(self, configured):
        """A message to a player on each of two teams is two relays, one per
        team, each with its own coaches."""
        from mail import relay
        from storage import mail_storage
        from mail import directory as directory_mod
        other = configured["other_team"]
        from storage import player_storage, team_storage, index_storage
        zed = player_storage.save_player({"name": "Zed Quinn"})
        team_storage.update_team(other, {"playerIds": [zed]})
        index_storage.rebuild_index()
        mail_storage.create_mail_directory(other, "other", "Other")
        directory_mod.ensure_player_aliases(other)
        mail_storage.add_mail_contact(other, {"kind": "guardian", "name": "Zed Dad", "email": "coach@x.test", "playerIds": [zed]})
        both = [f"alice-cudo@{DOMAIN}", f"zed-other@{DOMAIN}"]
        results = relay.process_inbound(raw_mail("Coach Dave <coach@x.test>", ", ".join(both)), envelope_recipients=both)
        assert [(r.address, r.action) for r in results] == [(both[0], "relay"), (both[1], "relay")]
        assert sorted(sorted(s["recipients"]) for s in configured["outbox"].sent()) == sorted([
            ["dad@x.test", "mom@x.test"], ["coach2@x.test", "coach@x.test"],       # CUDO: Alice's guardians, CUDO coaches
            ["coach@x.test"], ["out@x.test"],                                      # Other: Zed's guardian, Other's coach
        ])

    def test_loop_verdicts_and_unknown_address(self, configured):
        from mail import relay
        r = relay.process_inbound(raw_mail("mom@x.test", f"parents-cudo@{DOMAIN}", extra=["X-Breakside-List: parents-cudo"]),
                                  envelope_recipients=[f"parents-cudo@{DOMAIN}"])
        assert (r[0].action, r[0].reason) == ("drop", "loop-own-header")
        r = relay.process_inbound(raw_mail("mom@x.test", f"parents-cudo@{DOMAIN}"), envelope_recipients=[f"parents-cudo@{DOMAIN}"],
                                  verdicts={"spam": "FAIL"})
        assert (r[0].action, r[0].reason) == ("drop", "spam")
        r = relay.process_inbound(raw_mail("mom@x.test", f"parents-cudo@{DOMAIN}"), envelope_recipients=[f"parents-cudo@{DOMAIN}"],
                                  verdicts={"spam": "PASS", "dmarc": "FAIL"})
        assert (r[0].action, r[0].reason) == ("quarantine", "dmarc-fail")
        r = relay.process_inbound(raw_mail("mom@x.test", f"nothing@{DOMAIN}"), envelope_recipients=[f"nothing@{DOMAIN}"])
        assert (r[0].action, r[0].reason, r[0].team_id) == ("drop", "unknown-address", None)
        r = relay.process_inbound(raw_mail("mom@x.test", "mom@x.test"), envelope_recipients=["mom@x.test"])
        assert r == []
        # Only the dmarc-fail hold produced a send: the notice to the coaches.
        sends = configured["outbox"].sent()
        assert len(sends) == 1 and sends[0]["from"] == f"coaches-cudo@{DOMAIN}"

    def test_delivery_report_is_dropped_not_held(self, configured):
        """SES emails a Delivery Status Notification for a bounce to the
        message's From, i.e. the list address. It must be dropped quietly
        (the bounce itself arrives as an SES notification), not held as a
        stranger's post with a notice to the coaches."""
        from mail import relay
        from storage import mail_storage as ms
        tid = configured["team_id"]
        boundary = "----=_Part_1_2.3"
        dsn = "\r\n".join([
            "From: MAILER-DAEMON@amazonses.com",
            f"To: Coach via CUDO <cudo@{DOMAIN}>",
            "Subject: Delivery Status Notification (Failure)",
            "Message-ID: <dsn1@email.amazonses.com>",
            "MIME-Version: 1.0",
            f'Content-Type: multipart/report; boundary="{boundary}"; report-type=delivery-status',
            "",
            f"--{boundary}",
            "Content-Type: text/plain; charset=us-ascii",
            "",
            "An error occurred while trying to deliver the mail to the following recipients:",
            "bob@x.test",
            f"--{boundary}",
            "Content-Type: message/delivery-status",
            "",
            "Reporting-MTA: dns; a8-87.smtp-out.amazonses.com",
            "",
            "Action: failed",
            "Final-Recipient: rfc822; bob@x.test",
            "Diagnostic-Code: smtp; 552 5.2.2 <bob@x.test>: user is over quota",
            "Status: 5.2.2",
            f"--{boundary}--",
            "",
        ]).encode()
        r = relay.process_inbound(dsn, envelope_recipients=[f"cudo@{DOMAIN}"],
                                  envelope_from="postmaster@a14-86.smtp-out.amazonses.com")
        assert (r[0].action, r[0].reason) == ("drop", "auto-delivery-report")
        assert ms.list_mail_quarantine(tid) == []
        assert configured["outbox"].sent() == []                       # and no coach notice
        entry = ms.read_mail_log(tid, 1)[0]
        assert (entry["action"], entry["reason"], entry["from"]) == ("dropped", "auto-delivery-report", "mailer-daemon@amazonses.com")
        # An out-of-office from the null envelope sender is dropped the same way.
        r = relay.process_inbound(raw_mail("Bob <bob@x.test>", f"cudo@{DOMAIN}", subject="Out of office"),
                                  envelope_recipients=[f"cudo@{DOMAIN}"], envelope_from="<>")
        assert (r[0].action, r[0].reason) == ("drop", "auto-null-sender")
        assert ms.list_mail_quarantine(tid) == [] and configured["outbox"].sent() == []

    def test_disabled_players_list_then_enabled(self, configured):
        from mail import relay
        from storage import mail_storage as ms
        r = relay.process_inbound(raw_mail("coach@x.test", f"players-cudo@{DOMAIN}"), envelope_recipients=[f"players-cudo@{DOMAIN}"])
        assert (r[0].action, r[0].reason) == ("quarantine", "list-disabled")
        ms.update_mail_list(configured["team_id"], "players", {"enabled": True})
        r = relay.process_inbound(raw_mail("coach@x.test", f"players-cudo@{DOMAIN}"), envelope_recipients=[f"players-cudo@{DOMAIN}"])
        assert r[0].action == "relay"
        assert sorted(configured["outbox"].sent()[-1]["recipients"]) == ["bob@x.test", "coach2@x.test", "coach@x.test"]

    def test_optout_bounce_dedupe_and_multiple_targets(self, configured):
        from mail import relay
        from storage import mail_storage as ms
        tid = configured["team_id"]
        ms.update_mail_contact(tid, configured["mom"]["id"], {"optOut": ["parents"]})
        fails_at(tid, "carol@x.test")
        # coach2 is also a guardian under the same address: one copy
        ms.add_mail_contact(tid, {"kind": "guardian", "name": "Coach Two", "email": "coach2@x.test", "playerIds": [configured["alice"]]})
        r = relay.process_inbound(raw_mail("dad@x.test", f"parents-cudo@{DOMAIN}, coaches-cudo@{DOMAIN}"),
                                  envelope_recipients=[f"parents-cudo@{DOMAIN}", f"coaches-cudo@{DOMAIN}"])
        assert [x.action for x in r] == ["relay", "relay"]
        sends = configured["outbox"].sent()
        assert sorted(sends[0]["recipients"]) == ["coach2@x.test", "coach@x.test", "dad@x.test"]   # mom opted out, carol bounced, dad (author) included
        assert sorted(sends[1]["recipients"]) == ["coach2@x.test", "coach@x.test"]
        assert "X-Breakside-List: coaches-cudo" in sends[1]["raw"].decode()

    def test_contacts_with_several_addresses(self, configured):
        from mail import relay
        from storage import mail_storage as ms
        tid = configured["team_id"]
        bob = next(c for c in ms.get_mail_directory(tid)["contacts"] if c["kind"] == "player" and c["playerIds"] == [configured["bob"]])
        ms.update_mail_contact(tid, bob["id"], {"emails": ["bob@x.test", "bob.school@x.test"]})
        ms.update_mail_contact(tid, configured["dad"]["id"], {"emails": ["dad@x.test", "dad.work@x.test"]})
        # Coach writes to Bob: Bob's copy goes to both of his addresses; Dad's copy to both of his.
        r = relay.process_inbound(raw_mail("coach@x.test", f"bob-cudo@{DOMAIN}"), envelope_recipients=[f"bob-cudo@{DOMAIN}"])
        assert r[0].recipients == 6
        sends = {tuple(sorted(s["recipients"])) for s in configured["outbox"].sent()}
        assert ("bob.school@x.test", "bob@x.test") in sends
        assert ("dad.work@x.test", "dad@x.test") in sends
        assert ("coach2@x.test", "coach@x.test") in sends
        # Dad posts from his work address: both of his addresses get the relay, like everyone else's.
        r = relay.process_inbound(raw_mail("Dad <dad.work@x.test>", f"parents-cudo@{DOMAIN}"), envelope_recipients=[f"parents-cudo@{DOMAIN}"])
        assert r[0].action == "relay"
        assert sorted(configured["outbox"].sent()[-1]["recipients"]) == ["carol@x.test", "coach2@x.test", "coach@x.test", "dad.work@x.test", "dad@x.test", "mom@x.test"]
        # A hard bounce on one address leaves the other deliverable.
        fails_at(tid, "bob.school@x.test", list_key="bob-cudo")
        r = relay.process_inbound(raw_mail("mom@x.test", f"bob-cudo@{DOMAIN}"), envelope_recipients=[f"bob-cudo@{DOMAIN}"])
        sends = {tuple(sorted(s["recipients"])) for s in configured["outbox"].sent()[-3:]}
        assert ("bob@x.test",) in sends

    def test_reply_to_includes_author_only_when_outside_the_list(self, configured):
        import email as email_lib
        from email import policy as email_policy
        from mail import relay
        from storage import mail_storage as ms
        tid = configured["team_id"]
        ms.add_mail_contact(tid, {"kind": "other", "name": "Director", "email": "director@x.test"})

        def reply_to_of(send):
            msg = email_lib.message_from_bytes(send["raw"], policy=email_policy.default)
            return [a.addr_spec for a in msg["Reply-To"].addresses]

        # A coach writing to the coaches list is on it: Reply-To is just the list.
        relay.process_inbound(raw_mail("coach@x.test", f"coaches-cudo@{DOMAIN}"), envelope_recipients=[f"coaches-cudo@{DOMAIN}"])
        assert reply_to_of(configured["outbox"].sent()[-1]) == [f"coaches-cudo@{DOMAIN}"]
        # Someone off the list writing to the coaches: the reply must reach them too.
        relay.process_inbound(raw_mail("Director <director@x.test>", f"coaches-cudo@{DOMAIN}"), envelope_recipients=[f"coaches-cudo@{DOMAIN}"])
        assert reply_to_of(configured["outbox"].sent()[-1]) == [f"coaches-cudo@{DOMAIN}", "director@x.test"]
        # Mom (Alice's guardian, not Bob's) writes to Bob's alias: every group's copy names her.
        relay.process_inbound(raw_mail("Mom <mom@x.test>", f"bob-cudo@{DOMAIN}"), envelope_recipients=[f"bob-cudo@{DOMAIN}"])
        for send in configured["outbox"].sent()[-3:]:
            assert reply_to_of(send) == [f"bob-cudo@{DOMAIN}", "mom@x.test"]
        # A released message from an unknown sender: same rule.
        relay.process_inbound(raw_mail("Stranger <stranger@x.test>", f"parents-cudo@{DOMAIN}"), envelope_recipients=[f"parents-cudo@{DOMAIN}"])
        held = ms.list_mail_quarantine(tid)[0]
        relay.release_quarantine(tid, held["id"])
        assert reply_to_of(configured["outbox"].sent()[-1]) == [f"parents-cudo@{DOMAIN}", "stranger@x.test"]
        # And the RFC 2369 headers ride along on every relay.
        msg = email_lib.message_from_bytes(configured["outbox"].sent()[-1]["raw"], policy=email_policy.default)
        assert msg["List-Unsubscribe"].strip() == f"<mailto:coaches-cudo@{DOMAIN}?subject=unsubscribe%20parents-cudo>"

    def test_journal_lines_carry_masked_addresses_only(self, configured, caplog):
        """The system journal is root-readable for weeks; full addresses stay
        in the coach-visible activity log, not in journald."""
        import logging
        from mail import relay
        with caplog.at_level(logging.INFO, logger="mail.relay"):
            relay.process_inbound(raw_mail("Mom Smith <mom@x.test>", f"parents-cudo@{DOMAIN}"), envelope_recipients=[f"parents-cudo@{DOMAIN}"])
            relay.process_inbound(raw_mail("Stranger <stranger@x.test>", f"parents-cudo@{DOMAIN}"), envelope_recipients=[f"parents-cudo@{DOMAIN}"])
        assert "mom@x.test" not in caplog.text and "stranger@x.test" not in caplog.text
        assert "mo…@x.test" in caplog.text and "st…@x.test" in caplog.text
        assert "held message" in caplog.text and "relayed parents-cudo" in caplog.text

    def test_header_fallback_when_no_envelope(self, configured):
        from mail import relay
        r = relay.process_inbound(raw_mail("mom@x.test", f"Parents <parents-cudo@{DOMAIN}>", extra=[f"Cc: coaches-cudo@{DOMAIN}"]))
        assert sorted(x.address for x in r) == [f"coaches-cudo@{DOMAIN}", f"parents-cudo@{DOMAIN}"]

    def test_test_message(self, configured):
        from mail import relay
        pid = relay.send_test_message(configured["team_id"], "coach@x.test", "Coach Dave")
        send = configured["outbox"].sent()[-1]
        assert send["recipients"] == ["coach@x.test"] and send["from"] == f"cudo@{DOMAIN}"
        raw = send["raw"].decode()
        assert "Subject: [CUDO] Test message" in raw and "Auto-Submitted" not in raw
        assert f"Reply-To: coaches-cudo@{DOMAIN}" in raw


# =============================================================================
# API
# =============================================================================

def _as(user):
    from main import app
    from auth.jwt_validation import get_current_user, get_optional_user
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_optional_user] = lambda: user


@pytest.fixture
def client(env):
    from main import app
    return TestClient(app)


class TestApi:
    def test_access(self, client, env):
        url = f"/api/teams/{env['team_id']}/mail"
        _as(VIEWER)
        assert client.get(url).status_code == 403
        _as(OUTSIDER)
        assert client.get(url).status_code == 403
        assert client.post(url, json={"slug": "cudo"}).status_code == 403
        _as(COACH)
        body = client.get(url).json()
        assert body["configured"] is False and body["domain"] == DOMAIN
        assert sorted(m["email"] for m in body["members"]) == sorted(["coach@x.test", "coach2@x.test", "parent-viewer@x.test"])
        assert client.get("/api/teams/Nope-0000/mail").status_code in (403, 404)

    def test_configure_and_view(self, client, env):
        _as(COACH)
        url = f"/api/teams/{env['team_id']}/mail"
        r = client.post(url, json={"slug": "Cudo"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["configured"] and body["slug"] == "cudo" and body["displayName"] == "CUDO Mixed"
        assert body["addresses"]["parents"] == f"parents-cudo@{DOMAIN}"
        assert body["addresses"]["playerPattern"] == f"<name>-cudo@{DOMAIN}"
        assert {p["alias"] for p in body["roster"]} == {"alice", "alice-w", "bob"}
        assert [c["name"] for c in body["contacts"] if c["kind"] == "coach"] == ["Coach Dave", "coach2"]
        assert all(c.get("derived") for c in body["contacts"] if c["kind"] == "coach")
        assert body["lists"]["coaches"]["recipients"] and body["lists"]["players"]["enabled"] is False
        assert body["quarantineCount"] == 0
        # rename
        r = client.post(url, json={"slug": "cudo-mixed", "displayName": "CUDO"})
        assert r.status_code == 200 and r.json()["addresses"]["all"] == f"cudo-mixed@{DOMAIN}"
        # bad + taken slugs
        assert client.post(url, json={"slug": "parents-x"}).status_code == 400
        _as(OUTSIDER)
        assert client.post(f"/api/teams/{env['other_team']}/mail", json={"slug": "cudo-mixed"}).status_code == 409

    def test_lists_contacts_aliases(self, client, configured):
        _as(COACH)
        tid = configured["team_id"]
        r = client.patch(f"/api/teams/{tid}/mail/lists/players", json={"enabled": True, "replyTo": "author"})
        assert r.status_code == 200 and r.json()["settings"]["enabled"] is True
        assert client.patch(f"/api/teams/{tid}/mail/lists/all", json={"replyTo": "me"}).status_code == 400
        assert client.patch(f"/api/teams/{tid}/mail/lists/ghost", json={"enabled": True}).status_code == 400

        r = client.post(f"/api/teams/{tid}/mail/contacts", json={"kind": "guardian", "name": "Gran", "emails": "gran@x.test, gran.work@x.test", "playerIds": [configured["alice"]]})
        assert r.status_code == 200
        cid = r.json()["contact"]["id"]
        assert r.json()["contact"]["emails"] == ["gran@x.test", "gran.work@x.test"]
        view = client.get(f"/api/teams/{tid}/mail").json()
        assert next(c for c in view["contacts"] if c["id"] == cid)["emails"] == ["gran@x.test", "gran.work@x.test"]
        assert len([x for x in view["lists"]["parents"]["recipients"] if x["id"] == cid]) == 2   # one entry per address
        assert client.post(f"/api/teams/{tid}/mail/contacts", json={"kind": "guardian", "name": "X", "email": "x@x.test"}).status_code == 400
        r = client.patch(f"/api/teams/{tid}/mail/contacts/{cid}", json={"status": "alumni", "optOut": ["all"]})
        assert r.status_code == 200 and r.json()["contact"]["status"] == "alumni"
        assert client.patch(f"/api/teams/{tid}/mail/contacts/mc_none", json={"name": "y"}).status_code == 404
        # alias rename on a player contact
        alice = next(p for p in client.get(f"/api/teams/{tid}/mail").json()["roster"] if p["alias"] == "alice")
        r = client.patch(f"/api/teams/{tid}/mail/contacts/{alice['contactId']}", json={"alias": "Ali"})
        assert r.status_code == 200 and r.json()["contact"]["alias"] == "ali"
        assert client.patch(f"/api/teams/{tid}/mail/contacts/{alice['contactId']}", json={"alias": "parents"}).status_code == 400
        assert client.delete(f"/api/teams/{tid}/mail/contacts/{cid}").status_code == 200
        assert client.delete(f"/api/teams/{tid}/mail/contacts/{cid}").status_code == 404
        # alias sync after a roster addition
        from storage import player_storage, team_storage
        new = player_storage.save_player({"name": "Dana Q"})
        team = team_storage.get_team(tid)
        team["playerIds"].append(new)
        team_storage.update_team(tid, team)
        r = client.post(f"/api/teams/{tid}/mail/aliases/sync")
        assert r.status_code == 200 and [a["alias"] for a in r.json()["added"]] == ["dana"]

    def test_quarantine_and_log_endpoints(self, client, configured):
        from mail import relay
        _as(COACH)
        tid = configured["team_id"]
        relay.process_inbound(raw_mail("New <new@x.test>", f"parents-cudo@{DOMAIN}", subject="Hello", body="Long body here"),
                              envelope_recipients=[f"parents-cudo@{DOMAIN}"])
        items = client.get(f"/api/teams/{tid}/mail/quarantine").json()["items"]
        assert len(items) == 1
        qid = items[0]["id"]
        one = client.get(f"/api/teams/{tid}/mail/quarantine/{qid}").json()
        assert one["preview"].startswith("Long body") and one["reason"] == "unknown-sender"
        r = client.post(f"/api/teams/{tid}/mail/quarantine/{qid}/release", json={"addSender": {"kind": "manager", "name": "New Person"}})
        assert r.status_code == 200 and r.json()["results"][0]["action"] == "relay"
        assert client.get(f"/api/teams/{tid}/mail/quarantine/{qid}").status_code == 404
        assert client.post(f"/api/teams/{tid}/mail/quarantine/{qid}/release").status_code == 404
        relay.process_inbound(raw_mail("spam@x.test", f"parents-cudo@{DOMAIN}"), envelope_recipients=[f"parents-cudo@{DOMAIN}"])
        qid = client.get(f"/api/teams/{tid}/mail/quarantine").json()["items"][0]["id"]
        assert client.delete(f"/api/teams/{tid}/mail/quarantine/{qid}").status_code == 200
        log = client.get(f"/api/teams/{tid}/mail/log?limit=10").json()["entries"]
        assert [e["action"] for e in log][:3] == ["quarantined", "released", "quarantined"]
        assert all("bounces" in e for e in log if e["action"] in ("relayed", "released"))   # the endpoint joins bounces onto relays
        r = client.post(f"/api/teams/{tid}/mail/test")
        assert r.status_code == 200 and r.json()["to"] == "coach@x.test" and r.json()["transport"] == "file"

    def test_lookup_endpoint(self, client, configured, env):
        tid = configured["team_id"]
        _as(VIEWER)
        assert client.get(f"/api/teams/{tid}/mail/lookup?email=mom@x.test").status_code == 403
        _as(COACH)
        r = client.get(f"/api/teams/{tid}/mail/lookup?email=mom@x.test")
        assert r.status_code == 200 and r.json()["contacts"][0]["name"] == "Mom Smith"
        assert client.get(f"/api/teams/{tid}/mail/lookup").status_code == 422
        assert client.get(f"/api/teams/{env['other_team']}/mail/lookup?email=mom@x.test").status_code in (403, 404)

    def test_lookup_takes_the_address_in_the_body(self, client, configured, env):
        """Asked about in the request's body, the address stands in no log of
        requests. The answer is the one the query string gives."""
        tid = configured["team_id"]
        url = f"/api/teams/{tid}/mail/lookup"
        _as(VIEWER)
        assert client.post(url, json={"email": "mom@x.test"}).status_code == 403
        _as(COACH)
        r = client.post(url, json={"email": "mom@x.test"})
        assert r.status_code == 200 and r.json()["contacts"][0]["name"] == "Mom Smith"
        assert r.json() == client.get(f"{url}?email=mom@x.test").json()
        for body in ({}, {"email": None}, {"email": "x"}, {"email": "x" * 255}, "mom@x.test"):
            assert client.post(url, json=body).status_code == 422
        # the body is where it is read from: not the query string of a POST
        assert client.post(f"{url}?email=mom@x.test", json={}).status_code == 422
        r = client.post(f"/api/teams/{env['other_team']}/mail/lookup", json={"email": "mom@x.test"})
        assert r.status_code in (403, 404)

    def test_dev_inbound_gated(self, client, configured, monkeypatch):
        import config
        raw = raw_mail("mom@x.test", f"parents-cudo@{DOMAIN}")
        r = client.post("/api/mail/dev/inbound", content=raw, headers={"Content-Type": "message/rfc822"})
        assert r.status_code == 404
        monkeypatch.setenv("BREAKSIDE_AUTH_REQUIRED", "false")
        r = client.post(f"/api/mail/dev/inbound?to=coaches-cudo@{DOMAIN}", content=raw, headers={"Content-Type": "message/rfc822"})
        assert r.status_code == 200, r.text
        assert r.json()["results"][0]["address"] == f"coaches-cudo@{DOMAIN}"
        assert r.json()["results"][0]["action"] == "relay"
        assert client.post("/api/mail/dev/inbound", content=b"  ").status_code == 400


# =============================================================================
# Inbound poller
# =============================================================================

class FakeSQS:
    def __init__(self, bodies):
        self.messages = [{"MessageId": f"m{i}", "ReceiptHandle": f"h{i}", "Body": b} for i, b in enumerate(bodies)]
        self.deleted = []
        self.waits = []

    def arrive(self, body):
        """A message that reaches the queue after the poller started."""
        i = len(self.messages) + len(self.deleted) + 100
        self.messages.append({"MessageId": f"m{i}", "ReceiptHandle": f"h{i}", "Body": body})

    def receive_message(self, **kwargs):
        self.waits.append(kwargs.get("WaitTimeSeconds"))
        batch, self.messages = self.messages[:kwargs.get("MaxNumberOfMessages", 10)], self.messages[10:]
        return {"Messages": batch}

    def delete_message(self, QueueUrl, ReceiptHandle):
        self.deleted.append(ReceiptHandle)


class FakeS3:
    def __init__(self, objects):
        self.objects = objects

    def get_object(self, Bucket, Key):
        import io
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}


def ses_received(recipients, key, dmarc="PASS", source="mom@x.test", header_id=None):
    mail = {"source": source, "destination": recipients, "messageId": key}
    if header_id:
        mail["commonHeaders"] = {"messageId": header_id}
    return json.dumps({
        "notificationType": "Received",
        "mail": mail,
        "receipt": {"recipients": recipients, "spamVerdict": {"status": "PASS"}, "virusVerdict": {"status": "PASS"},
                    "spfVerdict": {"status": "PASS"}, "dkimVerdict": {"status": "GRAY"}, "dmarcVerdict": {"status": dmarc},
                    "action": {"type": "S3", "bucketName": "bkt", "objectKey": key}},
    })


class TestInbound:
    def test_bounce_is_tied_to_the_relay_it_came_from(self, configured):
        """A bounce notification names the SES id of our outbound send that
        bounced; the relay recorded every send's id on its log row, so the
        bounce row points at the message and the log view can say
        "4 recipients, 1 bounced" on the message itself."""
        from mail import inbound, policy, relay
        from storage import mail_storage as ms
        tid = configured["team_id"]
        both = [f"alice-cudo@{DOMAIN}", f"bob-cudo@{DOMAIN}"]
        relay.process_inbound(raw_mail("Coach Dave <coach@x.test>", ", ".join(both), subject="Practice"), envelope_recipients=both)
        rows = ms.read_mail_log(tid, 2)
        assert all(len(r["providerIds"]) == 4 and r["providerId"] == r["providerIds"][0] for r in rows)   # four sends, every id on both alias rows
        pid = rows[0]["providerIds"][1]
        bodies = [json.dumps({"eventType": "Bounce", "mail": {"messageId": pid},
                              "bounce": {"bounceType": "Transient", "bounceSubType": "MailboxFull",
                                         "bouncedRecipients": [{"emailAddress": "dad@x.test", "diagnosticCode": "552 over quota"}]}})]
        poller = inbound.InboundPoller("q", region="us-east-1", bucket="bkt", hold_seconds=0,
                                       sqs_client=FakeSQS(bodies), s3_client=FakeS3({}))
        assert poller.poll_once() == 1
        log = ms.attach_bounces(ms.read_mail_log(tid, 10))
        bounce = log[0]
        assert bounce["action"] == "bounce" and bounce["reason"] == "soft" and bounce["providerId"] == pid
        assert bounce["relayedId"] in {r["id"] for r in rows}
        assert bounce["subject"] == "Practice" and bounce["list"] in ("alice-cudo", "bob-cudo") and bounce["detail"] == "552 over quota"
        linked = next(r for r in log if r.get("id") == bounce["relayedId"])
        expected = [{"at": bounce["at"], "email": "dad@x.test", "kind": "soft", "detail": "552 over quota"}]
        assert linked["bounces"] == expected
        # the other alias's row shares the send ids, so it shows the bounce too
        assert [r["bounces"] for r in log if r["action"] == "relayed"] == [expected, expected]
        dad = ms.get_mail_contact(tid, configured["dad"]["id"])
        assert dad["bounces"]["dad@x.test"]["subject"] == "Practice" and dad["bounces"]["dad@x.test"]["relayedId"] == linked["id"]
        assert policy.deliverable_addresses(dad) == ["dad@x.test"]        # a soft bounce never stops delivery
        # An id we do not know, or none at all, is not a send of ours: nothing is recorded.
        assert ms.record_mail_bounce("mom@x.test", "hard", "550", provider_id="ses-unknown") is None
        assert ms.record_mail_bounce("mom@x.test", "hard", "550") is None
        assert ms.get_mail_contact(tid, configured["mom"]["id"])["bounces"] == {}
        # A send on record whose row the log search does not find: recorded, just not linked.
        assert fails_at(tid, "mom@x.test", "hard", "550") == 1
        unlinked = ms.read_mail_log(tid, 1)[0]
        assert unlinked["relayedId"] is None and unlinked["subject"] == "550" and unlinked["list"] is None
        assert "subject" not in ms.get_mail_contact(tid, configured["mom"]["id"])["bounces"]["mom@x.test"]
        # A group-list relay records its one send id the same way.
        relay.process_inbound(raw_mail("coach@x.test", f"coaches-cudo@{DOMAIN}"), envelope_recipients=[f"coaches-cudo@{DOMAIN}"])
        row = ms.read_mail_log(tid, 1)[0]
        assert row["providerIds"] == [row["providerId"]] and row["providerId"]

    def test_received_and_bounce_and_poison(self, configured):
        from mail import inbound
        from storage import mail_storage as ms
        tid = configured["team_id"]
        raw = raw_mail("mom@x.test", f"parents-cudo@{DOMAIN}")
        # a list message that went out earlier: the bounce and the complaint below are about it
        ms.record_mail_sends(tid, [{"id": "ses-earlier", "recipients": ["dad@x.test", "carol@x.test"]}], lists=["parents-cudo"])
        bodies = [
            ses_received([f"parents-cudo@{DOMAIN}"], "inbound/k1"),
            json.dumps({"Type": "Notification", "Message": ses_received([f"coaches-cudo@{DOMAIN}"], "inbound/k2", dmarc="FAIL")}),
            json.dumps({"eventType": "Bounce", "mail": {"messageId": "ses-earlier"},
                        "bounce": {"bounceType": "Permanent", "bounceSubType": "General",
                                   "bouncedRecipients": [{"emailAddress": "dad@x.test", "diagnosticCode": "550"}]}}),
            json.dumps({"notificationType": "Complaint", "mail": {"messageId": "ses-earlier"},
                        "complaint": {"complaintFeedbackType": "abuse",
                                      "complainedRecipients": [{"emailAddress": "carol@x.test"}]}}),
            json.dumps({"notificationType": "Received", "receipt": {"recipients": [f"parents-cudo@{DOMAIN}"], "action": {}}, "mail": {}}),  # poison: no S3 key
            "not json",
            json.dumps({"eventType": "Delivery"}),
            # a bounce that names no send, and one about a message this server did not send: read and dropped
            json.dumps({"eventType": "Bounce", "bounce": {"bounceType": "Permanent", "bounceSubType": "General",
                                                          "bouncedRecipients": [{"emailAddress": "mom@x.test", "diagnosticCode": "550"}]}}),
            json.dumps({"notificationType": "Complaint", "mail": {"messageId": "ses-somebody-elses"},
                        "complaint": {"complaintFeedbackType": "abuse",
                                      "complainedRecipients": [{"emailAddress": "mom@x.test"}]}}),
        ]
        poller = inbound.InboundPoller("q", region="us-east-1", bucket="bkt", hold_seconds=0,
                                       sqs_client=FakeSQS(bodies), s3_client=FakeS3({("bkt", "inbound/k1"): raw, ("bkt", "inbound/k2"): raw}))
        handled = poller.poll_once()
        assert handled == 8                      # only the JSON message with no S3 key stays in the queue
        assert poller.processed == 2
        assert sorted(poller.sqs.deleted) == ["h0", "h1", "h2", "h3", "h5", "h6", "h7", "h8"]
        sends = configured["outbox"].sent()
        assert sends[0]["from"] == f"parents-cudo@{DOMAIN}"                                    # k1 relayed
        assert ms.list_mail_quarantine(configured["team_id"])[0]["reason"] == "dmarc-fail"      # k2 held
        assert ms.get_mail_contact(tid, configured["dad"]["id"])["bounces"]["dad@x.test"]["kind"] == "hard"
        assert ms.get_mail_contact(tid, configured["mgr"]["id"])["bounces"]["carol@x.test"]["kind"] == "complaint"
        assert ms.get_mail_contact(tid, configured["mom"]["id"])["bounces"] == {}

    def test_two_deliveries_of_one_message_relay_as_one(self, configured):
        """Gmail delivers a mail to two of our addresses as two SMTP
        transactions, so SES stores two copies and sends two notifications.
        Same Message-ID header and sender: one relay with both recipients,
        so the coaches get one copy; both queue messages are deleted."""
        import email as email_lib
        from email import policy as email_policy
        from mail import inbound
        both = [f"alice-cudo@{DOMAIN}", f"bob-cudo@{DOMAIN}"]
        raw = raw_mail("Coach Dave <coach@x.test>", ", ".join(both), subject="Practice")
        bodies = [ses_received([both[0]], "inbound/a", source="coach@x.test", header_id="<m1@x.test>"),
                  ses_received([both[1]], "inbound/b", source="coach@x.test", header_id="<m1@x.test>"),
                  ses_received([f"parents-cudo@{DOMAIN}"], "inbound/c", source="coach@x.test", header_id="<m2@x.test>")]
        poller = inbound.InboundPoller("q", region="us-east-1", bucket="bkt", hold_seconds=0,
                                       sqs_client=FakeSQS(bodies),
                                       s3_client=FakeS3({("bkt", "inbound/a"): raw, ("bkt", "inbound/b"): raw,
                                                         ("bkt", "inbound/c"): raw_mail("Coach Dave <coach@x.test>", f"parents-cudo@{DOMAIN}")}))
        assert poller.poll_once() == 3
        assert poller.processed == 2 and sorted(poller.sqs.deleted) == ["h0", "h1", "h2"]
        sends = configured["outbox"].sent()
        coach_copies = [email_lib.message_from_bytes(s["raw"], policy=email_policy.default) for s in sends
                        if sorted(s["recipients"]) == ["coach2@x.test", "coach@x.test"]]
        assert len(coach_copies) == 1
        assert [a.addr_spec for a in coach_copies[0]["Reply-To"].addresses] == both

    def test_hold_window_waits_for_a_late_sibling(self, configured):
        from mail import inbound
        both = [f"alice-cudo@{DOMAIN}", f"bob-cudo@{DOMAIN}"]
        raw = raw_mail("Coach Dave <coach@x.test>", ", ".join(both))
        sqs = FakeSQS([ses_received([both[0]], "inbound/a", source="coach@x.test", header_id="<m1@x.test>")])
        poller = inbound.InboundPoller("q", region="us-east-1", bucket="bkt", hold_seconds=5, sqs_client=sqs,
                                       s3_client=FakeS3({("bkt", "inbound/a"): raw, ("bkt", "inbound/b"): raw}))
        now = [1000.0]
        poller._clock = lambda: now[0]
        assert poller.poll_once() == 0 and poller.processed == 0 and sqs.deleted == []   # held, not relayed
        assert sqs.waits == [20]
        now[0] += 2
        sqs.arrive(ses_received([both[1]], "inbound/b", source="coach@x.test", header_id="<m1@x.test>"))
        assert poller.poll_once() == 0                      # sibling joins the hold; window still open
        assert sqs.waits[-1] == 3                           # long-poll only until the window closes
        now[0] += 4
        assert poller.poll_once() == 2 and poller.processed == 1
        assert len(sqs.deleted) == 2 and sqs.waits[-1] == 0
        sends = configured["outbox"].sent()
        assert len([s for s in sends if sorted(s["recipients"]) == ["coach2@x.test", "coach@x.test"]]) == 1
        assert sqs.waits.__len__() == 3 and poller._next_wait() == 20   # nothing held: back to the full wait

    def test_parse_and_verdicts(self):
        from mail import inbound
        assert inbound.parse_notification(json.dumps({"Type": "Notification", "Message": "{\"a\": 1}"})) == {"a": 1}
        assert inbound.parse_notification(json.dumps({"a": 2})) == {"a": 2}
        assert inbound.parse_notification("Successfully validated SNS topic for Amazon SES event publishing.")["Type"] == "Text"
        assert inbound.parse_notification(json.dumps({"Type": "Notification", "Message": "plain text"})) == {"Type": "Text", "text": "plain text"}
        assert inbound.verdicts_from_receipt({"spfVerdict": {"status": "pass"}}) == {"spam": "", "virus": "", "spf": "PASS", "dkim": "", "dmarc": ""}

    def test_build_poller_off_by_default(self, monkeypatch):
        from mail import inbound
        monkeypatch.delenv("BREAKSIDE_MAIL_QUEUE_URL", raising=False)
        assert inbound.build_poller() is None
        monkeypatch.setenv("BREAKSIDE_MAIL_TRANSPORT", "ses")
        monkeypatch.setenv("BREAKSIDE_MAIL_QUEUE_URL", "https://sqs.example/q")
        poller = inbound.build_poller()
        assert poller is not None and poller.queue_url == "https://sqs.example/q"


requires_nonroot = pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores file permissions")


class TestWhileTheServerCannotTellWhoIsMeant:
    """A message is passed on once. A coach whose membership the server
    cannot read would never get it, and one to an address that it cannot
    place would be dropped. Such a message stays in the queue, which hands it
    over again, until somebody has put the file right."""

    COACHES = f"coaches-cudo@{DOMAIN}"
    OTHER_COACHES = f"coaches-other@{DOMAIN}"

    @pytest.fixture
    def two_teams(self, configured):
        """The other team has lists too. ``membership`` has the file of
        everybody's membership."""
        from storage import mail_storage
        mail_storage.create_mail_directory(configured["other_team"], "other", "Other")
        return {**configured, "membership": {
            json.loads(path.read_text())["userId"]: path
            for path in (configured["tmp"] / "memberships").glob("mem_*.json")}}

    @staticmethod
    def leaves_the_queue(*to):
        """The queue hands over a parent's message to these addresses.
        Returns whether it is done with then."""
        from mail import inbound
        raw = raw_mail("Mom Smith <mom@x.test>", ", ".join(to))
        poller = inbound.InboundPoller("q", region="us-east-1", bucket="bkt", hold_seconds=0,
                                       sqs_client=FakeSQS([ses_received(list(to), "inbound/k1")]),
                                       s3_client=FakeS3({("bkt", "inbound/k1"): raw}))
        poller.poll_once()
        return poller.sqs.deleted == ["h0"]

    @requires_nonroot
    def test_a_coach_whose_membership_cannot_be_opened_gets_it_later(self, two_teams):
        from storage import mail_storage
        file, team_id, outbox = two_teams["membership"][COACH["id"]], two_teams["team_id"], two_teams["outbox"]
        file.chmod(0)

        for _ in range(2):
            assert not self.leaves_the_queue(self.COACHES)
        assert outbox.sent() == [] and mail_storage.read_mail_log(team_id, 9) == []
        assert mail_storage.list_mail_quarantine(team_id) == []

        file.chmod(0o644)
        assert self.leaves_the_queue(self.COACHES)
        assert sent_to(outbox) == [["coach2@x.test", "coach@x.test"]]

    @requires_nonroot
    def test_whoever_can_have_it_gets_it_at_once_and_not_again(self, two_teams):
        """It is for a list of the other team first, and then for a list and a
        player's address of this one."""
        file, outbox = two_teams["membership"][OUTSIDER["id"]], two_teams["outbox"]
        to = (self.OTHER_COACHES, self.COACHES, f"alice-cudo@{DOMAIN}")
        file.chmod(0)

        assert not self.leaves_the_queue(*to)
        at_once = sent_to(outbox)
        assert set(itertools.chain(*at_once)) == {
            "coach@x.test", "coach2@x.test", "mom@x.test", "dad@x.test"}
        assert not self.leaves_the_queue(*to)
        assert sent_to(outbox) == at_once

        file.chmod(0o644)
        assert self.leaves_the_queue(*to)
        assert sent_to(outbox) == [*at_once, ["out@x.test"]]

    def test_a_broken_membership_counts_for_nothing_unless_no_other_coach_is_left(self, two_teams):
        """It will not come back by itself, so the others are not kept waiting."""
        two_teams["membership"][COACH["id"]].write_text("{ torn")
        assert self.leaves_the_queue(self.COACHES)
        assert sent_to(two_teams["outbox"]) == [["coach2@x.test"]]

        two_teams["membership"][OUTSIDER["id"]].write_text("{ torn")
        assert not self.leaves_the_queue(self.OTHER_COACHES)
        assert len(two_teams["outbox"].sent()) == 1

    @requires_nonroot
    def test_nobody_gets_it_while_hardly_any_membership_can_be_opened(self, two_teams):
        """The look-up file cannot either, and the server was started anew: it
        cannot tell that it does not know one of the coaches."""
        from storage import membership_storage
        files = [path for who, path in two_teams["membership"].items() if who != COACH2["id"]]
        for path in (*files, two_teams["tmp"] / "memberships" / "_index.json"):
            path.chmod(0)
        membership_storage._index._last_good = (None, {})

        assert not self.leaves_the_queue(self.COACHES)

        for path in files:
            path.chmod(0o644)
        assert self.leaves_the_queue(self.COACHES)
        assert sent_to(two_teams["outbox"]) == [["coach2@x.test", "coach@x.test"]]

    @requires_nonroot
    @pytest.mark.parametrize("remembered", [True, False])
    def test_an_address_may_be_that_of_a_team_whose_directory_cannot_be_opened(self, two_teams, remembered):
        """The look-up file of the addresses cannot be opened either, and the
        server may not have seen it since it was started."""
        from storage import mail_storage
        directory = two_teams["tmp"] / "mail" / two_teams["other_team"] / "directory.json"
        for path in (directory, two_teams["tmp"] / "mail" / "_slugs.json"):
            path.chmod(0)
        if not remembered:
            mail_storage._slugs._last_good = (None, {})

        assert not self.leaves_the_queue(self.OTHER_COACHES)
        assert self.leaves_the_queue(self.COACHES)
        assert sent_to(two_teams["outbox"]) == [["coach2@x.test", "coach@x.test"]]

        directory.chmod(0o644)
        assert self.leaves_the_queue(self.OTHER_COACHES)
        assert sent_to(two_teams["outbox"])[1:] == [["out@x.test"]]
        assert self.leaves_the_queue(f"coaches-nobody@{DOMAIN}")

    @pytest.mark.parametrize("damage", [
        pytest.param(lambda path: path.chmod(0), marks=requires_nonroot, id="may not be read"),
        pytest.param(lambda path: path.write_text("{ torn"), id="is torn"),
        pytest.param(lambda path: path.write_text("[7]"), id="is no object"),
        pytest.param(lambda path: path.write_text("{}"), id="has nothing in it"),
        pytest.param(lambda path: path.write_text(json.dumps({"teamId": path.parent.name})), id="has no name in it"),
        pytest.param(lambda path: path.write_bytes(next(
            other for other in path.parent.parent.glob("*/directory.json") if other != path).read_bytes()),
            id="is the other team's")])
    def test_a_team_whose_directory_is_damaged_keeps_no_other_waiting(self, two_teams, damage):
        directory, outbox = two_teams["tmp"] / "mail" / two_teams["team_id"] / "directory.json", two_teams["outbox"]
        good = directory.read_bytes()
        damage(directory)

        for _ in range(2):
            assert not self.leaves_the_queue(self.COACHES, self.OTHER_COACHES)
        assert sent_to(outbox) == [["out@x.test"]]

        directory.chmod(0o644)
        directory.write_bytes(good)
        assert self.leaves_the_queue(self.COACHES, self.OTHER_COACHES)
        assert sent_to(outbox)[1:] == [["coach2@x.test", "coach@x.test"]]

    @requires_nonroot
    def test_an_address_that_can_be_read_two_ways_does_not_go_to_the_wrong_team(self, two_teams):
        """``cudo-other@`` is an event list of this team. If nobody can tell,
        it reads as a player ``cudo`` of the other team, whose coaches would
        be sent the beginning of the message, to review it."""
        from storage import mail_storage
        team_id, other_team, outbox = (two_teams[name] for name in ("team_id", "other_team", "outbox"))
        mail_storage.update_mail_settings(other_team, slug="sharks")
        mail_storage.add_mail_event(team_id, {
            "slug": "other", "name": "Other", "playerIds": [two_teams["alice"]]})
        mail_storage.update_mail_settings(other_team, slug="other")
        directory = two_teams["tmp"] / "mail" / team_id / "directory.json"
        for path in (directory, two_teams["tmp"] / "mail" / "_slugs.json"):
            path.chmod(0)
        mail_storage._slugs._last_good = (None, {})

        assert not self.leaves_the_queue(f"cudo-other@{DOMAIN}")
        assert outbox.sent() == [] and mail_storage.list_mail_quarantine(other_team) == []

        directory.chmod(0o644)
        assert self.leaves_the_queue(f"cudo-other@{DOMAIN}")
        assert mail_storage.list_mail_quarantine(other_team) == []
        assert "mom@x.test" in sent_to(outbox)[0] and "out@x.test" not in sent_to(outbox)[0]

    def test_a_message_to_two_lists_with_one_name_goes_to_both(self, two_teams, monkeypatch):
        """``cudo-states`` is an event list of this team. The other one took
        it for its name while this one's directory was torn. In the subdomain
        spelling each of the two still has an address of its own."""
        import config
        from storage import mail_storage
        monkeypatch.setattr(config, "MAIL_BASE_DOMAIN", "breakside.test")
        team_id, other_team = two_teams["team_id"], two_teams["other_team"]
        mail_storage.add_mail_event(team_id, {
            "slug": "states", "name": "States", "playerIds": [two_teams["alice"]]})
        directory = two_teams["tmp"] / "mail" / team_id / "directory.json"
        good = directory.read_bytes()
        for path in (directory, two_teams["tmp"] / "mail" / "_slugs.json"):
            path.write_text("{ torn")
        mail_storage._slugs._last_good = (None, {})
        mail_storage.update_mail_settings(other_team, slug="cudo-states")
        directory.write_bytes(good)

        assert self.leaves_the_queue("team@cudo-states.breakside.test", "states@cudo.breakside.test")

        assert [row["list"] for team in (team_id, other_team)
                for row in mail_storage.read_mail_log(team, 9)] == ["cudo-states", "cudo-states"]

    @requires_nonroot
    def test_what_is_certainly_the_teams_does_not_wait_for_that(self, two_teams, client):
        """A message to a player who is there, and one that is held already."""
        from storage import mail_storage
        team_id = two_teams["team_id"]
        assert self.leaves_the_queue(f"nobody-cudo@{DOMAIN}")
        [held] = mail_storage.list_mail_quarantine(team_id)
        assert held["reason"] == "unknown-alias"
        _as(COACH)

        def release():
            answer = client.post(f"/api/teams/{team_id}/mail/quarantine/{held['id']}/release", json={})
            return answer.status_code, answer.json()
        before = release()
        for path in (two_teams["tmp"] / "mail" / two_teams["other_team"] / "directory.json",
                     two_teams["tmp"] / "mail" / "_slugs.json"):
            path.chmod(0)
        mail_storage._slugs._last_good = (None, {})

        assert release() == before
        assert self.leaves_the_queue(f"alice-cudo@{DOMAIN}")
        assert ["dad@x.test", "mom@x.test"] in sent_to(two_teams["outbox"])
        assert not self.leaves_the_queue(f"zoe-cudo@{DOMAIN}")

    @requires_nonroot
    def test_a_held_message_stays_held(self, two_teams, client):
        """A coach releases it, and another one would not get it."""
        from mail import relay
        from storage import mail_storage
        team_id, list_address = two_teams["team_id"], f"parents-cudo@{DOMAIN}"
        relay.process_inbound(raw_mail("Eve <eve@x.test>", list_address), envelope_recipients=[list_address])
        [held] = mail_storage.list_mail_quarantine(team_id)
        sent = len(two_teams["outbox"].sent())  # The coaches were told that it is held
        file = two_teams["membership"][COACH["id"]]
        file.chmod(0)
        _as(COACH2)

        def release():
            return client.post(f"/api/teams/{team_id}/mail/quarantine/{held['id']}/release", json={}).status_code
        assert release() == 503
        assert mail_storage.list_mail_quarantine(team_id) == [held]
        assert len(two_teams["outbox"].sent()) == sent

        file.chmod(0o644)
        assert release() == 200
        assert mail_storage.list_mail_quarantine(team_id) == []
        assert "coach@x.test" in sent_to(two_teams["outbox"])[-1]


# =============================================================================
# Erasure hooks
# =============================================================================

class TestErasure:
    def test_erase_player_scrubs_mail(self, configured):
        from storage import erasure, mail_storage as ms
        from mail import relay
        tid = configured["team_id"]
        relay.process_inbound(raw_mail("mom@x.test", f"alice-cudo@{DOMAIN}"), envelope_recipients=[f"alice-cudo@{DOMAIN}"])
        relay.process_inbound(raw_mail("who@x.test", f"alice-cudo@{DOMAIN}"), envelope_recipients=[f"alice-cudo@{DOMAIN}"])
        preview = erasure.erase_player(configured["alice"], dry_run=True)
        assert preview["counts"]["mailContacts"] == 2                  # Alice's alias + mom (only Alice's)
        assert ms.get_mail_directory(tid)["contacts"]                    # untouched by the preview
        result = erasure.erase_player(configured["alice"])
        assert result["counts"]["mailContacts"] == 2
        d = ms.get_mail_directory(tid)
        names = {c["name"] for c in d["contacts"]}
        assert "Alice Smith" not in names and "Mom Smith" not in names
        dad = next(c for c in d["contacts"] if c["name"] == "Dad Smith")
        assert dad["playerIds"] == [configured["bob"]]
        assert ms.list_mail_quarantine(tid) == []
        assert all(e.get("list") != "alice-cudo" for e in ms.read_mail_log(tid, 100))

    def test_erase_team_removes_directory(self, configured):
        from storage import erasure, mail_storage as ms
        tid = configured["team_id"]
        preview = erasure.erase_team(tid, dry_run=True)
        assert preview["counts"]["mailContacts"] == 6
        erasure.erase_team(tid)
        assert ms.get_mail_directory(tid) is None and ms.resolve_mail_slug("cudo") is None


class FakeSesClient:
    """Records every sesv2 ``send_email`` call; ``fail`` makes it raise."""

    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    def send_email(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail:
            raise RuntimeError("throttled")
        return {"MessageId": f"ses-{len(self.calls)}"}


class TestSesTransport:
    RAW = b'From: "Bob Smith via Coaches CUDO" <coaches-cudo@team.breakside.pro>\r\n\r\nhi\r\n'

    def test_raw_from_header_is_authoritative(self):
        """No FromEmailAddress in the call: SES applies that parameter over the
        raw message's From header, and the "Name via List" display name every
        recipient relies on is lost (the bare-address From of 2.1.0–2.1.7)."""
        from mail import transport
        client = FakeSesClient()
        ses = transport.SesTransport("us-east-1", "team-mail", client=client)
        assert ses.send(from_addr="coaches-cudo@team.breakside.pro",
                        recipients=["a@x.test"], raw=self.RAW) == "ses-1"
        (call,) = client.calls
        assert "FromEmailAddress" not in call
        assert call["Content"] == {"Raw": {"Data": self.RAW}}
        assert call["Destination"] == {"ToAddresses": ["a@x.test"]}
        assert call["ConfigurationSetName"] == "team-mail"

    def test_batches_of_fifty_envelope_recipients(self):
        from mail import transport
        client = FakeSesClient()
        ses = transport.SesTransport("us-east-1", client=client)
        recipients = [f"r{i}@x.test" for i in range(120)]
        assert ses.send(from_addr="coaches-cudo@team.breakside.pro",
                        recipients=recipients, raw=self.RAW) == "ses-1"
        assert [len(c["Destination"]["ToAddresses"]) for c in client.calls] == [50, 50, 20]
        assert all("ConfigurationSetName" not in c and "FromEmailAddress" not in c
                   for c in client.calls)

    def test_provider_failure_is_a_transport_error(self):
        from mail import transport
        ses = transport.SesTransport("us-east-1", client=FakeSesClient(fail=True))
        with pytest.raises(transport.TransportError):
            ses.send(from_addr="coaches-cudo@team.breakside.pro", recipients=["a@x.test"], raw=self.RAW)


# =============================================================================
# Event lists (<slug>-<event>@): a subset of the roster plus pickup players
# =============================================================================

@pytest.fixture
def with_event(configured):
    """configured plus an event list ``cudo-states``: Alice Smith going (so
    mom and dad), Bob not; a pickup player Zed with two parent addresses."""
    from storage import mail_storage as ms
    tid = configured["team_id"]
    ev = ms.add_mail_event(tid, {"slug": "states", "name": "States", "playerIds": [configured["alice"]]})
    zed = ms.add_mail_event_contact(tid, ev["id"], {"kind": "player", "name": "Zed Pickup", "email": "zed@x.test"})
    zed_parents = ms.add_mail_event_contact(tid, ev["id"], {
        "kind": "guardian", "name": "Parents of Zed", "emails": "zedmom@x.test, zeddad@x.test", "playerIds": zed["playerIds"]})
    configured.update({"event": ev, "zed": zed, "zed_parents": zed_parents})
    return configured


class TestEventLists:
    def test_lookup_address_covers_event_lists(self, with_event):
        """A pickup parent exists only on the event list: the lookup names the
        list rather than calling the address unknown. A roster parent going
        to the event is on its list too; one staying home is not."""
        from mail import directory as dm
        tid = with_event["team_id"]
        zedmom = dm.lookup_address(tid, "zedmom@x.test")
        assert zedmom["contacts"] == [] and zedmom["mayPost"] == [] and zedmom["receives"] == []
        assert [(e["slug"], e["mayPost"], e["receives"]) for e in zedmom["events"]] == [("states", True, True)]
        c = zedmom["events"][0]["contacts"][0]
        assert (c["name"], c["kind"], c["addressIndex"], c["addressCount"], c["playerNames"]) == ("Parents of Zed", "guardian", 1, 2, ["Zed Pickup"])
        mom = dm.lookup_address(tid, "mom@x.test")             # Alice is going
        assert [(e["slug"], e["mayPost"], e["receives"], e["contacts"]) for e in mom["events"]] == [("states", True, True, [])]
        bob_dad = dm.lookup_address(tid, "lee@x.test")
        assert bob_dad["events"] == []                           # nobody at all
        from storage import mail_storage as ms
        ms.add_mail_contact(tid, {"kind": "guardian", "name": "Bob Only", "email": "bobonly@x.test", "playerIds": [with_event["bob"]]})
        assert dm.lookup_address(tid, "bobonly@x.test")["events"] == []   # Bob is not going: not on the list, may not post

    def test_address_rules(self):
        from mail import addresses as a
        assert a.validate_event_slug(" States ") == "states"
        for bad in ("", "x" * 25, "Sta tes", "parents", "coaches", "-states"):
            with pytest.raises(a.AddressError):
                a.validate_event_slug(bad)
        assert a.local_part("event", "cudo", "states") == "cudo-states"
        locals_ = {"cudo-states": ("cudo", "states")}
        assert a.parse_local_part("Cudo-States", ["cudo", "states"], locals_) == ("event", "cudo", "states")
        # without the registration the same local reads as a player on team "states"
        assert a.parse_local_part("cudo-states", ["cudo", "states"]) == ("player", "states", "cudo")
        assert a.parse_local_part("parents-cudo", ["cudo"], locals_) == ("parents", "cudo", None)

    def test_storage_and_index(self, with_event):
        from storage import mail_storage as ms
        tid, ev = with_event["team_id"], with_event["event"]
        assert ms.list_mail_event_locals() == {"cudo-states": ("cudo", "states")}
        assert ev["subjectTag"] == "[CUDO States]" and ev["postPolicy"] == ["anyone"] and ev["replyTo"] == "list"
        assert ev["enabled"] is True and ev["playerIds"] == [with_event["alice"]]
        # duplicates and bad names
        with pytest.raises(ValueError):
            ms.add_mail_event(tid, {"slug": "states", "name": "Again"})
        with pytest.raises(Exception):
            ms.add_mail_event(tid, {"slug": "bad name", "name": "X"})
        with pytest.raises(ValueError):
            ms.add_mail_event(tid, {"slug": "x", "name": ""})
        # rename the event: the index follows
        ev2 = ms.update_mail_event(tid, ev["id"], {"slug": "states-2026", "name": "States 2026", "subjectTag": "[States]"})
        assert ev2["slug"] == "states-2026" and ms.list_mail_event_locals() == {"cudo-states-2026": ("cudo", "states-2026")}
        assert ms.update_mail_event(tid, "me_missing", {"name": "x"}) is None
        # rename the team: the index follows too
        ms.update_mail_settings(tid, slug="cudo-mixed")
        assert ms.list_mail_event_locals() == {"cudo-mixed-states-2026": ("cudo-mixed", "states-2026")}
        ms.update_mail_settings(tid, slug="cudo")
        # the event list's own contacts
        contacts = ms.get_mail_event(tid, ev["id"])["contacts"]
        assert [c["kind"] for c in contacts] == ["player", "guardian"]
        assert contacts[0]["playerIds"][0].startswith("pickup_") and contacts[1]["playerIds"] == contacts[0]["playerIds"]
        assert contacts[1]["emails"] == ["zedmom@x.test", "zeddad@x.test"]
        for bad in (
            {"kind": "manager", "name": "X", "email": "m@x.test"},                       # only players + guardians
            {"kind": "guardian", "name": "X", "email": "g@x.test"},                      # no pickup
            {"kind": "guardian", "name": "X", "email": "g@x.test", "playerIds": ["nope"]},
            {"kind": "player", "name": "Zed Again", "playerIds": contacts[0]["playerIds"]},
            {"kind": "guardian", "name": "Dup", "email": "zedmom@x.test", "playerIds": contacts[0]["playerIds"]},
        ):
            with pytest.raises(ValueError):
                ms.add_mail_event_contact(tid, ev["id"], bad)
        with pytest.raises(KeyError):
            ms.add_mail_event_contact(tid, "me_missing", {"kind": "player", "name": "X"})
        # editing keeps the kind and gives nobody an alias; removing the pickup takes the guardians linked only to them
        zed = ms.update_mail_event_contact(tid, ev["id"], with_event["zed"]["id"], {"kind": "guardian", "alias": "zed", "emails": "zed2@x.test"})
        assert zed["kind"] == "player" and zed["alias"] is None and zed["emails"] == ["zed2@x.test"]
        assert ms.remove_mail_event_contact(tid, ev["id"], with_event["zed"]["id"]) is True
        assert ms.get_mail_event(tid, ev["id"])["contacts"] == []
        assert ms.remove_mail_event_contact(tid, ev["id"], "mc_missing") is False
        # removing the list clears its address
        assert ms.remove_mail_event(tid, ev["id"]) is True and ms.list_mail_event_locals() == {}
        assert ms.remove_mail_event(tid, ev["id"]) is False

    def test_event_address_cannot_shadow_another_team(self, with_event):
        """Team "cudo" wants an event "mixed"; team "cudo-mixed" exists and
        cudo-mixed@ is its everyone address. And team "states" exists: a
        player alias "cudo" there would be cudo-states@, which is our event."""
        from storage import mail_storage as ms, team_storage
        tid, other = with_event["team_id"], with_event["other_team"]
        ms.create_mail_directory(other, "cudo-mixed", "Other")
        with pytest.raises(ValueError):
            ms.add_mail_event(tid, {"slug": "mixed", "name": "Mixed"})
        third = team_storage.save_team({"name": "Third", "playerIds": []})
        with pytest.raises(ValueError):            # cudo-states@ is already an event address
            ms.update_mail_settings(other, slug="cudo-states")
        ms.create_mail_directory(third, "states", "States Team")
        with pytest.raises(ValueError):            # alias cudo on team states = cudo-states@
            ms.add_mail_contact(third, {"kind": "player", "name": "Cudo Kid", "playerIds": ["Kid-1"], "alias": "cudo"})
        # and the other way round: our event "zz-states" would be cudo-zz-states@,
        # which reads as player "cudo-zz" on team "states"
        with pytest.raises(ValueError):
            ms.add_mail_event(tid, {"slug": "zz-states", "name": "x"})
        # within the team: slug "cudo", event "x-cudo" is cudo-x-cudo@, player alias "cudo-x"
        ms.add_mail_contact(tid, {"kind": "player", "name": "Odd Kid", "playerIds": ["Kid-3"], "alias": "cudo-x"})
        with pytest.raises(ValueError):
            ms.add_mail_event(tid, {"slug": "x-cudo", "name": "x"})
        assert ms.add_mail_event(tid, {"slug": "y-cudo", "name": "y"})["slug"] == "y-cudo"

    def test_recipients_and_posting(self, with_event):
        from mail import relay
        from storage import mail_storage as ms
        tid = with_event["team_id"]
        addr = f"cudo-states@{DOMAIN}"
        # Alice's dad posts: coaches, the manager, Alice's guardians, Zed and Zed's parents. Not Bob.
        r = relay.process_inbound(raw_mail("Dad Smith <dad@x.test>", addr, subject="Hotel block"), envelope_recipients=[addr])
        assert (r[0].action, r[0].recipients) == ("relay", 8)
        send = with_event["outbox"].sent()[-1]
        assert sorted(send["recipients"]) == ["carol@x.test", "coach2@x.test", "coach@x.test", "dad@x.test", "mom@x.test",
                                              "zed@x.test", "zeddad@x.test", "zedmom@x.test"]
        import email as email_lib
        from email import policy as email_policy
        out = email_lib.message_from_bytes(send["raw"], policy=email_policy.default)
        assert out["From"].addresses[0].display_name == "Dad Smith via States (CUDO)"
        assert out["From"].addresses[0].addr_spec == addr
        assert out["Subject"] == "[CUDO States] Hotel block"
        assert [(a.display_name, a.addr_spec) for a in out["Reply-To"].addresses] == [("States (CUDO)", addr)]
        assert out["X-Breakside-List"] == "cudo-states"
        entry = ms.read_mail_log(tid, 1)[0]
        assert entry["kind"] == "event" and entry["list"] == "cudo-states" and entry["senderKinds"] == ["guardian"]
        # Zed's mom (an event-only contact) may post to the event list …
        r = relay.process_inbound(raw_mail("Zed Mom <zedmom@x.test>", addr), envelope_recipients=[addr])
        assert r[0].action == "relay"
        # … but is a stranger to every other list.
        r = relay.process_inbound(raw_mail("Zed Mom <zedmom@x.test>", f"parents-cudo@{DOMAIN}"), envelope_recipients=[f"parents-cudo@{DOMAIN}"])
        assert (r[0].action, r[0].reason) == ("quarantine", "unknown-sender")
        assert "zedmom@x.test" not in sum((s["recipients"] for s in with_event["outbox"].sent() if s["from"] != addr), [])
        # Bob (in the directory, not going) is held with its own reason; a coach can release.
        r = relay.process_inbound(raw_mail("Bob <bob@x.test>", addr), envelope_recipients=[addr])
        assert (r[0].action, r[0].reason) == ("quarantine", "not-on-event")
        held = ms.list_mail_quarantine(tid)[0]
        out = relay.release_quarantine(tid, held["id"])
        assert out[0].action == "relay"
        # A stranger is still unknown-sender; a disabled list holds everything.
        r = relay.process_inbound(raw_mail("who@x.test", addr), envelope_recipients=[addr])
        assert (r[0].action, r[0].reason) == ("quarantine", "unknown-sender")
        ms.update_mail_event(tid, with_event["event"]["id"], {"enabled": False})
        r = relay.process_inbound(raw_mail("coach@x.test", addr), envelope_recipients=[addr])
        assert (r[0].action, r[0].reason) == ("quarantine", "list-disabled")
        # Post policy by kind applies within the membership.
        ms.update_mail_event(tid, with_event["event"]["id"], {"enabled": True, "postPolicy": ["coach"]})
        r = relay.process_inbound(raw_mail("dad@x.test", addr), envelope_recipients=[addr])
        assert (r[0].action, r[0].reason) == ("quarantine", "not-allowed-to-post")

    def test_bounces_and_erasure_reach_event_contacts(self, with_event):
        from mail import relay
        from storage import erasure, mail_storage as ms
        tid, ev = with_event["team_id"], with_event["event"]
        assert fails_at(tid, "zeddad@x.test", list_key="cudo-states") == 1
        parents = next(c for c in ms.get_mail_event(tid, ev["id"])["contacts"] if c["kind"] == "guardian")
        assert parents["bounces"]["zeddad@x.test"]["kind"] == "hard"
        addr = f"cudo-states@{DOMAIN}"
        relay.process_inbound(raw_mail("coach@x.test", addr), envelope_recipients=[addr])
        assert "zeddad@x.test" not in with_event["outbox"].sent()[-1]["recipients"]
        ms.update_mail_event_contact(tid, ev["id"], parents["id"], {"bounces": None})
        assert ms.get_mail_event(tid, ev["id"])["contacts"][1]["bounces"] == {}
        # Erasing Alice takes her off the event list.
        erasure.erase_player(with_event["alice"])
        assert ms.get_mail_event(tid, ev["id"])["playerIds"] == []

    def test_sync_from_tournament_event(self, with_event):
        from mail import directory as dm
        from storage import event_storage, mail_storage as ms
        tid, ev = with_event["team_id"], with_event["event"]
        with pytest.raises(ValueError):
            dm.sync_event_roster(tid, ev["id"])                    # not linked
        with pytest.raises(KeyError):
            dm.sync_event_roster(tid, "me_missing")
        tourney = event_storage.save_event({"name": "HS States", "teamId": tid, "roster": {
            "playerIds": [with_event["bob"], with_event["alice2"], "Gone-0000"],
            "pickupPlayers": [{"id": "Pickup-Yul-1a2b", "name": "Yul Pickup", "gender": "MMP"},
                              {"id": with_event["zed"]["playerIds"][0], "name": "Zed Pickup"}],
        }})
        ms.update_mail_event(tid, ev["id"], {"eventId": tourney})
        result = dm.sync_event_roster(tid, ev["id"])
        assert sorted(result["playerIds"]) == sorted([with_event["bob"], with_event["alice2"]])     # unknown ids dropped
        assert [c["name"] for c in result["added"]] == ["Yul Pickup"]                            # Zed already there
        updated = ms.get_mail_event(tid, ev["id"])
        assert [c["name"] for c in updated["contacts"] if c["kind"] == "player"] == ["Zed Pickup", "Yul Pickup"]
        assert dm.sync_event_roster(tid, ev["id"])["added"] == []                                 # idempotent
        view = dm.directory_view(tid)
        assert view["tournamentEvents"][0] == {"id": tourney, "name": "HS States", "status": "open", "playerCount": 3, "pickupCount": 2}
        e = view["events"][0]
        assert e["address"] == f"cudo-states@{DOMAIN}" and e["eventId"] == tourney
        assert {r["email"] for r in e["recipients"]} == {"coach@x.test", "coach2@x.test", "carol@x.test", "bob@x.test", "dad@x.test",
                                                          "zed@x.test", "zedmom@x.test", "zeddad@x.test"}

    def test_api(self, client, configured):
        from storage import event_storage
        _as(COACH)
        tid = configured["team_id"]
        base = f"/api/teams/{tid}/mail/events"
        r = client.post(base, json={"slug": "States", "name": "States 2026", "playerIds": [configured["alice"]]})
        assert r.status_code == 200, r.text
        ev = r.json()["event"]
        assert ev["address"] == f"cudo-states@{DOMAIN}" and ev["slug"] == "states" and len(ev["recipients"]) == 5
        assert client.post(base, json={"slug": "states", "name": "Again"}).status_code == 400
        assert client.post(base, json={"slug": "parents", "name": "Nope"}).status_code == 400
        # a pickup with parent addresses in one call
        r = client.post(f"{base}/{ev['id']}/contacts", json={"kind": "player", "name": "Zed Pickup",
                                                             "email": "", "guardianEmails": "zm@x.test, zd@x.test"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["contact"]["kind"] == "player" and body["guardian"]["name"] == "Parents of Zed Pickup"
        assert body["guardian"]["emails"] == ["zm@x.test", "zd@x.test"] and len(body["event"]["recipients"]) == 7
        # a bad guardian address rolls the pickup back too
        r = client.post(f"{base}/{ev['id']}/contacts", json={"kind": "player", "name": "Yul", "guardianEmails": "not-an-address"})
        assert r.status_code == 400 and [c["name"] for c in client.get(f"/api/teams/{tid}/mail").json()["events"][0]["contacts"]] == ["Zed Pickup", "Parents of Zed Pickup"]
        # another guardian by name, edit, remove
        pickup_id = body["contact"]["playerIds"][0]
        r = client.post(f"{base}/{ev['id']}/contacts", json={"kind": "guardian", "name": "Zed Gran", "emails": "gran@x.test", "playerIds": [pickup_id]})
        assert r.status_code == 200
        gran = r.json()["contact"]
        r = client.patch(f"{base}/{ev['id']}/contacts/{gran['id']}", json={"emails": "gran@x.test, gran2@x.test"})
        assert r.status_code == 200 and r.json()["contact"]["emails"] == ["gran@x.test", "gran2@x.test"]
        assert client.patch(f"{base}/{ev['id']}/contacts/mc_missing", json={"name": "x"}).status_code == 404
        assert client.delete(f"{base}/{ev['id']}/contacts/{gran['id']}").status_code == 200
        # settings and roster
        r = client.patch(f"{base}/{ev['id']}", json={"playerIds": [configured["alice"], configured["bob"]], "replyTo": "coaches", "subjectTag": "[States]"})
        assert r.status_code == 200 and len(r.json()["event"]["recipients"]) == 8
        assert client.patch(f"{base}/{ev['id']}", json={"replyTo": "me"}).status_code == 400
        assert client.patch(f"{base}/me_missing", json={"name": "x"}).status_code == 404
        # link to a tournament event and sync
        tourney = event_storage.save_event({"name": "HS States", "teamId": tid, "roster": {"playerIds": [configured["alice2"]], "pickupPlayers": []}})
        assert client.post(f"{base}/{ev['id']}/sync").status_code == 400          # not linked yet
        r = client.patch(f"{base}/{ev['id']}", json={"eventId": tourney})
        r = client.post(f"{base}/{ev['id']}/sync")
        assert r.status_code == 200 and r.json()["playerIds"] == [configured["alice2"]]
        # creating a linked list copies the roster on creation
        r = client.post(base, json={"slug": "states-b", "name": "States B", "eventId": tourney})
        assert r.status_code == 200 and r.json()["event"]["playerIds"] == [configured["alice2"]]
        view = client.get(f"/api/teams/{tid}/mail").json()
        assert [e["slug"] for e in view["events"]] == ["states", "states-b"] and view["addresses"]["eventPattern"] == f"cudo-<event>@{DOMAIN}"
        assert view["tournamentEvents"][0]["id"] == tourney
        # viewers and outsiders see nothing
        _as(VIEWER)
        assert client.post(base, json={"slug": "x", "name": "x"}).status_code == 403
        assert client.get(f"/api/teams/{tid}/mail").status_code == 403
        _as(COACH)
        assert client.delete(f"{base}/{ev['id']}").status_code == 200
        assert client.delete(f"{base}/{ev['id']}").status_code == 404


# =============================================================================
# Per-team subdomains, the apex and system forwards (Comms Phase 0.5)
# =============================================================================

BASE = "breakside.pro"


@pytest.fixture
def with_base(configured, monkeypatch):
    """configured plus a base domain, in the default (list) display style,
    with a help@ forward to the maintainer's address."""
    import config
    monkeypatch.setattr(config, "MAIL_BASE_DOMAIN", BASE)
    monkeypatch.setattr(config, "MAIL_ADDRESS_STYLE", "list")
    monkeypatch.setattr(config, "MAIL_FORWARDS", "help=owner@x.test, postmaster=owner@x.test,bad,=x,abuse=nope")
    return configured


def head_of(send):
    return send["raw"].split(b"\r\n\r\n")[0].decode()


def header(send, name):
    """One header of a sent message, unfolded (long List-* values wrap in the raw bytes)."""
    import email
    from email import policy as email_policy
    msg = email.message_from_bytes(send["raw"], policy=email_policy.default)
    value = msg[name]
    return " ".join(str(value).split()) if value is not None else None


class TestSubdomainSpelling:
    @pytest.mark.parametrize("to", [
        f"parents@cudo.{BASE}", f"Parents@CUDO.{BASE}", f"parents-cudo@{BASE}",
    ])
    def test_every_spelling_is_the_parents_list(self, with_base, to):
        from mail import relay
        from storage import mail_storage as ms
        results = relay.process_inbound(raw_mail("Mom Smith <mom@x.test>", to), envelope_recipients=[to], source="test")
        assert [(r.action, r.recipients) for r in results] == [("relay", 5)]
        # the display style is still "list", so From and the result address are the old spelling
        assert results[0].address == f"parents-cudo@{DOMAIN}"
        send = with_base["outbox"].sent()[-1]
        assert send["from"] == f"parents-cudo@{DOMAIN}"
        head = head_of(send)
        assert f"From: Mom Smith via Parents CUDO <parents-cudo@{DOMAIN}>" in head
        assert f"To: {to}" in head                                   # To passes through as written
        assert f"List-Id: \"Parents CUDO\" <parents-cudo.{DOMAIN}>" in head
        assert "X-Breakside-List: parents-cudo" in head
        entry = ms.read_mail_log(with_base["team_id"], 1)[0]
        assert entry["list"] == "parents-cudo" and entry["kind"] == "parents"   # the canonical key, whatever arrived

    @pytest.mark.parametrize("to", [f"team@cudo.{BASE}", f"cudo@cudo.{BASE}", f"cudo@{BASE}", f"cudo@{DOMAIN}"])
    def test_everyone_four_ways(self, with_base, to):
        from mail import relay
        results = relay.process_inbound(raw_mail("Dad <dad@x.test>", to), envelope_recipients=[to])
        assert (results[0].action, results[0].recipients) == ("relay", 6)
        assert f"Reply-To: Coaches CUDO <coaches-cudo@{DOMAIN}>" in head_of(with_base["outbox"].sent()[-1])

    def test_player_alias_and_event_at_the_subdomain(self, with_event, monkeypatch):
        import config
        from mail import relay
        from storage import mail_storage as ms
        monkeypatch.setattr(config, "MAIL_BASE_DOMAIN", BASE)
        monkeypatch.setattr(config, "MAIL_ADDRESS_STYLE", "list")
        tid = with_event["team_id"]
        results = relay.process_inbound(raw_mail("Coach Dave <coach@x.test>", f"alice@cudo.{BASE}"), envelope_recipients=[f"alice@cudo.{BASE}"])
        assert results[0].action == "relay" and results[0].address == f"alice-cudo@{DOMAIN}"
        assert ms.read_mail_log(tid, 1)[0]["list"] == "alice-cudo"
        results = relay.process_inbound(raw_mail("Mom Smith <mom@x.test>", f"states@cudo.{BASE}"), envelope_recipients=[f"states@cudo.{BASE}"])
        assert (results[0].action, results[0].address) == ("relay", f"cudo-states@{DOMAIN}")
        assert ms.read_mail_log(tid, 1)[0]["list"] == "cudo-states"
        # an unknown alias at the subdomain is held like the list spelling's would be
        results = relay.process_inbound(raw_mail("Mom Smith <mom@x.test>", f"nobody@cudo.{BASE}"), envelope_recipients=[f"nobody@cudo.{BASE}"])
        assert (results[0].action, results[0].reason) == ("quarantine", "unknown-alias")

    def test_two_spellings_of_one_list_on_one_envelope_relay_once(self, with_base):
        from mail import relay
        to = [f"parents-cudo@{DOMAIN}", f"parents@cudo.{BASE}"]
        results = relay.process_inbound(raw_mail("Mom Smith <mom@x.test>", ", ".join(to)), envelope_recipients=to)
        assert [r.action for r in results] == ["relay"]
        assert len(with_base["outbox"].sent()) == 1

    def test_unregistered_subdomain_is_dropped(self, with_base):
        from mail import relay
        to = f"parents@nosuchteam.{BASE}"
        results = relay.process_inbound(raw_mail("Mom Smith <mom@x.test>", to), envelope_recipients=[to])
        assert [(r.action, r.reason, r.address) for r in results] == [("drop", "unknown-address", to)]
        assert with_base["outbox"].sent() == []

    def test_a_reply_to_the_subdomain_from_is_a_loop_too(self, with_base):
        from mail import relay
        to = f"parents-cudo@{DOMAIN}"
        results = relay.process_inbound(raw_mail(f"List <parents@cudo.{BASE}>", to), envelope_recipients=[to])
        assert (results[0].action, results[0].reason) == ("drop", "loop-own-address")
        # ...but a coach writing from the support identity is a person
        results = relay.process_inbound(raw_mail(f"Dave <help@{BASE}>", f"coaches-cudo@{DOMAIN}"), envelope_recipients=[f"coaches-cudo@{DOMAIN}"])
        assert (results[0].action, results[0].reason) == ("quarantine", "unknown-sender")   # not in the directory, not a loop

    def test_subdomain_style_changes_from_and_views_but_not_list_id(self, with_base, monkeypatch):
        import config
        from mail import relay, directory as dm
        monkeypatch.setattr(config, "MAIL_ADDRESS_STYLE", "subdomain")
        tid = with_base["team_id"]
        results = relay.process_inbound(raw_mail("Mom Smith <mom@x.test>", f"parents-cudo@{DOMAIN}"), envelope_recipients=[f"parents-cudo@{DOMAIN}"])
        assert results[0].address == f"parents@cudo.{BASE}"
        send = with_base["outbox"].sent()[-1]
        assert send["from"] == f"parents@cudo.{BASE}"
        head = head_of(send)
        assert f"From: Mom Smith via Parents CUDO <parents@cudo.{BASE}>" in head
        assert f"Reply-To: Parents CUDO <parents@cudo.{BASE}>" in head
        assert header(send, "List-Id") == f'"Parents CUDO" <parents-cudo.{DOMAIN}>'     # pinned
        assert header(send, "List-Unsubscribe") == f"<mailto:coaches@cudo.{BASE}?subject=unsubscribe%20parents-cudo>"
        assert header(send, "X-Breakside-List") == "parents-cudo"
        # a player alias copy: From, Reply-To and the "also" all in the new spelling
        relay.process_inbound(raw_mail("Coach Dave <coach@x.test>", f"alice-cudo@{DOMAIN}"), envelope_recipients=[f"alice-cudo@{DOMAIN}"])
        send = with_base["outbox"].sent()[-1]
        assert send["from"] == f"alice@cudo.{BASE}"
        assert header(send, "From").endswith(f"<alice@cudo.{BASE}>")
        assert f"<alice@cudo.{BASE}>" in header(send, "Reply-To")
        assert header(send, "List-Post") == f"<mailto:alice@cudo.{BASE}>"
        assert header(send, "List-Id") == f'"Alice Smith (CUDO)" <alice-cudo.{DOMAIN}>'
        assert header(send, "To") == f"alice-cudo@{DOMAIN}"              # as the sender wrote it
        # the admin view
        view = dm.directory_view(tid)
        assert view["addressStyle"] == "subdomain" and view["baseDomain"] == BASE and view["domain"] == DOMAIN
        a = view["addresses"]
        assert a["all"] == f"team@cudo.{BASE}" and a["apex"] == f"cudo@{BASE}" and a["coaches"] == f"coaches@cudo.{BASE}"
        assert a["playerPattern"] == f"<name>@cudo.{BASE}" and a["eventPattern"] == f"<event>@cudo.{BASE}"
        assert view["altAddresses"]["parents"] == [f"parents-cudo@{DOMAIN}"]
        assert view["altAddresses"]["coaches"] == [f"coach@cudo.{BASE}", f"coaches-cudo@{DOMAIN}"]
        assert view["altAddresses"]["playerPattern"] == [f"<name>-cudo@{DOMAIN}"]
        assert view["lists"]["player"]["address"] == f"<name>@cudo.{BASE}"
        assert next(p for p in view["roster"] if p["alias"] == "alice")["address"] == f"alice@cudo.{BASE}"
        # the test message goes out from the new spelling and replies to the new coaches address
        relay.send_test_message(tid, "coach@x.test", "Coach Dave")
        head = head_of(with_base["outbox"].sent()[-1])
        assert f"<team@cudo.{BASE}>" in head and f"Reply-To: coaches@cudo.{BASE}" in head

    def test_list_style_view_still_offers_the_apex_and_the_other_spelling(self, with_base):
        from mail import directory as dm
        view = dm.directory_view(with_base["team_id"])
        assert view["addressStyle"] == "list"
        assert view["addresses"]["all"] == f"cudo@{DOMAIN}" and view["addresses"]["apex"] == f"cudo@{BASE}"
        assert view["altAddresses"]["all"] == [f"team@cudo.{BASE}"]
        assert view["altAddresses"]["coaches"] == [f"coach-cudo@{DOMAIN}", f"coaches@cudo.{BASE}"]
        assert view["altAddresses"]["eventPattern"] == [f"<event>@cudo.{BASE}"]

    def test_no_base_domain_means_only_synonyms_and_no_apex(self, configured):
        from mail import directory as dm
        view = dm.directory_view(configured["team_id"])
        assert view["baseDomain"] == "" and "apex" not in view["addresses"]
        assert view["altAddresses"] == {"coaches": [f"coach-cudo@{DOMAIN}"]}

    def test_coach_singular_reaches_the_coaches(self, with_base):
        from mail import relay
        from storage import mail_storage as ms
        for to in (f"coach@cudo.{BASE}", f"coach-cudo@{DOMAIN}"):
            # two messages: the same one a second time would be a repeat for the list
            results = relay.process_inbound(raw_mail("Mom Smith <mom@x.test>", to, subject=f"For {to}"),
                                            envelope_recipients=[to])
            assert (results[0].action, results[0].address) == ("relay", f"coaches-cudo@{DOMAIN}")
            assert sorted(with_base["outbox"].sent()[-1]["recipients"]) == ["coach2@x.test", "coach@x.test"]   # a parent writing in is not a coach
            assert ms.read_mail_log(with_base["team_id"], 1)[0]["list"] == "coaches-cudo"

    def test_quarantine_release_and_notice_use_the_preferred_spelling(self, with_base, monkeypatch):
        import config
        from mail import relay
        from storage import mail_storage as ms
        monkeypatch.setattr(config, "MAIL_ADDRESS_STYLE", "subdomain")
        tid = with_base["team_id"]
        to = f"parents@cudo.{BASE}"
        results = relay.process_inbound(raw_mail("Stranger <who@x.test>", to), envelope_recipients=[to])
        assert results[0].action == "quarantine" and results[0].address == to
        notice = head_of(with_base["outbox"].sent()[-1]) + with_base["outbox"].sent()[-1]["raw"].decode(errors="replace")
        assert f"A message to {to} was held" in notice
        assert f'From: "Breakside (CUDO)" <coaches@cudo.{BASE}>' in notice
        item = ms.list_mail_quarantine(tid)[0]
        assert item["list"] == "parents-cudo"                               # stored under the canonical key
        released = relay.release_quarantine(tid, item["id"])
        assert released[0].action == "relay" and released[0].address == to


class TestSystemForwards:
    def test_help_is_forwarded_to_the_configured_address(self, with_base):
        import config
        from mail import relay
        assert config.mail_forwards() == {"help": "owner@x.test", "postmaster": "owner@x.test"}   # malformed pairs skipped
        to = f"help@{BASE}"
        raw = raw_mail("Stranger <who@x.test>", to, subject="Login trouble", extra=["Cc: someone@else.test"])
        results = relay.process_inbound(raw, envelope_recipients=[to], verdicts={"spf": "FAIL", "dkim": "PASS", "dmarc": "PASS"})
        assert [(r.action, r.team_id, r.recipients, r.address) for r in results] == [("relay", None, 1, to)]
        send = with_base["outbox"].sent()[-1]
        assert send["recipients"] == ["owner@x.test"] and send["from"] == to
        head = head_of(send)
        assert f"From: Stranger via Breakside Help <help@{BASE}>" in head
        assert "Reply-To: Stranger <who@x.test>" in head
        assert f"To: help@{BASE}" in head and "Cc: someone@else.test" in head   # headers pass through
        assert "Subject: Login trouble" in head                               # no tag
        assert "X-Breakside-List: help" in head
        assert "List-Id" not in head and "List-Unsubscribe" not in head and "Precedence" not in head
        assert "X-Original-From: Stranger <who@x.test>" in head

    def test_forward_drops_what_a_list_would_hold(self, with_base):
        from mail import relay
        to = f"help@{BASE}"
        # SES says the sender's domain disowns it: no quarantine to review for help@, so drop
        results = relay.process_inbound(raw_mail("Spoof <ceo@bank.test>", to), envelope_recipients=[to], verdicts={"dmarc": "FAIL"})
        assert (results[0].action, results[0].reason) == ("drop", "dmarc-fail")
        results = relay.process_inbound(raw_mail("Spam <x@y.test>", to), envelope_recipients=[to], verdicts={"spam": "FAIL"})
        assert (results[0].action, results[0].reason) == ("drop", "spam")
        # our own forward coming back carries the marker
        results = relay.process_inbound(raw_mail("Owner <owner@x.test>", to, extra=["X-Breakside-List: help"]), envelope_recipients=[to])
        assert (results[0].action, results[0].reason) == ("drop", "loop-own-header")
        # a bulk-precedence report (DMARC aggregate) is NOT a loop for a forward
        results = relay.process_inbound(raw_mail("DMARC <noreply-dmarc@mail.test>", to, extra=["Precedence: bulk"]), envelope_recipients=[to])
        assert results[0].action == "relay"
        # but a vacation responder is
        results = relay.process_inbound(raw_mail("Owner <owner@x.test>", to, extra=["Auto-Submitted: auto-replied"]), envelope_recipients=[to])
        assert (results[0].action, results[0].reason) == ("drop", "loop-auto-submitted")
        assert len(with_base["outbox"].sent()) == 1

    def test_forwards_need_the_base_domain_and_leave_lists_alone(self, configured, monkeypatch):
        import config
        from mail import relay
        monkeypatch.setattr(config, "MAIL_FORWARDS", "help=owner@x.test")
        # no base domain: help@breakside.pro is not ours at all
        results = relay.process_inbound(raw_mail("Who <who@x.test>", f"help@{BASE}"), envelope_recipients=[f"help@{BASE}"])
        assert results == []
        monkeypatch.setattr(config, "MAIL_BASE_DOMAIN", BASE)
        # help@ at the list domain or a team subdomain is nobody
        for to in (f"help@{DOMAIN}", f"help@cudo.{BASE}"):
            results = relay.process_inbound(raw_mail("Who <who@x.test>", to), envelope_recipients=[to])
            assert results[0].action != "relay"
        # a forward and a list on one envelope: two independent results
        to = [f"help@{BASE}", f"coaches-cudo@{DOMAIN}"]
        results = relay.process_inbound(raw_mail("Mom Smith <mom@x.test>", ", ".join(to)), envelope_recipients=to)
        assert [(r.action, r.team_id is None) for r in results] == [("relay", True), ("relay", False)]


class TestInTeamNamespace:
    """alias, event name and slug share one namespace in the subdomain spelling."""

    def test_alias_may_not_equal_an_event_name_either_way(self, with_event):
        from storage import mail_storage as ms
        from mail import directory as dm
        tid = with_event["team_id"]
        alice = next(c for c in ms.get_mail_directory(tid)["contacts"] if c.get("alias") == "alice")
        with pytest.raises(ValueError, match="event list"):
            ms.update_mail_contact(tid, alice["id"], {"alias": "states"})
        with pytest.raises(ValueError, match="player address name"):
            ms.add_mail_event(tid, {"slug": "alice", "name": "Alice Cup"})
        with pytest.raises(ValueError, match="player address name"):
            ms.update_mail_event(tid, with_event["event"]["id"], {"slug": "bob"})
        # a new roster player named like an event gets a different alias
        from storage import player_storage, team_storage
        pid = player_storage.save_player({"name": "States Jones"})
        team_storage.update_team(tid, {"playerIds": team_storage.get_team(tid)["playerIds"] + [pid]})
        added = dm.ensure_player_aliases(tid)
        assert [c["alias"] for c in added] == ["states-j"]

    def test_slug_may_not_equal_an_alias_or_event_name(self, with_event):
        from storage import mail_storage as ms
        tid = with_event["team_id"]
        with pytest.raises(ValueError, match="player address name"):
            ms.update_mail_settings(tid, slug="alice")
        with pytest.raises(ValueError, match="event list"):
            ms.update_mail_settings(tid, slug="states")
        with pytest.raises(ValueError, match="team's own"):
            ms.add_mail_event(tid, {"slug": "cudo", "name": "Cudo Cup"})
        alice = next(c for c in ms.get_mail_directory(tid)["contacts"] if c.get("alias") == "alice")
        with pytest.raises(ValueError, match="team's own"):
            ms.update_mail_contact(tid, alice["id"], {"alias": "cudo"})
        ms.update_mail_settings(tid, slug="cudo-mixed")   # a free name still works
        assert ms.get_mail_slug_for_team(tid) == "cudo-mixed"

    def test_old_data_with_both_resolves_to_the_event(self):
        from mail import addresses as a
        assert a.parse_subdomain_local("states", "cudo", ["states"]) == ("event", "cudo", "states")
        assert a.parse_subdomain_local("states", "cudo", []) == ("player", "cudo", "states")



# =============================================================================
# Delivery tracking: who each send went to, and what the provider reported
# =============================================================================

def ses_delivery(provider_id, recipients, millis=1800, when="2026-11-10T15:12:49.000Z"):
    return json.dumps({"eventType": "Delivery", "mail": {"messageId": provider_id},
                       "delivery": {"timestamp": when, "processingTimeMillis": millis, "recipients": recipients,
                                    "smtpResponse": "250 2.0.0 OK", "reportingMTA": "a.x.test"}})


def ses_delay(provider_id, address, code="421 4.7.0 Try again later"):
    return json.dumps({"eventType": "DeliveryDelay", "mail": {"messageId": provider_id},
                       "deliveryDelay": {"timestamp": "2026-11-10T15:20:00.000Z", "delayType": "TransientCommunicationFailure",
                                         "delayedRecipients": [{"emailAddress": address, "status": "4.7.0",
                                                                "diagnosticCode": code}]}})


def _poller():
    from mail import inbound
    return inbound.InboundPoller("q", region="us-east-1", bucket="bkt", hold_seconds=0,
                                 sqs_client=FakeSQS([]), s3_client=FakeS3({}))


def _relay_to_parents(configured, subject="Hotel block"):
    from mail import relay
    from storage import mail_storage as ms
    relay.process_inbound(raw_mail("mom@x.test", f"parents-cudo@{DOMAIN}", subject=subject),
                          envelope_recipients=[f"parents-cudo@{DOMAIN}"])
    return ms.read_mail_log(configured["team_id"], 1)[0]


class TestDeliveryTracking:
    def test_every_recipient_starts_pending_and_events_fill_in(self, configured):
        from storage import mail_storage as ms
        tid = configured["team_id"]
        row = _relay_to_parents(configured)
        pid = row["providerId"]
        status = ms.mail_delivery_status(tid, row)
        everyone = ["carol@x.test", "coach2@x.test", "coach@x.test", "dad@x.test", "mom@x.test"]
        assert sorted(r["email"] for r in status["recipients"]) == everyone
        assert status["counts"]["sent"] == 5 and status["counts"]["pending"] == 5 and status["slowestSeconds"] is None

        poller = _poller()
        poller.handle_body(ses_delivery(pid, ["mom@x.test", "Coach@X.test"]))        # one event, two recipients; case folded
        poller.handle_body(ses_delay(pid, "dad@x.test"))
        by = {r["email"]: r for r in ms.mail_delivery_status(tid, row)["recipients"]}
        assert by["mom@x.test"]["status"] == "delivered" and by["mom@x.test"]["seconds"] == 1.8
        assert by["mom@x.test"]["at"] == "2026-11-10T15:12:49.000Z" and by["mom@x.test"]["detail"] == "250 2.0.0 OK"
        assert by["coach@x.test"]["status"] == "delivered"
        assert by["dad@x.test"]["status"] == "delayed" and by["dad@x.test"]["detail"].startswith("421 4.7.0")
        assert by["carol@x.test"]["status"] == "pending"

        # the deferred copy arrives three hours later: delivered, and it still says why it was slow
        poller.handle_body(ses_delivery(pid, ["dad@x.test"], millis=11_400_000, when="2026-11-10T18:22:00.000Z"))
        # a bounce is the last word for that address, also when "delivered" was reported first
        poller.handle_body(ses_delivery(pid, ["carol@x.test"]))
        poller.handle_body(json.dumps({"notificationType": "Bounce", "mail": {"messageId": pid},
                                       "bounce": {"bounceType": "Permanent", "bounceSubType": "General",
                                                  "timestamp": "2026-11-10T15:13:00.000Z",
                                                  "bouncedRecipients": [{"emailAddress": "carol@x.test",
                                                                         "diagnosticCode": "550 5.1.1 no such user"}]}}))
        status = ms.mail_delivery_status(tid, row)
        by = {r["email"]: r for r in status["recipients"]}
        assert by["dad@x.test"]["status"] == "delivered" and by["dad@x.test"]["seconds"] == 11400.0
        assert by["dad@x.test"]["delay"].startswith("421 4.7.0")
        assert by["carol@x.test"]["status"] == "bounced" and by["carol@x.test"]["detail"] == "hard: 550 5.1.1 no such user"
        assert status["counts"] == {"sent": 5, "pending": 1, "delivered": 3, "delayed": 0, "bounced": 1,
                                    "complaint": 0, "rejected": 0}
        assert status["slowestSeconds"] == 11400.0
        # the contact is still flagged exactly as before tracking existed
        assert ms.get_mail_contact(tid, configured["mgr"]["id"])["bounces"]["carol@x.test"]["kind"] == "hard"

        (shown,) = [e for e in ms.attach_delivery(tid, ms.read_mail_log(tid, 10)) if e["id"] == row["id"]]
        assert shown["delivery"] == {**status["counts"], "slowestSeconds": 11400.0}
        assert all(e["delivery"] is None for e in ms.attach_delivery(tid, ms.read_mail_log(tid, 10)) if e["action"] == "bounce")

    def test_a_list_over_fifty_logs_every_send_id(self, configured):
        """SES takes 50 recipients per call. Only the first call's id used to
        reach the log row, so nothing reported about recipients 51 and up
        could be tied to the message."""
        from mail import relay, transport
        from storage import mail_storage as ms
        tid = configured["team_id"]
        for i in range(50):
            ms.add_mail_contact(tid, {"kind": "guardian", "name": f"Parent {i}", "email": f"p{i}@x.test",
                                      "playerIds": [configured["bob"]]})
        client = FakeSesClient()
        transport.set_transport(transport.SesTransport("us-east-1", "team-mail", client=client))
        row = _relay_to_parents(configured)
        assert [len(c["Destination"]["ToAddresses"]) for c in client.calls] == [50, 5]
        assert row["providerIds"] == ["ses-1", "ses-2"] and row["providerId"] == "ses-1" and row["recipients"] == 55
        second = client.calls[1]["Destination"]["ToAddresses"]
        _poller().handle_body(ses_delivery("ses-2", second[:1]))
        status = ms.mail_delivery_status(tid, row)
        assert status["counts"]["sent"] == 55 and status["counts"]["delivered"] == 1 and status["counts"]["pending"] == 54
        # a bounce from the second call is tied to the message now
        ms.record_mail_bounce(second[1], "hard", "550", provider_id="ses-2")
        assert ms.read_mail_log(tid, 1)[0]["relayedId"] == row["id"]

    def test_send_batches_wraps_a_transport_that_only_sends(self):
        from mail import transport

        class Plain:
            def send(self, *, from_addr, recipients, raw):
                return "id-1"

        assert transport.send_batches(Plain(), from_addr="a@x.test", recipients=["b@x.test"], raw=b"") == \
            [{"id": "id-1", "recipients": ["b@x.test"]}]
        ses = transport.SesTransport("us-east-1", client=FakeSesClient())
        batches = ses.send_batches(from_addr="a@x.test", recipients=[f"r{i}@x.test" for i in range(53)], raw=b"x")
        assert [(b["id"], len(b["recipients"])) for b in batches] == [("ses-1", 50), ("ses-2", 3)]

    def test_each_alias_row_shows_its_own_recipients(self, configured):
        """One message to two player aliases is several sends (one per
        audience), and every send id is on both rows; a row's delivery view
        is still only the people behind that alias."""
        from mail import relay
        from storage import mail_storage as ms
        tid = configured["team_id"]
        both = [f"alice-cudo@{DOMAIN}", f"bob-cudo@{DOMAIN}"]
        relay.process_inbound(raw_mail("Coach Dave <coach@x.test>", ", ".join(both)), envelope_recipients=both)
        rows = {r["list"]: r for r in ms.read_mail_log(tid, 2)}
        alice = {r["email"] for r in ms.mail_delivery_status(tid, rows["alice-cudo"])["recipients"]}
        bob = {r["email"] for r in ms.mail_delivery_status(tid, rows["bob-cudo"])["recipients"]}
        assert "mom@x.test" in alice and "mom@x.test" not in bob        # mom is only Alice's
        assert "bob@x.test" in bob and "bob@x.test" not in alice
        assert "dad@x.test" in alice and "dad@x.test" in bob            # dad is behind both
        assert len(alice) == rows["alice-cudo"]["recipients"] and len(bob) == rows["bob-cudo"]["recipients"]

    def test_what_is_not_tracked(self, configured):
        from mail import transport
        from storage import mail_storage as ms
        tid = configured["team_id"]
        # an event for a send nobody recorded (a system forward, a coach notice): nothing written
        assert ms.record_mail_delivery("ses-unknown", "mom@x.test", "delivered") is None
        _poller().handle_body(ses_delivery("ses-unknown", ["mom@x.test"]))
        assert not (configured["tmp"] / "mail" / tid / "delivery").exists()
        with pytest.raises(ValueError):
            ms.record_mail_delivery("x", "mom@x.test", "opened")
        # a row from before tracking: an id, but no record of who it went to
        old = ms.append_mail_log(tid, {"action": "relayed", "list": "parents-cudo", "recipients": 5,
                                       "providerId": "ses-old", "providerIds": ["ses-old"]})
        assert ms.mail_delivery_status(tid, old) is None
        assert ms.attach_delivery(tid, [dict(old)])[0]["delivery"] is None
        # the null transport's id names no send
        transport.set_transport(transport.NullTransport())
        row = _relay_to_parents(configured)
        assert row["providerId"] == "none" and ms.mail_delivery_status(tid, row) is None
        # a held message is not a send
        assert ms.mail_delivery_status(tid, {"action": "quarantined", "providerId": "ses-old"}) is None

    def test_events_find_their_team_after_a_restart(self, configured):
        from storage import mail_storage as ms
        tid = configured["team_id"]
        row = _relay_to_parents(configured)
        ms._send_teams.clear()                                         # a new process remembers nothing
        assert ms.find_mail_send_team(row["providerId"]) == tid
        _poller().handle_body(ses_delivery(row["providerId"], ["mom@x.test"]))
        assert ms.mail_delivery_status(tid, row)["counts"]["delivered"] == 1

    def test_retention(self, configured):
        from datetime import datetime, timezone
        from storage import mail_storage as ms
        tid = configured["team_id"]
        _relay_to_parents(configured)
        folder = configured["tmp"] / "mail" / tid / "delivery"
        (folder / "2026-07.jsonl").write_text("{}\n")
        (folder / "2026-08.jsonl").write_text("{}\n")
        current = sorted(p.name for p in folder.glob("*.jsonl"))[-1]
        assert ms.purge_mail_delivery(tid, today=datetime(2026, 11, 10, tzinfo=timezone.utc)) == 1
        assert sorted(p.name for p in folder.glob("*.jsonl")) == ["2026-08.jsonl", current]   # three whole months back are kept
        assert ms.purge_mail_delivery(tid, today=datetime(2027, 1, 2, tzinfo=timezone.utc)) == 1   # across a year end

    def test_erasure_scrubs_delivery_records(self, configured):
        from storage import erasure, mail_storage as ms
        tid = configured["team_id"]
        row = _relay_to_parents(configured)
        _poller().handle_body(ses_delivery(row["providerId"], ["mom@x.test", "dad@x.test"]))
        folder = configured["tmp"] / "mail" / tid / "delivery"
        assert "mom@x.test" in "".join(p.read_text() for p in folder.glob("*.jsonl"))
        erasure.erase_player(configured["alice"], dry_run=True)
        assert "mom@x.test" in "".join(p.read_text() for p in folder.glob("*.jsonl"))   # a preview changes nothing
        erasure.erase_player(configured["alice"])                      # mom is only Alice's: her contact goes
        text = "".join(p.read_text() for p in folder.glob("*.jsonl"))
        assert "mom@x.test" not in text and "dad@x.test" in text       # dad is also Bob's: he stays
        status = ms.mail_delivery_status(tid, row)
        assert status["counts"]["sent"] == 4 and status["counts"]["delivered"] == 1

    def test_api(self, client, configured, monkeypatch):
        tid = configured["team_id"]
        row = _relay_to_parents(configured)
        _poller().handle_body(ses_delivery(row["providerId"], ["mom@x.test"], millis=900_000))
        _poller().handle_body(ses_delay(row["providerId"], "dad@x.test"))
        _as(VIEWER)
        assert client.get(f"/api/teams/{tid}/mail/log/{row['id']}/delivery").status_code == 403
        _as(COACH)
        entry = next(e for e in client.get(f"/api/teams/{tid}/mail/log").json()["entries"] if e["id"] == row["id"])
        assert entry["delivery"]["sent"] == 5 and entry["delivery"]["delivered"] == 1 and entry["delivery"]["delayed"] == 1
        assert entry["delivery"]["slowestSeconds"] == 900.0
        view = client.get(f"/api/teams/{tid}/mail/log/{row['id']}/delivery").json()
        assert view["tracked"] is True and view["subject"] == "Hotel block" and view["list"] == "parents-cudo"
        assert [r["status"] for r in view["recipients"]] == ["delayed", "pending", "pending", "pending", "delivered"]
        dad, mom = view["recipients"][0], view["recipients"][-1]
        assert dad["contacts"] == [{"name": "Dad Smith", "kind": "guardian", "playerNames": ["Alice Smith", "Bob Jones"]}]
        assert mom["contacts"][0]["name"] == "Mom Smith" and mom["seconds"] == 900.0
        coach = next(r for r in view["recipients"] if r["email"] == "coach@x.test")
        assert coach["contacts"] == [{"name": "Coach Dave", "kind": "coach", "playerNames": []}]
        assert client.get(f"/api/teams/{tid}/mail/log/ml_nope/delivery").status_code == 404
        held = client.get(f"/api/teams/{tid}/mail/log").json()["entries"]
        assert all(e["delivery"] is None for e in held if e["action"] != "relayed")
        # the dev event endpoint is closed unless the backend runs without auth
        body = ses_delivery(row["providerId"], ["dad@x.test"])
        assert client.post("/api/mail/dev/event", content=body).status_code == 404
        monkeypatch.setenv("BREAKSIDE_AUTH_REQUIRED", "false")
        assert client.post("/api/mail/dev/event", content=body).json() == {"handled": "Delivery"}
        assert client.post("/api/mail/dev/event", content="not json").status_code == 400
        assert client.post("/api/mail/dev/event", content=ses_received(["x@x.test"], "k")).status_code == 400
        monkeypatch.setenv("BREAKSIDE_AUTH_REQUIRED", "true")
        view = client.get(f"/api/teams/{tid}/mail/log/{row['id']}/delivery").json()
        assert next(r for r in view["recipients"] if r["email"] == "dad@x.test")["status"] == "delivered"


# =============================================================================
# Failure and complaint notices: whose mail they are about
# =============================================================================
#
# The notices are the sending identity's, so one arrives for any mail that
# left from it, whoever sent it. A notice counts only when this server has
# the send on record as having gone to the address it names.

def ses_bounce(provider_id, address, permanent=True, code="550 5.1.1 no such user"):
    """A failure notice as the sending identity publishes it. With no
    ``provider_id`` it names no send at all."""
    return json.dumps({"notificationType": "Bounce",
                       "mail": {"messageId": provider_id} if provider_id else {},
                       "bounce": {"bounceType": "Permanent" if permanent else "Transient",
                                  "bounceSubType": "General", "timestamp": "2026-12-29T15:13:00.000Z",
                                  "bouncedRecipients": [{"emailAddress": address, "diagnosticCode": code}]}})


def ses_complaint(provider_id, address):
    return json.dumps({"notificationType": "Complaint",
                       "mail": {"messageId": provider_id} if provider_id else {},
                       "complaint": {"complaintFeedbackType": "abuse", "timestamp": "2026-12-29T15:20:00.000Z",
                                     "complainedRecipients": [{"emailAddress": address}]}})


def ses_soft_bounce(provider_id, address):
    return ses_bounce(provider_id, address, permanent=False, code="452 4.2.2 mailbox full")


def mail_files(env):
    """Every file the email lists keep, for every team, with its bytes: the
    contacts and their marks, the logs, the delivery records, held mail."""
    root = env["tmp"] / "mail"
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def give_other_team_lists(env, *contacts):
    """Email lists for the fixture's second team, with these contacts."""
    from storage import mail_storage as ms
    ms.create_mail_directory(env["other_team"], "teamb", "Team B")
    return [ms.add_mail_contact(env["other_team"], c) for c in contacts]


class TestANoticeAboutMailNotSentHere:
    """A notice about a message this server has no record of sending marks
    no contact and writes no line, in any team."""

    @pytest.fixture
    def two_teams(self, configured):
        """A list message has gone out, so the team has a log and delivery
        records, and mom is a contact of the second team as well."""
        give_other_team_lists(configured, {"kind": "manager", "name": "Morgan Vale", "email": "mom@x.test"})
        _relay_to_parents(configured)
        return configured

    @pytest.mark.parametrize("provider_id", ["0100018f-sent-by-somebody-else", None],
                             ids=["an id not sent here", "no id"])
    @pytest.mark.parametrize("notice", [ses_bounce, ses_soft_bounce, ses_complaint],
                             ids=["a permanent failure", "a temporary failure", "a complaint"])
    def test_nothing_is_marked_or_logged_in_any_team(self, two_teams, notice, provider_id):
        before = mail_files(two_teams)
        _poller().handle_body(notice(provider_id, "mom@x.test"))
        assert mail_files(two_teams) == before

    def test_a_temporary_failure_leaves_a_standing_mark_where_it_is(self, configured):
        from mail import policy
        from storage import mail_storage as ms
        tid = configured["team_id"]
        row = _relay_to_parents(configured)
        _poller().handle_body(ses_bounce(row["providerId"], "dad@x.test"))
        dad = ms.get_mail_contact(tid, configured["dad"]["id"])
        assert dad["bounces"]["dad@x.test"]["kind"] == "hard" and policy.deliverable_addresses(dad) == []
        before = mail_files(configured)
        _poller().handle_body(ses_soft_bounce("0100018f-sent-by-somebody-else", "dad@x.test"))
        assert mail_files(configured) == before
        assert policy.deliverable_addresses(ms.get_mail_contact(tid, configured["dad"]["id"])) == []

    def test_a_send_on_record_counts_only_for_the_addresses_it_went_to(self, configured):
        from mail import relay
        from storage import mail_storage as ms
        addr = f"coaches-cudo@{DOMAIN}"
        relay.process_inbound(raw_mail("coach@x.test", addr), envelope_recipients=[addr])
        row = ms.read_mail_log(configured["team_id"], 1)[0]
        assert row["action"] == "relayed" and row["recipients"] == 2
        before = mail_files(configured)
        _poller().handle_body(ses_bounce(row["providerId"], "mom@x.test"))     # the coaches' list does not reach mom
        assert mail_files(configured) == before

    def test_a_send_does_not_count_for_an_address_only_another_send_went_to(self, configured):
        """Two sends of one team: the parents' list reached mom, the
        coaches' list did not. A notice that names the second send and mom
        is about mail she was not sent."""
        from mail import relay
        from storage import mail_storage as ms
        _relay_to_parents(configured)
        addr = f"coaches-cudo@{DOMAIN}"
        relay.process_inbound(raw_mail("coach@x.test", addr), envelope_recipients=[addr])
        row = ms.read_mail_log(configured["team_id"], 1)[0]
        assert row["action"] == "relayed" and row["list"] == "coaches-cudo"
        before = mail_files(configured)
        for notice in (ses_bounce, ses_soft_bounce, ses_complaint):
            _poller().handle_body(notice(row["providerId"], "mom@x.test"))
        assert mail_files(configured) == before

    def test_a_notice_that_names_two_addresses_is_judged_address_by_address(self, configured):
        from storage import mail_storage as ms
        tid = configured["team_id"]
        row = _relay_to_parents(configured)
        note = json.loads(ses_bounce(row["providerId"], "bob@x.test"))         # a player: not on the parents' list
        note["bounce"]["bouncedRecipients"].append({"emailAddress": "dad@x.test", "diagnosticCode": "550"})
        _poller().handle_body(json.dumps(note))
        marks = {address: c["bounces"] for c in ms.get_mail_directory(tid)["contacts"] for address in c["emails"]}
        assert marks["bob@x.test"] == {} and marks["dad@x.test"]["dad@x.test"]["kind"] == "hard"
        assert [e["from"] for e in ms.read_mail_log(tid, 5) if e["action"] == "bounce"] == ["dad@x.test"]

    def test_the_poller_takes_such_a_notice_off_the_queue(self, configured):
        """Nothing to record is not a failure: the notice is handled and
        deleted, not left in the queue to come round again."""
        from mail import inbound
        _relay_to_parents(configured)
        before = mail_files(configured)
        sqs = FakeSQS([ses_bounce("0100018f-sent-by-somebody-else", "mom@x.test"), ses_complaint(None, "dad@x.test")])
        poller = inbound.InboundPoller("q", region="us-east-1", bucket="bkt", hold_seconds=0,
                                       sqs_client=sqs, s3_client=FakeS3({}))
        assert poller.poll_once() == 2 and sorted(sqs.deleted) == ["h0", "h1"]
        assert mail_files(configured) == before

    def test_the_journal_notes_it_with_the_address_masked(self, configured, caplog):
        import logging
        _relay_to_parents(configured)
        with caplog.at_level(logging.INFO, logger="mail.inbound"):
            _poller().handle_body(ses_bounce("0100018f-sent-by-somebody-else", "mom@x.test"))
            _poller().handle_body(ses_complaint("0100018f-sent-by-somebody-else", "dad@x.test"))
        assert "mom@x.test" not in caplog.text and "dad@x.test" not in caplog.text
        assert "mo…@x.test" in caplog.text and "da…@x.test" in caplog.text
        assert caplog.text.count("nothing marked") == 2 and "recorded on" not in caplog.text

    def test_a_coach_sees_no_trace_of_it(self, two_teams, client, monkeypatch):
        """Through the API, as the coaches' screen reads it: no mark on the
        contact, no line in the activity log, and the message that did go
        out still waits for its own reports. The notice comes in through the
        dev endpoint, which handles it as the poller does."""
        tid = two_teams["team_id"]
        monkeypatch.setenv("BREAKSIDE_AUTH_REQUIRED", "false")
        for body in (ses_bounce("0100018f-sent-by-somebody-else", "mom@x.test"), ses_complaint(None, "mom@x.test")):
            assert client.post("/api/mail/dev/event", content=body).status_code == 200
        monkeypatch.setenv("BREAKSIDE_AUTH_REQUIRED", "true")
        _as(COACH)
        contacts = client.get(f"/api/teams/{tid}/mail").json()["contacts"]
        assert [c["bounces"] for c in contacts if "mom@x.test" in c["emails"]] == [{}]
        entries = client.get(f"/api/teams/{tid}/mail/log").json()["entries"]
        assert [e["action"] for e in entries] == ["relayed"] and not entries[0].get("bounces")
        assert (entries[0]["delivery"]["bounced"], entries[0]["delivery"]["complaint"]) == (0, 0)
        _as(OUTSIDER)                                                  # the second team's coach
        other = two_teams["other_team"]
        theirs = client.get(f"/api/teams/{other}/mail").json()["contacts"]
        assert [c["bounces"] for c in theirs if "mom@x.test" in c["emails"]] == [{}]
        assert client.get(f"/api/teams/{other}/mail/log").json()["entries"] == []

    def test_the_storage_call_refuses_by_itself(self, two_teams):
        """``None`` is "no such send on record"; a number, 0 included, is how
        many contacts were marked for a send that is."""
        from mail import relay
        from storage import mail_storage as ms
        before = mail_files(two_teams)
        assert ms.record_mail_bounce("mom@x.test", "hard", "550", provider_id="0100018f-sent-by-somebody-else") is None
        assert ms.record_mail_bounce("mom@x.test", "complaint", "abuse") is None
        assert mail_files(two_teams) == before
        # a send on record that went to an address nobody keeps as a contact: known, and nobody to mark
        addr = f"coaches-cudo@{DOMAIN}"
        relay.process_inbound(raw_mail("coach@x.test", addr), envelope_recipients=[addr])
        pid = ms.read_mail_log(two_teams["team_id"], 1)[0]["providerId"]
        assert ms.record_mail_bounce("coach2@x.test", "hard", "550", provider_id=pid) == 0


class TestWhichOfTheServersOwnMailCanLeaveAMark:
    """A list message and a team's test message are sends the server keeps
    on record, and a notice about one marks the address as before. The
    notice of a held message, a forward and Give Feedback are sent without
    a record, and a notice about one of them marks nothing."""

    def test_a_list_message_marks_the_address_in_the_team_that_sent_it_and_no_other(self, configured):
        from mail import policy
        from storage import mail_storage as ms
        tid, other = configured["team_id"], configured["other_team"]
        (theirs,) = give_other_team_lists(configured, {"kind": "manager", "name": "Morgan Vale", "email": "mom@x.test"})
        row = _relay_to_parents(configured, subject="Hotel block")
        _poller().handle_body(ses_bounce(row["providerId"], "Mom@X.test"))
        mom = ms.get_mail_contact(tid, configured["mom"]["id"])
        assert mom["bounces"]["mom@x.test"]["kind"] == "hard" and mom["bounces"]["mom@x.test"]["relayedId"] == row["id"]
        assert policy.deliverable_addresses(mom) == []
        line = ms.read_mail_log(tid, 1)[0]
        assert (line["action"], line["reason"], line["from"], line["relayedId"], line["subject"]) == \
            ("bounce", "hard", "mom@x.test", row["id"], "Hotel block")
        # the second team keeps the same address as a contact: what the first
        # team's mail met there is not its business, and it is left as it was
        assert ms.get_mail_contact(other, theirs["id"])["bounces"] == {}
        assert ms.read_mail_log(other, 5) == []
        # and the send's own record says what became of that copy
        by = {r["email"]: r["status"] for r in ms.mail_delivery_status(tid, row)["recipients"]}
        assert by["mom@x.test"] == "bounced" and by["dad@x.test"] == "pending"

    def test_a_held_message_that_a_coach_released_is_a_list_message(self, configured):
        from mail import relay
        from storage import mail_storage as ms
        tid = configured["team_id"]
        addr = f"parents-cudo@{DOMAIN}"
        (held,) = relay.process_inbound(raw_mail("Nora <nora@x.test>", addr), envelope_recipients=[addr])
        relay.release_quarantine(tid, held.quarantine_id)
        row = ms.read_mail_log(tid, 1)[0]
        assert row["action"] == "released"
        _poller().handle_body(ses_complaint(row["providerId"], "carol@x.test"))
        assert ms.get_mail_contact(tid, configured["mgr"]["id"])["bounces"]["carol@x.test"]["kind"] == "complaint"
        line = ms.read_mail_log(tid, 1)[0]
        assert (line["action"], line["relayedId"]) == ("complaint", row["id"])

    def test_a_teams_test_message_marks_the_address_too(self, configured):
        """The test goes to the coach who asked for it. A coach's address is
        marked only where it is also somebody's contact, as with list mail:
        here the coach is a parent on the team as well."""
        from mail import relay
        from storage import mail_storage as ms
        tid = configured["team_id"]
        parent = ms.add_mail_contact(tid, {"kind": "guardian", "name": "Tara", "email": "coach@x.test",
                                           "playerIds": [configured["bob"]]})
        pid = relay.send_test_message(tid, "coach@x.test", "Tara")
        _poller().handle_body(ses_bounce(pid, "coach@x.test"))
        assert ms.get_mail_contact(tid, parent["id"])["bounces"]["coach@x.test"]["kind"] == "hard"
        line, test_row = ms.read_mail_log(tid, 2)
        assert (line["action"], line["providerId"], test_row["action"]) == ("bounce", pid, "test")
        assert ms.mail_delivery_status(tid, test_row)["counts"]["bounced"] == 1

    def test_the_notice_of_a_held_message_marks_nothing(self, configured):
        """The notice goes to the coaches' own addresses. One of them is
        also a parent on this team here, and a contact of another team."""
        from mail import relay
        from storage import mail_storage as ms
        ms.add_mail_contact(configured["team_id"], {"kind": "guardian", "name": "Tara", "email": "coach@x.test",
                                                    "playerIds": [configured["bob"]]})
        give_other_team_lists(configured, {"kind": "manager", "name": "Tara", "email": "coach@x.test"})
        addr = f"parents-cudo@{DOMAIN}"
        relay.process_inbound(raw_mail("Nora <nora@x.test>", addr), envelope_recipients=[addr])
        notice = configured["outbox"].sent()[-1]
        assert sorted(notice["recipients"]) == ["coach2@x.test", "coach@x.test"] and b"Subject: [Held]" in notice["raw"]
        before = mail_files(configured)
        for body in (ses_bounce(notice["name"], "coach@x.test"), ses_soft_bounce(notice["name"], "coach@x.test"),
                     ses_complaint(notice["name"], "coach@x.test")):
            _poller().handle_body(body)
        assert mail_files(configured) == before

    def test_a_forward_marks_nothing(self, with_base):
        """A forward has no team. Its one receiver is also a team's contact here."""
        from mail import relay
        from storage import mail_storage as ms
        ms.add_mail_contact(with_base["team_id"], {"kind": "manager", "name": "Morgan Vale", "email": "owner@x.test"})
        to = f"help@{BASE}"
        (result,) = relay.process_inbound(raw_mail("Omar <omar@x.test>", to), envelope_recipients=[to])
        assert result.action == "relay" and with_base["outbox"].sent()[-1]["recipients"] == ["owner@x.test"]
        assert result.message_id == with_base["outbox"].sent()[-1]["name"]
        before = mail_files(with_base)
        for body in (ses_bounce(result.message_id, "owner@x.test"), ses_soft_bounce(result.message_id, "owner@x.test"),
                     ses_complaint(result.message_id, "owner@x.test")):
            _poller().handle_body(body)
        assert mail_files(with_base) == before

    def test_give_feedback_marks_nothing(self, with_base):
        """Feedback goes where the help forward goes, and has no team either."""
        from mail import feedback
        from storage import mail_storage as ms
        ms.add_mail_contact(with_base["team_id"], {"kind": "manager", "name": "Morgan Vale", "email": "owner@x.test"})
        feedback.reset_rate_limits()
        try:
            pid = feedback.send_feedback(user=COACH, profile=None, message="The score went backwards after an undo.")
        finally:
            feedback.reset_rate_limits()
        sent = with_base["outbox"].sent()[-1]
        assert sent["recipients"] == ["owner@x.test"] and sent["name"] == pid
        before = mail_files(with_base)
        for body in (ses_bounce(pid, "owner@x.test"), ses_soft_bounce(pid, "owner@x.test"),
                     ses_complaint(pid, "owner@x.test")):
            _poller().handle_body(body)
        assert mail_files(with_base) == before


class TestHowLongASendIsKnown:
    """A notice can come days after its message. The send is looked for in
    the delivery records, which are kept for about three months and read
    whole; what is no longer there is no longer acted on."""

    def test_a_notice_finds_its_send_after_a_restart_and_beyond_the_reach_of_the_log_search(self, configured):
        from storage import mail_storage as ms
        tid = configured["team_id"]
        row = _relay_to_parents(configured)
        ms._send_teams.clear()                                         # a new process remembers nothing
        log = max((configured["tmp"] / "mail" / tid / "log").glob("*.jsonl"))
        with open(log, "a") as f:                                      # and the log has moved on by 5,000 lines
            f.writelines(json.dumps({"id": f"ml_later{i}", "at": row["at"], "action": "dropped"}) + "\n"
                         for i in range(5000))
        assert ms.find_mail_log_by_provider(tid, row["providerId"]) is None
        _poller().handle_body(ses_bounce(row["providerId"], "mom@x.test"))
        mark = ms.get_mail_contact(tid, configured["mom"]["id"])["bounces"]["mom@x.test"]
        assert mark["kind"] == "hard" and "relayedId" not in mark      # marked; only the link to the message is lost

    def test_a_send_older_than_the_delivery_records_is_no_longer_known(self, configured):
        from datetime import datetime, timedelta, timezone
        from storage import mail_storage as ms
        tid = configured["team_id"]
        row = _relay_to_parents(configured)
        assert ms.purge_mail_delivery(tid, today=datetime.now(timezone.utc) + timedelta(days=200)) == 1
        before = mail_files(configured)
        _poller().handle_body(ses_complaint(row["providerId"], "mom@x.test"))
        assert mail_files(configured) == before

    def test_an_address_erased_from_the_send_is_marked_nowhere(self, configured):
        """Erasing a player takes the addresses that go with the player out
        of the delivery records. A notice that comes afterwards finds no
        record that the message went there, so another team that has the
        address gets no mark for it."""
        from storage import erasure, mail_storage as ms
        (theirs,) = give_other_team_lists(configured, {"kind": "manager", "name": "Morgan Vale", "email": "mom@x.test"})
        row = _relay_to_parents(configured)
        erasure.erase_player(configured["alice"])                      # mom is only Alice's: her contact goes
        before = mail_files(configured)
        _poller().handle_body(ses_bounce(row["providerId"], "mom@x.test"))
        assert mail_files(configured) == before
        assert ms.get_mail_contact(configured["other_team"], theirs["id"])["bounces"] == {}
