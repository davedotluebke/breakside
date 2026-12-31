"""
Share links after the game or the event they open is deleted.

A share link lets anyone who holds it watch a game, or a whole event, with no
account. It lasts no longer than what it opens:

- deleting a game deletes its share links, whoever deletes it: the share
  records, and their entries in the look-up file of the share links;
- a link stays gone when a game is stored again under the same ID (a device
  that still holds a deleted game stores it anew with its next sync): a game
  that is new to the server has no link until a coach makes one;
- a link to the game's event is a link to the event, and stays. It shows the
  event's games that are stored, so the deleted game is no longer among them;
- deleting an event deletes the links to the event in the same way. Its games
  stay, and so do the links to them.

``test_index_after_delete.py`` is the same for the index of games.

Run: pytest breakside_server/test_share_links_after_delete.py
"""
import json
import os
import shutil
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import act_as

COACH_A = {"id": "links-coach-a", "email": "coach-a@test", "role": "authenticated"}
VIEWER_A = {"id": "links-viewer-a", "email": "viewer-a@test", "role": "authenticated"}
COACH_B = {"id": "links-coach-b", "email": "coach-b@test", "role": "authenticated"}
NEWCOMER = {"id": "links-newcomer", "email": "newcomer@test", "role": "authenticated"}

TEAM_A = "Team-A-aaaa"
TEAM_B = "Team-B-bbbb"

ALICE = "Alice-7f3a"
BOB = "Bob-1a2b"
DANA = "Dana-4d4d"

# Team A's two games, both in its event, and Team B's one.
GAME_A1 = "2026-10-03_Team-A_vs_Team-F_1791000000001"
GAME_A2 = "2026-10-04_Team-A_vs_Team-G_1791000000002"
GAME_B1 = "2026-10-05_Team-B_vs_Team-H_1791000000003"
# A game whose ID begins with all of game A1's.
GAME_A1_AND_MORE = GAME_A1 + "0"


def tree(root):
    """Every file's bytes, to prove that something changed nothing."""
    return {str(p.relative_to(root)): p.read_bytes()
            for p in sorted(Path(root).rglob("*")) if p.is_file()}


def files_naming(root, text):
    """The files under ``root`` whose bytes contain ``text``."""
    needle = text.encode("utf-8")
    return sorted(str(p.relative_to(root)) for p in Path(root).rglob("*")
                  if p.is_file() and needle in p.read_bytes())


def game_document(game_id, team_id, team, opponent, player_ids, event_id=None,
                  started="2026-10-03T10:00:00Z"):
    return {
        "id": game_id, "teamId": team_id, "team": team, "opponent": opponent,
        "eventId": event_id,
        "scores": {"team": 1, "opponent": 0},
        "gameStartTimestamp": started,
        "rosterSnapshot": {"capturedAt": "2026-10-03T09:59:00", "players": [
            {"id": player_id, "name": player_id.split("-")[0]} for player_id in player_ids]},
        "points": [{
            "players": list(player_ids), "winner": "team",
            "possessions": [{"offensive": True, "events": [
                {"type": "Throw", "throwerId": player_ids[0], "receiverId": player_ids[-1]},
            ]}],
        }],
    }


def share_records(root):
    """The stored share records, by share ID (a file that is not JSON is
    passed over)."""
    found = {}
    for path in (Path(root) / "shares").glob("*.json"):
        if path.name.startswith("_"):
            continue
        try:
            found[path.stem] = json.loads(path.read_text())
        except ValueError:
            continue
    return found


def share_index(root):
    return json.loads((Path(root) / "shares" / "_index.json").read_text())


def write_share_index(root, index):
    (Path(root) / "shares" / "_index.json").write_text(json.dumps(index))


def comparable(index):
    """The look-up file of the share links without the order of its lists."""
    return {"byHash": dict(index.get("byHash", {})),
            **{bucket: {key: sorted(values) for key, values in index.get(bucket, {}).items()}
               for bucket in ("byGame", "byEvent")}}


def entries_naming(index, share):
    """Where the look-up file still has ``share``: the names of its lists."""
    found = ["byHash"] if share["hash"] in index.get("byHash", {}) else []
    found += [bucket for bucket in ("byHash", "byGame", "byEvent")
              if bucket not in found and any(
                  share["id"] == value or (isinstance(value, list) and share["id"] in value)
                  for value in index.get(bucket, {}).values())]
    return found


def answer(client, link, path=""):
    """What a guest who holds ``link`` is answered."""
    return client.get(f"/api/share/{link['hash']}{path}").status_code


def delete_as(client, user, game_id):
    """``user`` deletes the game. Later requests are signed out, as a guest's
    are."""
    act_as(user)
    response = client.delete(f"/api/games/{game_id}")
    act_as(None)
    return response


def sync_as(client, user, game_id, document):
    act_as(user)
    response = client.post(f"/api/games/{game_id}/sync", json=document)
    act_as(None)
    return response


def beside(work):
    """Start ``work`` in a thread of its own and give it time to finish. If
    it has to wait for a lock that the caller holds, it is still at it when
    this returns: join the thread once the caller has let go."""
    thread = threading.Thread(target=work)
    thread.start()
    thread.join(timeout=0.5)
    return thread


@pytest.fixture
def world(isolated_data):
    """Team A with an event that holds its two games, and Team B with one
    game; a coach and a viewer of Team A, a coach of Team B, and somebody
    who is on no team."""
    from storage import (
        event_storage, game_storage, index_storage, membership_storage,
        team_storage,
    )

    team_storage.save_team({"name": "Team A", "playerIds": [ALICE, BOB], "lines": []}, TEAM_A)
    team_storage.save_team({"name": "Team B", "playerIds": [DANA], "lines": []}, TEAM_B)
    membership_storage.create_membership(TEAM_A, COACH_A["id"], "coach")
    membership_storage.create_membership(TEAM_A, VIEWER_A["id"], "viewer")
    membership_storage.create_membership(TEAM_B, COACH_B["id"], "coach")

    event = event_storage.save_event({"name": "Fall Cup", "teamId": TEAM_A, "phases": ["Pool"]})
    index_storage.rebuild_index()
    game_storage.save_game_version(GAME_A1, game_document(
        GAME_A1, TEAM_A, "Team A", "Team F", [ALICE, BOB], event))
    game_storage.save_game_version(GAME_A2, game_document(
        GAME_A2, TEAM_A, "Team A", "Team G", [ALICE], event, started="2026-10-04T10:00:00Z"))
    game_storage.save_game_version(GAME_B1, game_document(
        GAME_B1, TEAM_B, "Team B", "Team H", [DANA], started="2026-10-05T10:00:00Z"))
    event_storage.add_game_to_event(event, GAME_A1)
    event_storage.add_game_to_event(event, GAME_A2)
    return {"root": isolated_data, "event": event}


@pytest.fixture
def client(world):
    from main import app
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture
def links(client, world):
    """The share links of the world, each made by a coach of its team: two to
    game A1, of which the second has been turned off again, one to game A2,
    one to Team A's event, and one to Team B's game. Later requests are
    signed out, as a guest's are."""
    def make(path):
        response = client.post(path)
        assert response.status_code == 200, response.text
        return response.json()["share"]

    act_as(COACH_A)
    made = {
        "a1": make(f"/api/games/{GAME_A1}/share"),
        "a1_off": make(f"/api/games/{GAME_A1}/share"),
        "a2": make(f"/api/games/{GAME_A2}/share"),
        "event": make(f"/api/events/{world['event']}/share"),
    }
    assert client.delete(f"/api/shares/{made['a1_off']['id']}").status_code == 200
    act_as(COACH_B)
    made["b1"] = make(f"/api/games/{GAME_B1}/share")
    act_as(None)
    return made


# =============================================================================
# Deleting a game that has share links
# =============================================================================

class TestDeletingAGame:
    def test_the_world_has_five_links(self, client, world, links):
        """What the tests below start from: each link answers for what it
        was made for, and the one that was turned off says so."""
        assert answer(client, links["a1"]) == 200
        assert answer(client, links["a1"], "/poll") == 200
        assert answer(client, links["a1_off"]) == 410
        assert answer(client, links["a2"]) == 200
        assert answer(client, links["b1"]) == 200
        shown = client.get(f"/api/share/{links['event']['hash']}").json()["games"]
        assert [card["id"] for card in shown] == [GAME_A1, GAME_A2]

        index = comparable(share_index(world["root"]))
        assert index["byGame"] == {
            GAME_A1: sorted([links["a1"]["id"], links["a1_off"]["id"]]),
            GAME_A2: [links["a2"]["id"]], GAME_B1: [links["b1"]["id"]]}
        assert index["byEvent"] == {world["event"]: [links["event"]["id"]]}
        assert len(index["byHash"]) == len(share_records(world["root"])) == 5

    def test_its_links_open_nothing(self, client, world, links):
        assert delete_as(client, COACH_A, GAME_A1).status_code == 200

        for link in (links["a1"], links["a1_off"]):
            assert answer(client, link) == 404
            assert answer(client, link, "/poll") == 404

    def test_its_share_records_are_deleted(self, client, world, links):
        assert delete_as(client, COACH_A, GAME_A1).status_code == 200

        assert sorted(share_records(world["root"])) == sorted(
            links[name]["id"] for name in ("a2", "event", "b1"))

    def test_the_look_up_file_no_longer_has_them(self, client, world, links):
        assert delete_as(client, COACH_A, GAME_A1).status_code == 200

        index = share_index(world["root"])
        assert GAME_A1 not in index["byGame"]
        assert entries_naming(index, links["a1"]) == []
        assert entries_naming(index, links["a1_off"]) == []

    def test_the_look_up_file_is_then_what_a_rebuild_would_write(self, client, world, links):
        from storage import share_storage
        assert delete_as(client, COACH_A, GAME_A1).status_code == 200

        stored = comparable(share_index(world["root"]))

        assert stored == comparable(share_storage.rebuild_share_index())

    def test_nothing_on_the_server_names_the_game_afterwards(self, client, world, links):
        """The game's ID is made of its date and the two teams' names, and a
        share record carries it."""
        assert any(name.startswith("shares/") for name in files_naming(world["root"], GAME_A1))

        assert delete_as(client, COACH_A, GAME_A1).status_code == 200

        assert files_naming(world["root"], GAME_A1) == []

    def test_a_link_that_had_run_out_goes_too(self, client, world, links):
        from storage import share_storage
        from storage.file_utils import atomic_write_json
        ran_out = dict(links["a1"], expiresAt=(
            datetime.now(timezone.utc) - timedelta(days=1)).isoformat().replace("+00:00", "Z"))
        atomic_write_json(share_storage._share_file(ran_out["id"]), ran_out)
        assert answer(client, ran_out) == 410

        assert delete_as(client, COACH_A, GAME_A1).status_code == 200

        assert answer(client, ran_out) == 404
        assert ran_out["id"] not in share_records(world["root"])

    def test_the_links_to_other_games_are_left_as_they_are(self, client, world, links):
        kept = {name: (Path(world["root"]) / "shares" / f"{links[name]['id']}.json").read_bytes()
                for name in ("a2", "event", "b1")}
        before = comparable(share_index(world["root"]))

        assert delete_as(client, COACH_A, GAME_A1).status_code == 200

        assert answer(client, links["a2"]) == 200
        assert answer(client, links["a2"], "/poll") == 200
        assert answer(client, links["b1"]) == 200
        for name, record in kept.items():
            assert (Path(world["root"]) / "shares" / f"{links[name]['id']}.json").read_bytes() == record
        after = comparable(share_index(world["root"]))
        assert after["byGame"] == {game: ids for game, ids in before["byGame"].items()
                                   if game != GAME_A1}
        assert after["byEvent"] == before["byEvent"]
        assert after["byHash"] == {hash_: share_id for hash_, share_id in before["byHash"].items()
                                   if share_id in (links["a2"]["id"], links["event"]["id"],
                                                   links["b1"]["id"])}

    def test_a_team_whose_only_shared_game_goes_has_no_list_left(self, client, world, links):
        assert delete_as(client, COACH_B, GAME_B1).status_code == 200

        assert answer(client, links["b1"]) == 404
        assert GAME_B1 not in share_index(world["root"])["byGame"]
        assert answer(client, links["a1"]) == 200

    def test_someone_who_may_not_delete_it_changes_nothing(self, client, world, links):
        before = tree(world["root"])
        for user in (VIEWER_A, COACH_B, NEWCOMER):
            assert delete_as(client, user, GAME_A1).status_code == 403

        assert tree(world["root"]) == before
        assert answer(client, links["a1"]) == 200

    def test_a_game_that_was_never_shared_is_deleted_as_before(self, client, world):
        """With no share link anywhere there is no look-up file of them, and
        deleting a game does not make one."""
        assert delete_as(client, COACH_A, GAME_A1).status_code == 200

        assert not (world["root"] / "games" / GAME_A1).exists()
        assert list((world["root"] / "shares").iterdir()) == []


# =============================================================================
# A game stored again under the ID of a deleted one
# =============================================================================

class TestAGameStoredAgain:
    """A device that still holds a deleted game stores it anew with its next
    sync, under the same ID. It is a game like any new one: nobody has shared
    it."""

    @pytest.fixture
    def stored_again(self, client, world, links):
        assert delete_as(client, COACH_A, GAME_A1).status_code == 200
        again = sync_as(client, COACH_A, GAME_A1, game_document(
            GAME_A1, TEAM_A, "Team A", "Team F", [ALICE, BOB], world["event"]))
        assert again.status_code == 200
        return world

    def test_the_links_made_before_the_delete_still_open_nothing(self, client, stored_again, links):
        for link in (links["a1"], links["a1_off"]):
            assert answer(client, link) == 404
            assert answer(client, link, "/poll") == 404

    def test_it_has_no_share_links(self, client, stored_again, links):
        act_as(COACH_A)

        listed = client.get(f"/api/games/{GAME_A1}/shares")

        assert listed.status_code == 200
        assert listed.json() == {"shares": [], "count": 0}

    def test_a_link_made_for_it_now_opens_it(self, client, stored_again, links):
        act_as(COACH_A)
        made = client.post(f"/api/games/{GAME_A1}/share").json()["share"]
        act_as(None)

        assert made["hash"] not in (links["a1"]["hash"], links["a1_off"]["hash"])
        assert answer(client, made) == 200
        assert answer(client, links["a1"]) == 404
        assert share_index(stored_again["root"])["byGame"][GAME_A1] == [made["id"]]


class TestANewGameStartsWithNoLink:
    """A link is made for a stored game only. So what is filed under an ID
    that no stored game has is left of a game that is gone, and goes when a
    game is stored under the ID: the server may have been stopped after the
    delete took the game's files and before it took the links."""

    @pytest.fixture
    def document(self, world):
        return game_document(GAME_A1, TEAM_A, "Team A", "Team F", [ALICE, BOB], world["event"])

    def test_links_that_outlived_their_game_go_when_it_is_stored_again(
            self, client, world, links, document):
        shutil.rmtree(world["root"] / "games" / GAME_A1)
        assert {links["a1"]["id"], links["a1_off"]["id"]} <= set(share_records(world["root"]))

        assert sync_as(client, COACH_A, GAME_A1, document).status_code == 200

        assert answer(client, links["a1"]) == 404
        assert answer(client, links["a1_off"]) == 404
        assert sorted(share_records(world["root"])) == sorted(
            links[name]["id"] for name in ("a2", "event", "b1"))
        assert GAME_A1 not in share_index(world["root"])["byGame"]
        assert [answer(client, links[name]) for name in ("a2", "event", "b1")] == [200, 200, 200]

    def test_the_links_of_a_stored_game_outlast_its_syncs(self, client, world, links, document):
        for _ in range(2):
            assert sync_as(client, COACH_A, GAME_A1, document).status_code == 200

        assert answer(client, links["a1"]) == 200
        assert answer(client, links["a1_off"]) == 410

    def test_a_game_whose_stored_copy_does_not_read_is_not_new(self, client, world, links, document):
        """Its file is there, so it is a stored game, and a shared one."""
        from storage import game_storage
        (world["root"] / "games" / GAME_A1 / "current.json").write_text("{ torn")

        game_storage.save_game_version(GAME_A1, document)

        assert answer(client, links["a1"]) == 200

    @pytest.mark.parametrize("why", ["its writer may not", "its team is being deleted"])
    def test_a_save_that_is_refused_takes_nothing(self, world, links, document, why):
        from storage import game_storage, tombstones
        shutil.rmtree(world["root"] / "games" / GAME_A1)
        before = tree(world["root"] / "shares")

        def refuse(incoming, existing):
            raise PermissionError("not this writer's team")
        if why == "its writer may not":
            with pytest.raises(PermissionError):
                game_storage.save_game_version(GAME_A1, document, guard=refuse)
        else:
            tombstones.close_team_for_delete(TEAM_A)
            try:
                with pytest.raises(tombstones.TeamClosed):
                    game_storage.save_game_version(GAME_A1, document)
            finally:
                tombstones.reopen_team(TEAM_A)

        assert tree(world["root"] / "shares") == before

    def test_a_game_is_stored_though_the_links_cannot_be_taken(
            self, world, links, document, monkeypatch, caplog):
        """...and the log says so without the game's ID, which is made of two
        teams' names."""
        from storage import game_storage, share_storage
        shutil.rmtree(world["root"] / "games" / GAME_A1)

        def refuse(game_id):
            raise OSError("a folder of share links the server may not write")
        monkeypatch.setattr(share_storage, "delete_game_shares", refuse)

        game_storage.save_game_version(GAME_A1, document)

        assert game_storage.get_game_current(GAME_A1)["opponent"] == "Team F"
        assert "a folder of share links the server may not write" in caplog.text
        assert GAME_A1 not in caplog.text

    def test_a_new_game_with_nothing_under_its_id_costs_no_look_at_the_records(
            self, world, links, monkeypatch):
        from storage import game_storage, share_storage

        def not_asked(*args):
            raise AssertionError("every share record was read")
        monkeypatch.setattr(share_storage, "stored_shares", not_asked)

        assert share_storage.delete_leftover_shares(GAME_A1_AND_MORE) == 0


# =============================================================================
# The link to the event the game was in
# =============================================================================

class TestTheLinkToItsEvent:
    """An event link opens the event, and the event says which games it
    shows: the ones on its list that are stored. Deleting one of them is not
    a reason to take the link away from the others."""

    def test_it_still_opens_the_event_without_the_game(self, client, world, links):
        assert delete_as(client, COACH_A, GAME_A1).status_code == 200

        opened = client.get(f"/api/share/{links['event']['hash']}")

        assert opened.status_code == 200
        assert opened.json()["event"]["name"] == "Fall Cup"
        assert [card["id"] for card in opened.json()["games"]] == [GAME_A2]

    def test_the_game_cannot_be_opened_through_it(self, client, world, links):
        through = f"/games/{GAME_A1}"
        assert answer(client, links["event"], through) == 200
        assert answer(client, links["event"], through + "/poll") == 200

        assert delete_as(client, COACH_A, GAME_A1).status_code == 200

        assert answer(client, links["event"], through) == 404
        assert answer(client, links["event"], through + "/poll") == 404

    def test_a_guest_watching_the_event_is_told_that_it_changed(self, client, world, links):
        before = client.get(f"/api/share/{links['event']['hash']}/poll").json()["version"]

        assert delete_as(client, COACH_A, GAME_A1).status_code == 200

        after = client.get(f"/api/share/{links['event']['hash']}/poll").json()["version"]
        assert after != before
        assert client.get(f"/api/share/{links['event']['hash']}").json()["version"] == after

    def test_the_events_other_game_still_opens_through_it(self, client, world, links):
        assert delete_as(client, COACH_A, GAME_A1).status_code == 200

        assert answer(client, links["event"], f"/games/{GAME_A2}") == 200
        assert answer(client, links["event"], f"/games/{GAME_A2}/poll") == 200

    def test_its_record_and_its_entries_are_left_as_they_are(self, client, world, links):
        record = Path(world["root"]) / "shares" / f"{links['event']['id']}.json"
        before = record.read_bytes()

        assert delete_as(client, COACH_A, GAME_A1).status_code == 200

        assert record.read_bytes() == before
        index = share_index(world["root"])
        assert index["byEvent"] == {world["event"]: [links["event"]["id"]]}
        assert index["byHash"][links["event"]["hash"]] == links["event"]["id"]

    def test_it_opens_an_event_whose_games_are_all_deleted(self, client, world, links):
        assert delete_as(client, COACH_A, GAME_A1).status_code == 200
        assert delete_as(client, COACH_A, GAME_A2).status_code == 200

        opened = client.get(f"/api/share/{links['event']['hash']}")

        assert opened.status_code == 200
        assert opened.json()["games"] == []
        assert answer(client, links["event"], "/poll") == 200

    def test_a_game_stored_again_is_a_game_of_its_event_again(self, client, world, links):
        """The event's list is what its link shows. A game that is stored
        again and names the event joins the list as any game does, so the
        event's link shows it, while the game's own old links stay gone."""
        assert delete_as(client, COACH_A, GAME_A1).status_code == 200
        again = sync_as(client, COACH_A, GAME_A1, game_document(
            GAME_A1, TEAM_A, "Team A", "Team F", [ALICE, BOB], world["event"]))
        assert again.status_code == 200 and again.json()["eventListed"] is True

        shown = client.get(f"/api/share/{links['event']['hash']}").json()["games"]

        assert [card["id"] for card in shown] == [GAME_A1, GAME_A2]
        assert answer(client, links["event"], f"/games/{GAME_A1}") == 200
        assert answer(client, links["a1"]) == 404


# =============================================================================
# The storage functions under the delete
# =============================================================================

class TestTakingAGamesLinks:
    def test_deleting_through_storage_does_it_too(self, client, world, links):
        """Whoever deletes a game deletes it through ``delete_game``: the
        route, and a team erase for each of the team's games."""
        from storage import game_storage

        assert game_storage.delete_game(GAME_A1) is True

        assert answer(client, links["a1"]) == 404
        assert GAME_A1 not in share_index(world["root"])["byGame"]
        assert not {links["a1"]["id"], links["a1_off"]["id"]} & set(share_records(world["root"]))

    def test_a_team_erase_counts_its_links_and_leaves_none(self, client, world, links):
        """A team erase deletes the team's games, and its links with them,
        the event's included. It says how many links went."""
        from storage import erasure
        previewed = erasure.erase_team(TEAM_A, dry_run=True)["counts"]["shares"]

        erased = erasure.erase_team(TEAM_A)

        assert previewed == erased["counts"]["shares"] == 4
        assert list(share_records(world["root"])) == [links["b1"]["id"]]
        index = comparable(share_index(world["root"]))
        assert index == {"byHash": {links["b1"]["hash"]: links["b1"]["id"]},
                         "byGame": {GAME_B1: [links["b1"]["id"]]}, "byEvent": {}}
        assert answer(client, links["b1"]) == 200

    def test_a_team_erase_takes_links_whose_game_or_event_is_not_stored(self, world, links):
        """No delete of a game or an event comes past those."""
        from storage import erasure, share_storage
        share_storage.create_share_link(
            "2026-09-12_Team-A_vs_Team-G_1789000000009", TEAM_A, COACH_A["id"])
        share_storage.create_event_share_link("Winter-Cup-0a1b", TEAM_A, COACH_A["id"])
        previewed = erasure.erase_team(TEAM_A, dry_run=True)["counts"]["shares"]

        erased = erasure.erase_team(TEAM_A)

        assert previewed == erased["counts"]["shares"] == 6
        assert list(share_records(world["root"])) == [links["b1"]["id"]]
        assert comparable(share_index(world["root"])) == {
            "byHash": {links["b1"]["hash"]: links["b1"]["id"]},
            "byGame": {GAME_B1: [links["b1"]["id"]]}, "byEvent": {}}

    def test_links_with_no_game_go_when_that_game_is_deleted(self, client, world, links):
        """A game that has links and no folder (a folder removed by hand,
        say) is not there to delete, and deleting it still takes the links."""
        from storage import game_storage
        shutil.rmtree(world["root"] / "games" / GAME_A1)
        assert links["a1"]["id"] in share_records(world["root"])

        assert game_storage.delete_game(GAME_A1) is False

        assert not {links["a1"]["id"], links["a1_off"]["id"]} & set(share_records(world["root"]))
        assert GAME_A1 not in share_index(world["root"])["byGame"]

    def test_taking_them_says_how_many_and_is_idempotent(self, world, links):
        from storage import share_storage

        assert share_storage.delete_game_shares(GAME_A1) == 2
        once = tree(world["root"])
        assert share_storage.delete_game_shares(GAME_A1) == 0

        assert tree(world["root"]) == once

    def test_a_game_with_no_links_has_none_taken_and_nothing_is_written(self, world, links):
        from storage import share_storage
        before = tree(world["root"])

        assert share_storage.delete_game_shares("2026-10-09_Team-A_vs_Team-I_1791000000009") == 0

        assert tree(world["root"]) == before

    def test_with_no_look_up_file_yet_none_is_written(self, world):
        from storage import share_storage

        assert share_storage.delete_game_shares(GAME_A1) == 0

        assert not (world["root"] / "shares" / "_index.json").exists()

    def test_the_records_go_before_their_entries(self, client, world, links, monkeypatch):
        """It is a record that opens something. Stopped between the two, the
        delete leaves entries that lead nowhere, until a game is stored under
        the ID again."""
        from storage import game_storage, share_storage

        def refuse(index):
            raise OSError("a look-up file the server may not write")
        with monkeypatch.context() as for_the_delete:
            for_the_delete.setattr(share_storage._index, "save", refuse)
            with pytest.raises(OSError):
                game_storage.delete_game(GAME_A1)
        assert entries_naming(share_index(world["root"]), links["a1"]) == ["byHash", "byGame"]
        assert not {links["a1"]["id"], links["a1_off"]["id"]} & set(share_records(world["root"]))

        game_storage.save_game_version(GAME_A1, game_document(
            GAME_A1, TEAM_A, "Team A", "Team F", [ALICE, BOB]))

        assert entries_naming(share_index(world["root"]), links["a1"]) == []
        assert answer(client, links["a1"]) == 404
        assert answer(client, links["a1_off"]) == 404
        assert share_storage.list_game_shares(GAME_A1) == []

    def test_only_the_game_named_is_meant(self, client, world, links):
        """A game whose ID begins with another game's keeps its links."""
        from storage import game_storage, share_storage
        game_storage.save_game_version(GAME_A1_AND_MORE, game_document(
            GAME_A1_AND_MORE, TEAM_A, "Team A", "Team F", [ALICE]))
        other = share_storage.create_share_link(GAME_A1_AND_MORE, TEAM_A, COACH_A["id"])

        assert game_storage.delete_game(GAME_A1) is True

        assert answer(client, other) == 200
        assert share_index(world["root"])["byGame"][GAME_A1_AND_MORE] == [other["id"]]

    def test_a_delete_that_fails_partway_keeps_the_links_of_a_game_still_stored(
            self, client, world, links, monkeypatch):
        """The links follow the files, as the index does: a game whose
        current file is still there is still a game, and still shared."""
        from storage import game_storage

        def refuse(path, *args, **kwargs):
            raise PermissionError("a folder the server may not remove")
        monkeypatch.setattr(game_storage.shutil, "rmtree", refuse)
        before = tree(world["root"])

        with pytest.raises(PermissionError):
            game_storage.delete_game(GAME_A1)

        assert tree(world["root"]) == before
        assert answer(client, links["a1"]) == 200

    def test_a_delete_that_fails_after_the_current_file_went_takes_the_links(
            self, client, world, links, monkeypatch):
        """...and one whose current file is gone is no game any more, though
        part of its folder is left."""
        from storage import game_storage

        def remove_part_of_it(path, *args, **kwargs):
            (Path(path) / "current.json").unlink()
            raise PermissionError("a folder the server may not remove")
        monkeypatch.setattr(game_storage.shutil, "rmtree", remove_part_of_it)

        with pytest.raises(PermissionError):
            game_storage.delete_game(GAME_A1)

        assert answer(client, links["a1"]) == 404
        assert not {links["a1"]["id"], links["a1_off"]["id"]} & set(share_records(world["root"]))
        assert GAME_A1 not in share_index(world["root"])["byGame"]

    def test_the_links_go_though_the_index_of_games_cannot_be_written(
            self, client, world, links, monkeypatch):
        from storage import game_storage

        def refuse(game_id):
            raise OSError("an index the server may not write")
        monkeypatch.setattr(game_storage, "remove_game_from_index", refuse)

        with pytest.raises(OSError):
            game_storage.delete_game(GAME_A1)

        assert answer(client, links["a1"]) == 404
        assert links["a1"]["id"] not in share_records(world["root"])

    def test_the_index_of_games_is_cleared_though_the_links_cannot_be_taken(
            self, world, links, monkeypatch):
        from storage import game_storage, share_storage

        def refuse(game_id):
            raise OSError("a folder of share links the server may not write")
        monkeypatch.setattr(share_storage, "delete_game_shares", refuse)

        with pytest.raises(OSError):
            game_storage.delete_game(GAME_A1)

        index = json.loads((world["root"] / "index.json").read_text())
        assert GAME_A1 not in index["gameRoster"]
        assert GAME_A1 not in index["teamGames"].get(TEAM_A, [])


# =============================================================================
# While other work is going on
# =============================================================================

class TestBesideOtherWork:
    """Team erases and account deletions run in threads, beside the requests.
    Whatever changes or deletes a stored share record holds one lock from
    reading it to writing it (``share_storage.records_lock``), so a record
    that is deleted in between is not written back."""

    @pytest.fixture(params=["turned off", "rid of a deleted account"])
    def change(self, request, links, monkeypatch):
        """A change to a link's record, as a function of the link and of the
        work that is started between its reading and its writing. Returns the
        thread that work runs in."""
        import account_deletion
        from storage import share_storage

        def turn_off(link):
            share_storage.revoke_share(link["id"], COACH_A["id"])

        def take_the_account_out(link):
            account_deletion._scrub_user_references(
                COACH_A["id"], "deleted-user-00000000", dry_run=False)

        module, make_it = {"turned off": (share_storage, turn_off),
                           "rid of a deleted account": (account_deletion, take_the_account_out),
                           }[request.param]

        def run(link, work):
            write, started = module.atomic_write_json, []

            def write_beside_it(path, *args, **kwargs):
                if Path(path).stem == link["id"] and not started:
                    started.append(beside(work))
                write(path, *args, **kwargs)
            monkeypatch.setattr(module, "atomic_write_json", write_beside_it)
            make_it(link)
            assert started, "the record was not written at all"
            started[0].join(10)
        return run

    def test_a_link_changed_while_its_game_is_deleted_stays_deleted(self, world, links, change):
        from storage import share_storage

        change(links["a1"], lambda: share_storage.delete_game_shares(GAME_A1))

        assert not {links["a1"]["id"], links["a1_off"]["id"]} & set(share_records(world["root"]))

    def test_a_link_changed_while_its_event_is_deleted_stays_deleted(self, world, links, change):
        from storage import share_storage

        change(links["event"], lambda: share_storage.delete_event_shares(world["event"]))

        assert links["event"]["id"] not in share_records(world["root"])
        assert entries_naming(share_index(world["root"]), links["event"]) == []

    def test_a_link_changed_while_it_is_deleted_by_itself_stays_deleted(self, world, links, change):
        """As a team erase deletes a link whose game or event is not stored."""
        from storage import share_storage

        change(links["event"], lambda: share_storage.delete_share(links["event"]["id"]))

        assert links["event"]["id"] not in share_records(world["root"])
        assert entries_naming(share_index(world["root"]), links["event"]) == []

    def test_a_link_made_while_a_games_links_are_taken_is_not_lost(
            self, client, world, links, monkeypatch):
        from storage import share_storage
        save, made, started = share_storage._index.save, [], []

        def make_one():
            made.append(share_storage.create_share_link(GAME_A2, TEAM_A, COACH_A["id"]))

        def save_beside_a_new_link(index):
            if not started:
                started.append(None)  # The new link is saved through here too.
                started[0] = beside(make_one)
            save(index)
        monkeypatch.setattr(share_storage._index, "save", save_beside_a_new_link)

        share_storage.delete_game_shares(GAME_A1)
        started[0].join(10)

        assert answer(client, made[0]) == 200
        assert GAME_A1 not in share_index(world["root"])["byGame"]

    def test_the_links_are_taken_before_another_save_of_the_game(
            self, world, links, monkeypatch):
        """Under the save lock: a save that waits for the delete stores a new
        game, and must not have the links it gets taken from it."""
        from storage import game_storage, share_storage
        take, lock_was_free = share_storage.delete_game_shares, []

        def ask_for_the_save_lock():
            free = game_storage._SAVE_LOCK.acquire(blocking=False)
            if free:
                game_storage._SAVE_LOCK.release()
            lock_was_free.append(free)

        def take_and_ask(game_id):
            beside(ask_for_the_save_lock).join(10)
            return take(game_id)
        monkeypatch.setattr(share_storage, "delete_game_shares", take_and_ask)

        assert game_storage.delete_game(GAME_A1) is True

        assert lock_was_free == [False]

    def test_a_record_that_goes_while_it_is_looked_up_is_not_found(self, world, links, monkeypatch):
        from storage import json_index, share_storage

        def open_too_late(path, *args, **kwargs):
            if path.stem != "_index":
                path.unlink()
            return open(path, *args, **kwargs)
        monkeypatch.setattr(json_index, "open", open_too_late, raising=False)

        assert share_storage.get_share(links["a1"]["id"]) is None
        assert share_storage.get_share_by_hash(links["a2"]["hash"]) is None


# =============================================================================
# A look-up file and a folder that do not agree
# =============================================================================

class TestWhenTheLookUpFileAndTheRecordsDisagree:
    """The look-up file is worked out from the share records, and the two
    can come apart: a record written or removed by hand, an older copy of the
    file put back. A link goes by what its record says. (A look-up file that
    is itself damaged or missing is made anew: test_damaged_records.py.)"""

    def test_a_record_the_look_up_file_does_not_have_goes_too(self, world, links):
        from storage import game_storage
        index = share_index(world["root"])
        index["byGame"][GAME_A1].remove(links["a1"]["id"])
        del index["byHash"][links["a1"]["hash"]]
        write_share_index(world["root"], index)

        assert game_storage.delete_game(GAME_A1) is True

        assert links["a1"]["id"] not in share_records(world["root"])
        assert files_naming(world["root"] / "shares", GAME_A1) == []

    def test_a_record_goes_when_the_look_up_file_is_missing(self, world, links):
        from storage import game_storage
        (world["root"] / "shares" / "_index.json").unlink()

        assert game_storage.delete_game(GAME_A1) is True

        left = sorted(links[name]["id"] for name in ("a2", "event", "b1"))
        assert sorted(share_records(world["root"])) == left
        assert sorted(share_index(world["root"])["byHash"].values()) == left

    def test_an_entry_with_no_record_goes_too(self, client, world, links):
        from storage import game_storage
        (world["root"] / "shares" / f"{links['a1']['id']}.json").unlink()

        assert game_storage.delete_game(GAME_A1) is True

        index = share_index(world["root"])
        assert GAME_A1 not in index["byGame"]
        assert entries_naming(index, links["a1"]) == []
        assert answer(client, links["a1"]) == 404

    def test_another_games_link_filed_under_this_game_stays_a_link(self, client, world, links):
        """An entry is not a record: a link that says it opens game B1
        opens game B1, wherever the look-up file has put it."""
        from storage import game_storage
        index = share_index(world["root"])
        index["byGame"][GAME_A1].append(links["b1"]["id"])
        write_share_index(world["root"], index)

        assert game_storage.delete_game(GAME_A1) is True

        assert answer(client, links["b1"]) == 200
        index = share_index(world["root"])
        assert GAME_A1 not in index["byGame"]
        assert index["byGame"][GAME_B1] == [links["b1"]["id"]]
        assert index["byHash"][links["b1"]["hash"]] == links["b1"]["id"]

    def test_an_event_link_is_not_taken_for_a_game_link(self, client, world, links):
        """...and a link that says it opens an event opens the event."""
        from storage import game_storage
        index = share_index(world["root"])
        index["byGame"][GAME_A1].append(links["event"]["id"])
        write_share_index(world["root"], index)

        assert game_storage.delete_game(GAME_A1) is True

        assert answer(client, links["event"]) == 200
        assert links["event"]["id"] in share_records(world["root"])

    def test_a_file_that_does_not_read_as_a_share_record_is_left_alone(self, world, links):
        from storage import game_storage
        odd = world["root"] / "shares" / "share_000000000000.json"
        odd.write_text("{ not a share record")
        a_list = world["root"] / "shares" / "share_111111111111.json"
        a_list.write_text(json.dumps([GAME_A1]))

        assert game_storage.delete_game(GAME_A1) is True

        assert odd.read_text() == "{ not a share record"
        assert json.loads(a_list.read_text()) == [GAME_A1]
        assert links["a1"]["id"] not in share_records(world["root"])

    @pytest.mark.parametrize("spoil", [
        lambda record: record.chmod(0),
        lambda record: record.write_text("{ not a share record"),
        lambda record: record.write_text(json.dumps([GAME_A1])),
    ], ids=["may not be read", "is not JSON", "is no record"])
    def test_a_record_that_cannot_be_read_goes_by_the_look_up_file(self, client, world, links, spoil):
        """It cannot say which game it opens; the look-up file has it under
        this one."""
        from storage import game_storage
        record = world["root"] / "shares" / f"{links['a1']['id']}.json"
        spoil(record)

        assert delete_as(client, COACH_A, GAME_A1).status_code == 200

        assert not record.exists()
        assert entries_naming(share_index(world["root"]), links["a1"]) == []
        game_storage.save_game_version(GAME_A1, game_document(
            GAME_A1, TEAM_A, "Team A", "Team F", [ALICE, BOB]))
        assert answer(client, links["a1"]) == 404

    def test_an_event_link_that_names_a_game_as_well_is_the_events(self, client, world, links):
        from storage import game_storage
        record = world["root"] / "shares" / f"{links['event']['id']}.json"
        record.write_text(json.dumps(dict(json.loads(record.read_text()), gameId=GAME_A1)))

        assert game_storage.delete_game(GAME_A1) is True

        assert answer(client, links["event"]) == 200

    def test_an_entry_under_the_hash_alone_goes_too(self, client, world, links):
        from storage import game_storage
        index = share_index(world["root"])
        del index["byGame"][GAME_A1]
        write_share_index(world["root"], index)

        assert game_storage.delete_game(GAME_A1) is True

        assert entries_naming(share_index(world["root"]), links["a1"]) == []
        assert entries_naming(share_index(world["root"]), links["a1_off"]) == []

    @pytest.mark.parametrize("content", [
        b"[]", b"null", b"7", b"{ torn", b"\xff\xfe\x00", b"{}",
        b'{"byHash": null, "byGame": null, "byEvent": null}',
        b'{"byHash": [], "byGame": [], "byEvent": []}',
    ])
    def test_a_look_up_file_that_holds_no_index_does_not_stop_a_delete(
            self, client, world, links, content):
        """The records say which links are the game's. The file is made anew
        from them."""
        from storage import event_storage, share_storage
        (world["root"] / "shares" / "_index.json").write_bytes(content)

        assert delete_as(client, COACH_A, GAME_A1).status_code == 200

        stored = comparable(share_index(world["root"]))
        assert GAME_A1 not in stored["byGame"]
        assert len(stored["byHash"]) == 3
        assert stored == comparable(share_storage.rebuild_share_index())
        assert event_storage.get_event(world["event"])["gameIds"] == [GAME_A2]
        assert answer(client, links["a1"]) == 404
        assert answer(client, links["a2"]) == 200

    def test_an_odd_entry_under_the_game_goes_and_the_others_stay(self, client, world, links):
        from storage import game_storage
        index = share_index(world["root"])
        index["byGame"][GAME_A1] = 7  # Not a list
        write_share_index(world["root"], index)

        assert game_storage.delete_game(GAME_A1) is True

        assert comparable(share_index(world["root"])) == {
            "byHash": {links[name]["hash"]: links[name]["id"] for name in ("a2", "event", "b1")},
            "byGame": {GAME_A2: [links["a2"]["id"]], GAME_B1: [links["b1"]["id"]]},
            "byEvent": {world["event"]: [links["event"]["id"]]}}


# =============================================================================
# Deleting an event that has share links
# =============================================================================

# What a guest can ask of a link to the event: the event, one of its games,
# and whether either has changed.
GUEST_PATHS = ("", "/poll", f"/games/{GAME_A1}", f"/games/{GAME_A1}/poll")


def record_of(root, link):
    return Path(root) / "shares" / f"{link['id']}.json"


def delete_event_as(client, user, event_id):
    """``user`` deletes the event. Later requests are signed out, as a
    guest's are."""
    act_as(user)
    response = client.delete(f"/api/events/{event_id}")
    act_as(None)
    return response


@pytest.fixture
def event_links(client, world, links):
    """Links to Team A's events: three to the one that holds its games, of
    which one is good, one has been turned off again and one has run out, and
    a good one to another event, which has no games."""
    from storage import event_storage, share_storage
    from storage.file_utils import atomic_write_json

    another = event_storage.save_event({"name": "Spring Cup", "teamId": TEAM_A})
    made = {
        "good": links["event"],
        "off": share_storage.create_event_share_link(world["event"], TEAM_A, COACH_A["id"]),
        "ran_out": share_storage.create_event_share_link(world["event"], TEAM_A, COACH_A["id"]),
        "another": share_storage.create_event_share_link(another, TEAM_A, COACH_A["id"]),
    }
    assert share_storage.revoke_share(made["off"]["id"], COACH_A["id"])
    atomic_write_json(record_of(world["root"], made["ran_out"]), dict(made["ran_out"], expiresAt=(
        datetime.now(timezone.utc) - timedelta(days=1)).isoformat().replace("+00:00", "Z")))
    return made


class TestDeletingAnEvent:
    def test_the_event_has_three_links(self, client, world, event_links):
        """What the tests below start from."""
        for path in GUEST_PATHS:
            assert answer(client, event_links["good"], path) == 200, path
            assert answer(client, event_links["off"], path) == 410, path
            assert answer(client, event_links["ran_out"], path) == 410, path
        assert answer(client, event_links["another"]) == 200
        assert comparable(share_index(world["root"]))["byEvent"] == {
            world["event"]: sorted(event_links[name]["id"] for name in ("good", "off", "ran_out")),
            event_links["another"]["eventId"]: [event_links["another"]["id"]]}

    def test_its_links_open_nothing(self, client, world, event_links):
        assert delete_event_as(client, COACH_A, world["event"]).status_code == 200

        for name in ("good", "off", "ran_out"):
            for path in GUEST_PATHS:
                assert answer(client, event_links[name], path) == 404, (name, path)

    def test_its_share_records_are_deleted(self, client, world, links, event_links):
        assert delete_event_as(client, COACH_A, world["event"]).status_code == 200

        assert sorted(share_records(world["root"])) == sorted(
            [links[name]["id"] for name in ("a1", "a1_off", "a2", "b1")]
            + [event_links["another"]["id"]])

    def test_the_look_up_file_is_then_what_a_rebuild_would_write(self, client, world, event_links):
        from storage import share_storage
        assert delete_event_as(client, COACH_A, world["event"]).status_code == 200

        stored = share_index(world["root"])

        assert world["event"] not in stored["byEvent"]
        for name in ("good", "off", "ran_out"):
            assert entries_naming(stored, event_links[name]) == []
        assert comparable(stored) == comparable(share_storage.rebuild_share_index())

    def test_nothing_about_share_links_names_the_event_afterwards(self, client, world, event_links):
        """The event's ID is made of its name, and a share record carries it.
        (Its games keep the ID of the event they were in.)"""
        shares = world["root"] / "shares"
        assert len(files_naming(shares, world["event"])) == 4  # The look-up file too

        assert delete_event_as(client, COACH_A, world["event"]).status_code == 200

        assert files_naming(shares, world["event"]) == []

    def test_its_games_stay_with_the_links_of_their_own(self, client, world, links, event_links):
        others = [links[name] for name in ("a1", "a1_off", "a2", "b1")] + [event_links["another"]]
        records = [record_of(world["root"], link).read_bytes() for link in others]
        games = tree(world["root"] / "games")
        before = comparable(share_index(world["root"]))

        assert delete_event_as(client, COACH_A, world["event"]).status_code == 200

        assert tree(world["root"] / "games") == games
        assert [record_of(world["root"], link).read_bytes() for link in others] == records
        assert [answer(client, link) for link in others] == [200, 410, 200, 200, 200]
        assert comparable(share_index(world["root"])) == {
            "byHash": {link["hash"]: link["id"] for link in others},
            "byGame": before["byGame"],
            "byEvent": {event_links["another"]["eventId"]: [event_links["another"]["id"]]}}

    def test_someone_who_may_not_delete_it_changes_nothing(self, client, world, event_links):
        before = tree(world["root"])
        for user, status in ((VIEWER_A, 403), (COACH_B, 403), (NEWCOMER, 403), (None, 401)):
            assert delete_event_as(client, user, world["event"]).status_code == status

        assert tree(world["root"]) == before
        assert answer(client, event_links["good"]) == 200

    def test_an_event_that_was_never_shared_is_deleted_as_before(self, client, world):
        """With no share link anywhere there is no look-up file of them, and
        deleting an event does not make one."""
        assert delete_event_as(client, COACH_A, world["event"]).status_code == 200

        assert not (world["root"] / "events" / f"{world['event']}.json").exists()
        assert list((world["root"] / "shares").iterdir()) == []

    def test_it_is_never_stored_again_under_its_id(self, client, world, event_links):
        """A device that still has a deleted game stores it again under its
        ID, and links left there are taken then. There is no such second
        chance for an event's: sent again, it is a new event."""
        from storage import event_storage
        document = event_storage.get_event(world["event"])
        assert delete_event_as(client, COACH_A, world["event"]).status_code == 200

        act_as(COACH_A)
        assert client.put(f"/api/events/{world['event']}", json=document).status_code == 404
        made = client.post("/api/events", json=dict(document, event_id=world["event"]))
        assert made.status_code == 200
        assert made.json()["event_id"] != world["event"]
        assert client.get(f"/api/events/{made.json()['event_id']}/shares").json()["count"] == 0
        act_as(None)
        assert not event_storage.event_exists(world["event"])

    def test_a_team_that_deletes_its_only_shared_event_can_be_deleted(self, client, world):
        """A team that has share links is not deleted, only erased (409). One
        whose shared event is gone has none."""
        from storage import event_storage, membership_storage, share_storage, team_storage
        team = "Team-C-cccc"
        team_storage.save_team({"name": "Team C", "playerIds": [], "lines": []}, team)
        membership_storage.create_membership(team, COACH_B["id"], "coach")
        event = event_storage.save_event({"name": "Winter Cup", "teamId": team})
        share_storage.create_event_share_link(event, team, COACH_B["id"])

        def delete_the_team():
            act_as(COACH_B)
            response = client.delete(f"/api/teams/{team}")
            act_as(None)
            return response.status_code

        assert delete_the_team() == 409
        assert delete_event_as(client, COACH_B, event).status_code == 200
        assert delete_the_team() == 200


class TestTakingAnEventsLinks:
    """The storage functions under the delete."""

    def test_deleting_through_storage_does_it_too(self, world, event_links):
        """Whoever deletes an event deletes it through ``delete_event``: the
        route, a team erase for each of the team's events, and
        ``admin_group_games.py``."""
        from storage import event_storage

        assert event_storage.delete_event(world["event"]) is True

        assert files_naming(world["root"] / "shares", world["event"]) == []

    def test_links_with_no_event_go_when_that_event_is_deleted(self, world, event_links):
        """An event that has links and no file (removed by hand, say) is not
        there to delete, and deleting it still takes the links."""
        from storage import event_storage
        (world["root"] / "events" / f"{world['event']}.json").unlink()

        assert event_storage.delete_event(world["event"]) is False

        assert files_naming(world["root"] / "shares", world["event"]) == []

    def test_taking_them_says_how_many_and_is_idempotent(self, world, event_links):
        from storage import share_storage

        assert share_storage.delete_event_shares(world["event"]) == 3
        once = tree(world["root"])
        assert share_storage.delete_event_shares(world["event"]) == 0

        assert tree(world["root"]) == once

    def test_an_event_with_no_links_has_none_taken_and_nothing_is_written(self, world, links):
        from storage import event_storage, share_storage
        unshared = event_storage.save_event({"name": "Winter Cup", "teamId": TEAM_A})
        before = tree(world["root"])

        assert share_storage.delete_event_shares(unshared) == 0

        assert tree(world["root"]) == before

    def test_with_no_look_up_file_yet_none_is_written(self, world):
        from storage import share_storage

        assert share_storage.delete_event_shares(world["event"]) == 0

        assert not (world["root"] / "shares" / "_index.json").exists()

    def test_an_event_whose_links_cannot_be_taken_can_be_deleted_again(
            self, client, world, event_links, monkeypatch):
        """The links go first. An event that is still there can be deleted
        again. Links that outlived their event could not be taken that way: a
        request about an event starts from the stored event."""
        from storage import event_storage, share_storage

        def refuse(index):
            raise OSError("a look-up file the server may not write")
        with monkeypatch.context() as for_the_first_delete:
            for_the_first_delete.setattr(share_storage._index, "save", refuse)
            with pytest.raises(OSError):
                event_storage.delete_event(world["event"])
        assert event_storage.event_exists(world["event"])

        assert delete_event_as(client, COACH_A, world["event"]).status_code == 200

        assert not event_storage.event_exists(world["event"])
        assert files_naming(world["root"] / "shares", world["event"]) == []

    def test_an_event_that_outlasts_its_delete_can_be_deleted_again(
            self, client, world, event_links, monkeypatch):
        from storage import event_storage

        def refuse(event_id):
            raise PermissionError("a file the server may not remove")
        with monkeypatch.context() as for_the_first_delete:
            for_the_first_delete.setattr(event_storage._store, "delete", refuse)
            with pytest.raises(PermissionError):
                event_storage.delete_event(world["event"])
        assert event_storage.event_exists(world["event"])

        assert delete_event_as(client, COACH_A, world["event"]).status_code == 200

        assert not event_storage.event_exists(world["event"])
        assert files_naming(world["root"] / "shares", world["event"]) == []

    def test_only_the_event_named_is_meant(self, client, world, event_links):
        """An event whose ID begins with another event's keeps its links."""
        from storage import event_storage, share_storage
        and_more = event_storage.save_event({"name": "Fall Cup", "teamId": TEAM_A},
                                            world["event"] + "0")
        its_link = share_storage.create_event_share_link(and_more, TEAM_A, COACH_A["id"])

        assert event_storage.delete_event(world["event"]) is True

        assert answer(client, its_link) == 200
        assert share_index(world["root"])["byEvent"][and_more] == [its_link["id"]]

    def test_a_team_erase_takes_an_events_link_that_the_look_up_file_does_not_have(
            self, world, links):
        """An erase finds the team's share links through the look-up file. An
        event's own delete reads the records."""
        from storage import erasure
        index = share_index(world["root"])
        del index["byEvent"][world["event"]]
        del index["byHash"][links["event"]["hash"]]
        write_share_index(world["root"], index)

        erasure.erase_team(TEAM_A)

        assert list(share_records(world["root"])) == [links["b1"]["id"]]


class TestWhenAnEventsLinksAndTheLookUpFileDisagree:
    """As for a game's links: a link goes by what its record says, and one
    that cannot be read by where the look-up file has it."""

    def test_a_link_to_something_else_filed_under_the_event_stays(
            self, client, world, links, event_links):
        from storage import event_storage
        index = share_index(world["root"])
        index["byEvent"][world["event"]] += [event_links["another"]["id"], links["a1"]["id"]]
        write_share_index(world["root"], index)

        assert event_storage.delete_event(world["event"]) is True

        assert answer(client, event_links["another"]) == 200
        assert answer(client, links["a1"]) == 200
        assert world["event"] not in share_index(world["root"])["byEvent"]

    def test_a_game_link_that_names_the_event_as_well_is_the_games(self, client, world, links):
        from storage import event_storage
        record = record_of(world["root"], links["a1"])
        record.write_text(json.dumps(dict(json.loads(record.read_text()), eventId=world["event"])))

        assert event_storage.delete_event(world["event"]) is True

        assert answer(client, links["a1"]) == 200

    def test_a_record_that_does_not_say_its_kind_is_the_events_if_it_names_it(self, world, links):
        from storage import event_storage
        record = record_of(world["root"], links["event"])
        stored = json.loads(record.read_text())
        del stored["kind"]
        record.write_text(json.dumps(stored))

        assert event_storage.delete_event(world["event"]) is True

        assert not record.exists()

    @pytest.mark.parametrize("spoil", [
        lambda record: record.chmod(0),
        lambda record: record.write_text("{ not a share record"),
        lambda record: record.write_text("[]"),
    ], ids=["may not be read", "is not JSON", "is no record"])
    def test_a_record_that_cannot_be_read_goes_by_the_look_up_file(self, client, world, links, spoil):
        record = record_of(world["root"], links["event"])
        spoil(record)

        assert delete_event_as(client, COACH_A, world["event"]).status_code == 200

        assert not record.exists()
        assert entries_naming(share_index(world["root"]), links["event"]) == []

    def test_a_look_up_file_with_no_place_for_events_loses_the_link_all_the_same(self, world, links):
        """One written before there were links to events."""
        from storage import event_storage
        index = share_index(world["root"])
        del index["byEvent"]
        write_share_index(world["root"], index)

        assert event_storage.delete_event(world["event"]) is True

        assert links["event"]["id"] not in share_records(world["root"])
        assert entries_naming(share_index(world["root"]), links["event"]) == []

    @pytest.mark.parametrize("content", [b"[]", b"{ torn", b"\xff\xfe\x00", b"{}"])
    def test_a_look_up_file_that_holds_no_index_does_not_stop_a_delete(
            self, client, world, links, content):
        from storage import share_storage
        (world["root"] / "shares" / "_index.json").write_bytes(content)

        assert delete_event_as(client, COACH_A, world["event"]).status_code == 200

        stored = comparable(share_index(world["root"]))
        assert stored["byEvent"] == {} and len(stored["byHash"]) == 4
        assert stored == comparable(share_storage.rebuild_share_index())
        assert not (world["root"] / "events" / f"{world['event']}.json").exists()
        assert answer(client, links["event"]) == 404
        assert answer(client, links["a1"]) == 200


# =============================================================================
# Erasing a team that has share links
# =============================================================================

requires_nonroot = pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores file permissions")

# What can have become of the file of a share record.
DAMAGE = {
    "may not be read": lambda record: record.chmod(0),
    "is torn": lambda record: record.write_text('{"id": "share_'),
    "is not text": lambda record: record.write_bytes(b"\xff\xfe\x00"),
    "is empty": lambda record: record.write_bytes(b""),
    "is no record": lambda record: record.write_text(json.dumps([GAME_A1])),
    "is nested too deep": lambda record: record.write_text("[" * 100_000),
    "names nothing": lambda record: record.write_text('{"id": "share_000000000000"}'),
}
every_kind_of_damage = pytest.mark.parametrize("damage", [
    pytest.param(do, id=kind, marks=[requires_nonroot] if kind == "may not be read" else [])
    for kind, do in DAMAGE.items()])


def tear(record):
    """The one kind of damage for the tests that are not about the kinds."""
    DAMAGE["is torn"](record)


def share_files(root):
    """The IDs of the stored share records, whatever is in them."""
    return sorted(path.stem for path in (Path(root) / "shares").glob("share_*.json"))


def erase_as(client, user, team_id):
    """What ``user`` is told before the team is erased, and what after."""
    act_as(user)
    previewed = client.get(f"/api/teams/{team_id}/erase-preview")
    erased = client.post(f"/api/teams/{team_id}/erase")
    act_as(None)
    assert previewed.status_code == erased.status_code == 200, (previewed.text, erased.text)
    return previewed.json(), erased.json()


def said_of_damaged_links(answer_to_an_erase):
    return [warning for warning in answer_to_an_erase["warnings"] if "damaged" in warning]


def games_said_to_be_shared(answer_to_an_erase):
    return [int(warning.split()[0]) for warning in answer_to_an_erase["warnings"]
            if "are shared publicly" in warning]


def only_team_b_is_left(root, links):
    """Whether the share links are Team B's one, in the folder and in the
    look-up file."""
    return share_files(root) == [links["b1"]["id"]] and comparable(share_index(root)) == {
        "byHash": {links["b1"]["hash"]: links["b1"]["id"]},
        "byGame": {GAME_B1: [links["b1"]["id"]]}, "byEvent": {}}


class TestErasingATeamWithADamagedShareRecordAbout:
    """A share record that does not read stops nobody's erase. It goes by what
    the look-up file has it under, as for the delete of a game or an event."""

    @every_kind_of_damage
    def test_another_teams_is_left_and_not_spoken_of(self, client, world, links, damage):
        damage(record_of(world["root"], links["b1"]))

        previewed, erased = erase_as(client, COACH_A, TEAM_A)

        assert previewed["willErase"]["shares"] == erased["erased"]["shares"] == 4
        assert only_team_b_is_left(world["root"], links)
        assert said_of_damaged_links(previewed) == said_of_damaged_links(erased) == []

    @pytest.mark.parametrize("which, shared", [("a1", 1), ("event", 2)])
    def test_the_teams_own_goes_with_its_game_or_event_and_is_counted(
            self, client, world, links, which, shared):
        """As a link, and not as one that lets anybody watch."""
        from storage import share_storage
        if which == "a1":  # The event's link lets anybody watch this game too.
            share_storage.revoke_share(links["event"]["id"], COACH_A["id"])
        tear(record_of(world["root"], links[which]))

        previewed, erased = erase_as(client, COACH_A, TEAM_A)

        assert previewed["willErase"]["shares"] == erased["erased"]["shares"] == 4
        assert games_said_to_be_shared(previewed) == [shared]
        assert only_team_b_is_left(world["root"], links)
        assert said_of_damaged_links(previewed) == said_of_damaged_links(erased) == []

    @pytest.mark.parametrize("filed", [
        {}, {"byHash": {"0" * 12: "share_000000000000"}},
        {"byGame": {"2026-09-12_Team-A_vs_Team-H_1789000000009": ["share_000000000000"]}},
        {"byEvent": {"Winter-Cup-0a1b": ["share_000000000000"]}},
    ], ids=["nowhere", "under its hash", "under a game that is gone", "under an event that is gone"])
    def test_one_that_could_be_anybodys_is_left_and_the_coach_is_told(
            self, client, world, links, filed, caplog):
        tear(world["root"] / "shares" / "share_000000000000.json")
        index = share_index(world["root"])
        for bucket, entries in filed.items():
            index[bucket].update(entries)
        write_share_index(world["root"], index)

        previewed, erased = erase_as(client, COACH_A, TEAM_A)

        assert previewed["willErase"]["shares"] == erased["erased"]["shares"] == 4
        assert share_files(world["root"]) == sorted(["share_000000000000", links["b1"]["id"]])
        [warning] = said_of_damaged_links(previewed)
        assert said_of_damaged_links(erased) == [warning]
        assert warning.startswith("1 damaged share link(s) cannot be matched to a team")
        assert "share_000000000000" not in " ".join(previewed["warnings"] + erased["warnings"])
        assert "share_000000000000" in caplog.text  # For whoever runs the server
        for name in ("Winter-Cup", "Team-H"):
            assert name not in warning and name not in caplog.text

    @pytest.mark.parametrize("record", [
        {}, {"gameId": 7}, {"gameId": "2026-09-12_Team-A_vs_Team-H_1789000000009"},
    ])
    def test_a_record_that_does_not_say_is_such_a_one(self, client, world, links, record):
        """It is JSON, names no team, and what it opens is not stored."""
        (world["root"] / "shares" / "share_000000000000.json").write_text(json.dumps(record))

        previewed, _ = erase_as(client, COACH_A, TEAM_A)

        assert len(said_of_damaged_links(previewed)) == 1
        assert "share_000000000000" in share_files(world["root"])

    @pytest.mark.parametrize("record", [{}, {"gameId": GAME_B1}])
    def test_one_that_names_no_team_is_its_games(self, client, world, links, record):
        record_of(world["root"], links["b1"]).write_text(json.dumps(record))

        previewed, _ = erase_as(client, COACH_A, TEAM_A)
        assert said_of_damaged_links(previewed) == []
        assert only_team_b_is_left(world["root"], links)

        previewed, erased = erase_as(client, COACH_B, TEAM_B)
        assert previewed["willErase"]["shares"] == erased["erased"]["shares"] == 1
        assert share_files(world["root"]) == []

    def test_another_teams_link_to_what_is_gone_is_not_a_damaged_one(self, client, world, links):
        """The record reads, and says whose it is."""
        from storage import share_storage
        left = share_storage.create_share_link(
            "2026-09-12_Team-B_vs_Team-H_1789000000009", TEAM_B, COACH_B["id"])

        previewed, erased = erase_as(client, COACH_A, TEAM_A)

        assert said_of_damaged_links(previewed) == said_of_damaged_links(erased) == []
        assert share_files(world["root"]) == sorted([links["b1"]["id"], left["id"]])

    def test_an_event_that_lacks_its_id_is_the_teams_all_the_same(self, client, world, links):
        """It goes by the name of its file, and so does the link to it."""
        event = world["root"] / "events" / f"{world['event']}.json"
        stored = json.loads(event.read_text())
        del stored["id"]
        event.write_text(json.dumps(stored))
        tear(record_of(world["root"], links["event"]))
        act_as(COACH_A)
        assert client.delete(f"/api/teams/{TEAM_A}").status_code == 409

        previewed, erased = erase_as(client, COACH_A, TEAM_A)

        for counts in (previewed["willErase"], erased["erased"]):
            assert (counts["events"], counts["shares"]) == (1, 4)
        assert not event.exists()
        assert only_team_b_is_left(world["root"], links)

    def test_another_teams_odd_event_does_not_stop_the_look(self, client, world, links):
        tear(record_of(world["root"], links["b1"]))
        (world["root"] / "events" / "Winter-Cup-0a1b.json").write_text(
            json.dumps({"teamId": TEAM_B}))

        erase_as(client, COACH_A, TEAM_A)

        assert only_team_b_is_left(world["root"], links)

    def test_the_plain_delete_of_a_team_looks_past_it(self, client, world, links):
        tear(record_of(world["root"], links["b1"]))
        act_as(NEWCOMER)
        team = client.post("/api/teams", json={"name": "Team N", "playerIds": [], "lines": []})
        assert team.status_code == 200, team.text

        assert client.delete(f"/api/teams/{team.json()['team_id']}").status_code == 200

    @every_kind_of_damage
    def test_a_coach_still_sees_the_other_links_and_can_make_one(self, client, world, links, damage):
        damage(record_of(world["root"], links["a1"]))
        damage(record_of(world["root"], links["event"]))
        act_as(COACH_A)

        listed = client.get(f"/api/games/{GAME_A1}/shares")
        assert listed.status_code == 200
        assert [share["id"] for share in listed.json()["shares"]] == [links["a1_off"]["id"]]
        assert client.get(f"/api/events/{world['event']}/shares").json()["shares"] == []
        for path in (f"/api/games/{GAME_A1}/share", f"/api/events/{world['event']}/share"):
            assert client.post(path).status_code == 200

    def test_a_list_looks_past_an_entry_with_no_record_and_a_date_that_is_no_text(
            self, client, world, links):
        record = record_of(world["root"], links["a1_off"])
        record.write_text(json.dumps(dict(json.loads(record.read_text()), createdAt=7)))
        index = share_index(world["root"])
        index["byGame"][GAME_A1].insert(0, "share_000000000000")
        write_share_index(world["root"], index)
        act_as(COACH_A)

        listed = client.get(f"/api/games/{GAME_A1}/shares").json()["shares"]

        assert [share["id"] for share in listed] == [links["a1"]["id"], links["a1_off"]["id"]]

    def test_the_log_says_that_a_link_is_left_out_of_a_list(self, client, world, links, caplog):
        """By the ID of its record, which is random. The game's is not said."""
        tear(record_of(world["root"], links["a1"]))
        act_as(COACH_A)

        client.get(f"/api/games/{GAME_A1}/shares")

        [said] = [record.getMessage() for record in caplog.records
                  if record.name.endswith("json_index")]
        assert links["a1"]["id"] in said
        assert "Team-A" not in said and links["a1"]["hash"] not in said


class TestWhatTheEraseOfATeamSaysIsShared:
    """The preview says how many of the team's games anybody can watch who
    has a link: a link to the game, or one to an event, which shows every
    game of the event."""

    def off(self, *links):
        from storage import share_storage
        for link in links:
            assert share_storage.revoke_share(link["id"], COACH_A["id"])

    def test_a_link_to_an_event_shares_all_of_its_games(self, client, world, links):
        self.off(links["a1"], links["a2"])

        previewed, erased = erase_as(client, COACH_A, TEAM_A)

        assert games_said_to_be_shared(previewed) == games_said_to_be_shared(erased) == [2]

    def test_a_game_with_a_link_of_its_own_as_well_counts_once(self, client, world, links):
        self.off(links["a2"])

        previewed, _ = erase_as(client, COACH_A, TEAM_A)

        assert games_said_to_be_shared(previewed) == [2]

    def test_one_that_was_turned_off_or_has_run_out_shares_nothing(self, client, world, links):
        from storage import share_storage
        self.off(links["a1"], links["a2"], links["event"])
        ran_out = share_storage.create_event_share_link(world["event"], TEAM_A, COACH_A["id"])
        record_of(world["root"], ran_out).write_text(
            json.dumps(dict(ran_out, expiresAt="2026-01-01T00:00:00Z")))

        previewed, _ = erase_as(client, COACH_A, TEAM_A)

        assert games_said_to_be_shared(previewed) == []

    def test_the_games_are_the_ones_the_link_would_show(self, client, world, links):
        """Stored, and this team's, whatever else is on the event's list."""
        self.off(links["a1"], links["a2"])
        event = world["root"] / "events" / f"{world['event']}.json"
        event.write_text(json.dumps(dict(json.loads(event.read_text()), gameIds=[
            GAME_A2, GAME_B1, "2026-09-12_Team-A_vs_Team-H_1789000000009", 7, None])))
        shown = client.get(f"/api/share/{links['event']['hash']}").json()["games"]

        previewed, _ = erase_as(client, COACH_A, TEAM_A)

        assert [card["id"] for card in shown] == [GAME_A2]
        assert games_said_to_be_shared(previewed) == [1]


class TestErasingATeamLeavesNoEntryOfItsLinks:
    """The look-up file of the share links names games and events by their IDs,
    which are made of names. After an erase it names none of the team's."""

    def test_all_of_its_links_go_in_one_step(self, world, links, monkeypatch):
        """A step writes the look-up file to disk. Whoever makes a link or
        turns one off waits for it, and every other request with them: link by
        link, they could wait until the last one is gone."""
        from storage import erasure, share_storage
        save, saved = share_storage._index.save, []

        def save_and_count(index):
            saved.append(True)
            save(index)
        monkeypatch.setattr(share_storage._index, "save", save_and_count)

        erasure.erase_team(TEAM_A)

        assert len(saved) == 1
        assert only_team_b_is_left(world["root"], links)

    @pytest.mark.parametrize("stop_at", [0, 1, 2, 3, "the look-up file"])
    def test_an_erase_that_stopped_among_the_links_is_finished_by_the_next(
            self, client, world, links, monkeypatch, stop_at):
        """It stopped at one of the team's four records, or once they were
        gone and before the look-up file was written."""
        from storage import erasure, share_storage
        unlink, gone = Path.unlink, []

        def refuse(*args):
            raise OSError("input/output error")

        def unlink_so_many(path, *args, **kwargs):
            if path.name.startswith("share_"):
                if len(gone) == stop_at:
                    refuse()
                gone.append(path.stem)
            unlink(path, *args, **kwargs)
        with monkeypatch.context() as for_the_first_erase:
            for_the_first_erase.setattr(Path, "unlink", unlink_so_many)
            if stop_at == "the look-up file":
                for_the_first_erase.setattr(share_storage._index, "save", refuse)
            with pytest.raises(OSError):
                erasure.erase_team(TEAM_A)
        assert len(gone) == (4 if stop_at == "the look-up file" else stop_at)
        assert len(share_files(world["root"])) == 5 - len(gone)

        erase_as(client, COACH_A, TEAM_A)

        assert only_team_b_is_left(world["root"], links)
        assert files_naming(world["root"] / "shares", "Team-A") == []

    def test_so_is_one_that_stopped_at_a_link_made_meanwhile(
            self, client, world, links, monkeypatch):
        """The game's own delete takes that link, once the game's folder is
        gone: the next erase does not come past the game again."""
        from storage import erasure, game_storage, share_storage
        delete_game = game_storage.delete_game

        def refuse(index):
            raise OSError("no space left on the device")
        with monkeypatch.context() as for_the_first_erase:
            def make_a_link_and_delete(game_id):
                share_storage.create_share_link(game_id, TEAM_A, COACH_A["id"])
                for_the_first_erase.setattr(share_storage._index, "save", refuse)
                delete_game(game_id)
            for_the_first_erase.setattr(game_storage, "delete_game", make_a_link_and_delete)
            with pytest.raises(OSError):
                erasure.erase_team(TEAM_A)
        assert files_naming(world["root"] / "shares", GAME_A1) == ["_index.json"]
        assert game_storage.game_exists(GAME_A1) is False

        erase_as(client, COACH_A, TEAM_A)

        assert only_team_b_is_left(world["root"], links)

    def test_a_damaged_link_goes_before_the_game_that_says_whose_it_is(
            self, client, world, links, monkeypatch):
        """The other way round, an erase that stopped once the game's folder
        was gone would leave a link that could be any team's."""
        from storage import erasure, game_storage, share_storage
        tear(record_of(world["root"], links["a1"]))

        def refuse(game_id):
            raise OSError("no space left on the device")
        with monkeypatch.context() as for_the_first_erase:
            for_the_first_erase.setattr(share_storage, "delete_game_shares", refuse)
            with pytest.raises(OSError):
                erasure.erase_team(TEAM_A)
        assert game_storage.game_exists(GAME_A1) is False

        _, erased = erase_as(client, COACH_A, TEAM_A)

        assert said_of_damaged_links(erased) == []
        assert only_team_b_is_left(world["root"], links)

    def test_entries_that_lead_nowhere_go_whosever_they_are(self, client, world, links):
        """Nothing says any more which team's they were. An entry with a
        record behind it stays, whatever the record looks like."""
        tear(record_of(world["root"], links["b1"]))
        index = share_index(world["root"])
        index["byHash"]["0" * 12] = "share_000000000000"
        index["byHash"]["1" * 12] = [links["b1"]["id"]]
        index["byGame"]["2026-09-12_Team-A_vs_Team-H_1789000000009"] = ["share_000000000000"]
        index["byGame"][GAME_B1].append("share_000000000000")
        index["byEvent"]["Winter-Cup-0a1b"] = ["share_000000000000", 7, None]
        index["byEvent"]["Spring-Cup-0a1b"] = []
        index["byEvent"]["Summer-Cup-0a1b"] = 7
        write_share_index(world["root"], index)

        erase_as(client, COACH_A, TEAM_A)

        assert only_team_b_is_left(world["root"], links)

    def test_a_look_up_file_with_nothing_to_take_out_is_not_written(
            self, client, world, links, monkeypatch):
        from storage import erasure, share_storage
        team = "Team-C-cccc"

        def refuse(index):
            raise AssertionError("written with nothing to take out")
        monkeypatch.setattr(share_storage._index, "save", refuse)

        erasure.erase_team(team)

    @pytest.mark.parametrize("content", [
        b"[]", b"null", b"{ torn 2026-09-12_Team-A_vs_Team-H", b"\xff\xfe\x00", b"{}",
        b'{"byHash": 7, "byGame": [], "byEvent": null}',
    ])
    def test_a_look_up_file_that_holds_no_index_does_not_stop_an_erase(
            self, client, world, links, content):
        """The records say which links are the team's. The file is made anew
        from them: a torn one could still name the team's games."""
        from storage import share_storage
        share_storage.create_share_link(
            "2026-09-12_Team-A_vs_Team-H_1789000000009", TEAM_A, COACH_A["id"])
        (world["root"] / "shares" / "_index.json").write_bytes(content)

        previewed, erased = erase_as(client, COACH_A, TEAM_A)

        assert previewed["willErase"]["shares"] == erased["erased"]["shares"] == 5
        assert games_said_to_be_shared(previewed) == [2]  # The fifth's is not stored
        assert only_team_b_is_left(world["root"], links)

    @pytest.mark.parametrize("opens", ["game", "event"])
    @pytest.mark.parametrize("before_the_record", [True, False], ids=["before", "after"])
    def test_a_link_made_while_its_team_is_erased_leaves_nothing(
            self, world, links, monkeypatch, opens, before_the_record):
        """A new link is a record and its entries. An erase that comes in
        between the two would take the one and not see the other."""
        from storage import erasure, share_storage
        write, erasing = share_storage.atomic_write_json, []

        def write_beside_an_erase(path, record):
            def start():
                erasing.append(beside(lambda: erasure.erase_team(TEAM_A)))
            if before_the_record:
                start()
            write(path, record)
            if not before_the_record:
                start()
        monkeypatch.setattr(share_storage, "atomic_write_json", write_beside_an_erase)

        if opens == "game":
            share_storage.create_share_link(GAME_A1, TEAM_A, COACH_A["id"])
        else:
            share_storage.create_event_share_link(world["event"], TEAM_A, COACH_A["id"])
        [thread] = erasing
        thread.join(timeout=30)

        assert not thread.is_alive()
        assert only_team_b_is_left(world["root"], links)

    def test_a_new_link_that_stopped_before_its_entries_is_a_record(
            self, client, world, links, monkeypatch):
        """And so goes with its team. The other way round it would be entries
        that name the game and lead nowhere."""
        from storage import share_storage

        def refuse(index):
            raise OSError("no space left on the device")
        with monkeypatch.context() as for_this_link:
            for_this_link.setattr(share_storage._index, "save", refuse)
            with pytest.raises(OSError):
                share_storage.create_share_link(GAME_A1, TEAM_A, COACH_A["id"])

        previewed, erased = erase_as(client, COACH_A, TEAM_A)

        assert previewed["willErase"]["shares"] == erased["erased"]["shares"] == 5
        assert only_team_b_is_left(world["root"], links)

    @pytest.mark.parametrize("clean_up", ["one link is deleted", "entries are dropped"])
    def test_another_teams_link_made_meanwhile_keeps_its_entries(
            self, client, world, links, monkeypatch, clean_up):
        """What is written back is the look-up file as it was read. A link
        made in between would be missing from it, and would open nothing."""
        from storage import share_storage
        index = share_index(world["root"])
        index["byGame"]["2026-09-12_Team-A_vs_Team-H_1789000000009"] = ["share_000000000000"]
        write_share_index(world["root"], index)
        save, made, started = share_storage._index.save, [], []

        def save_beside_a_new_link(index):
            if not started:
                started.append(None)
                started.append(beside(lambda: made.append(
                    share_storage.create_share_link(GAME_B1, TEAM_B, COACH_B["id"]))))
            save(index)
        monkeypatch.setattr(share_storage._index, "save", save_beside_a_new_link)

        if clean_up == "one link is deleted":
            share_storage.delete_share(links["a1"]["id"])
        else:
            share_storage.drop_entries_without_record()
        started[1].join(timeout=30)

        [link] = made
        assert answer(client, link) == 200
        assert link["id"] in share_index(world["root"])["byGame"][GAME_B1]


class TestErasingATeamFindsItsLinksByTheirRecords:
    """The look-up file can lack one."""

    @pytest.fixture
    def not_in_the_look_up_file(self, world, links):
        index = share_index(world["root"])
        index["byEvent"].pop(world["event"])
        index["byGame"][GAME_A1].remove(links["a1"]["id"])
        for name in ("a1", "event"):
            index["byHash"].pop(links[name]["hash"])
        write_share_index(world["root"], index)

    def test_it_says_how_many_it_deletes(self, client, world, links, not_in_the_look_up_file):
        previewed, erased = erase_as(client, COACH_A, TEAM_A)

        assert previewed["willErase"]["shares"] == erased["erased"]["shares"] == 4
        assert only_team_b_is_left(world["root"], links)

    def test_a_link_that_only_the_record_knows_of_is_content_of_the_team(self, client, world, links):
        """So the plain delete, which would leave it behind, refuses."""
        from storage import share_storage
        act_as(NEWCOMER)
        team = client.post("/api/teams", json={
            "name": "Team N", "playerIds": [], "lines": []}).json()["team_id"]
        link = share_storage.create_event_share_link("Winter-Cup-0a1b", team, NEWCOMER["id"])
        index = share_index(world["root"])
        index["byEvent"].pop("Winter-Cup-0a1b")
        index["byHash"].pop(link["hash"])
        write_share_index(world["root"], index)

        assert client.delete(f"/api/teams/{team}").status_code == 409
        assert client.post(f"/api/teams/{team}/erase").json()["erased"]["shares"] == 1
        assert link["id"] not in share_files(world["root"])

    def test_a_record_that_lacks_what_every_link_has_goes_with_its_team(self, client, world, links):
        record_of(world["root"], links["a1"]).write_text(json.dumps({"teamId": TEAM_A}))
        record_of(world["root"], links["a2"]).write_text(json.dumps(
            {"teamId": TEAM_A, "gameId": GAME_A2, "expiresAt": 7, "createdAt": 7}))

        previewed, erased = erase_as(client, COACH_A, TEAM_A)

        assert previewed["willErase"]["shares"] == erased["erased"]["shares"] == 4
        assert only_team_b_is_left(world["root"], links)

    def test_one_that_goes_while_the_records_are_read_is_passed_over(
            self, client, world, links, monkeypatch):
        """Another request deleted it after the folder was listed."""
        from storage import share_storage
        record_ids = share_storage.record_ids
        monkeypatch.setattr(share_storage, "record_ids", lambda folder: [
            "share_000000000000", *record_ids(folder)])

        previewed, erased = erase_as(client, COACH_A, TEAM_A)

        assert previewed["willErase"]["shares"] == erased["erased"]["shares"] == 4
        assert said_of_damaged_links(previewed) == []

    def test_a_server_where_no_link_was_ever_made_has_no_folder_for_them(self, client, world, caplog):
        shutil.rmtree(world["root"] / "shares", ignore_errors=True)

        previewed, erased = erase_as(client, COACH_A, TEAM_A)

        assert previewed["willErase"]["shares"] == erased["erased"]["shares"] == 0
        assert not (world["root"] / "shares").exists()
        assert "could not be used" not in caplog.text

    @requires_nonroot
    def test_a_folder_that_cannot_be_listed_is_not_taken_for_an_empty_one(self, world, links):
        """An erase that cannot see the links does not say that there are none."""
        from storage import RecordsUnreadable, erasure
        folder = world["root"] / "shares"
        before = tree(folder)
        folder.chmod(0o300)
        try:
            with pytest.raises(RecordsUnreadable):
                erasure.erase_team(TEAM_A)
        finally:
            folder.chmod(0o755)
        assert tree(folder) == before


class TestDeletingShareRecords:
    """``delete_shares``, by which an erase takes the links of its team, and
    ``delete_share`` for one."""

    def test_they_go_with_their_entries_and_nothing_else_does(self, client, world, links):
        from storage import share_storage
        going = [links["a1"]["id"], "share_000000000000", links["event"]["id"]]

        assert share_storage.delete_shares(going) == 2  # One of the three is no link

        assert share_files(world["root"]) == sorted(
            links[name]["id"] for name in ("a1_off", "a2", "b1"))
        index = share_index(world["root"])
        assert entries_naming(index, links["a1"]) == entries_naming(index, links["event"]) == []
        assert index["byGame"][GAME_A1] == [links["a1_off"]["id"]]
        assert share_storage.delete_shares(going) == 0

    def test_one_is_deleted_once_whatever_is_in_its_record(self, world, links):
        from storage import share_storage
        tear(record_of(world["root"], links["a1"]))

        assert share_storage.delete_share(links["a1"]["id"]) is True

        assert links["a1"]["id"] not in share_files(world["root"])
        assert entries_naming(share_index(world["root"]), links["a1"]) == []
        assert share_storage.delete_share(links["a1"]["id"]) is False

    def test_the_records_go_before_their_entries(self, world, links, monkeypatch):
        """Stopped in between, that leaves entries that lead nowhere, and not
        links that a look-up file made anew would open again."""
        from storage import share_storage

        def refuse(index):
            raise OSError("no space left on the device")
        monkeypatch.setattr(share_storage._index, "save", refuse)
        with pytest.raises(OSError):
            share_storage.delete_shares([links["a1"]["id"], links["a2"]["id"]])

        assert share_files(world["root"]) == sorted(
            links[name]["id"] for name in ("a1_off", "event", "b1"))


def test_storage_that_no_fixture_redirects_is_not_the_checkouts():
    """Every test that stores a new game reaches the share storage, also where
    its fixtures redirect the games only. The run's own data directory is
    there for that (``pytest_configure`` in ``conftest.py``)."""
    import config
    from storage import share_storage

    checkout = Path(config.__file__).resolve().parent.parent

    for path in (config.DATA_DIR, share_storage.SHARES_DIR, share_storage.INDEX_FILE):
        assert checkout not in Path(path).resolve().parents
