"""
The places a player's name is kept besides the play-by-play, and what an
erasure does with each.

A game stores a note for every substitution and every lineup correction: a
sentence the app composes from the players' names, plus the lineup as it was
before the substitution. A tournament roster can hold settings for one player,
filed under their ID. The email log keeps the subject of each message and a
contact can carry a free-text note. An erasure has to reach all of them, and a
device that has not caught up must not put any of it back.

Run: pytest breakside_server/test_erasure_notes.py
"""
import copy
import json
import logging
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import act_as

COACH = {"id": "notes-coach", "email": "notes-coach@test", "role": "authenticated"}
OTHER_COACH = {"id": "notes-other-coach", "email": "notes-other@test", "role": "authenticated"}

TEAM = "Team-C-cccc"
OTHER_TEAM = "Team-D-dddd"
GAME = "2026-10-10_Team-C_vs_Team-H_1792000000001"
EVENT = "Winter-Cup-w1w1"

ALICE = {"id": "Alice-7f3a", "name": "Alice Example", "nickname": "Ace"}
BOB = {"id": "Bob-1a2b", "name": "Bob Sample", "nickname": ""}
EVE = {"id": "Eve-e5e5", "name": "Eve Sample", "nickname": ""}
TARA = {"id": "Tara-t1t1", "name": "Tara"}                   # pickup: no record

REMOVED = "Removed Player"
SUB_NOTE = "Sub: Eve in for Alice"
CORRECTION_NOTE = "Corrected lineup: Bob Sample in for Alice Example (2 events reassigned)"


# =============================================================================
# Documents
# =============================================================================

def snapshot_entry(player, number):
    return {"id": player["id"], "name": player["name"],
            "nickname": player.get("nickname", ""), "number": number, "gender": "FMP"}


def game_document(players=(ALICE, BOB, EVE)):
    """A game in which Alice was substituted out for Eve, and in which a
    lineup mistake that involved her was corrected afterwards."""
    return {
        "id": GAME, "teamId": TEAM, "team": "Team C", "opponent": "Team H",
        "scores": {"team": 0, "opponent": 0},
        "gameStartTimestamp": "2026-10-10T10:00:00",
        "rosterSnapshot": {
            "capturedAt": "2026-10-10T09:59:00",
            "players": [snapshot_entry(p, str(i + 1)) for i, p in enumerate(players)],
        },
        "points": [{
            "players": ["Bob Sample", "Eve Sample"],
            "substitutedOutPlayers": ["Alice Example"],
            "substitutedInPlayers": ["Eve Sample"],
            "startingPosition": "offense", "winner": "",
            "possessions": [{"offensive": True, "events": [
                {"type": "Throw", "thrower": "Alice Example", "throwerId": ALICE["id"],
                 "receiver": "Bob Sample", "receiverId": BOB["id"]},
                {"type": "Other", "injury_flag": True, "description": SUB_NOTE,
                 # The lineup before the substitution, as the app keeps it for
                 # undo: display names, and IDs in older data.
                 "playersBefore": ["Alice Example", "Bob Sample"],
                 "subbedOutBefore": ["Ace"],
                 "subbedInBefore": [ALICE["id"]],
                 "playTimeAtSub": 42000},
                {"type": "Other", "lineupCorrection_flag": True,
                 "description": CORRECTION_NOTE},
            ]}],
        }],
    }


def notes(game):
    """The two note events of the stored game: (substitution, correction)."""
    events = game["points"][0]["possessions"][0]["events"]
    return events[1], events[2]


def stored_game():
    from storage import get_game_current
    return get_game_current(GAME)


def stored_event(event_id=EVENT):
    from storage import get_event
    return get_event(event_id)


def stored_directory(team_id=TEAM):
    from storage import mail_storage
    return mail_storage.get_mail_directory(team_id)


def backups(root):
    return sorted((Path(root) / "games" / GAME / "versions").glob("*.json"))


def files_mentioning(root, value):
    """Stored files whose bytes contain ``value``. The erasure list holds
    digests only, so it is left out."""
    forms = {value.encode("utf-8"), json.dumps(value)[1:-1].encode("utf-8")}
    hits = []
    for path in sorted(Path(root).rglob("*")):
        if path.is_file() and path.name != "erased.json":
            blob = path.read_bytes()
            if any(form in blob for form in forms):
                hits.append(str(path.relative_to(root)))
    return hits


def tree(root):
    return {str(p.relative_to(root)): p.read_bytes()
            for p in sorted(Path(root).rglob("*")) if p.is_file()}


# =============================================================================
# Fixtures
# =============================================================================

@pytest.fixture
def world(isolated_data):
    """Team C (one coach): Alice, Bob and Eve.

    Its game holds a substitution note and a correction note that name Alice.
    Its tournament event has a setting filed under her ID, and a pickup
    player, Tara. Its email lists have her own address, a parent who is also
    Bob's parent (with a note that names her), and three log lines.

    Team D (another coach) has nothing to do with any of them.
    """
    from storage import (
        event_storage, game_storage, index_storage, mail_storage,
        membership_storage, player_storage, team_storage,
    )

    for player in (ALICE, BOB, EVE):
        player_storage.save_player(
            {"name": player["name"], "nickname": player["nickname"], "number": "9",
             "createdBy": COACH["id"]}, player["id"])
    team_storage.save_team(
        {"name": "Team C", "playerIds": [ALICE["id"], BOB["id"], EVE["id"]]}, TEAM)
    team_storage.save_team({"name": "Team D", "playerIds": []}, OTHER_TEAM)
    membership_storage.create_membership(TEAM, COACH["id"], "coach")
    membership_storage.create_membership(OTHER_TEAM, OTHER_COACH["id"], "coach")

    for _ in range(2):                       # the second save leaves a backup
        game_storage.save_game_version(GAME, game_document())

    event_storage.save_event({
        "name": "Winter Cup", "teamId": TEAM,
        "roster": {
            "playerIds": [ALICE["id"], BOB["id"]],
            "overrides": {
                ALICE["id"]: {"position": "handler", "defaultLine": "O"},
                BOB["id"]: {"position": "cutter", "defaultLine": "D"},
            },
            "pickupPlayers": [{"id": TARA["id"], "name": TARA["name"],
                               "gender": "MMP", "number": "44"}],
        },
    }, EVENT)

    mail_storage.create_mail_directory(TEAM, "teamc", "Team C")
    mail_storage.add_mail_contact(TEAM, {
        "kind": "player", "name": ALICE["name"], "playerIds": [ALICE["id"]],
        "alias": "alice"})
    parent = mail_storage.add_mail_contact(TEAM, {
        "kind": "guardian", "name": "Morgan Vale", "emails": ["morgan@example.test"],
        "playerIds": [ALICE["id"], BOB["id"]],
        "notes": "Parent of Alice Example and of Bob. Brings the cones."})
    for subject in ("Alice Example is out sick on Saturday",
                    "Ace forgot her cleats",
                    "Practice moved to Sunday"):
        mail_storage.append_mail_log(TEAM, {
            "action": "relayed", "list": "parents-teamc", "from": "morgan@example.test",
            "fromName": "Morgan Vale", "subject": subject, "recipients": 3})
    mail_event = mail_storage.add_mail_event(
        TEAM, {"slug": "wintercup", "name": "Winter Cup", "eventId": EVENT,
               "playerIds": [BOB["id"]]})

    index_storage.rebuild_index()
    return {"root": isolated_data, "parent": parent["id"], "mail_event": mail_event["id"]}


@pytest.fixture
def client(world):
    from main import app
    yield TestClient(app)
    app.dependency_overrides.clear()


def erase(client, player_id=ALICE["id"], user=COACH):
    act_as(user)
    response = client.post(f"/api/players/{player_id}/erase")
    assert response.status_code == 200, response.text
    return response.json()


def log_subjects(team_id=TEAM):
    from storage import mail_storage
    return sorted(entry["subject"] for entry in mail_storage.read_mail_log(team_id))


# =============================================================================
# Substitution and correction notes
# =============================================================================

class TestSubstitutionNotes:
    def test_the_lineup_before_a_substitution_forgets_the_player(self, client, world):
        receipt = erase(client)
        substitution, _ = notes(stored_game())

        assert substitution["playersBefore"] == [REMOVED, "Bob Sample"]
        assert substitution["subbedOutBefore"] == [REMOVED]
        assert substitution["subbedInBefore"] == [receipt["tombstoneId"]]
        # What the note is for still works: the undo restores a lineup of
        # the same size, and the time split of the point is untouched.
        assert substitution["injury_flag"] is True
        assert substitution["playTimeAtSub"] == 42000

    def test_a_substitution_note_no_longer_names_the_player(self, client, world):
        erase(client)
        substitution, _ = notes(stored_game())
        assert substitution["description"] == f"Sub: Eve in for {REMOVED}"

    def test_a_correction_note_no_longer_names_the_player(self, client, world):
        erase(client)
        _, correction = notes(stored_game())
        assert correction["description"] == (
            f"Corrected lineup: Bob Sample in for {REMOVED} (2 events reassigned)")

    def test_every_backup_of_the_game_is_rewritten_too(self, client, world):
        assert backups(world["root"]), "the fixture leaves a backup"
        erase(client)
        for backup in backups(world["root"]):
            substitution, correction = notes(json.loads(backup.read_text()))
            assert substitution["description"] == f"Sub: Eve in for {REMOVED}"
            assert substitution["playersBefore"] == [REMOVED, "Bob Sample"]
            assert "Alice" not in correction["description"]

    def test_nothing_stored_names_the_player_afterwards(self, client, world):
        erase(client)
        # Her first name is in her name and in her ID, so this covers all
        # three; the nickname is looked for on its own.
        assert files_mentioning(world["root"], "Alice") == []
        assert "Ace" not in json.dumps(stored_game())

    def test_the_other_players_in_a_note_keep_their_names(self, client, world):
        erase(client, EVE["id"])
        substitution, correction = notes(stored_game())
        assert substitution["description"] == f"Sub: {REMOVED} in for Alice"
        assert substitution["playersBefore"] == ["Alice Example", "Bob Sample"]
        assert correction["description"] == CORRECTION_NOTE

    def test_a_first_name_shared_with_a_teammate_stays_in_the_note(self, isolated_data):
        """The substitution note holds first names only. With two players
        called Alice in the game, "Alice" names the one who is still there as
        much as the one who was erased, exactly as in a lineup."""
        from storage.erasure import PlayerScrubber

        namesake = {"id": "Alice-9c9c", "name": "Alice Other", "nickname": ""}
        game = game_document(players=(ALICE, BOB, EVE, namesake))
        scrubber = PlayerScrubber(ALICE["id"], ALICE["name"], "Removed-aaaa1111",
                                  player_nickname=ALICE["nickname"])

        assert scrubber.scrub_game(game) is True

        substitution, correction = notes(game)
        assert substitution["description"] == SUB_NOTE
        # Her full name is hers alone, so the other note and the lists change.
        assert correction["description"] == (
            f"Corrected lineup: Bob Sample in for {REMOVED} (2 events reassigned)")
        assert substitution["playersBefore"] == [REMOVED, "Bob Sample"]

    def test_a_name_inside_a_longer_word_is_left_alone(self, isolated_data):
        from storage.erasure import PlayerScrubber

        sam = {"id": "Sam-s1s1", "name": "Sam Example", "nickname": ""}
        game = game_document(players=(ALICE, BOB, EVE, sam))
        scrubber = PlayerScrubber(sam["id"], sam["name"], "Removed-bbbb2222")
        scrubber.scrub_game(game)

        substitution, correction = notes(game)
        assert substitution["description"] == SUB_NOTE
        assert correction["description"] == CORRECTION_NOTE     # "Sample", not "Sam"

    def test_a_full_name_shared_with_a_teammate_stays_in_the_note(self, isolated_data):
        """Two players with one full name: the note names the one who is
        still there as much as the one who is not."""
        from storage.erasure import PlayerScrubber

        namesake = {"id": "Alice-9c9c", "name": "Alice Example", "nickname": ""}
        game = game_document(players=(ALICE, BOB, EVE, namesake))
        scrubber = PlayerScrubber(ALICE["id"], ALICE["name"], "Removed-ffff6666",
                                  player_nickname=ALICE["nickname"])
        scrubber.scrub_game(game)

        substitution, correction = notes(game)
        assert substitution["description"] == SUB_NOTE
        assert correction["description"] == CORRECTION_NOTE

    @pytest.mark.parametrize("apostrophe", ["'", "\u2019"], ids=["straight", "curly"])
    def test_a_name_that_starts_a_longer_one_with_an_apostrophe_is_left_alone(
            self, isolated_data, apostrophe):
        from storage.erasure import PlayerScrubber

        mia = {"id": "Mia-m1m1", "name": "Mia Sample", "nickname": ""}
        longer = {"id": "Mia-m2m2", "name": f"Mia{apostrophe}Zoe Example", "nickname": ""}
        game = game_document(players=(BOB, EVE, mia, longer))
        substitution, _ = notes(game)
        substitution["description"] = f"Sub: Mia{apostrophe}Zoe in for Mia"
        scrubber = PlayerScrubber(mia["id"], mia["name"], "Removed-eeee5555")
        scrubber.scrub_game(game)

        assert substitution["description"] == f"Sub: Mia{apostrophe}Zoe in for {REMOVED}"

    def test_a_player_called_like_a_word_of_the_note_leaves_the_sentence_alone(
            self, isolated_data):
        """ "Sub" opens every substitution note. A player whose first name is
        that word keeps it there, or the sentence itself would be rewritten;
        the full name is still taken out."""
        from storage.erasure import PlayerScrubber

        sub = {"id": "Sub-s0s0", "name": "Sub Sample", "nickname": ""}
        game = game_document(players=(BOB, EVE, sub))
        substitution, correction = notes(game)
        substitution["description"] = "Sub: Eve in for Sub"
        correction["description"] = (
            "Corrected lineup: Bob Sample in for Sub Sample (2 events reassigned)")
        scrubber = PlayerScrubber(sub["id"], sub["name"], "Removed-dddd4444")
        scrubber.scrub_game(game)

        assert substitution["description"] == "Sub: Eve in for Sub"
        assert correction["description"] == (
            f"Corrected lineup: Bob Sample in for {REMOVED} (2 events reassigned)")

    def test_a_note_keeps_an_earlier_removed_player_as_it_is(self, isolated_data):
        """A player whose name is a word of "Removed Player" does not turn an
        earlier erasure's stand-in into nonsense."""
        from storage.erasure import PlayerScrubber

        player = {"id": "Player-p9p9", "name": "Player Sample", "nickname": ""}
        game = game_document(players=(BOB, EVE, player))
        substitution, _ = notes(game)
        substitution["description"] = f"Sub: Player in for {REMOVED}"
        scrubber = PlayerScrubber(player["id"], player["name"], "Removed-cccc3333")
        scrubber.scrub_game(game)

        assert substitution["description"] == f"Sub: {REMOVED} in for {REMOVED}"

    def test_the_preview_counts_the_game_and_changes_nothing(self, client, world):
        before = tree(world["root"])
        act_as(COACH)

        preview = client.get(f"/api/players/{ALICE['id']}/erase-preview")

        assert preview.status_code == 200, preview.text
        assert preview.json()["willErase"]["games"] == 1
        assert tree(world["root"]) == before

    def test_a_second_erase_finds_nothing_left(self, client, world):
        erase(client)
        after_first = tree(world["root"])
        again = erase(client)
        assert again["erased"]["games"] == 0
        assert tree(world["root"]) == after_first


# =============================================================================
# The tournament roster
# =============================================================================

class TestTournamentRoster:
    def test_a_setting_filed_under_the_player_goes(self, client, world):
        erase(client)
        roster = stored_event()["roster"]
        assert ALICE["id"] not in roster["overrides"]
        assert ALICE["id"] not in roster["playerIds"]

    def test_the_other_players_settings_stay(self, client, world):
        erase(client)
        assert stored_event()["roster"]["overrides"] == {
            BOB["id"]: {"position": "cutter", "defaultLine": "D"}}

    def test_an_event_with_only_the_setting_is_still_found(self, client, world):
        """Off the roster already, with the setting left behind."""
        from storage import event_storage
        event = stored_event()
        event["roster"]["playerIds"] = [BOB["id"]]
        event_storage.save_event(event, EVENT)

        receipt = erase(client)

        assert receipt["erased"]["events"] == 1
        assert ALICE["id"] not in stored_event()["roster"]["overrides"]


# =============================================================================
# Free text in the email lists
# =============================================================================

def log_line(subject, **more):
    from storage import mail_storage
    return mail_storage.append_mail_log(TEAM, {
        "action": "relayed", "list": "parents-teamc", "from": "morgan@example.test",
        "fromName": "Morgan Vale", "subject": subject, "recipients": 3, **more})


class TestMailFreeText:
    """A subject or a note is a sentence somebody typed. A name of two or
    more words can be found in one and replaced. A single word cannot be
    told from an ordinary word (a player called Will, a practice in May) or
    from somebody else with that name, and what is replaced is gone for
    good, so a single word is left where it is and counted."""

    def test_a_log_subject_that_spells_out_the_name_is_rewritten(self, client, world):
        erase(client)
        assert log_subjects() == sorted([
            f"{REMOVED} is out sick on Saturday",
            "Ace forgot her cleats",
            "Practice moved to Sunday",
        ])

    def test_the_name_is_found_whatever_its_capitals(self, client, world):
        log_line("ALICE EXAMPLE and alice example, and Alice  Example")
        erase(client)
        assert f"{REMOVED} and {REMOVED}, and Alice  Example" in log_subjects()

    def test_a_name_inside_a_longer_one_is_left(self, client, world):
        log_line("Malice Example and Alice Examples")
        erase(client)
        assert "Malice Example and Alice Examples" in log_subjects()

    def test_a_note_on_a_contact_who_stays_is_rewritten(self, client, world):
        erase(client)
        parent = next(c for c in stored_directory()["contacts"] if c["id"] == world["parent"])
        assert parent["playerIds"] == [BOB["id"]]
        assert parent["notes"] == f"Parent of {REMOVED} and of Bob. Brings the cones."

    def test_a_note_on_an_event_lists_contact_is_rewritten(self, client, world):
        act_as(COACH)
        response = client.post(
            f"/api/teams/{TEAM}/mail/events/{world['mail_event']}/contacts",
            json={"kind": "player", "name": TARA["name"], "playerIds": [TARA["id"]],
                  "notes": "Rides with Alice Example."})
        assert response.status_code == 200, response.text

        erase(client)

        contact = stored_directory()["events"][0]["contacts"][0]
        assert contact["notes"] == f"Rides with {REMOVED}."

    def test_a_player_with_no_address_is_looked_for_in_the_teams_lists_too(
            self, client, world):
        """Eve has no address of her own and no parent on the lists. Her
        team's lists are read all the same: people wrote about her there."""
        from storage import mail_storage
        mail_storage.append_mail_log(TEAM, {
            "action": "relayed", "list": "parents-teamc", "from": "morgan@example.test",
            "fromName": "Morgan Vale", "subject": "Eve Sample is out sick on Saturday",
            "recipients": 3})

        erase(client, EVE["id"])

        assert f"{REMOVED} is out sick on Saturday" in log_subjects()
        assert files_mentioning(world["root"], "Eve Sample") == []

    def test_the_receipt_counts_what_was_replaced_and_what_was_left(self, client, world):
        receipt = erase(client)
        joined = " ".join(receipt["warnings"])
        assert "2 email subject(s), name(s) or contact note(s) spell out" in joined
        assert "1 more contain(s) a single word this player went by" in joined

    def test_a_player_with_a_one_word_name(self, client, world):
        """Every subject and note stays as it was typed, and the receipt
        says how many hold the word."""
        from storage import mail_storage, player_storage, team_storage
        player_storage.save_player({"name": "Sam", "nickname": "", "createdBy": COACH["id"]},
                                   "Sam-s4s4")
        team_storage.save_team({"name": "Team C", "playerIds": [
            ALICE["id"], BOB["id"], EVE["id"], "Sam-s4s4"]}, TEAM)
        mail_storage.add_mail_contact(TEAM, {
            "kind": "guardian", "name": "Morgan Vale", "emails": ["mv@example.test"],
            "playerIds": ["Sam-s4s4", EVE["id"]], "notes": "Drives Sam and Eve on Tuesdays"})
        for subject in ("Sam is out sick", "Will Sam play on Sunday?"):
            log_line(subject)
        before = log_subjects()

        receipt = erase(client, "Sam-s4s4")

        assert log_subjects() == before
        notes = [c.get("notes") for c in stored_directory()["contacts"]]
        assert "Drives Sam and Eve on Tuesdays" in notes
        joined = " ".join(receipt["warnings"])
        assert "3 email subject(s), name(s) or contact note(s) contain a single word" in joined
        assert "spell out" not in joined

    def test_the_receipt_says_what_can_be_changed_and_where(self, client, world):
        """Email Lists has a box for a contact's name and none for a note;
        the activity log has none at all. The line promises only the first."""
        receipt = erase(client)
        left = [w for w in receipt["warnings"] if "a single word this player went by" in w]
        assert len(left) == 1
        assert "A contact's name can be changed in Email Lists." in left[0]
        assert "no field for a contact's note; for a note, write to us" in left[0]
        assert "activity log cannot be changed" in left[0]
        assert "name and note can be changed" not in left[0]

    def test_the_receipt_says_what_free_text_can_still_hold(self, client, world):
        receipt = erase(client)
        joined = " ".join(receipt["warnings"])
        assert "free text" in joined
        assert "first name" in joined

    def test_the_preview_says_the_same_and_rewrites_nothing(self, client, world):
        before = tree(world["root"])
        act_as(COACH)
        preview = client.get(f"/api/players/{ALICE['id']}/erase-preview").json()
        assert "free text" in " ".join(preview["warnings"])
        assert tree(world["root"]) == before

    def test_a_team_without_email_lists_gets_no_such_line(self, client, world):
        from storage import mail_storage
        mail_storage.delete_mail_directory(TEAM)
        receipt = erase(client)
        assert "free text" not in " ".join(receipt["warnings"])


# =============================================================================
# What else the email lists keep
# =============================================================================

class TestWhatElseTheEmailListsKeep:
    """Besides subjects and notes: the name a sender wrote under, the name
    of a contact who stays, the subject kept with a bounce, and the records
    of who each message was delivered to."""

    def test_the_name_a_sender_wrote_under(self, client, world):
        from storage import mail_storage
        log_line("Carpool", **{"from": "another@example.test", "fromName": "Alice Example"})
        erase(client)
        names = {entry["fromName"] for entry in mail_storage.read_mail_log(TEAM)}
        assert names == {"Morgan Vale", REMOVED}

    def test_the_name_of_a_contact_who_stays(self, client, world):
        from storage import mail_storage
        mail_storage.update_mail_contact(TEAM, world["parent"], {"name": "Parent of Alice Example"})
        erase(client)
        parent = next(c for c in stored_directory()["contacts"] if c["id"] == world["parent"])
        assert parent["name"] == f"Parent of {REMOVED}"

    def test_the_subject_kept_with_a_bounce(self, client, world):
        from storage import mail_storage
        log_line("Alice Example is out sick again", providerId="send-0009")
        # A notice counts only for a send on record as having gone to the address.
        mail_storage.record_mail_sends(
            TEAM, [{"id": "send-0009", "recipients": ["morgan@example.test"]}],
            lists=["parents-teamc"])
        assert mail_storage.record_mail_bounce(
            "morgan@example.test", "hard", "mailbox full", provider_id="send-0009") == 1
        erase(client)
        parent = next(c for c in stored_directory()["contacts"] if c["id"] == world["parent"])
        assert parent["bounces"]["morgan@example.test"]["subject"] == f"{REMOVED} is out sick again"
        assert files_mentioning(world["root"], "Alice Example") == []

    def test_a_send_to_the_players_own_address_leaves_the_delivery_records(self, client, world):
        from storage import mail_storage
        mail_storage.record_mail_sends(
            TEAM, [{"id": "send-0010", "recipients": ["morgan@example.test"]}],
            lists=["alice-teamc"])
        mail_storage.record_mail_delivery("send-0010", "morgan@example.test", "delivered")
        assert files_mentioning(world["root"], "alice-teamc") != []

        erase(client)

        assert files_mentioning(world["root"], "alice-teamc") == []
        assert files_mentioning(world["root"], "send-0010") == []

    def test_a_send_that_also_went_to_another_list_keeps_that_one(self, client, world):
        from storage import mail_storage
        mail_storage.record_mail_sends(
            TEAM, [{"id": "send-0011", "recipients": ["morgan@example.test"]}],
            lists=["alice-teamc", "bob-teamc"])
        mail_storage.record_mail_delivery("send-0011", "morgan@example.test", "delivered")

        erase(client)

        assert files_mentioning(world["root"], "alice-teamc") == []
        records = [r for r in mail_storage._read_delivery(TEAM) if r["providerId"] == "send-0011"]
        assert [r.get("lists") for r in records if r["event"] == "sent"] == [["bob-teamc"]]
        assert [r["event"] for r in records] == ["sent", "delivered"]

    def test_the_preview_changes_none_of_it(self, client, world):
        from storage import mail_storage
        log_line("Carpool", **{"from": "another@example.test", "fromName": "Alice Example"})
        mail_storage.record_mail_sends(
            TEAM, [{"id": "send-0010", "recipients": ["morgan@example.test"]}],
            lists=["alice-teamc"])
        before = tree(world["root"])
        act_as(COACH)
        assert client.get(f"/api/players/{ALICE['id']}/erase-preview").status_code == 200
        assert tree(world["root"]) == before


class TestHeldMail:
    """A message held for a coach's decision is kept for two weeks. Nothing
    in it is changed, so the erasure has to be able to say that it goes. Of
    its text only the subject is read, to count the messages that spell out
    a name of two or more words."""

    def _hold(self, subject, days_ago=0):
        from datetime import datetime, timedelta, timezone
        from storage import mail_storage
        at = (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()
        return mail_storage.add_mail_quarantine(TEAM, {
            "at": at, "list": "parents-teamc", "from": "stranger@example.test",
            "subject": subject, "reason": "unknown-sender"},
            f"Subject: {subject}\r\n\r\nSee the subject.".encode())

    def _held(self):
        from storage import mail_storage
        return sorted(item["subject"] for item in mail_storage.list_mail_quarantine(TEAM))

    def test_held_mail_past_its_time_goes_with_the_erase(self, client, world):
        self._hold("Practice on Sunday", days_ago=1)
        self._hold("About Alice Example", days_ago=20)
        assert len(self._held()) == 2

        erase(client)

        assert self._held() == ["Practice on Sunday"]
        assert files_mentioning(world["root"], "Alice Example") == []

    def test_the_preview_leaves_it(self, client, world):
        self._hold("About Alice Example", days_ago=20)
        act_as(COACH)
        assert client.get(f"/api/players/{ALICE['id']}/erase-preview").status_code == 200
        assert self._held() == ["About Alice Example"]

    def test_the_receipt_says_how_much_of_held_mail_is_read(self, client, world):
        self._hold("Practice on Sunday", days_ago=1)
        receipt = erase(client)
        joined = " ".join(receipt["warnings"])
        assert "1 email(s) held for a coach's decision are left as they are." in joined
        assert "only the subject is read" in joined
        assert "a name of two or more words" in joined
        assert "the rest of the message is not read" in joined
        # The subject is read, so the line does not say that nothing is.
        assert "not searched" not in joined
        assert "name this player" not in joined

    def test_a_player_known_by_one_word_gets_no_number(self, client, world):
        """A single word is not looked for in a held message, so the receipt
        gives no count, whatever the subjects say; it says that instead."""
        from storage import player_storage, team_storage
        player_storage.save_player({"name": "Sam", "nickname": "", "createdBy": COACH["id"]},
                                   "Sam-s4s4")
        team_storage.save_team({"name": "Team C", "playerIds": [
            ALICE["id"], BOB["id"], EVE["id"], "Sam-s4s4"]}, TEAM)
        self._hold("Sam is out sick", days_ago=1)
        self._hold("Will Sam play on Sunday?", days_ago=2)

        receipt = erase(client, "Sam-s4s4")

        held = [w for w in receipt["warnings"] if "held for a coach's decision" in w]
        assert len(held) == 1
        assert held[0].startswith("2 email(s) held for a coach's decision are left as they are.")
        assert "name this player" not in held[0]
        assert "a single word this player went by is not looked for" in held[0]
        assert self._held() == ["Sam is out sick", "Will Sam play on Sunday?"]

    def test_the_receipt_says_how_many_of_them_name_the_player(self, client, world):
        self._hold("Practice on Sunday", days_ago=1)
        self._hold("About Alice Example", days_ago=2)

        receipt = erase(client)

        joined = " ".join(receipt["warnings"])
        assert "2 email(s) held for a coach's decision" in joined
        assert "(1 name this player in the subject)" in joined
        assert self._held() == ["About Alice Example", "Practice on Sunday"]

    def test_a_new_held_message_clears_out_the_old_ones(self, client, world):
        self._hold("About Alice Example", days_ago=20)
        self._hold("Practice on Sunday")
        assert self._held() == ["Practice on Sunday"]

    def test_starting_the_server_clears_them_out_too(self, world, monkeypatch):
        from main import app
        monkeypatch.setenv("BREAKSIDE_AUTH_REQUIRED", "false")
        self._hold("Practice on Sunday", days_ago=1)
        self._hold("About Alice Example", days_ago=20)
        assert len(self._held()) == 2

        with TestClient(app):                # entering runs the startup
            pass

        assert self._held() == ["Practice on Sunday"]


# =============================================================================
# A device that has not caught up
# =============================================================================

class TestStaleEventWrites:
    def test_an_event_update_cannot_put_the_player_back(self, client, world):
        stale = copy.deepcopy(stored_event())
        erase(client)

        act_as(COACH)
        response = client.put(f"/api/events/{EVENT}", json=stale)

        assert response.status_code == 200, response.text
        roster = stored_event()["roster"]
        assert roster["playerIds"] == [BOB["id"]]
        assert list(roster["overrides"]) == [BOB["id"]]
        assert files_mentioning(world["root"], ALICE["id"]) == []

    def test_a_new_event_cannot_list_the_player(self, client, world):
        erase(client)

        act_as(COACH)
        response = client.post("/api/events", json={
            "name": "Spring Cup", "teamId": TEAM,
            "roster": {"playerIds": [ALICE["id"], EVE["id"]],
                       "overrides": {ALICE["id"]: {"position": "handler"}}},
        })

        assert response.status_code == 200, response.text
        roster = stored_event(response.json()["event_id"])["roster"]
        assert roster["playerIds"] == [EVE["id"]]
        assert roster["overrides"] == {}

    def test_an_event_that_names_the_player_only_in_a_setting(self, client, world):
        erase(client)

        act_as(COACH)
        response = client.post("/api/events", json={
            "name": "Spring Cup", "teamId": TEAM,
            "roster": {"playerIds": [EVE["id"]],
                       "overrides": {ALICE["id"]: {"position": "handler"},
                                     EVE["id"]: {"position": "cutter"}}},
        })

        assert response.status_code == 200, response.text
        roster = stored_event(response.json()["event_id"])["roster"]
        assert roster["overrides"] == {EVE["id"]: {"position": "cutter"}}
        assert files_mentioning(world["root"], ALICE["id"]) == []

    def test_an_erased_pickup_player_stays_off_the_roster(self, client, world):
        stale = copy.deepcopy(stored_event())
        erase(client, TARA["id"])
        assert stored_event()["roster"]["pickupPlayers"] == []

        act_as(COACH)
        assert client.put(f"/api/events/{EVENT}", json=stale).status_code == 200

        assert stored_event()["roster"]["pickupPlayers"] == []
        assert files_mentioning(world["root"], TARA["id"]) == []

    def test_the_rest_of_the_update_is_kept(self, client, world):
        stale = copy.deepcopy(stored_event())
        stale["name"] = "Winter Cup (indoor)"
        erase(client)

        act_as(COACH)
        assert client.put(f"/api/events/{EVENT}", json=stale).status_code == 200

        assert stored_event()["name"] == "Winter Cup (indoor)"

    def test_another_teams_event_is_stored_as_sent(self, client, world):
        """An erasure reaches the teams the player was on. Another team's
        documents are not searched for the same ID, on the way in or ever."""
        erase(client)

        act_as(OTHER_COACH)
        response = client.post("/api/events", json={
            "name": "Their Cup", "teamId": OTHER_TEAM,
            "roster": {"playerIds": [ALICE["id"]]},
        })

        assert response.status_code == 200, response.text
        assert stored_event(response.json()["event_id"])["roster"]["playerIds"] == [ALICE["id"]]

    def test_a_stale_game_does_not_bring_the_notes_back(self, client, world):
        erase(client)

        act_as(COACH)
        response = client.post(f"/api/games/{GAME}/sync", json=game_document())

        assert response.status_code == 200, response.text
        substitution, correction = notes(stored_game())
        assert substitution["description"] == f"Sub: Eve in for {REMOVED}"
        assert substitution["playersBefore"] == [REMOVED, "Bob Sample"]
        assert substitution["subbedOutBefore"] == [REMOVED]
        assert "Alice" not in correction["description"]
        assert files_mentioning(world["root"], "Alice") == []


    @pytest.mark.parametrize("as_stored", [ALICE["id"], ALICE["name"]])
    def test_a_stale_game_that_names_the_player_only_in_a_substitution(
            self, client, world, as_stored):
        """The lineup a substitution replaced is the one place a game can
        hold a player who is in none of its points and not in its squad."""
        erase(client)
        other_game = "2026-10-11_Team-C_vs_Team-I_1792000000002"
        document = game_document(players=(BOB, EVE))
        document["id"] = other_game
        point = document["points"][0]
        point["substitutedOutPlayers"] = []
        point["possessions"][0]["events"] = [
            {"type": "Other", "injury_flag": True, "description": "Sub: Eve in for Bob",
             "playersBefore": ["Bob Sample"], "subbedOutBefore": [],
             "subbedInBefore": [as_stored], "playTimeAtSub": 42000},
        ]

        act_as(COACH)
        response = client.post(f"/api/games/{other_game}/sync", json=document)

        assert response.status_code == 200, response.text
        assert files_mentioning(world["root"], as_stored) == []


class TestStaleMailWrites:
    def test_a_new_event_list_does_not_take_the_erased_player(self, client, world):
        erase(client)

        act_as(COACH)
        response = client.post(f"/api/teams/{TEAM}/mail/events", json={
            "slug": "springcup", "name": "Spring Cup",
            "playerIds": [ALICE["id"], BOB["id"]]})

        assert response.status_code == 200, response.text
        created = [e for e in stored_directory()["events"] if e["slug"] == "springcup"]
        assert [e["playerIds"] for e in created] == [[BOB["id"]]]
        assert files_mentioning(world["root"], ALICE["id"]) == []

    def test_an_edit_to_a_parent_on_an_event_list_drops_the_erased_pickup_player(
            self, client, world):
        """The rest of the edit is kept, as everywhere else."""
        act_as(COACH)
        base = f"/api/teams/{TEAM}/mail/events/{world['mail_event']}/contacts"
        wes = {"id": "Wes-w4w4", "name": "Wes"}
        for pickup in (TARA, wes):
            added = client.post(base, json={
                "kind": "player", "name": pickup["name"], "playerIds": [pickup["id"]]})
            assert added.status_code == 200, added.text
        parent = client.post(base, json={
            "kind": "guardian", "name": "Morgan Vale", "emails": ["vale@example.test"],
            "playerIds": [TARA["id"], wes["id"]]})
        assert parent.status_code == 200, parent.text
        erase(client, TARA["id"])

        act_as(COACH)
        response = client.patch(f"{base}/{parent.json()['contact']['id']}", json={
            "name": "Morgan Vale (drives)", "playerIds": [TARA["id"], wes["id"]]})

        assert response.status_code == 200, response.text
        assert response.json()["contact"]["playerIds"] == [wes["id"]]
        assert response.json()["contact"]["name"] == "Morgan Vale (drives)"
        assert files_mentioning(world["root"], TARA["id"]) == []

    def test_a_round_of_addresses_begun_before_the_erase_skips_the_player(
            self, client, world):
        """Giving every player an address reads the roster first and writes
        afterwards. A player erased in between gets none."""
        from storage import mail_storage
        erase(client)

        added = mail_storage.add_player_contacts(TEAM, [
            (ALICE["id"], ALICE["name"], "alice"),
            (EVE["id"], EVE["name"], "eve"),
        ])

        assert [contact["playerIds"] for contact in added] == [[EVE["id"]]]
        assert files_mentioning(world["root"], ALICE["id"]) == []

    def test_a_parent_cannot_be_linked_to_an_erased_player(self, client, world):
        erase(client)
        before = stored_directory()

        act_as(COACH)
        response = client.post(f"/api/teams/{TEAM}/mail/contacts", json={
            "kind": "guardian", "name": "Sam Vale", "emails": ["sam@example.test"],
            "playerIds": [ALICE["id"]]})

        assert response.status_code == 400
        assert stored_directory()["contacts"] == before["contacts"]

    def test_a_contact_update_drops_the_erased_player(self, client, world):
        erase(client)

        act_as(COACH)
        response = client.patch(
            f"/api/teams/{TEAM}/mail/contacts/{world['parent']}",
            json={"playerIds": [ALICE["id"], BOB["id"]]})

        assert response.status_code == 200, response.text
        assert response.json()["contact"]["playerIds"] == [BOB["id"]]

    def test_an_event_list_does_not_take_the_erased_player(self, client, world):
        erase(client)

        act_as(COACH)
        response = client.patch(
            f"/api/teams/{TEAM}/mail/events/{world['mail_event']}",
            json={"playerIds": [ALICE["id"], BOB["id"]]})

        assert response.status_code == 200, response.text
        events = stored_directory()["events"]
        assert events[0]["playerIds"] == [BOB["id"]]

    def test_an_erased_pickup_player_is_not_added_to_an_event_list_again(self, client, world):
        erase(client, TARA["id"])

        act_as(COACH)
        response = client.post(
            f"/api/teams/{TEAM}/mail/events/{world['mail_event']}/contacts",
            json={"kind": "player", "name": TARA["name"], "playerIds": [TARA["id"]]})

        assert response.status_code == 400
        assert stored_directory()["events"][0]["contacts"] == []

    def test_a_live_player_is_linked_as_before(self, client, world):
        erase(client)

        act_as(COACH)
        response = client.post(f"/api/teams/{TEAM}/mail/contacts", json={
            "kind": "guardian", "name": "Sam Vale", "emails": ["sam@example.test"],
            "playerIds": [EVE["id"]]})

        assert response.status_code == 200, response.text
        assert response.json()["contact"]["playerIds"] == [EVE["id"]]


# =============================================================================
# What the server's own log keeps
# =============================================================================

def server_log(caplog):
    """What the server wrote to its log. The test client logs each request it
    makes, address and all; that is the client's doing and is left out."""
    return "\n".join(
        record.getMessage() for record in caplog.records
        if not record.name.startswith(("httpx", "asyncio"))
    )


class TestWhatTheLogKeeps:
    """A player's ID is made from their name, and a team's from its name. The
    log of an erasure says that one happened and what it touched, not whose."""

    def test_a_player_erase_does_not_log_the_id(self, client, world, caplog):
        caplog.set_level(logging.DEBUG)
        receipt = erase(client)

        text = server_log(caplog)
        assert receipt["tombstoneId"] in text, "the erasure itself is logged"
        assert ALICE["id"] not in text
        assert "Alice" not in text

    def test_a_refused_player_erase_does_not_log_the_id(self, client, world, caplog, monkeypatch):
        from storage import erasure

        monkeypatch.setattr(erasure, "_writable_dir", lambda path: False)
        caplog.set_level(logging.DEBUG)
        act_as(COACH)

        response = client.post(f"/api/players/{ALICE['id']}/erase")

        assert response.status_code == 409
        text = server_log(caplog)
        assert "refused" in text.lower(), "the refusal itself is logged"
        assert ALICE["id"] not in text

    def test_a_team_erase_does_not_log_the_id(self, client, world, caplog):
        caplog.set_level(logging.DEBUG)
        act_as(COACH)

        response = client.post(f"/api/teams/{TEAM}/erase")

        assert response.status_code == 200, response.text
        text = server_log(caplog)
        assert "ERASED" in text, "the erasure itself is logged"
        assert TEAM not in text


# =============================================================================
# Erasing a team's players together
# =============================================================================

OTHER_GAMES = [f"2026-10-1{n}_Team-D_vs_Team-I_179200000100{n}" for n in range(3)]


def other_teams_game(game_id, players=()):
    return {
        "id": game_id, "teamId": OTHER_TEAM, "team": "Team D", "opponent": "Team I",
        "scores": {"team": 0, "opponent": 0},
        "rosterSnapshot": {"players": [snapshot_entry(p, "5") for p in players]},
        "points": [{"players": [p["name"] for p in players], "possessions": []}],
    }


class TestSeveralPlayersAtOnce:
    """Erasing a team with the players it leaves on no team: every stored
    game has to be searched for each of them, and reading all of them once
    per player turns a full roster into minutes."""

    def _erase_team_c_with_its_players(self, coach_of=(TEAM,)):
        from storage import erasure
        return erasure.erase_team(
            TEAM, erase_orphaned_players=True, allowed_teams=set(coach_of),
            requested_by=COACH["id"])

    def test_another_teams_games_are_read_once_and_not_once_per_player(
        self, world, monkeypatch
    ):
        from storage import game_storage

        for game_id in OTHER_GAMES:
            for _ in range(3):                # each save leaves a backup as well
                game_storage.save_game_version(game_id, other_teams_game(game_id))
        documents = [
            path for game_id in OTHER_GAMES
            for path in (Path(world["root"]) / "games" / game_id).rglob("*.json")
        ]
        assert len(documents) > len(OTHER_GAMES)
        # Stored a while ago, as another team's games are. (What is stored
        # while an erasure runs is looked at again: test_erase_interleaving.)
        an_hour_ago = time.time() - 3600
        for game_id in OTHER_GAMES:
            game_dir = Path(world["root"]) / "games" / game_id
            for path in [*documents, game_dir, game_dir / "versions"]:
                if game_id in str(path):
                    os.utime(path, (an_hour_ago, an_hour_ago))

        reads = self._count_reads(monkeypatch)
        opened = self._count_opened(monkeypatch)
        dated = self._count_dated(monkeypatch)
        result = self._erase_team_c_with_its_players()

        assert result["counts"]["players"] == 3
        assert set(reads) == {str(path) for path in documents}, "each was looked at"
        assert set(reads.values()) == {1}, "and only once"
        # ...nor is any of them opened to see whose game it is, or any backup
        # asked when it was written, player after player.
        assert opened == {}
        assert dated == {}

    def _count_reads(self, monkeypatch):
        """How often each of the other team's documents is read whole."""
        reads = {}
        real_read_bytes = Path.read_bytes

        def counting_read_bytes(path):
            if any(game_id in str(path) for game_id in OTHER_GAMES):
                reads[str(path)] = reads.get(str(path), 0) + 1
            return real_read_bytes(path)

        monkeypatch.setattr(Path, "read_bytes", counting_read_bytes)
        return reads

    def _count_dated(self, monkeypatch):
        """How often each of their backups is asked for its date."""
        dated = {}
        real_stat = Path.stat

        def counting_stat(path, **kwargs):
            if path.parent.name == "versions" and any(g in str(path) for g in OTHER_GAMES):
                dated[str(path)] = dated.get(str(path), 0) + 1
            return real_stat(path, **kwargs)

        monkeypatch.setattr(Path, "stat", counting_stat)
        return dated

    def _count_opened(self, monkeypatch):
        """How often the search for a player opens and parses each of them."""
        from storage import erasure
        opened = {}
        real_load = erasure._load_json

        def counting_load(path):
            if any(game_id in str(path) for game_id in OTHER_GAMES):
                opened[str(path)] = opened.get(str(path), 0) + 1
            return real_load(path)

        monkeypatch.setattr(erasure, "_load_json", counting_load)
        return opened

    def test_a_game_synced_a_moment_ago_does_not_have_its_old_backups_read_again(
        self, world, monkeypatch
    ):
        """One of the coach's other games is in use while the players are
        erased. What was just stored is looked at again for each player; the
        backups from before are not."""
        from storage import game_storage, membership_storage

        membership_storage.create_membership(OTHER_TEAM, COACH["id"], "coach")
        game_id = OTHER_GAMES[0]
        game_dir = Path(world["root"]) / "games" / game_id
        for _ in range(3):
            game_storage.save_game_version(game_id, other_teams_game(game_id))
        old = sorted(game_dir.rglob("*.json"))
        an_hour_ago = time.time() - 3600
        for path in old:
            os.utime(path, (an_hour_ago, an_hour_ago))
        old_backups = [path for path in old if path.parent.name == "versions"]
        game_storage.save_game_version(game_id, other_teams_game(game_id))
        fresh = [path for path in game_dir.rglob("*.json") if path not in old_backups]
        assert len(old_backups) == 3 and len(fresh) == 2

        reads = self._count_reads(monkeypatch)
        result = self._erase_team_c_with_its_players(coach_of=(TEAM, OTHER_TEAM))

        assert result["counts"]["players"] == 3
        assert {reads[str(path)] for path in old_backups} == {1}
        assert {reads[str(path)] for path in fresh} == {1 + 3}

    def test_a_game_that_does_mention_one_of_them_is_still_rewritten(self, world):
        """The coach also coaches Team D, where Alice once played: her name
        goes from that game too, and the others' games are left alone."""
        from storage import game_storage, membership_storage

        membership_storage.create_membership(OTHER_TEAM, COACH["id"], "coach")
        game_storage.save_game_version(
            OTHER_GAMES[0], other_teams_game(OTHER_GAMES[0], players=(ALICE,)))
        game_storage.save_game_version(OTHER_GAMES[1], other_teams_game(OTHER_GAMES[1]))
        untouched = (Path(world["root"]) / "games" / OTHER_GAMES[1] / "current.json").read_bytes()

        result = self._erase_team_c_with_its_players(coach_of=(TEAM, OTHER_TEAM))

        assert result["counts"]["players"] == 3
        rewritten = game_storage.get_game_current(OTHER_GAMES[0])
        assert rewritten["rosterSnapshot"]["players"][0]["name"] == REMOVED
        assert rewritten["points"][0]["players"] == [REMOVED]
        assert files_mentioning(world["root"], "Alice") == []
        assert (Path(world["root"]) / "games" / OTHER_GAMES[1] / "current.json").read_bytes() == untouched

    def test_a_name_only_one_game_knows_is_still_found_in_the_others(self, world):
        """One game lists Alice's ID under a name her record does not have,
        and another has that name with no ID at all. Looking for the group by
        ID and record name alone would pass the second game by."""
        from storage import game_storage, membership_storage

        membership_storage.create_membership(OTHER_TEAM, COACH["id"], "coach")
        renamed = dict(ALICE, name="Zoe Formerly", nickname="")
        game_storage.save_game_version(
            OTHER_GAMES[0], other_teams_game(OTHER_GAMES[0], players=(renamed,)))
        name_only = other_teams_game(OTHER_GAMES[1])
        name_only["points"] = [{"players": ["Zoe Formerly"], "possessions": []}]
        game_storage.save_game_version(OTHER_GAMES[1], name_only)

        self._erase_team_c_with_its_players(coach_of=(TEAM, OTHER_TEAM))

        assert game_storage.get_game_current(OTHER_GAMES[1])["points"][0]["players"] == [REMOVED]
        assert files_mentioning(world["root"], "Zoe") == []

    def test_a_player_another_teams_game_names_goes_too_and_that_game_stays(self, world):
        from storage import game_storage, player_storage

        game_storage.save_game_version(
            OTHER_GAMES[0], other_teams_game(OTHER_GAMES[0], players=(ALICE,)))
        theirs = {path.name: path.read_bytes()
                  for path in (world["root"] / "games" / OTHER_GAMES[0]).rglob("*.json")}

        result = self._erase_team_c_with_its_players()

        assert result["counts"]["players"] == 3
        assert result["orphanedPlayerIds"] == []
        for player in (ALICE, BOB, EVE):
            assert not player_storage.player_exists(player["id"])
        assert {path.name: path.read_bytes()
                for path in (world["root"] / "games" / OTHER_GAMES[0]).rglob("*.json")} == theirs
        assert any("another team" in w and "left as they are" in w for w in result["warnings"])
        # The number in that line, for a caller that words its own.
        assert result["playersNamedElsewhere"] == 1

    def test_the_preview_hands_on_the_same_number(self, world):
        from storage import erasure, game_storage, index_storage

        game_storage.save_game_version(
            OTHER_GAMES[0], other_teams_game(OTHER_GAMES[0], players=(ALICE, BOB)))
        index_storage.rebuild_index()

        preview = erasure.erase_team(
            TEAM, dry_run=True, erase_orphaned_players=True, allowed_teams={TEAM})
        assert preview["playersNamedElsewhere"] == 2
        # Nobody is erased with the team, so nobody is left in another's.
        kept = erasure.erase_team(TEAM, dry_run=True, allowed_teams={TEAM})
        assert kept["playersNamedElsewhere"] == 0
        # That other team is the caller's too: its documents are rewritten.
        both = erasure.erase_team(
            TEAM, dry_run=True, erase_orphaned_players=True,
            allowed_teams={TEAM, OTHER_TEAM})
        assert both["playersNamedElsewhere"] == 0

    def test_a_player_another_roster_lists_is_left_and_the_rest_go(self, world):
        from storage import index_storage, player_storage, team_storage

        other = team_storage.get_team(OTHER_TEAM)
        other["playerIds"] = list(other.get("playerIds") or []) + [ALICE["id"]]
        team_storage.update_team(OTHER_TEAM, other)
        index_storage.rebuild_index()

        result = self._erase_team_c_with_its_players()

        assert result["counts"]["players"] == 2
        assert result["orphanedPlayerIds"] == []        # she is on a roster still
        assert player_storage.player_exists(ALICE["id"])
        assert not player_storage.player_exists(BOB["id"])
        assert not player_storage.player_exists(EVE["id"])


# =============================================================================
# A server that keeps its games under version control
# =============================================================================

class TestVersionControlHistory:
    """With BREAKSIDE_ENABLE_GIT_VERSIONING on, each game directory is a
    repository holding every earlier state of the game."""

    def _history(self, root, game_id=GAME):
        history = Path(root) / "games" / game_id / ".git"
        (history / "objects").mkdir(parents=True)
        (history / "objects" / "pack").write_text("Alice Example, as she was")
        return history

    def test_the_history_of_a_rewritten_game_goes(self, client, world):
        history = self._history(world["root"])

        receipt = erase(client)

        assert not history.exists()
        assert "version control" in " ".join(receipt["warnings"])
        assert files_mentioning(world["root"], "Alice") == []

    def test_the_preview_says_so_and_leaves_it(self, client, world):
        history = self._history(world["root"])
        act_as(COACH)

        preview = client.get(f"/api/players/{ALICE['id']}/erase-preview").json()

        assert history.exists()
        assert "version control" in " ".join(preview["warnings"])

    def test_the_history_of_a_game_the_player_was_never_in_stays(self, client, world):
        from storage import game_storage

        game_storage.save_game_version(OTHER_GAMES[0], other_teams_game(OTHER_GAMES[0]))
        history = self._history(world["root"], OTHER_GAMES[0])

        receipt = erase(client)

        assert history.exists()
        assert "version control" not in " ".join(receipt["warnings"])
