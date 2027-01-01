"""
Invites, memberships and look-up files when one of the files is damaged.

Memberships, invites and share links are stored one JSON file each, with a
look-up file (``_index.json``) beside them. The addresses of the email lists
have one as well (``_slugs.json``). Any of these files can be damaged: its
owner or its mode is wrong, so that the server cannot open it, or it is torn,
is not text, or holds something else (``storage/json_index.py``). Then:

- who may see a team is decided by the memberships themselves. A damaged
  look-up file is made anew from them, and nothing changes for anybody;
- a damaged membership or invite gives nobody anything, stops nobody else and
  is left out of every list. The log names it by its ID, which is random;
- somebody whose membership cannot be *opened* is told that the server cannot
  tell (503), which makes the app wait, and not that they are on no team;
- whose a damaged record is, only the look-up file still says. The server
  remembers the last one that was whole, until it is started again. A record
  that nothing places is nobody's, and holds nobody up;
- an erase takes a team's damaged files along, and an account deletion never
  takes a team on a guess.

``test_share_links_after_delete.py`` has the same for damaged share records.

Run: pytest breakside_server/test_damaged_records.py
"""
import json
import os
import shutil
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from conftest import act_as

COACH_A = {"id": "damaged-coach-a", "email": "coach-a@test", "role": "authenticated"}
VIEWER_A = {"id": "damaged-viewer-a", "email": "viewer-a@test", "role": "authenticated"}
COACH_B = {"id": "damaged-coach-b", "email": "coach-b@test", "role": "authenticated"}
NEWCOMER = {"id": "damaged-newcomer", "email": "newcomer@test", "role": "authenticated"}
EVERYBODY = (COACH_A, VIEWER_A, COACH_B, NEWCOMER)

TEAM_A = "Team-A-aaaa"
TEAM_B = "Team-B-bbbb"
TEAM_C = "Team-C-cccc"

ALICE = "Alice-7f3a"
BOB = "Bob-1a2b"
GAME_A = "2026-10-03_Team-A_vs_Team-F_1791000000001"
GAME_B = "2026-10-05_Team-B_vs_Team-H_1791000000003"

requires_nonroot = pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores file permissions")


# =============================================================================
# What can have become of a file
# =============================================================================

def anothers(path):
    """The file has become a copy of another record's: of a coach's, if there
    is one, and of Team A's rather than Team B's."""
    others = [p for p in path.parent.glob("*.json") if p != path and not p.name.startswith("_")]

    def rank(other):
        record = json.loads(other.read_text())
        return record.get("role") != "coach", record["teamId"], other.name
    path.write_bytes(min(others, key=rank).read_bytes())


# The first can come back as it was. The others say nothing any more.
UNREADABLE = "may not be read"
DAMAGE = {
    UNREADABLE: lambda path: path.chmod(0),
    "is torn": lambda path: path.write_bytes(path.read_bytes()[:40]),
    "is not text": lambda path: path.write_bytes(b"\xff\xfe\x00"),
    "is empty": lambda path: path.write_bytes(b""),
    "is no object": lambda path: path.write_text("[7]"),
    "is nested too deep": lambda path: path.write_text("[" * 100_000),
    "says nothing": lambda path: path.write_text("{}"),
    "is another's": anothers,
}


def change_index(change):
    def do(path):
        index = json.loads(path.read_text())
        change(index, next(iter(index)))
        path.write_text(json.dumps(index))
    return do


LOOK_UP_DAMAGE = {
    "is missing": lambda path: path.unlink(),
    **{kind: do for kind, do in DAMAGE.items() if kind != "is another's"},
    "is null": lambda path: path.write_text("null"),
    "lacks one of its maps": change_index(lambda index, name: index.pop(name)),
    "has a map of another kind": change_index(lambda index, name: index.update({name: []})),
    "has an entry of another kind": change_index(
        lambda index, name: index[name].update({next(iter(index[name])): 7})),
    "names the damaged records in another way": change_index(
        lambda index, name: index.update(damaged=7)),
}


def each(damage):
    return pytest.mark.parametrize("kind", [
        pytest.param(kind, marks=[requires_nonroot] if kind == UNREADABLE else [])
        for kind in damage])


every_damage = each(DAMAGE)
every_look_up_damage = each(LOOK_UP_DAMAGE)


def files_naming(root, text):
    """The files under ``root`` whose bytes contain ``text``."""
    return sorted(str(p.relative_to(root)) for p in Path(root).rglob("*")
                  if p.is_file() and text.encode() in p.read_bytes())


def put_right(path):
    path.chmod(0o644)


def restart_server():
    """What it remembers of the look-up files is gone. A damaged one, it has
    never seen whole then."""
    from storage import invite_storage, mail_storage, membership_storage, share_storage
    for index in (membership_storage._index, invite_storage._index,
                  share_storage._index, mail_storage._slugs):
        index._last_good = (None, {})
        index._told.clear()


# =============================================================================
# The world
# =============================================================================

def tree(root):
    """Every file's bytes, to prove that something changed nothing."""
    return {str(p.relative_to(root)): p.read_bytes()
            for p in sorted(Path(root).rglob("*")) if p.is_file()}


def game_document(game_id, team_id, team):
    return {"id": game_id, "teamId": team_id, "team": team, "opponent": "Team F",
            "scores": {"team": 1, "opponent": 0},
            "gameStartTimestamp": "2026-10-03T10:00:00Z", "points": []}


@pytest.fixture
def world(isolated_data, monkeypatch):
    """Team A with a coach and a viewer, Team B with a coach and the same
    viewer, somebody who is on no team, and invites to both teams.

    ``m`` and ``i`` are the memberships and the invites as they were made,
    and ``file`` is where a record is stored."""
    # These files need not outlast a power cut, and there are many of them.
    monkeypatch.setattr(os, "fsync", lambda descriptor: None)
    from storage import (
        game_storage, index_storage, invite_storage, membership_storage,
        player_storage, team_storage, user_storage,
    )
    for user in EVERYBODY:
        user_storage.create_or_update_user(user["id"], user["email"])
    player_storage.save_player({"name": "Alice"}, ALICE)
    team_storage.save_team({"name": "Team A", "playerIds": [ALICE], "lines": []}, TEAM_A)
    team_storage.save_team({"name": "Team B", "playerIds": [], "lines": []}, TEAM_B)
    index_storage.rebuild_index()
    join, invite = membership_storage.create_membership, invite_storage.create_invite
    m = {
        "coach_a": join(TEAM_A, COACH_A["id"], "coach"),
        "viewer_a": join(TEAM_A, VIEWER_A["id"], "viewer"),
        "viewer_a_on_b": join(TEAM_B, VIEWER_A["id"], "viewer"),
        "coach_b": join(TEAM_B, COACH_B["id"], "coach"),
    }
    i = {
        "a": invite(TEAM_A, "viewer", COACH_A["id"]),
        "a_coach": invite(TEAM_A, "coach", COACH_A["id"]),
        "b": invite(TEAM_B, "viewer", COACH_B["id"]),
    }
    game_storage.save_game_version(GAME_A, game_document(GAME_A, TEAM_A, "Team A"))
    game_storage.save_game_version(GAME_B, game_document(GAME_B, TEAM_B, "Team B"))

    def file(record):
        folder = {"mem": "memberships", "inv": "invites", "sha": "shares"}[record["id"][:3]]
        return isolated_data / folder / f"{record['id']}.json"
    return SimpleNamespace(root=isolated_data, m=m, i=i, file=file)


@pytest.fixture
def client(world):
    """An error in the server is a 500 here, as it is for the app."""
    from main import app
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def ask(client, user, method, path, **kwargs):
    act_as(user)
    return client.request(method, path, **kwargs)


def sync(client, user, game_id, team_id):
    return ask(client, user, "POST", f"/api/games/{game_id}/sync",
               json=game_document(game_id, team_id, "Team"))


@pytest.fixture
def sign_in_service(monkeypatch):
    """The accounts that the sign-in service was asked to delete. Nothing is
    asked of a real one."""
    import account_deletion
    asked = []

    async def delete(user_id):
        asked.append(user_id)
    monkeypatch.setattr(account_deletion, "delete_supabase_auth_user", delete)
    return asked


def delete_account(client, user):
    return ask(client, user, "DELETE", "/api/auth/me?confirm_erase_teams=true")


CANNOT_TELL = "the server cannot tell"


def every_role():
    """Everybody's role on every team, as the server sees it now. None is no
    role."""
    from storage import RecordsUnreadable, membership_storage

    def role(user, team):
        try:
            return membership_storage.get_user_team_role(user["id"], team)
        except RecordsUnreadable:
            return CANNOT_TELL
    return {(user["id"], team): role(user, team)
            for user in EVERYBODY for team in (TEAM_A, TEAM_B)}


def sorted_lists(index):
    """A look-up file without the order of its lists."""
    return {name: {key: sorted(value) if isinstance(value, list) else value
                   for key, value in entries.items()} if isinstance(entries, dict)
            else sorted(entries)
            for name, entries in index.items()}


def look_up_file(world, folder):
    return sorted_lists(json.loads((world.root / folder / "_index.json").read_text()))


def said_in_the_log(caplog):
    return [record.getMessage() for record in caplog.records
            if record.name.endswith("json_index")]


def beside(work):
    """Start ``work`` in a thread of its own and give it time to finish. If it
    has to wait for a lock that the caller holds, it is still at it when this
    returns: join the thread once the caller has let go."""
    thread = threading.Thread(target=work)
    thread.start()
    thread.join(timeout=0.5)
    return thread


# =============================================================================
# A damaged look-up file
# =============================================================================
#
# For each of the four: its file, what it tells the rest of the server, how
# one more is added to it, and how it is made anew by hand.

def _memberships():
    from storage import membership_storage as storage

    def one_more():
        storage.create_membership(TEAM_B, NEWCOMER["id"], "viewer")
        assert storage.get_user_team_role(NEWCOMER["id"], TEAM_B) == "viewer"
    return SimpleNamespace(
        file="memberships/_index.json",
        says=lambda: ({key: role for key, role in every_role().items() if key[0] != NEWCOMER["id"]},
                      {m["userId"] for m in storage.get_team_memberships(TEAM_A)}),
        one_more=one_more, rebuild=storage.rebuild_membership_index)


def _invites():
    from storage import invite_storage as storage
    invites = storage.list_all_invites()

    def one_more():
        new = storage.create_invite(TEAM_B, "viewer", COACH_B["id"])
        assert storage.get_invite_by_code(new["code"]) == new
    return SimpleNamespace(
        file="invites/_index.json",
        says=lambda: ([storage.get_invite_by_code(invite["code"]) for invite in invites],
                      storage.list_team_invites(TEAM_A)),
        one_more=one_more, rebuild=storage.rebuild_invite_index)


def _share_links():
    from storage import share_storage as storage
    links = [storage.create_share_link(GAME_A, TEAM_A, COACH_A["id"]),
             storage.create_event_share_link("Fall-Cup-0a1b", TEAM_A, COACH_A["id"])]

    def one_more():
        new = storage.create_share_link(GAME_B, TEAM_B, COACH_B["id"])
        assert storage.get_share_by_hash(new["hash"]) == new
    return SimpleNamespace(
        file="shares/_index.json",
        says=lambda: ([storage.get_share_by_hash(link["hash"]) for link in links],
                      storage.list_game_shares(GAME_A), storage.list_event_shares("Fall-Cup-0a1b")),
        one_more=one_more, rebuild=storage.rebuild_share_index)


def _mail_addresses():
    from storage import mail_storage as storage
    storage.create_mail_directory(TEAM_A, "team-a", "Team A")
    storage.add_mail_event(TEAM_A, {"name": "Fall Cup", "slug": "fall-cup"})

    def one_more():
        with pytest.raises(ValueError):
            storage.create_mail_directory(TEAM_B, "team-a", "Team B")  # Team A's
        storage.create_mail_directory(TEAM_B, "team-b", "Team B")
        assert storage.resolve_mail_slug("team-b") == TEAM_B
    return SimpleNamespace(
        file="mail/_slugs.json",
        says=lambda: (storage.resolve_mail_slug("team-a"), storage.get_mail_slug_for_team(TEAM_A),
                      storage.list_mail_event_locals()),
        one_more=one_more, rebuild=storage._slugs.rebuild)


LOOK_UP_FILES = {"memberships": _memberships, "invites": _invites,
                 "share links": _share_links, "mail addresses": _mail_addresses}


class TestADamagedLookUpFile:
    """It is made anew from the records at once. They hold all it says."""

    @pytest.fixture(params=LOOK_UP_FILES)
    def look_up(self, request, world):
        return LOOK_UP_FILES[request.param]()

    @every_look_up_damage
    def test_says_what_it_said(self, world, look_up, kind):
        before = look_up.says()
        LOOK_UP_DAMAGE[kind](world.root / look_up.file)

        assert look_up.says() == before

        stored = json.loads((world.root / look_up.file).read_text())
        assert sorted_lists(stored) == sorted_lists(look_up.rebuild())

    @every_look_up_damage
    def test_loses_nothing_to_the_next_new_entry(self, world, look_up, kind):
        """It used to be taken for an empty one, and written back with the
        new entry in it and nothing else."""
        before = look_up.says()
        LOOK_UP_DAMAGE[kind](world.root / look_up.file)

        look_up.one_more()

        assert look_up.says() == before

    def test_is_reported_once_and_without_a_name(self, world, look_up, caplog):
        (world.root / look_up.file).write_text('{ torn "Team-A')

        for _ in range(3):
            look_up.says()

        [said] = said_in_the_log(caplog)
        assert str(world.root / look_up.file) in said
        for name in ("Team-A", "damaged-coach", "team-a"):
            assert name not in said.replace(str(world.root), "")


class TestADamagedLookUpFileOfTheMailAddresses:
    """A name in an address is chosen, and not random like a code or a hash:
    if it looks free, somebody else can take it, and gets the mail."""

    @pytest.fixture
    def team_a_has_mail(self, world):
        from storage import mail_storage
        mail_storage.create_mail_directory(TEAM_A, "team-a", "Team A")
        return SimpleNamespace(directory=world.root / "mail" / TEAM_A / "directory.json",
                               look_up=world.root / "mail" / "_slugs.json")

    @requires_nonroot
    @pytest.mark.parametrize("restarted", [False, True])
    def test_no_name_is_given_away_while_somebodys_cannot_be_read(self, team_a_has_mail, restarted):
        """The server remembers which one that is. Started again, it only
        knows that there is one."""
        from storage import RecordsUnreadable, mail_storage
        mail_storage.create_mail_directory(TEAM_B, "team", "Team B")
        mail_storage.create_mail_directory(TEAM_C, "team-c", "Team C")
        for path in (team_a_has_mail.directory, team_a_has_mail.look_up):
            path.chmod(0)
        if restarted:
            restart_server()

        refused = RecordsUnreadable if restarted else ValueError
        with pytest.raises(refused):
            mail_storage.update_mail_settings(TEAM_C, slug="team-a")
        with pytest.raises(refused):  # team-a@ as well
            mail_storage.add_mail_event(TEAM_B, {"name": "A", "slug": "a"})
        assert mail_storage.list_mail_slugs() == {
            "team": TEAM_B, "team-c": TEAM_C, **({} if restarted else {"team-a": TEAM_A})}

        put_right(team_a_has_mail.directory)
        assert mail_storage.resolve_mail_slug("team-a") == TEAM_A
        with pytest.raises(ValueError):
            mail_storage.update_mail_settings(TEAM_C, slug="team-a")

    @requires_nonroot
    def test_nor_a_players_address_that_may_be_somebodys_event_list(self, team_a_has_mail):
        """``team-a-cup@`` is Team A's event list ``cup``. It would be the
        address of a player ``team-a`` as well, on a team that is called
        ``cup``."""
        from storage import RecordsUnreadable, mail_storage
        mail_storage.add_mail_event(TEAM_A, {"name": "Cup", "slug": "cup"})
        mail_storage.create_mail_directory(TEAM_B, "cup", "Team B")
        alice = mail_storage.add_mail_contact(TEAM_B, {
            "kind": "player", "name": "Alice", "playerIds": [ALICE], "alias": "alice"})
        for path in (team_a_has_mail.directory, team_a_has_mail.look_up):
            path.chmod(0)
        restart_server()

        def is_refused(why):
            for take in (
                    lambda: mail_storage.add_mail_contact(TEAM_B, {
                        "kind": "player", "name": "Bob", "playerIds": [BOB], "alias": "team-a"}),
                    lambda: mail_storage.add_player_contacts(TEAM_B, [(BOB, "Bob", "team-a")]),
                    lambda: mail_storage.update_mail_contact(TEAM_B, alice["id"], {"alias": "team-a"})):
                with pytest.raises(why):
                    take()
        is_refused(RecordsUnreadable)
        # Whoever takes no new name need not wait.
        assert mail_storage.update_mail_contact(TEAM_B, alice["id"], {"notes": "Number 7"})["alias"] == "alice"
        assert mail_storage.add_mail_contact(TEAM_B, {"kind": "manager", "name": "Mia", "email": "mia@x.test"})

        put_right(team_a_has_mail.directory)
        is_refused(ValueError)

    def test_the_log_does_not_name_a_team_whose_directory_is_damaged(self, team_a_has_mail, caplog):
        from storage import mail_storage
        team_a_has_mail.directory.write_text("{ torn")
        team_a_has_mail.look_up.write_text("{ torn")
        restart_server()

        assert mail_storage.list_mail_slugs() == {}

        said = said_in_the_log(caplog)
        assert any("Email directory record" in line for line in said)
        assert not any(TEAM_A in line for line in said)

    @requires_nonroot
    @pytest.mark.parametrize("mode", [0, 0o600])
    def test_nor_one_whose_folder_cannot_be_looked_into(self, team_a_has_mail, world, mode, caplog):
        from storage import RecordsUnreadable, mail_storage
        restart_server()
        (world.root / "mail").chmod(mode)
        try:
            with pytest.raises(RecordsUnreadable):
                mail_storage.list_mail_slugs()
        finally:
            (world.root / "mail").chmod(0o755)

        said = said_in_the_log(caplog)
        assert any("The folder of the email directory records" in line for line in said)
        assert not any(TEAM_A in line for line in said)

    def test_a_delete_that_stops_in_between_does_not_give_the_name_back(
            self, team_a_has_mail, monkeypatch):
        from storage import mail_storage

        def refuse(index):
            raise OSError("no space left on the device")
        with monkeypatch.context() as for_this_delete:
            for_this_delete.setattr(mail_storage._slugs, "save", refuse)
            with pytest.raises(OSError):
                mail_storage.delete_mail_directory(TEAM_A)
        mail_storage._slugs.rebuild()

        assert mail_storage.list_mail_slugs() == {}

    def test_a_new_name_that_could_not_be_stored_can_be_taken_back(self, team_a_has_mail, monkeypatch):
        """The look-up file has it already. The coach sees that it has gone
        wrong, and saves the old one."""
        from storage import mail_storage
        mail_storage.add_mail_event(TEAM_A, {"name": "Cup", "slug": "cup"})

        def refuse(directory):
            raise OSError("no space left on the device")
        with monkeypatch.context() as for_this_change:
            for_this_change.setattr(mail_storage, "_save_directory", refuse)
            with pytest.raises(OSError):
                mail_storage.update_mail_settings(TEAM_A, slug="others")

        mail_storage.update_mail_settings(TEAM_A, slug="team-a", display_name="Team A")

        assert mail_storage.list_mail_slugs() == {"team-a": TEAM_A}
        assert mail_storage.list_mail_event_locals() == {"team-a-cup": ("team-a", "cup")}

    @pytest.mark.parametrize("name", ["team-a", "others"])
    def test_what_such_a_delete_leaves_is_gone_once_the_team_has_mail_again(self, team_a_has_mail, name):
        """...or somebody has moved its folder away."""
        from storage import mail_storage
        mail_storage.add_mail_event(TEAM_A, {"name": "Cup", "slug": "cup"})
        shutil.rmtree(team_a_has_mail.directory.parent)
        assert mail_storage.list_mail_event_locals() == {"team-a-cup": ("team-a", "cup")}

        mail_storage.create_mail_directory(TEAM_A, name, "Team A")

        assert mail_storage.list_mail_slugs() == {name: TEAM_A}
        assert mail_storage.list_mail_event_locals() == {}


class TestTwoTeamsWithOneAddress:
    """Team A's directory was torn, and the look-up file with it. Team B took
    an address that is one of Team A's. Then somebody put the directory
    right."""

    # The address, and of each team the name and the event lists.
    CASES = {
        "a name, a name": ("team-a", ("team-a", []), ("team-a", ["spring"])),
        "a name, an event list": ("team-a-cup", ("team-a-cup", []), ("team-a", ["cup", "spring"])),
        "an event list, a name": ("team-a-cup", ("team-a", ["cup"]), ("team-a-cup", ["spring"])),
        "an event list, an event list": ("team-a-cup", ("team", ["a-cup"]), ("team-a", ["cup", "spring"])),
    }

    @pytest.fixture(params=CASES)
    def two(self, request, world):
        from storage import mail_storage
        address, team_a, team_b = self.CASES[request.param]
        directory = world.root / "mail" / TEAM_A / "directory.json"
        look_up = world.root / "mail" / "_slugs.json"

        def set_up(team, name, events):
            mail_storage.create_mail_directory(team, name, "Team")
            for event in events:
                mail_storage.add_mail_event(team, {"name": event, "slug": event})
        set_up(TEAM_A, *team_a)
        whole = directory.read_bytes()
        for path in (directory, look_up):
            path.write_text("{ torn")
        restart_server()
        set_up(TEAM_B, *team_b)
        directory.write_bytes(whole)
        return SimpleNamespace(address=address, look_up=look_up, name_b=team_b[0],
                               same_name=team_a[0] == team_b[0], lost_event=team_b[1][:-1])

    @staticmethod
    def goes_to(address):
        from mail import addresses
        from storage import mail_storage
        slugs = mail_storage.list_mail_slugs()
        found = addresses.parse_local_part(address, slugs, mail_storage.list_mail_event_locals())
        return found and slugs[found[1]]

    def test_the_one_that_had_it_first_keeps_it(self, two, caplog):
        """Nobody tells Team B whose mail comes there now, so the log does."""
        for _ in range(2):
            assert self.goes_to(two.address) == TEAM_A
            two.look_up.unlink()

        [said] = [record.getMessage() for record in caplog.records
                  if f"({two.address})" in record.getMessage()]
        assert TEAM_A not in said and TEAM_B not in said

    @pytest.mark.parametrize("torn", [TEAM_A, TEAM_B])
    def test_nor_does_it_lose_it_when_a_directory_is_torn_again(self, two, world, torn):
        """If it is its own, its mail waits. It does not go to the other team."""
        directory = world.root / "mail" / torn / "directory.json"
        assert self.goes_to(two.address) == TEAM_A
        whole = directory.read_bytes()
        directory.write_text("{ torn")
        two.look_up.unlink()

        assert self.goes_to(two.address) == TEAM_A
        directory.write_bytes(whole)
        assert self.goes_to(two.address) == TEAM_A

    ONLY = pytest.mark.parametrize("two", ["a name, an event list"], indirect=True)

    @ONLY
    def test_which_one_had_it_first_is_not_guessed(self, two, world):
        """Team B's directory is torn while Team A's is put right, and then
        the other way round. What the look-up file kept for Team B meanwhile
        does not say that it is the older one."""
        [directory, others] = [world.root / "mail" / team / "directory.json" for team in (TEAM_A, TEAM_B)]
        whole, whole_others = directory.read_bytes(), others.read_bytes()
        others.write_text("{ torn")
        assert self.goes_to(two.address) == TEAM_B, "its mail waits, whoever it is for"

        directory.write_text("{ torn")
        others.write_bytes(whole_others)

        assert self.goes_to(two.address) == TEAM_A, "its mail waits"
        directory.write_bytes(whole)
        assert self.goes_to(two.address) == TEAM_A

    @ONLY
    def test_nor_from_a_look_up_file_that_has_both(self, two):
        """This server writes none like that. Both directories can be read,
        so they say it."""
        from storage import mail_storage
        assert self.goes_to(two.address) == TEAM_A
        index = json.loads(two.look_up.read_text())
        index["events"][two.address] = {"team": TEAM_B, "slug": "team-a", "event": "cup"}
        two.look_up.write_text(json.dumps(index))

        mail_storage._slugs.rebuild()

        assert self.goes_to(two.address) == TEAM_A

    @ONLY
    def test_nor_from_an_old_copy_of_the_look_up_file(self, two, world):
        """...from before there were event lists. Somebody has put it back
        while Team A's directory is torn, and the server had forgotten by
        then that Team A has a name."""
        (world.root / "mail" / TEAM_A / "directory.json").write_text("{ torn")
        two.look_up.unlink()
        restart_server()
        assert self.goes_to(two.address) == TEAM_B

        two.look_up.write_text(json.dumps({"bySlug": {two.address: TEAM_A}, "byTeam": {TEAM_A: two.address}}))

        assert self.goes_to(two.address) == TEAM_A, "its mail waits"

    def test_the_other_one_keeps_the_rest_of_its_own(self, two):
        """If it is the name of both, there is no rest."""
        assert self.goes_to(f"parents-{two.name_b}") == (TEAM_A if two.same_name else TEAM_B)
        assert self.goes_to(f"{two.name_b}-spring") == (None if two.same_name else TEAM_B)

    def test_the_other_ones_coach_can_change_the_rest(self, two):
        from storage import mail_storage
        ids = {event["slug"]: event["id"] for event in mail_storage.get_mail_directory(TEAM_B)["events"]}

        def takes(address, change):
            """...if Team B has a name for it."""
            if two.same_name:
                with pytest.raises(ValueError, match='"team-a" is already in use by another team'):
                    change()
            else:
                change()
                assert self.goes_to(address) == TEAM_B
        takes(f"{two.name_b}-fall", lambda: mail_storage.add_mail_event(TEAM_B, {"name": "Fall", "slug": "fall"}))
        takes(f"{two.name_b}-may", lambda: mail_storage.update_mail_event(TEAM_B, ids["spring"], {"slug": "may"}))
        assert mail_storage.remove_mail_event(TEAM_B, ids["spring"])
        assert self.goes_to(two.address) == TEAM_A

        for event in two.lost_event:
            mail_storage.update_mail_event(TEAM_B, ids[event], {"slug": "june"})
            assert self.goes_to(f"{two.name_b}-june") == TEAM_B
        mail_storage.update_mail_settings(TEAM_B, slug="others")
        mail_storage.add_mail_event(TEAM_B, {"name": "July", "slug": "july"})
        assert self.goes_to("others") == self.goes_to("others-july") == TEAM_B
        assert self.goes_to(two.address) == TEAM_A

    def test_the_other_ones_coach_is_told_when_saving_the_settings(self, two):
        """...if it is the team's own name. The app sends that along whatever
        has been changed."""
        from storage import mail_storage

        def save():
            mail_storage.update_mail_settings(TEAM_B, slug=two.name_b, display_name="New")
        if two.name_b == two.address:
            with pytest.raises(ValueError, match=f'"{two.address}" is already in use by another team'):
                save()
            for event in mail_storage.get_mail_directory(TEAM_A)["events"]:
                mail_storage.remove_mail_event(TEAM_A, event["id"])
            mail_storage.update_mail_settings(TEAM_A, slug="elsewhere")
        save()

        assert self.goes_to(two.name_b) == self.goes_to(f"{two.name_b}-spring") == TEAM_B

    @requires_nonroot
    def test_a_change_without_a_new_name_waits_for_nobody(self, two, world):
        """...while nobody can tell which names a third team has."""
        from storage import RecordsUnreadable, mail_storage
        mail_storage.create_mail_directory(TEAM_C, "third", "Team C")
        (world.root / "mail" / TEAM_C / "directory.json").chmod(0)
        two.look_up.unlink()
        restart_server()
        [*_, spring] = mail_storage.get_mail_directory(TEAM_B)["events"]

        with pytest.raises(RecordsUnreadable):
            mail_storage.add_mail_event(TEAM_B, {"name": "Fall", "slug": "fall"})
        with pytest.raises(RecordsUnreadable):
            mail_storage.update_mail_event(TEAM_B, spring["id"], {"slug": "may"})
        assert mail_storage.update_mail_event(TEAM_B, spring["id"], {"name": "May"})
        assert mail_storage.remove_mail_event(TEAM_B, spring["id"])

    def test_what_the_other_ones_coach_tries_does_not_stop_the_first(self, two):
        """All addresses that begin with a team's name are for that team."""
        from storage import mail_storage
        name_a = mail_storage.get_mail_directory(TEAM_A)["slug"]
        try:
            mail_storage.add_mail_event(TEAM_B, {"name": "Fall", "slug": "fall"})
        except ValueError:
            pass

        mail_storage.add_mail_event(TEAM_A, {"name": "Winter", "slug": "winter"})
        assert self.goes_to(f"{name_a}-winter") == TEAM_A
        if two.same_name:
            mail_storage.add_mail_event(TEAM_A, {"name": "Spring", "slug": "spring"})
            assert self.goes_to("team-a-spring") == TEAM_A

    @pytest.mark.parametrize("change", ["adds one", "removes one"])
    def test_the_other_one_has_it_back_once_the_first_gives_it_up(self, two, change):
        """...with the next change of its lists."""
        from storage import mail_storage
        for event in mail_storage.get_mail_directory(TEAM_A)["events"]:
            mail_storage.remove_mail_event(TEAM_A, event["id"])
        mail_storage.update_mail_settings(TEAM_A, slug="elsewhere")

        if change == "adds one":
            mail_storage.add_mail_event(TEAM_B, {"name": "Fall", "slug": "fall"})
            assert self.goes_to(f"{two.name_b}-fall") == TEAM_B
        else:
            [*_, spring] = mail_storage.get_mail_directory(TEAM_B)["events"]
            mail_storage.remove_mail_event(TEAM_B, spring["id"])

        assert self.goes_to(two.address) == self.goes_to(two.name_b) == TEAM_B


class TestADamagedLookUpFileOfTheMemberships:
    @every_look_up_damage
    def test_everybody_opens_the_app_as_before(self, client, world, kind):
        def opened():
            answers = [ask(client, user, "GET", path) for user in EVERYBODY for path in (
                "/api/auth/teams", "/api/auth/me", f"/api/teams/{TEAM_A}", f"/api/teams/{TEAM_B}")]
            return [(answer.status_code, answer.json()) for answer in answers]
        before = opened()
        LOOK_UP_DAMAGE[kind](world.root / "memberships" / "_index.json")

        assert opened() == before

    @every_look_up_damage
    def test_what_takes_a_team_or_an_account_out_leaves_the_others_in(self, world, kind):
        """Both write the file, and neither is about a membership that is
        stored."""
        from storage import membership_storage
        before = every_role()
        look_up = world.root / "memberships" / "_index.json"

        for take_out, key in (
                (membership_storage.remove_team_from_membership_index, TEAM_C),
                (membership_storage.remove_user_from_membership_index, NEWCOMER["id"])):
            LOOK_UP_DAMAGE[kind](look_up)
            assert take_out(key) == 0
            assert every_role() == before

    def test_a_file_that_says_more_than_the_records_gives_nobody_more(self, world):
        """The file is whole, and wrong. The newcomer is under Team A with
        the coach's membership, and the viewer has the coach's as well. And
        Team A has Team B's coach."""
        from storage import membership_storage

        def said():
            return every_role(), membership_storage.get_team_memberships(TEAM_A)
        look_up = world.root / "memberships" / "_index.json"
        index = json.loads(look_up.read_text())
        coachs = world.m["coach_a"]["id"]
        index["byUser"][NEWCOMER["id"]] = [coachs]
        index["byUser"][VIEWER_A["id"]].insert(0, coachs)
        index["byTeam"][TEAM_A].append(world.m["coach_b"]["id"])
        before = said()

        look_up.write_text(json.dumps(index))

        assert said() == before

    def test_one_that_is_made_while_the_file_is_made_anew_is_in_it(self, world, monkeypatch):
        """What is written is what the records said a moment before."""
        from storage import membership_storage
        make, joining = membership_storage._index._make, []

        def make_beside_a_new_one():
            index = make()
            if not joining:
                joining.append(None)
                joining.append(beside(lambda: membership_storage.create_membership(
                    TEAM_B, NEWCOMER["id"], "viewer")))
            return index
        monkeypatch.setattr(membership_storage._index, "_make", make_beside_a_new_one)
        (world.root / "memberships" / "_index.json").unlink()

        assert every_role()[COACH_A["id"], TEAM_A] == "coach"
        joining[1].join(timeout=30)

        assert every_role()[NEWCOMER["id"], TEAM_B] == "viewer"
        assert len(look_up_file(world, "memberships")["byTeam"][TEAM_B]) == 3


@requires_nonroot
class TestWhenTheRecordsCannotBeReadEither:
    """The whole folder has the wrong owner, say, and the look-up file with
    it. "You are on no team" would be wrong for nearly everybody."""

    @pytest.fixture
    def shut(self, world):
        folder = world.root / "memberships"

        def close(restarted):
            for path in folder.iterdir():
                path.chmod(0)
            if restarted:
                restart_server()
        yield SimpleNamespace(
            folder=folder, close=close, open=lambda: [put_right(p) for p in folder.iterdir()])
        folder.chmod(0o755)

    @pytest.mark.parametrize("restarted", [False, True])
    def test_nobody_is_told_on_a_guess_that_they_are_on_no_team(self, client, world, shut, restarted):
        """The server remembers who has a membership that it cannot open, and
        tells the others the truth. Started again, it cannot tell anybody."""
        on_a, on_a_team = (COACH_A, VIEWER_A), (COACH_A, VIEWER_A, COACH_B)
        shut.close(restarted)

        for path, whose, otherwise in (
                ("/api/auth/teams", on_a_team, 200), ("/api/auth/me", on_a_team, 200),
                ("/api/auth/sync-check", on_a_team, 200), ("/api/teams", on_a_team, 200),
                ("/api/games", on_a_team, 200), ("/api/players", on_a_team, 200),
                ("/api/auth/me/delete-preview", on_a_team, 200),
                (f"/api/teams/{TEAM_A}", on_a, 403), (f"/api/games/{GAME_A}", on_a, 403)):
            for user in EVERYBODY:
                answer = ask(client, user, "GET", path)
                if user in whose or restarted:
                    assert answer.status_code == 503, (user["id"], path, answer.text)
                    assert answer.headers["Retry-After"] == "60"
                    assert "cannot read" in answer.json()["detail"]
                else:
                    assert answer.status_code == otherwise, (user["id"], path, answer.text)

    @pytest.mark.parametrize("restarted", [False, True])
    def test_all_is_as_before_once_the_files_are_put_right(self, client, world, shut, restarted):
        def on_disk():
            return {name: held for name, held in tree(world.root).items()
                    if name != "memberships/_index.json"}
        before, stored = every_role(), on_disk()
        filed = look_up_file(world, "memberships")
        shut.close(restarted)

        assert sync(client, COACH_A, GAME_A, TEAM_A).status_code == 503
        if restarted:  # Nothing is stored that would need a coach, or be a second membership
            assert ask(client, NEWCOMER, "POST", "/api/teams", json={
                "name": "Team C", "playerIds": [], "lines": []}).status_code == 503
            assert ask(client, NEWCOMER, "POST",
                       f"/api/invites/{world.i['a']['code']}/redeem").status_code == 503

        shut.open()
        assert every_role() == before
        assert on_disk() == stored
        assert look_up_file(world, "memberships") == filed

    def test_somebody_else_can_join_meanwhile(self, client, world, shut):
        before = every_role()
        shut.close(restarted=False)

        joined = ask(client, NEWCOMER, "POST", f"/api/invites/{world.i['a']['code']}/redeem")

        assert joined.status_code == 200
        shut.open()
        assert every_role() == {**before, (NEWCOMER["id"], TEAM_A): "viewer"}

    def test_a_few_that_can_be_opened_do_not_speak_for_the_others(self, client, world, shut):
        """...as long as there are fewer of them. Then it is more likely that
        those that cannot be opened are nobody's who asks."""
        before = every_role()
        shut.close(restarted=True)
        for name, others, taken_off in (("coach_a", CANNOT_TELL, 503), ("coach_b", None, 404)):
            put_right(world.file(world.m[name]))
            readable = {(m["userId"], m["teamId"]) for m in (world.m["coach_a"], world.m[name])}

            assert every_role() == {
                key: role if key in readable else others for key, role in before.items()}
            assert take_off(client, COACH_A, VIEWER_A).status_code == taken_off

    def test_a_folder_that_cannot_be_listed_is_not_an_empty_one(self, client, world, shut, caplog):
        (shut.folder / "_index.json").unlink()
        shut.folder.chmod(0o300)

        for _ in range(2):
            assert ask(client, COACH_A, "GET", "/api/auth/teams").status_code == 503

        [said] = said_in_the_log(caplog)
        assert "cannot be listed" in said

    @pytest.mark.parametrize("mode", [0, 0o600])
    def test_the_log_says_it_once_for_each_time_that_a_folder_is_shut(
            self, client, world, shut, mode, caplog):
        """Whatever did it can do it again: a script, say."""
        for _ in range(2):
            caplog.clear()
            shut.folder.chmod(mode)
            for _ in range(3):
                assert ask(client, COACH_A, "GET", "/api/auth/teams").status_code == 503
            said = said_in_the_log(caplog)
            assert said and len(said) == len(set(said)), said

            shut.folder.chmod(0o755)
            assert ask(client, COACH_A, "GET", "/api/auth/teams").status_code == 200

    def test_no_code_and_no_link_is_unknown_on_a_guess(self, client, world):
        """It is the invites and the share links that cannot be read here.
        "This link is dead" is final for whoever has opened it."""
        link = _link_to(GAME_A, TEAM_A, COACH_A)
        code, opened = world.i["a"]["code"], f"/api/share/{link['hash']}"
        for folder in ("invites", "shares"):
            for path in (world.root / folder).iterdir():
                path.chmod(0)
        restart_server()

        assert ask(client, None, "GET", opened).status_code == 503
        assert ask(client, NEWCOMER, "GET", f"/api/invites/{code}/info").status_code == 503
        assert ask(client, NEWCOMER, "POST", f"/api/invites/{code}/redeem").status_code == 503

        for record in (link, *world.i.values()):
            put_right(world.file(record))
        assert ask(client, None, "GET", opened).status_code == 200
        assert ask(client, NEWCOMER, "POST", f"/api/invites/{code}/redeem").status_code == 200

    def test_a_file_that_cannot_be_written_back_is_made_anew_for_every_request(
            self, client, world, shut, caplog):
        before = every_role()
        torn = shut.folder / "_index.json"
        torn.write_text("{ torn")
        shut.folder.chmod(0o500)

        assert every_role() == before
        assert every_role() == before

        assert torn.read_text() == "{ torn"
        [said] = said_in_the_log(caplog)
        assert "cannot be written" in said


# =============================================================================
# A damaged membership
# =============================================================================

class TestADamagedMembership:
    @every_damage
    @pytest.mark.parametrize("whose", ["coach_a", "viewer_a", "viewer_a_on_b", "coach_b"])
    @pytest.mark.parametrize("look_up", ["whole", "gone", "gone since the server was started"])
    def test_gives_nobody_more_and_the_others_what_they_had(self, world, whose, kind, look_up):
        """...and the person has it back as soon as somebody puts it right."""
        before = every_role()
        damaged = world.m[whose]
        file = world.file(damaged)
        good = file.read_bytes()

        DAMAGE[kind](file)
        if look_up != "whole":
            (world.root / "memberships" / "_index.json").unlink()
        if look_up == "gone since the server was started":
            restart_server()

        # If nothing says whose it is, it is nobody's.
        unclear = kind == UNREADABLE and look_up != "gone since the server was started"
        assert every_role() == {
            **before, (damaged["userId"], damaged["teamId"]): CANNOT_TELL if unclear else None}

        put_right(file)
        file.write_bytes(good)
        assert every_role() == before

    @requires_nonroot
    @pytest.mark.parametrize("how", ["read", "written"])
    def test_whose_it_is_the_server_knows_from_the_last_whole_look_up_file(self, world, how):
        """...whether it has read that since it was started or written it."""
        from storage import membership_storage
        restart_server()
        if how == "read":
            damaged = world.m["viewer_a"]
            every_role()
        else:
            damaged = membership_storage.create_membership(TEAM_A, NEWCOMER["id"], "viewer")

        for path in (world.file(damaged), world.root / "memberships" / "_index.json"):
            path.chmod(0)

        assert every_role()[damaged["userId"], TEAM_A] == CANNOT_TELL

    @pytest.mark.parametrize("odd", [
        {"role": None}, {"role": "owner"}, {"role": ["coach"]}, {"role": {"coach": True}},
        {"teamId": None}, {"teamId": 7}, {"teamId": ""}, {"userId": None}, {"userId": [COACH_A["id"]]}])
    def test_that_lacks_something_or_holds_something_odd_gives_nothing(self, client, world, odd):
        """Reading a team takes a role, and any role would do."""
        file = world.file(world.m["coach_a"])
        record = dict(world.m["coach_a"], **odd)
        file.write_text(json.dumps({name: value for name, value in record.items() if value is not None}))

        assert every_role()[COACH_A["id"], TEAM_A] is None
        for path in (f"/api/teams/{TEAM_A}", f"/api/games/{GAME_A}", f"/api/teams/{TEAM_A}/members"):
            assert ask(client, COACH_A, "GET", path).status_code == 403, path
        assert ask(client, COACH_A, "GET", "/api/auth/teams").json()["teams"] == []

    @every_damage
    def test_its_entries_stay_when_the_look_up_file_is_cleaned_up(self, world, kind):
        """They are all that says whose it is."""
        from storage import membership_storage
        DAMAGE[kind](world.file(world.m["viewer_a"]))
        before = look_up_file(world, "memberships")

        assert membership_storage.remove_team_from_membership_index(TEAM_A) == 0
        assert membership_storage.remove_user_from_membership_index(VIEWER_A["id"]) == 0

        assert look_up_file(world, "memberships") == before

    @every_damage
    def test_the_person_gets_the_list_of_their_other_teams(self, client, world, kind):
        DAMAGE[kind](world.file(world.m["viewer_a"]))

        answer = ask(client, VIEWER_A, "GET", "/api/auth/teams")

        assert answer.status_code == 200
        assert [entry["team"]["id"] for entry in answer.json()["teams"]] == [TEAM_B]
        for path in ("/api/auth/me", "/api/auth/sync-check", "/api/teams", "/api/games", "/api/players"):
            assert ask(client, VIEWER_A, "GET", path).status_code == 200, path

    @requires_nonroot
    def test_the_list_is_not_empty_on_a_guess_if_the_other_team_is_gone(self, client, world):
        """Its record was deleted by hand, and the membership is still there."""
        from storage import team_storage
        world.file(world.m["viewer_a"]).chmod(0)
        team_storage.delete_team(TEAM_B)

        assert ask(client, VIEWER_A, "GET", "/api/auth/teams").status_code == 503

    @every_damage
    def test_a_person_with_no_other_team_is_not_told_that_they_have_none(self, client, world, kind):
        """...while theirs may come back: on "no teams" the app says so, and
        on an error it shows the teams it has saved. So with all that is
        listed by way of the teams."""
        file = world.file(world.m["coach_a"])
        DAMAGE[kind](file)

        for path in ("/api/auth/teams", "/api/auth/me", "/api/auth/sync-check",
                     "/api/teams", "/api/games", "/api/players"):
            answer = ask(client, COACH_A, "GET", path)
            assert answer.status_code == (503 if kind == UNREADABLE else 200), path

        if kind != UNREADABLE:
            assert ask(client, COACH_A, "GET", "/api/auth/teams").json()["teams"] == []
            return
        put_right(file)
        [entry] = ask(client, COACH_A, "GET", "/api/auth/teams").json()["teams"]
        assert (entry["team"]["id"], entry["role"]) == (TEAM_A, "coach")

    @every_damage
    def test_the_teams_list_of_members_leaves_it_out_and_the_log_names_it(
            self, client, world, kind, caplog):
        DAMAGE[kind](world.file(world.m["viewer_a"]))

        for _ in range(2):
            answer = ask(client, COACH_A, "GET", f"/api/teams/{TEAM_A}/members")
            assert answer.status_code == 200
            assert [m["userId"] for m in answer.json()["members"]] == [COACH_A["id"]]

        [said] = said_in_the_log(caplog)
        assert world.m["viewer_a"]["id"] in said
        assert "Team-A" not in said and VIEWER_A["id"] not in said

    def test_the_log_names_it_again_if_it_is_damaged_again(self, world, caplog):
        """Whoever put it right looks whether the log still says so."""
        file = world.file(world.m["viewer_a"])
        good = file.read_bytes()
        for times, kind in enumerate(("is torn", "is no object"), start=1):
            DAMAGE[kind](file)
            every_role()
            every_role()
            assert len([said for said in said_in_the_log(caplog) if file.stem in said]) == times
            file.write_bytes(good)
            every_role()

    @every_damage
    @pytest.mark.parametrize("on_another_team", [False, True])
    def test_nothing_of_the_team_is_open_to_the_person(self, client, world, kind, on_another_team):
        """What the server cannot tell is 503, which the app takes for a
        reason to wait. A 403 it takes for a no: it sets the change aside
        after five tries, and never sends it again."""
        from storage import membership_storage
        if on_another_team:
            membership_storage.create_membership(TEAM_B, COACH_A["id"], "viewer")
        DAMAGE[kind](world.file(world.m["coach_a"]))
        stored = {name: held for name, held in tree(world.root).items()
                  if not name.startswith("memberships/")} if kind != UNREADABLE else None
        team = {"name": "Team A", "playerIds": [ALICE], "lines": []}

        for method, path, body in (
                ("GET", f"/api/teams/{TEAM_A}", None),
                ("GET", f"/api/teams/{TEAM_A}/members", None),
                ("GET", f"/api/teams/{TEAM_A}/invites", None),
                ("GET", f"/api/games/{GAME_A}", None),
                ("GET", f"/api/players/{ALICE}", None),
                ("PUT", f"/api/teams/{TEAM_A}", team),
                ("POST", "/api/teams", dict(team, id=TEAM_A)),
                ("POST", f"/api/games/{GAME_A}/sync", game_document(GAME_A, TEAM_A, "Team A")),
                ("POST", "/api/events", {"name": "Fall Cup", "teamId": TEAM_A}),
                ("PUT", f"/api/players/{ALICE}", {"name": "Alice"}),
                ("POST", "/api/players", {"name": "Alice", "id": ALICE}),
                ("POST", "/api/players", {"name": "Bob", "teamId": TEAM_A}),
                ("POST", "/api/players", {"name": "Bob"}),
                ("POST", "/api/narration/token", {}),
                ("POST", f"/api/teams/{TEAM_A}/invites", {"role": "coach"}),
                ("DELETE", f"/api/invites/{world.i['a']['id']}", None),
                ("DELETE", f"/api/games/{GAME_A}", None),
                ("DELETE", f"/api/teams/{TEAM_A}", None),
                ("GET", f"/api/teams/{TEAM_A}/erase-preview", None),
                ("POST", f"/api/teams/{TEAM_A}/erase", None),
                ("GET", f"/api/players/{ALICE}/erase-preview", None),
                ("POST", f"/api/players/{ALICE}/erase", None)):
            answer = ask(client, COACH_A, method, path, **({"json": body} if body else {}))
            assert answer.status_code == (503 if kind == UNREADABLE else 403), (
                method, path, answer.status_code, answer.text)
        if stored is not None:
            assert {name: held for name, held in tree(world.root).items()
                    if not name.startswith("memberships/")} == stored

    @requires_nonroot
    def test_what_another_team_has_is_a_plain_no(self, client, world):
        """They were never on Team B, so there is nothing to wait for."""
        from storage import membership_storage, player_storage, team_storage
        player_storage.save_player({"name": "Bob"}, BOB)
        team_storage.save_team({"name": "Team B", "playerIds": [BOB], "lines": []}, TEAM_B)
        membership_storage.create_membership(TEAM_C, COACH_A["id"], "coach")
        DAMAGE[UNREADABLE](world.file(world.m["coach_a"]))

        for method, path, body in (
                ("GET", f"/api/teams/{TEAM_B}", None),
                ("GET", f"/api/players/{BOB}", None),
                ("PUT", f"/api/players/{BOB}", {"name": "Bob"}),
                ("POST", "/api/players", {"name": "Dana", "teamId": TEAM_B})):
            answer = ask(client, COACH_A, method, path, **({"json": body} if body else {}))
            assert answer.status_code == 403, (method, path, answer.text)

    @requires_nonroot
    def test_a_change_waits_and_is_taken_once_the_file_is_put_right(self, client, world):
        from storage import game_storage, membership_storage
        membership_storage.create_membership(TEAM_B, COACH_A["id"], "coach")
        file = world.file(world.m["coach_a"])
        DAMAGE[UNREADABLE](file)
        new_game = "2026-10-06_Team-A_vs_Team-F_1791000000006"

        waits = sync(client, COACH_A, new_game, TEAM_A)
        assert (waits.status_code, waits.headers["Retry-After"]) == (503, "60")
        assert not game_storage.game_exists(new_game)
        assert sync(client, COACH_A, GAME_B, TEAM_B).status_code == 200  # Their other team

        put_right(file)
        assert sync(client, COACH_A, new_game, TEAM_A).status_code == 200
        assert game_storage.game_exists(new_game)

    @every_damage
    def test_the_person_can_be_let_in_again_unless_it_may_come_back(self, client, world, kind):
        from storage import invite_storage
        file, code = world.file(world.m["coach_a"]), world.i["a"]["code"]
        DAMAGE[kind](file)

        joined = ask(client, COACH_A, "POST", f"/api/invites/{code}/redeem")

        if kind != UNREADABLE:
            assert joined.status_code == 200
            assert every_role()[COACH_A["id"], TEAM_A] == "viewer"
            return
        assert joined.status_code == 503
        assert invite_storage.get_invite_by_code(code)["uses"] == 0
        put_right(file)
        assert ask(client, COACH_A, "POST", f"/api/invites/{code}/redeem").status_code == 409
        assert every_role()[COACH_A["id"], TEAM_A] == "coach"

    @every_damage
    def test_the_erase_of_its_team_takes_it_along(self, client, world, kind):
        file = world.file(world.m["viewer_a"])
        DAMAGE[kind](file)

        previewed = ask(client, COACH_A, "GET", f"/api/teams/{TEAM_A}/erase-preview")
        erased = ask(client, COACH_A, "POST", f"/api/teams/{TEAM_A}/erase")

        assert (previewed.status_code, erased.status_code) == (200, 200), erased.text
        assert previewed.json()["willErase"]["memberships"] == 2
        assert erased.json()["erased"]["memberships"] == 2
        assert not any("damaged" in warning for warning in previewed.json()["warnings"])
        assert not file.exists()
        assert look_up_file(world, "memberships") == {
            "byTeam": {TEAM_B: sorted(world.m[name]["id"] for name in ("viewer_a_on_b", "coach_b"))},
            "byUser": {VIEWER_A["id"]: [world.m["viewer_a_on_b"]["id"]],
                       COACH_B["id"]: [world.m["coach_b"]["id"]]}}

    @every_damage
    def test_the_plain_delete_of_its_team_takes_it_along(self, client, world, kind):
        from storage import membership_storage, team_storage
        team_storage.save_team({"name": "Team C", "playerIds": [], "lines": []}, TEAM_C)
        membership_storage.create_membership(TEAM_C, COACH_B["id"], "coach")
        file = world.file(membership_storage.create_membership(TEAM_C, VIEWER_A["id"], "viewer"))
        DAMAGE[kind](file)

        assert ask(client, COACH_B, "DELETE", f"/api/teams/{TEAM_C}").status_code == 200

        assert not file.exists()
        assert TEAM_C not in look_up_file(world, "memberships")["byTeam"]

    @requires_nonroot
    def test_an_erase_waits_while_it_is_unclear_whose_the_teams_are(self, client, world):
        """A coach of Team A and of Team B erases a player who is on both. An
        erase does not touch the documents of teams that its caller does not
        coach, and here it cannot be told that they coach Team A."""
        from storage import membership_storage, team_storage
        membership_storage.create_membership(TEAM_B, COACH_A["id"], "coach")
        team_storage.save_team({"name": "Team B", "playerIds": [ALICE], "lines": []}, TEAM_B)
        file = world.file(world.m["coach_a"])
        DAMAGE[UNREADABLE](file)

        for path in (f"/api/players/{ALICE}/erase", f"/api/teams/{TEAM_B}/erase"):
            assert ask(client, COACH_A, "POST", path).status_code == 503, path
        assert team_storage.get_team(TEAM_B)["playerIds"] == [ALICE]

        put_right(file)
        assert ask(client, COACH_A, "POST", f"/api/players/{ALICE}/erase").status_code == 200
        for team in (TEAM_A, TEAM_B):
            assert ALICE not in team_storage.get_team(team)["playerIds"]

    @each({kind: do for kind, do in DAMAGE.items() if kind != "is another's"})
    def test_another_teams_is_left_by_an_erase(self, client, world, kind):
        file = world.file(world.m["viewer_a_on_b"])
        DAMAGE[kind](file)
        before = look_up_file(world, "memberships")["byTeam"][TEAM_B]

        erased = ask(client, COACH_A, "POST", f"/api/teams/{TEAM_A}/erase")

        assert erased.status_code == 200
        assert not any("damaged" in warning for warning in erased.json()["warnings"])
        assert file.exists()
        assert look_up_file(world, "memberships")["byTeam"] == {TEAM_B: before}

    @pytest.mark.parametrize("team, coach", [(TEAM_A, COACH_A), (TEAM_B, COACH_B)])
    @pytest.mark.parametrize("folder", ["memberships", "invites"])
    def test_one_that_has_become_a_copy_goes_with_the_team_it_names_and_with_its_own(
            self, client, world, team, coach, folder):
        """Team B's file names Team A. Neither erase may leave it."""
        file = world.file({"memberships": world.m["viewer_a_on_b"], "invites": world.i["b"]}[folder])
        anothers(file)
        assert TEAM_A in file.read_text()

        erased = ask(client, coach, "POST", f"/api/teams/{team}/erase")

        assert erased.status_code == 200, erased.text
        assert not file.exists()
        assert files_naming(world.root / folder, team) == []

    @every_damage
    def test_the_id_of_a_team_that_is_gone_is_not_free_while_one_is_left(self, client, world, kind):
        """Put right, it would let its user into whatever team has the ID."""
        from storage import membership_storage
        file = world.file(membership_storage.create_membership(TEAM_C, VIEWER_A["id"], "viewer"))
        DAMAGE[kind](file)

        answer = ask(client, NEWCOMER, "POST", "/api/teams", json={
            "id": TEAM_C, "name": "Team C", "playerIds": [], "lines": []})

        assert answer.status_code == 409

    @requires_nonroot
    @pytest.mark.parametrize("on_another_team", [False, True])
    def test_a_team_is_not_made_when_its_coach_cannot_be(self, client, world, on_another_team):
        """An administrator may take any ID. The team would be stored, and
        the membership of it then refused."""
        from storage import membership_storage, team_storage, user_storage
        user_storage.set_admin(NEWCOMER["id"], True)
        if on_another_team:
            membership_storage.create_membership(TEAM_B, NEWCOMER["id"], "viewer")
        DAMAGE[UNREADABLE](world.file(
            membership_storage.create_membership(TEAM_C, NEWCOMER["id"], "coach")))

        answer = ask(client, NEWCOMER, "POST", "/api/teams", json={
            "id": TEAM_C, "name": "Team C", "playerIds": [], "lines": []})

        assert answer.status_code == 503
        assert not team_storage.team_exists(TEAM_C)

    @requires_nonroot
    def test_a_roster_keeps_a_player_whose_creator_may_coach_it(self, client, world):
        """Somebody creates a player whose ID a team lists already. Teams that
        they do not coach lose the entry, and here it cannot be told."""
        from storage import membership_storage, player_storage, team_storage
        team_storage.save_team({"name": "Team A", "playerIds": [ALICE, BOB], "lines": []}, TEAM_A)
        membership_storage.create_membership(TEAM_B, COACH_A["id"], "coach")
        file = world.file(world.m["coach_a"])
        DAMAGE[UNREADABLE](file)

        def create():
            return ask(client, COACH_A, "POST", "/api/players", json={"id": BOB, "name": "Bob"})
        assert create().status_code == 503
        assert team_storage.get_team(TEAM_A)["playerIds"] == [ALICE, BOB]
        assert not player_storage.player_exists(BOB)

        put_right(file)
        assert create().status_code == 200
        assert team_storage.get_team(TEAM_A)["playerIds"] == [ALICE, BOB]

    @requires_nonroot
    def test_a_roster_is_not_cut_short_on_a_guess(self, client, world):
        """A coach of both teams puts a player of Team A on Team B's roster.
        Players that somebody may not edit are left off."""
        from storage import membership_storage, team_storage
        membership_storage.create_membership(TEAM_B, COACH_A["id"], "coach")
        file = world.file(world.m["coach_a"])
        DAMAGE[UNREADABLE](file)

        def save():
            return ask(client, COACH_A, "PUT", f"/api/teams/{TEAM_B}", json={
                "name": "Team B", "playerIds": [ALICE], "lines": []})
        assert save().status_code == 503
        assert team_storage.get_team(TEAM_B)["playerIds"] == []

        put_right(file)
        assert save().status_code == 200
        assert team_storage.get_team(TEAM_B)["playerIds"] == [ALICE]


def take_off(client, user, person, team=TEAM_A):
    return ask(client, user, "DELETE", f"/api/teams/{team}/members/{person['id']}")


class TestSomebodyWhoJoinedAgain:
    """Their membership was broken, so they were on no list, and somebody let
    them in once more. Then the first one is put right, from a backup, say."""

    @pytest.fixture
    def join_again(self, world):
        from storage import membership_storage

        def do(whose, role, put_right=True):
            first = world.m[whose]
            file = world.file(first)
            good = file.read_bytes()
            DAMAGE["is torn"](file)
            second = membership_storage.create_membership(first["teamId"], first["userId"], role)
            if put_right:
                file.write_bytes(good)
            return file, world.file(second)
        return do

    @pytest.mark.parametrize("whose, second, counts", [
        ("coach_a", "viewer", "coach"), ("viewer_a", "coach", "coach"),
        ("viewer_a", "statkeeper", "statkeeper"), ("viewer_a", "viewer", "viewer")])
    @pytest.mark.parametrize("rebuilt", [False, True])
    def test_is_on_the_team_once_and_everywhere_with_the_same_role(
            self, client, world, join_again, whose, second, counts, rebuilt):
        """Both were given to them, so the stronger one counts."""
        from storage import membership_storage
        join_again(whose, second)
        if rebuilt:
            membership_storage.rebuild_membership_index()
        [person] = [user for user in EVERYBODY if user["id"] == world.m[whose]["userId"]]

        assert every_role()[person["id"], TEAM_A] == counts
        members = ask(client, VIEWER_A, "GET", f"/api/teams/{TEAM_A}/members").json()["members"]
        assert [m["role"] for m in members if m["userId"] == person["id"]] == [counts]
        teams = ask(client, person, "GET", "/api/auth/teams").json()["teams"]
        assert [entry["role"] for entry in teams if entry["team"]["id"] == TEAM_A] == [counts]
        assert ask(client, person, "GET", f"/api/teams/{TEAM_A}/invites").status_code == (
            200 if counts == "coach" else 403)

    def test_is_still_the_only_coach_the_team_has(self, client, world, join_again):
        from storage import membership_storage
        files = join_again("coach_a", "coach")

        assert take_off(client, COACH_A, COACH_A).status_code == 400
        assert every_role()[COACH_A["id"], TEAM_A] == "coach"

        membership_storage.create_membership(TEAM_A, COACH_B["id"], "coach")
        assert take_off(client, COACH_A, COACH_A).status_code == 200
        assert not any(file.exists() for file in files)
        assert every_role()[COACH_A["id"], TEAM_A] is None

    @pytest.mark.parametrize("put_right", [False, True])
    def test_is_taken_off_the_team_for_good(self, client, world, join_again, put_right):
        """The first membership would let them in again."""
        files = join_again("viewer_a", "viewer", put_right)

        assert take_off(client, COACH_A, VIEWER_A).status_code == 200

        assert not any(file.exists() for file in files)
        assert every_role()[VIEWER_A["id"], TEAM_A] is None
        assert every_role()[VIEWER_A["id"], TEAM_B] == "viewer"


class TestTakingSomebodyOffATeam:
    @every_damage
    def test_works_also_if_their_membership_is_damaged(self, client, world, kind):
        """They are on no list then. Put right, it would let them in again."""
        file, before = world.file(world.m["viewer_a"]), every_role()
        DAMAGE[kind](file)

        assert take_off(client, COACH_A, VIEWER_A).status_code == 200

        assert not file.exists()
        assert every_role() == {**before, (VIEWER_A["id"], TEAM_A): None}
        assert take_off(client, COACH_A, VIEWER_A).status_code == 404

    @every_damage
    def test_is_refused_if_it_may_be_the_last_coach(self, client, world, kind):
        from storage import membership_storage, user_storage
        user_storage.set_admin(NEWCOMER["id"], True)
        file = world.file(world.m["coach_a"])
        DAMAGE[kind](file)

        assert take_off(client, NEWCOMER, COACH_A).status_code == 400
        assert file.exists()

        membership_storage.create_membership(TEAM_A, COACH_B["id"], "coach")
        assert take_off(client, NEWCOMER, COACH_A).status_code == 200
        assert not file.exists()

    @pytest.mark.parametrize("lacks", ["nothing", "id", "role"])
    def test_finds_a_membership_that_the_look_up_file_lacks(self, client, world, lacks):
        """It gives them nothing, until the file is made anew. A damaged one
        goes as well if it still says whose it is."""
        look_up, file = world.root / "memberships" / "_index.json", world.file(world.m["viewer_a"])
        index, membership = json.loads(look_up.read_text()), json.loads(file.read_text())
        for bucket, key in (("byUser", VIEWER_A["id"]), ("byTeam", TEAM_A)):
            index[bucket][key].remove(file.stem)
        look_up.write_text(json.dumps(index))
        membership.pop(lacks, None)
        file.write_text(json.dumps(membership))

        assert take_off(client, COACH_A, VIEWER_A).status_code == 200

        assert not file.exists()
        assert every_role()[VIEWER_A["id"], TEAM_B] == "viewer"

    @pytest.mark.parametrize("known", ["nothing", "the team", "the person"])
    @every_damage
    def test_the_log_names_what_may_be_theirs_and_let_them_in_again(
            self, client, world, kind, known, caplog):
        """It is left, since it may as well be somebody else's. They had
        joined again, or nobody could have taken them off."""
        from storage import membership_storage
        file, look_up = world.file(world.m["viewer_a"]), world.root / "memberships" / "_index.json"
        of_team_b = world.file(world.m["viewer_a_on_b"])
        index = json.loads(look_up.read_text())
        DAMAGE[kind](file)
        DAMAGE[kind](of_team_b)  # Which is known, and is not named
        for name, says in (("byTeam", "the team"), ("byUser", "the person")):
            if known != says:
                for key, ids in list(index[name].items()):
                    index[name][key] = [i for i in ids if i != file.stem] or ["mem_000000000000"]
        look_up.write_text(json.dumps(dict(index, damaged=[file.stem])))
        restart_server()
        membership_storage.create_membership(TEAM_A, VIEWER_A["id"], "viewer")
        caplog.clear()

        assert take_off(client, COACH_A, VIEWER_A).status_code == 200

        assert file.exists()
        [said] = [record.getMessage() for record in caplog.records if file.stem in record.getMessage()]
        assert of_team_b.stem not in said and TEAM_A not in said and VIEWER_A["id"] not in said

    @pytest.mark.parametrize("damage", ["is torn", "is a copy of theirs"])
    def test_one_that_is_somebody_elses_is_left_and_the_log_does_not_name_it(self, world, damage, caplog):
        """...or theirs on another team."""
        from storage import membership_storage
        theirs = world.file(world.m["viewer_a"]).read_bytes()
        others = [world.file(world.m[whose]) for whose in ("coach_b", "viewer_a_on_b", "coach_a")]
        for file in others:
            file.write_bytes(theirs[:40] if damage == "is torn" else theirs)
        every_role()
        caplog.clear()

        assert membership_storage.remove_member(VIEWER_A["id"], TEAM_A) == 1

        assert all(file.exists() for file in others)
        assert "mem_" not in caplog.text

    def test_opens_no_membership_of_another_team(self, client, world, monkeypatch):
        """Everybody else waits for as long as it takes."""
        from storage import json_index
        read, opened = json_index.read_record, []

        def read_and_note(path):
            opened.append(path)
            return read(path)
        monkeypatch.setattr(json_index, "read_record", read_and_note)

        assert take_off(client, COACH_A, VIEWER_A).status_code == 200

        assert world.file(world.m["viewer_a"]) in opened
        assert world.file(world.m["coach_b"]) not in opened


# =============================================================================
# A damaged invite
# =============================================================================

def test_a_look_up_file_that_says_more_than_the_invites_lets_nobody_in(client, world):
    """The file is whole, and wrong: a code leads to an invite that has
    another one, and Team A's list has an invite of Team B's. The code of
    that one is all that its coach would need to join Team B."""
    look_up = world.root / "invites" / "_index.json"
    index = json.loads(look_up.read_text())
    index["byCode"]["AAAAAAAA"] = world.i["a_coach"]["id"]
    index["byTeam"][TEAM_A].append(world.i["b"]["id"])
    look_up.write_text(json.dumps(index))

    assert ask(client, NEWCOMER, "GET", "/api/invites/AAAAAAAA/info").status_code == 404
    assert ask(client, NEWCOMER, "POST", "/api/invites/AAAAAAAA/redeem").status_code == 404
    assert every_role()[NEWCOMER["id"], TEAM_A] is None
    listed = ask(client, COACH_A, "GET", f"/api/teams/{TEAM_A}/invites").json()["invites"]
    assert {invite["teamId"] for invite in listed} == {TEAM_A}


class TestADamagedInvite:
    @every_damage
    def test_stops_nobodys_account_deletion(self, client, world, kind):
        DAMAGE[kind](world.file(world.i["a"]))

        for user in (VIEWER_A, NEWCOMER):
            answer = ask(client, user, "GET", "/api/auth/me/delete-preview")
            assert (answer.status_code, answer.json().get("canDelete")) == (200, True)
        assert ask(client, COACH_B, "GET", "/api/auth/me/delete-preview").status_code == 200

    @every_damage
    def test_the_teams_list_of_invites_leaves_it_out_and_the_log_names_it(
            self, client, world, kind, caplog):
        """By its ID. Its code is all that anybody needs to join."""
        DAMAGE[kind](world.file(world.i["a"]))

        for _ in range(2):
            answer = ask(client, COACH_A, "GET", f"/api/teams/{TEAM_A}/invites")
            assert answer.status_code == 200
            assert [invite["id"] for invite in answer.json()["invites"]] == [world.i["a_coach"]["id"]]
        assert ask(client, COACH_A, "POST", f"/api/teams/{TEAM_A}/invites",
                   json={"role": "viewer"}).status_code == 200

        [said] = said_in_the_log(caplog)
        assert world.i["a"]["id"] in said
        for secret in (world.i["a"]["code"], "Team-A"):
            assert secret not in caplog.text

    @every_damage
    def test_its_code_is_not_given_to_another(self, world, monkeypatch, kind):
        """Once it is put right, two would have it."""
        from storage import invite_storage
        DAMAGE[kind](world.file(world.i["a"]))
        codes = iter([world.i["a"]["code"], world.i["b"]["code"], "ZZZZZZZZ"])
        monkeypatch.setattr(invite_storage, "generate_invite_code", lambda: next(codes))

        assert invite_storage.create_invite(TEAM_B, "viewer", COACH_B["id"])["code"] == "ZZZZZZZZ"

    @every_damage
    def test_lets_nobody_in(self, client, world, kind):
        DAMAGE[kind](world.file(world.i["a_coach"]))
        code = world.i["a_coach"]["code"]

        shown = ask(client, NEWCOMER, "GET", f"/api/invites/{code}/info")
        joined = ask(client, NEWCOMER, "POST", f"/api/invites/{code}/redeem")

        expected = 503 if kind == UNREADABLE else 404
        assert (shown.status_code, joined.status_code) == (expected, expected)
        assert every_role()[NEWCOMER["id"], TEAM_A] is None

    @pytest.mark.parametrize("lost", ["expiresAt", "maxUses", "uses"])
    def test_that_has_lost_its_end_or_its_limit_is_not_good_for_ever(self, client, world, lost):
        """No end and no limit are things an invite can say. One that says
        nothing about them is damaged."""
        file = world.file(world.i["a_coach"])
        record = json.loads(file.read_text())
        record.update(uses=1, expiresAt=(
            datetime.now(timezone.utc) - timedelta(days=1)).isoformat())
        if lost != "expiresAt":
            record["expiresAt"] = None
        del record[lost]
        file.write_text(json.dumps(record))

        joined = ask(client, NEWCOMER, "POST", f"/api/invites/{world.i['a_coach']['code']}/redeem")

        assert joined.status_code == 404
        assert every_role()[NEWCOMER["id"], TEAM_A] is None

    @every_damage
    def test_the_erase_of_its_team_takes_it_along(self, client, world, kind):
        file = world.file(world.i["a"])
        DAMAGE[kind](file)

        previewed = ask(client, COACH_A, "GET", f"/api/teams/{TEAM_A}/erase-preview")
        erased = ask(client, COACH_A, "POST", f"/api/teams/{TEAM_A}/erase")

        assert (previewed.status_code, erased.status_code) == (200, 200), erased.text
        assert previewed.json()["willErase"]["invites"] == erased.json()["erased"]["invites"] == 2
        assert not file.exists()
        assert look_up_file(world, "invites") == {
            "byCode": {world.i["b"]["code"]: world.i["b"]["id"]},
            "byTeam": {TEAM_B: [world.i["b"]["id"]]}}


class TestADamagedShareLink:
    """What the lists of links and the deletes make of one is in
    test_share_links_after_delete.py."""

    @every_damage
    @pytest.mark.parametrize("look_up", ["whole", "gone"])
    def test_opens_nothing_and_the_log_does_not_have_its_hash(self, client, world, kind, look_up, caplog):
        """The hash is all that anybody needs to open the link."""
        link, other = (_link_to(GAME_A, TEAM_A, COACH_A) for _ in range(2))
        DAMAGE[kind](world.file(link))
        if look_up == "gone":
            (world.root / "shares" / "_index.json").unlink()

        expected = 503 if kind == UNREADABLE else 404
        for path in (f"/api/share/{link['hash']}", f"/api/share/{link['hash']}/poll",
                     f"/api/share/{link['hash']}/games/{GAME_A}"):
            assert ask(client, None, "GET", path).status_code == expected, path
        assert ask(client, COACH_A, "DELETE", f"/api/shares/{link['id']}").status_code == expected
        assert ask(client, None, "GET", f"/api/share/{other['hash']}").status_code == 200

        assert link["id"] in caplog.text
        assert link["hash"] not in "".join(said_in_the_log(caplog))
        assert not any(record.exc_info for record in caplog.records)

    def test_a_hash_that_only_the_look_up_file_knows_opens_nothing(self, client, world):
        """The file is whole, and wrong."""
        link = _link_to(GAME_A, TEAM_A, COACH_A)
        look_up = world.root / "shares" / "_index.json"
        index = json.loads(look_up.read_text())
        index["byHash"]["0" * 12] = link["id"]
        look_up.write_text(json.dumps(index))

        assert ask(client, None, "GET", f"/api/share/{'0' * 12}").status_code == 404
        assert ask(client, None, "GET", f"/api/share/{link['hash']}").status_code == 200

    @pytest.mark.parametrize("of", ["another game", "an event"])
    def test_a_list_has_no_link_to_something_else(self, client, world, of):
        """The file is whole, and wrong: it has links of Team B's under Team
        A's game and Team A's event. Whoever sees a link's hash can open it."""
        from storage import share_storage
        event = ask(client, COACH_A, "POST", "/api/events",
                    json={"name": "Fall Cup", "teamId": TEAM_A}).json()["event_id"]
        theirs = (_link_to(GAME_B, TEAM_B, COACH_B) if of == "another game" else
                  share_storage.create_event_share_link("Spring-Cup-0a1b", TEAM_B, COACH_B["id"]))
        own = {f"/api/games/{GAME_A}/shares": _link_to(GAME_A, TEAM_A, COACH_A),
               f"/api/events/{event}/shares": share_storage.create_event_share_link(
                   event, TEAM_A, COACH_A["id"])}
        look_up = world.root / "shares" / "_index.json"
        index = json.loads(look_up.read_text())
        for bucket, key in (("byGame", GAME_A), ("byEvent", event)):
            index[bucket][key].append(theirs["id"])
        look_up.write_text(json.dumps(index))

        for path, link in own.items():
            answer = ask(client, COACH_A, "GET", path)
            assert answer.status_code == 200, path
            assert [share["id"] for share in answer.json()["shares"]] == [link["id"]], path


@pytest.mark.parametrize("folder, record_id", [
    ("memberships", "mem_000000000000"), ("invites", "inv_000000000000")])
class TestADamagedRecordThatCouldBeAnybodys:
    """Neither its file nor the look-up file says whose it is."""

    def test_is_left_by_an_erase_and_the_coach_is_told(self, client, world, folder, record_id, caplog):
        file = world.root / folder / f"{record_id}.json"
        file.write_text("{ torn")

        previewed = ask(client, COACH_A, "GET", f"/api/teams/{TEAM_A}/erase-preview").json()
        erased = ask(client, COACH_A, "POST", f"/api/teams/{TEAM_A}/erase").json()

        assert file.exists()
        [warning] = [text for text in previewed["warnings"] if "damaged" in text]
        assert warning in erased["warnings"]
        assert warning.startswith("1 damaged invite(s) or membership(s) cannot be matched to a team")
        assert record_id not in warning and record_id in caplog.text

    def test_is_left_by_a_plain_delete_and_the_log_names_it(
            self, client, world, alone_on_team_c, folder, record_id, caplog):
        from storage import mail_storage
        mail_storage.delete_mail_directory(TEAM_C)
        file = world.root / folder / f"{record_id}.json"
        file.write_text("{ torn")

        assert ask(client, NEWCOMER, "DELETE", f"/api/teams/{TEAM_C}").status_code == 200

        assert file.exists()
        assert f"cannot be matched to a team: {record_id}" in caplog.text

    def test_is_left_by_an_account_deletion_and_the_person_is_told(
            self, client, world, folder, record_id):
        (world.root / folder / f"{record_id}.json").write_text("{ torn")

        previewed = ask(client, NEWCOMER, "GET", "/api/auth/me/delete-preview").json()

        assert previewed["canDelete"] is True
        [warning] = [text for text in previewed["warnings"] if "damaged" in text]
        assert warning.startswith("1 damaged invite or membership cannot be matched to an account")


# =============================================================================
# Damage that is somebody else's
# =============================================================================

def _link_to(game_id, team_id, coach):
    from storage import share_storage
    return share_storage.create_share_link(game_id, team_id, coach["id"])


def _lists_of(world, team_id, slug):
    """Give a team email lists. Returns the file of its directory."""
    from storage import mail_storage
    mail_storage.create_mail_directory(team_id, slug, "Lists")
    return world.root / "mail" / team_id / "directory.json"


@pytest.fixture
def alone_on_team_c(world):
    """The newcomer has a team of their own, with email lists. It goes with
    their account."""
    from storage import membership_storage, team_storage
    team_storage.save_team({"name": "Team C", "playerIds": [], "lines": []}, TEAM_C)
    membership_storage.create_membership(TEAM_C, NEWCOMER["id"], "coach")
    _lists_of(world, TEAM_C, "team-c")


# One record of Team B's, of each of the four kinds that have a look-up file.
OF_TEAM_B = {
    "membership": lambda world: world.file(world.m["coach_b"]),
    "invite": lambda world: world.file(world.i["b"]),
    "share link": lambda world: world.file(_link_to(GAME_B, TEAM_B, COACH_B)),
    "email directory": lambda world: _lists_of(world, TEAM_B, "team-b"),
}


@requires_nonroot
@pytest.mark.parametrize("restarted", [False, True])
class TestDamageThatIsSomebodyElses:
    """A record of Team B's cannot be opened, and neither can the look-up
    file that says it is Team B's. Everybody else goes on as before."""

    @pytest.fixture(params=OF_TEAM_B)
    def of_team_b(self, request, world, alone_on_team_c, restarted):
        """``kind`` says which record it is, ``file`` where. ``said`` is what
        the server says of Team B, and ``before`` what it said when nothing
        was damaged."""
        from storage import invite_storage, mail_storage, membership_storage, share_storage

        def said():
            return (membership_storage.get_team_memberships(TEAM_B),
                    membership_storage.get_user_team_role(COACH_B["id"], TEAM_B),
                    invite_storage.get_invite_by_code(world.i["b"]["code"]),
                    share_storage.list_game_shares(GAME_B),
                    mail_storage.get_mail_slug_for_team(TEAM_B))
        file, before = OF_TEAM_B[request.param](world), said()
        in_folder = file.parent.parent if request.param == "email directory" else file.parent
        for path in (file, next(in_folder.glob("_*.json"))):
            path.chmod(0)
        if restarted:
            restart_server()
        return SimpleNamespace(kind=request.param, file=file, said=said, before=before)

    def test_holds_nobody_up(self, client, world, of_team_b):
        new_game, team_d = "2026-10-06_Team-A_vs_Team-F_1791000000006", "Team-D-dddd"
        event = ask(client, COACH_A, "POST", "/api/events", json={"name": "Fall Cup", "teamId": TEAM_A})
        for user, method, path, body in (
                (NEWCOMER, "POST", "/api/teams", {"id": team_d, "name": "Team D", "playerIds": []}),
                (NEWCOMER, "DELETE", f"/api/teams/{team_d}", None),
                (NEWCOMER, "POST", "/api/teams", {"name": "Team E", "playerIds": []}),
                (COACH_A, "POST", f"/api/games/{new_game}/sync",
                 game_document(new_game, TEAM_A, "Team A")),
                (COACH_A, "DELETE", f"/api/games/{new_game}", None),
                (COACH_A, "DELETE", f"/api/events/{event.json()['event_id']}", None),
                (COACH_A, "GET", f"/api/teams/{TEAM_A}/erase-preview", None),
                (VIEWER_A, "GET", f"/api/teams/{TEAM_A}", None),
                (VIEWER_A, "GET", "/api/auth/me/delete-preview", None)):
            answer = ask(client, user, method, path, **({"json": body} if body else {}))
            assert answer.status_code == 200, (method, path, answer.status_code, answer.text)

    def test_leaves_no_erase_half_done(self, client, world, of_team_b):
        erased = ask(client, COACH_A, "POST", f"/api/teams/{TEAM_A}/erase")

        assert erased.status_code == 200, erased.text
        assert erased.json()["erased"]["games"] == 1
        for record in (world.m["coach_a"], world.m["viewer_a"], world.i["a"], world.i["a_coach"]):
            assert not world.file(record).exists()

    def test_leaves_no_account_deletion_half_done(
            self, client, world, sign_in_service, of_team_b, restarted):
        from storage import team_storage
        if of_team_b.kind == "membership" and restarted:
            # It could be of Team C, for all that anybody can tell.
            assert delete_account(client, NEWCOMER).status_code == 503
            assert sign_in_service == [] and team_storage.team_exists(TEAM_C)
            put_right(of_team_b.file)

        deleted = delete_account(client, NEWCOMER)

        assert deleted.status_code == 200, deleted.text
        assert sign_in_service == [NEWCOMER["id"]]
        assert not team_storage.team_exists(TEAM_C)
        assert not (world.root / "mail" / TEAM_C).exists()

    def test_can_be_put_right_and_nothing_is_lost(self, client, world, of_team_b):
        ask(client, COACH_A, "POST", f"/api/teams/{TEAM_A}/erase")

        put_right(of_team_b.file)

        assert of_team_b.said() == of_team_b.before


class TestADamagedEmailDirectory:
    """The file with a team's email lists and the people on them."""

    @pytest.fixture
    def lists_of_team_b(self, world, alone_on_team_c, kind):
        """Team B's file is damaged. (Another's is Team C's.)"""
        from storage import mail_storage
        file = _lists_of(world, TEAM_B, "team-b")
        for team_id, name in ((TEAM_B, "Mom Of B"), (TEAM_C, "Mom Of C")):
            mail_storage.add_mail_contact(team_id, {"kind": "manager", "name": name, "email": "mom@x.test"})
        if kind == "is another's":
            file.write_bytes((world.root / "mail" / TEAM_C / "directory.json").read_bytes())
        else:
            DAMAGE[kind](file)
        return file

    @every_damage
    def test_stops_nobody_else(self, client, sign_in_service, lists_of_team_b):
        """An account deletion and the erase of a player look through all the
        teams' files."""
        for method, path in (("GET", "erase-preview"), ("POST", "erase")):
            answer = ask(client, COACH_A, method, f"/api/players/{ALICE}/{path}")
            assert answer.status_code == 200, (path, answer.text)
            assert not any("could not be searched" in line for line in answer.json()["warnings"])
        assert ask(client, NEWCOMER, "GET", "/api/auth/me/delete-preview").status_code == 200
        assert delete_account(client, NEWCOMER).status_code == 200

    @each([kind for kind in DAMAGE if kind != "is another's"])
    def test_may_still_name_a_player_who_is_erased(self, client, world, kind):
        """The player's own team's. Whoever erases them is told."""
        from storage import mail_storage
        file = _lists_of(world, TEAM_A, "team-a")
        mail_storage.add_mail_contact(TEAM_A, {
            "kind": "guardian", "name": "Mom Of Alice", "playerIds": [ALICE], "email": "mom@x.test"})
        DAMAGE[kind](file)

        for method, path in (("GET", "erase-preview"), ("POST", "erase")):
            answer = ask(client, COACH_A, method, f"/api/players/{ALICE}/{path}")
            assert answer.status_code == 200, (path, answer.text)
            assert any("lists of 1 team(s) could not be searched" in line for line in answer.json()["warnings"])

    @every_damage
    def test_goes_with_its_team(self, client, world, lists_of_team_b):
        """How many people were on the lists, nobody can tell any more."""
        from storage import mail_storage
        team_c = (world.root / "mail" / TEAM_C / "directory.json").read_bytes()

        preview = ask(client, COACH_B, "GET", f"/api/teams/{TEAM_B}/erase-preview")
        erased = ask(client, COACH_B, "POST", f"/api/teams/{TEAM_B}/erase")

        assert (preview.status_code, erased.status_code) == (200, 200), (preview.text, erased.text)
        for answer in (preview.json(), erased.json()):
            assert any("email contacts cannot be counted" in line for line in answer["warnings"])
        assert not lists_of_team_b.parent.exists()
        assert mail_storage.list_mail_slugs() == {"team-c": TEAM_C}
        assert (world.root / "mail" / TEAM_C / "directory.json").read_bytes() == team_c

    @every_damage
    def test_shows_and_changes_nothing_of_another_teams(self, client, world, lists_of_team_b):
        team_c = (world.root / "mail" / TEAM_C / "directory.json").read_bytes()
        seen = ask(client, COACH_B, "GET", f"/api/teams/{TEAM_B}/mail")
        added = ask(client, COACH_B, "POST", f"/api/teams/{TEAM_B}/mail/contacts", json={
            "kind": "manager", "name": "Manager Of B", "email": "manager@x.test"})

        assert min(seen.status_code, added.status_code) >= 400
        assert "Mom Of C" not in seen.text + added.text
        assert (world.root / "mail" / TEAM_C / "directory.json").read_bytes() == team_c

    @requires_nonroot
    @pytest.mark.parametrize("mode", [0, 0o600])
    def test_in_a_folder_that_is_shut_stops_the_erase_before_anything_is_deleted(
            self, client, world, mode):
        """The folder could not be deleted with the rest."""
        folder = _lists_of(world, TEAM_B, "team-b").parent
        stored = tree(world.root)
        folder.chmod(mode)
        try:
            erased = ask(client, COACH_B, "POST", f"/api/teams/{TEAM_B}/erase")
        finally:
            folder.chmod(0o755)

        assert erased.status_code == 500
        assert tree(world.root) == stored


class TestAFileThatHoldsNobodyUp:
    """It lies among the memberships or the invites, and there is no record in
    it. Nobody has to wait for it."""

    @pytest.mark.parametrize("folder", ["memberships", "invites"])
    @pytest.mark.parametrize("name", [
        "index-2026-12", "._mem_0123456789ab", "mem_0123456789ab copy", "inv_0123456789ab-old"])
    @each({UNREADABLE: None, "is torn": None, "is a copy": None})
    def test_was_never_a_record(self, client, world, sign_in_service, alone_on_team_c,
                                folder, name, kind, caplog):
        """No record is ever given such a name."""
        def preview():
            return ask(client, NEWCOMER, "GET", "/api/auth/me/delete-preview").json()
        before = preview()
        stray = world.root / folder / f"{name}.json"
        stray.write_bytes((world.root / folder / "_index.json").read_bytes())
        if kind != "is a copy":
            DAMAGE[kind](stray)
        (world.root / folder / "_index.json").unlink()
        restart_server()

        assert preview() == before
        assert delete_account(client, NEWCOMER).status_code == 200

        assert stray.exists()
        assert "damaged" not in look_up_file(world, folder)
        assert name not in caplog.text

    def test_is_a_record_that_will_never_say_whose_it_is(
            self, client, world, sign_in_service, alone_on_team_c, caplog):
        """The log names it, and no team waits for it."""
        from storage import team_storage
        (world.root / "memberships" / "mem_000000000000.json").write_text("{ torn")

        assert delete_account(client, NEWCOMER).status_code == 200

        assert not team_storage.team_exists(TEAM_C)
        assert "mem_000000000000" in caplog.text

    def test_are_all_the_memberships_there_were(self, client, world):
        """Torn, every one of them, and nothing says any more whose they were:
        people can be let in again."""
        for path in (world.root / "memberships").iterdir():
            path.write_text("{ torn")
        restart_server()

        assert ask(client, COACH_A, "GET", "/api/auth/teams").json()["teams"] == []
        assert ask(client, COACH_A, "POST",
                   f"/api/invites/{world.i['a_coach']['code']}/redeem").status_code == 200
        assert every_role()[COACH_A["id"], TEAM_A] == "coach"


@requires_nonroot
@pytest.mark.parametrize("folder", ["memberships", "invites", "shares", "mail"])
def test_nothing_goes_while_a_folder_cannot_be_listed(
        client, world, alone_on_team_c, sign_in_service, folder):
    """An erase and an account deletion need all four look-up files. That one
    of them cannot be had is found out before anything is deleted."""
    _link_to(GAME_A, TEAM_A, COACH_A)
    where = world.root / folder
    next(where.glob("_*.json")).write_text("{ torn")
    stored = tree(world.root)
    where.chmod(0o300)
    try:
        answers = (ask(client, COACH_A, "POST", f"/api/teams/{TEAM_A}/erase"),
                   delete_account(client, NEWCOMER))
    finally:
        where.chmod(0o755)

    assert [answer.status_code for answer in answers] == [503, 503]
    assert sign_in_service == []
    assert tree(world.root) == stored


# =============================================================================
# Making a look-up file anew by hand
# =============================================================================

class TestARebuildWithADamagedRecord:
    """It passes over the record and keeps the entries, which may be all that
    says whose the record is."""

    @every_damage
    @pytest.mark.parametrize("folder", ["memberships", "invites", "shares"])
    def test_goes_on_past_it_and_keeps_its_entries(self, world, folder, kind, caplog):
        from storage import invite_storage, membership_storage, share_storage
        links = [share_storage.create_share_link(GAME_A, TEAM_A, COACH_A["id"]) for _ in range(2)]
        record, rebuild = {
            "memberships": (world.m["coach_a"], membership_storage.rebuild_membership_index),
            "invites": (world.i["a"], invite_storage.rebuild_invite_index),
            "shares": (links[0], share_storage.rebuild_share_index)}[folder]
        before = look_up_file(world, folder)
        DAMAGE[kind](world.file(record))

        rebuilt = rebuild()

        assert sorted_lists(rebuilt) == look_up_file(world, folder) == dict(
            before, damaged=[record["id"]])
        [said] = said_in_the_log(caplog)
        assert record["id"] in said

    def test_puts_one_down_that_nothing_places(self, world):
        from storage import membership_storage
        stray = world.root / "memberships" / "mem_000000000000.json"
        stray.write_text("{ torn")

        index = membership_storage.rebuild_membership_index()
        assert index["damaged"] == ["mem_000000000000"]
        assert every_role()[NEWCOMER["id"], TEAM_B] is None

        # Its file is put right: from now on it is a membership.
        stray.write_text(json.dumps(dict(
            world.m["viewer_a"], id="mem_000000000000", userId=NEWCOMER["id"], teamId=TEAM_B)))
        assert every_role()[NEWCOMER["id"], TEAM_B] == "viewer"
        assert "damaged" not in look_up_file(world, "memberships")

    @requires_nonroot
    @pytest.mark.parametrize("lost", ["byUser", "byTeam"])
    def test_files_one_in_full_that_was_filed_by_half(self, world, lost):
        """The look-up file had lost one of its two maps, and the record could
        not be opened when it was made anew."""
        file, look_up = world.file(world.m["viewer_a"]), world.root / "memberships" / "_index.json"
        before, filed = every_role(), look_up_file(world, "memberships")
        look_up.write_text(json.dumps({**json.loads(look_up.read_text()), lost: 7}))
        file.chmod(0)
        restart_server()

        every_role()
        kept = look_up_file(world, "memberships")
        assert {name: world.m["viewer_a"]["id"] in str(kept[name]) for name in filed} == {
            name: name != lost for name in filed}

        put_right(file)
        assert every_role() == before
        assert look_up_file(world, "memberships") == filed

    def test_no_longer_names_one_whose_file_is_gone(self, world):
        from storage import membership_storage
        stray = world.root / "memberships" / "mem_000000000000.json"
        stray.write_text("{ torn")
        membership_storage.rebuild_membership_index()
        stray.unlink()

        every_role()

        assert "damaged" not in look_up_file(world, "memberships")


# =============================================================================
# Making: the entries first, then the record
# =============================================================================

class TestMakingARecord:
    @pytest.fixture(params=["membership", "invite"])
    def making(self, request, world):
        from storage import invite_storage, membership_storage
        if request.param == "membership":
            return SimpleNamespace(
                storage=membership_storage, rebuild=membership_storage.rebuild_membership_index,
                make=lambda: membership_storage.create_membership(TEAM_B, NEWCOMER["id"], "coach"),
                counts=lambda: every_role()[NEWCOMER["id"], TEAM_B] is not None)
        return SimpleNamespace(
            storage=invite_storage, rebuild=invite_storage.rebuild_invite_index,
            make=lambda: invite_storage.create_invite(TEAM_B, "coach", COACH_B["id"]),
            counts=lambda: len(invite_storage.list_team_invites(TEAM_B)) > 1)

    def test_that_stops_in_between_leaves_nothing_that_counts(self, making, monkeypatch):
        """Whoever asked for it was told that it failed."""
        from storage import json_index

        def refuse(*args, **kwargs):
            raise OSError("no space left on the device")

        for target, name in ((making.storage._index, "save"), (json_index, "atomic_write_json")):
            with monkeypatch.context() as for_this_one:
                for_this_one.setattr(target, name, refuse)
                with pytest.raises(OSError):
                    making.make()
            assert not making.counts()
            making.rebuild()
            assert not making.counts()

        making.make()
        assert making.counts()

    def test_whose_record_cannot_be_written_can_be_tried_again(self, making, monkeypatch):
        """Its entries are there, and lead nowhere."""
        from storage import json_index
        write = json_index.atomic_write_json

        def refuse_a_record(path, record):
            if not path.name.startswith("_"):
                raise OSError("no space left on the device")
            write(path, record)
        with monkeypatch.context() as for_this_one:
            for_this_one.setattr(json_index, "atomic_write_json", refuse_a_record)
            with pytest.raises(OSError):
                making.make()
        assert not making.counts()

        making.make()
        assert making.counts()


class TestTwoAtOnce:
    """Whoever makes or changes a record holds the lock from reading it to
    writing it."""

    @staticmethod
    def beside_the_first_call(monkeypatch, module, name, work):
        """Start ``work`` once ``module.name`` is called: by then, whoever
        calls it has read what it goes by. Returns the thread, in a list."""
        original, started = getattr(module, name), []

        def call(*args, **kwargs):
            if not started:
                started.append(None)
                started[0] = beside(work)
            return original(*args, **kwargs)
        monkeypatch.setattr(module, name, call)
        return started

    def test_nobody_gets_two_memberships(self, world, monkeypatch):
        from storage import membership_storage
        refused = []

        def join():
            try:
                membership_storage.create_membership(TEAM_B, NEWCOMER["id"], "viewer")
            except ValueError as exc:
                refused.append(exc)
        beside_it = self.beside_the_first_call(
            monkeypatch, membership_storage, "_generate_membership_id", join)

        join()
        beside_it[0].join(timeout=30)

        assert len(refused) == 1
        held = [json.loads(p.read_text()) for p in (world.root / "memberships").glob("mem_*.json")]
        assert sum(membership["userId"] == NEWCOMER["id"] for membership in held) == 1

    def test_an_invite_for_one_lets_one_in(self, world, monkeypatch):
        from storage import invite_storage
        code, answers = world.i["a_coach"]["code"], []

        def redeem(user):
            answers.append(invite_storage.redeem_invite(code, user["id"])["success"])
        beside_it = self.beside_the_first_call(
            monkeypatch, invite_storage, "get_user_team_membership", lambda: redeem(COACH_B))

        redeem(NEWCOMER)
        beside_it[0].join(timeout=30)

        assert sorted(answers) == [False, True]
        assert [every_role()[user["id"], TEAM_A] for user in (NEWCOMER, COACH_B)] == ["coach", None]

    @pytest.mark.parametrize("change", ["an invite is revoked", "a role is changed"])
    def test_what_is_deleted_meanwhile_is_not_written_back(self, world, monkeypatch, change):
        from storage import invite_storage, membership_storage
        module, record, do, delete = {
            "an invite is revoked": (
                invite_storage, world.i["a"],
                lambda: invite_storage.revoke_invite(world.i["a"]["id"], COACH_A["id"]),
                lambda: invite_storage.delete_invite(world.i["a"]["id"])),
            "a role is changed": (
                membership_storage, world.m["viewer_a"],
                lambda: membership_storage.update_membership_role(world.m["viewer_a"]["id"], "coach"),
                lambda: membership_storage.delete_membership(world.m["viewer_a"]["id"]))}[change]
        beside_it = self.beside_the_first_call(monkeypatch, module, "atomic_write_json", delete)

        assert do()
        beside_it[0].join(timeout=30)

        assert not world.file(record).exists()

    def test_nobody_joins_with_an_invite_that_is_being_revoked(self, world, monkeypatch):
        """...and the invite still says who has joined with it."""
        from storage import invite_storage
        answers = []
        beside_it = self.beside_the_first_call(
            monkeypatch, invite_storage, "atomic_write_json",
            lambda: answers.append(invite_storage.redeem_invite(world.i["a"]["code"], NEWCOMER["id"])))

        invite_storage.revoke_invite(world.i["a"]["id"], COACH_A["id"])
        beside_it[0].join(timeout=30)

        assert answers[0]["reason"] == "revoked"
        assert every_role()[NEWCOMER["id"], TEAM_A] is None

    @requires_nonroot
    @pytest.mark.parametrize("on_another_team, method, path, body", [
        (None, "GET", "/api/auth/teams", None),
        *((role, *request) for role in (None, "viewer", "coach") for request in (
            ("GET", f"/api/teams/{TEAM_A}", None),
            ("DELETE", f"/api/teams/{TEAM_A}/members/{COACH_B['id']}", None),
            ("GET", f"/api/players/{ALICE}", None),
            ("PUT", f"/api/players/{ALICE}", {"name": "Alice"}),
            ("POST", "/api/players", {"name": "Bob", "id": BOB}),
            ("POST", "/api/players", {"name": "Bob", "id": BOB, "teamId": TEAM_A})))])
    def test_a_file_put_right_at_that_moment_is_no_reason_for_a_no(
            self, client, world, monkeypatch, on_another_team, method, path, body):
        """It cannot be opened when the coach's teams are looked up, and can
        be when the server looks why this one is not among them."""
        from storage import json_index, membership_storage, team_storage
        membership_storage.create_membership(TEAM_A, COACH_B["id"], "viewer")
        if on_another_team:
            membership_storage.create_membership(TEAM_B, COACH_A["id"], on_another_team)
        team_storage.save_team({"name": "Team A", "playerIds": [ALICE, BOB], "lines": []}, TEAM_A)
        file, look = world.file(world.m["coach_a"]), json_index.JsonIndex.is_unreadable
        file.chmod(0)

        def look_after_the_repair(*args):
            put_right(file)
            return look(*args)
        monkeypatch.setattr(json_index.JsonIndex, "is_unreadable", look_after_the_repair)

        answer = ask(client, COACH_A, method, path, json=body)

        assert answer.status_code == 200, answer.text
        assert team_storage.get_team(TEAM_A)["playerIds"] == [ALICE, BOB]
        if path == "/api/auth/teams":
            assert [team["role"] for team in answer.json()["teams"]] == ["coach"]

    @pytest.mark.parametrize("change", [
        "lists are set up", "their name is changed", "an event list is added", "its name is changed", "it is removed"])
    def test_an_address_name_is_not_lost_while_it_is_changed(self, world, monkeypatch, change):
        """The look-up file is made anew just then. It has to wait until the
        team's directory is stored, or it is made without the change."""
        from storage import mail_storage
        do, slugs, events = {
            "lists are set up": (
                lambda: mail_storage.create_mail_directory(TEAM_B, "team-b", "Team B"),
                {"team-a": TEAM_A, "team-b": TEAM_B}, ["team-a-cup"]),
            "their name is changed": (
                lambda: mail_storage.update_mail_settings(TEAM_A, slug="new"),
                {"new": TEAM_A}, ["new-cup"]),
            "an event list is added": (
                lambda: mail_storage.add_mail_event(TEAM_A, {"slug": "fall", "name": "Fall"}),
                {"team-a": TEAM_A}, ["team-a-cup", "team-a-fall"]),
            "its name is changed": (
                lambda: mail_storage.update_mail_event(TEAM_A, cup["id"], {"slug": "spring"}),
                {"team-a": TEAM_A}, ["team-a-spring"]),
            "it is removed": (
                lambda: mail_storage.remove_mail_event(TEAM_A, cup["id"]),
                {"team-a": TEAM_A}, [])}[change]
        _lists_of(world, TEAM_A, "team-a")
        cup = mail_storage.add_mail_event(TEAM_A, {"slug": "cup", "name": "Cup"})

        def make_anew():
            (world.root / "mail" / "_slugs.json").write_text("{ torn")
            mail_storage.list_mail_slugs()
        beside_it = self.beside_the_first_call(monkeypatch, mail_storage, "_save_directory", make_anew)

        do()
        beside_it[0].join(timeout=30)

        assert mail_storage.list_mail_slugs() == slugs
        assert sorted(mail_storage.list_mail_event_locals()) == events


def test_a_change_of_the_look_up_file_inside_another_is_refused(world):
    """The outer one would write back a copy without what the inner one did."""
    from storage import membership_storage
    before = every_role()

    with pytest.raises(RuntimeError), membership_storage._index.update():
        membership_storage.delete_membership(world.m["viewer_a"]["id"])

    assert every_role() == before
    assert membership_storage.delete_membership(world.m["viewer_a"]["id"])


# =============================================================================
# Deleting: the record first, then its entries, under one lock
# =============================================================================

class TestDeletingARecord:
    @pytest.fixture(params=["membership", "invite"])
    def deleting(self, request, world):
        from storage import invite_storage, membership_storage
        if request.param == "membership":
            record = world.m["viewer_a"]
            return SimpleNamespace(
                file=world.file(record), index=membership_storage._index,
                delete=lambda: membership_storage.delete_membership(record["id"]),
                counts=lambda: every_role()[VIEWER_A["id"], TEAM_A] is not None,
                rebuild=membership_storage.rebuild_membership_index)
        record = world.i["a"]
        return SimpleNamespace(
            file=world.file(record), index=invite_storage._index,
            delete=lambda: invite_storage.delete_invite(record["id"]),
            counts=lambda: invite_storage.get_invite_by_code(record["code"]) is not None,
            rebuild=invite_storage.rebuild_invite_index)

    def test_that_stops_in_between_leaves_nothing_a_rebuild_brings_back(self, deleting, monkeypatch):
        """Whichever of its two steps it stops at, the record is there and
        found, or it is gone for good."""
        def refuse(*args, **kwargs):
            raise OSError("no space left on the device")

        for target, name in ((deleting.index, "save"), (Path, "unlink")):
            if not deleting.file.exists():
                break
            with monkeypatch.context() as for_this_delete:
                for_this_delete.setattr(target, name, refuse)
                with pytest.raises(OSError):
                    deleting.delete()
            found = deleting.counts()
            assert found is deleting.file.exists()
            deleting.rebuild()
            assert deleting.counts() is found
        assert not deleting.file.exists()

    def test_is_done_before_anybody_else_changes_the_look_up_file(self, world, deleting, monkeypatch):
        """What is written back is the look-up file as it was read. One made
        in between would be missing from it, and would be on no list."""
        from storage import invite_storage, membership_storage
        save, made = deleting.index.save, []

        def save_beside_new_ones(index):
            if not made:
                made.append(None)
                made.append(beside(lambda: made.extend([
                    membership_storage.create_membership(TEAM_B, NEWCOMER["id"], "viewer"),
                    invite_storage.create_invite(TEAM_B, "viewer", COACH_B["id"])])))
            save(index)
        monkeypatch.setattr(deleting.index, "save", save_beside_new_ones)

        assert deleting.delete() is True
        made[1].join(timeout=30)

        assert every_role()[NEWCOMER["id"], TEAM_B] == "viewer"
        assert invite_storage.get_invite_by_code(made[3]["code"]) is not None
        assert deleting.counts() is False

    def test_all_of_a_teams_go_in_one_step(self, world, monkeypatch):
        """A step writes a look-up file to disk, and everybody waits for it."""
        from storage import erasure, invite_storage, membership_storage
        saved = []
        for storage in (invite_storage, membership_storage):
            def save_and_count(index, storage=storage, save=storage._index.save):
                saved.append(storage)
                save(index)
            monkeypatch.setattr(storage._index, "save", save_and_count)

        erasure.erase_team(TEAM_A)

        assert saved == [invite_storage, membership_storage]

    @pytest.mark.parametrize("how", ["erase_team", "delete_team_and_members"])
    def test_entries_with_no_invite_behind_them_go_with_the_team(self, world, how):
        """An earlier delete stopped in between, and they name the team."""
        from storage import erasure
        world.file(world.i["a"]).unlink()

        getattr(erasure, how)(TEAM_A)

        assert list(look_up_file(world, "invites")["byTeam"]) == [TEAM_B]
        assert world.i["a"]["code"] not in look_up_file(world, "invites")["byCode"]


# =============================================================================
# Account deletion
# =============================================================================

class TestTakingAnAccountsIdOutOfARecord:
    """What is left of a deleted account in other people's records is read,
    changed and written back."""

    @pytest.mark.parametrize("which", ["invite", "membership", "player"])
    def test_does_not_bring_back_one_that_is_deleted_meanwhile(self, world, monkeypatch, which):
        import account_deletion
        from storage import invite_storage, membership_storage, player_storage
        file, delete = {
            "invite": (world.file(world.i["a"]),
                       lambda: invite_storage.delete_invite(world.i["a"]["id"])),
            "membership": (world.file(world.m["viewer_a"]),
                           lambda: membership_storage.delete_membership(world.m["viewer_a"]["id"])),
            "player": (world.root / "players" / f"{ALICE}.json",
                       lambda: player_storage.delete_player(ALICE))}[which]
        field = "invitedBy" if which == "membership" else "createdBy"
        file.write_text(json.dumps(dict(json.loads(file.read_text()), **{field: COACH_A["id"]})))
        write, deleting = account_deletion.atomic_write_json, []

        def write_beside_a_delete(path, record):
            if path == file:
                deleting.append(beside(delete))
            write(path, record)
        monkeypatch.setattr(account_deletion, "atomic_write_json", write_beside_a_delete)

        account_deletion._scrub_user_references(COACH_A["id"], "deleted-user-00000000", dry_run=False)
        deleting[0].join(timeout=30)

        assert not deleting[0].is_alive()
        assert not file.exists()

    @pytest.mark.parametrize("odd", [{"usedBy": 7}, {"teamId": [TEAM_A]}, {"usedBy": [7, None]}])
    def test_copes_with_one_that_holds_odd_things(self, client, world, sign_in_service, odd):
        """It would stop the deletion when the sign-in is already gone."""
        file = world.file(world.i["b"])
        file.write_text(json.dumps(dict(json.loads(file.read_text()), **odd)))
        from storage import membership_storage, team_storage
        team_storage.save_team({"name": "Team C", "playerIds": [], "lines": []}, TEAM_C)
        membership_storage.create_membership(TEAM_C, NEWCOMER["id"], "coach")

        assert ask(client, NEWCOMER, "GET", "/api/auth/me/delete-preview").status_code == 200
        assert delete_account(client, NEWCOMER).status_code == 200
        assert not team_storage.team_exists(TEAM_C)


class TestAnAccountDeletionAndADamagedMembership:
    """An erase cannot be taken back, so no team goes on a guess."""

    @every_damage
    def test_a_team_is_nobodys_alone_while_it_has_one(self, client, world, sign_in_service, kind):
        """Without the viewer, Team A would go with its coach's account."""
        DAMAGE[kind](world.file(world.m["viewer_a"]))

        previewed = ask(client, COACH_A, "GET", "/api/auth/me/delete-preview").json()
        refused = delete_account(client, COACH_A)

        assert previewed["canDelete"] is False and previewed["teamsToErase"] == []
        [blocker] = previewed["blockers"]
        assert "1 other member." in blocker and "cannot be read" in blocker
        assert (refused.status_code, refused.json()["detail"]["reason"]) == (409, "team_handover_required")
        assert sign_in_service == []

    @every_damage
    def test_the_accounts_own_goes_if_the_team_has_another_coach(
            self, client, world, sign_in_service, kind):
        from storage import membership_storage, team_storage
        membership_storage.create_membership(TEAM_A, COACH_B["id"], "coach")
        file = world.file(world.m["coach_a"])
        DAMAGE[kind](file)

        previewed = ask(client, COACH_A, "GET", "/api/auth/me/delete-preview").json()
        deleted = delete_account(client, COACH_A)

        assert deleted.status_code == 200, deleted.text
        assert previewed["willErase"]["memberships"] == deleted.json()["erased"]["memberships"] == 1
        assert not file.exists() and team_storage.team_exists(TEAM_A)
        assert COACH_A["id"] not in look_up_file(world, "memberships")["byUser"]

    @every_damage
    def test_nothing_goes_if_the_account_may_be_the_teams_last_coach(
            self, client, world, sign_in_service, kind, caplog):
        file = world.file(world.m["coach_a"])
        DAMAGE[kind](file)
        file.chmod(0o644)
        stored = tree(world.root)
        if kind == UNREADABLE:
            file.chmod(0)

        previewed = ask(client, COACH_A, "GET", "/api/auth/me/delete-preview")
        refused = delete_account(client, COACH_A)

        assert (previewed.status_code, refused.status_code) == (503, 503)
        assert sign_in_service == []
        assert world.m["coach_a"]["id"] in caplog.text and "Team-A" not in caplog.text
        file.chmod(0o644)
        assert tree(world.root) == stored

    def test_nothing_goes_if_the_accounts_own_does_not_say_of_which_team(
            self, client, world, sign_in_service, caplog):
        """That team may have no other coach."""
        own = world.m["coach_a"]
        world.file(own).write_text(json.dumps({"id": own["id"], "userId": own["userId"]}))
        (world.root / "memberships" / "_index.json").unlink()
        restart_server()

        assert delete_account(client, COACH_A).status_code == 503
        assert sign_in_service == []
        assert f"Memberships to put right: {own['id']}" in caplog.text

    @requires_nonroot
    def test_nothing_goes_while_one_could_be_of_any_team(self, client, world, sign_in_service):
        """...if a team is to go with the account: it could be of that one.
        (One that is torn will never say whose it is. It keeps nobody:
        TestAFileThatHoldsNobodyUp.)"""
        from storage import membership_storage, team_storage
        team_storage.save_team({"name": "Team C", "playerIds": [], "lines": []}, TEAM_C)
        membership_storage.create_membership(TEAM_C, NEWCOMER["id"], "coach")
        stray = world.root / "memberships" / "mem_000000000000.json"
        stray.write_text("{}")
        stray.chmod(0)

        assert ask(client, NEWCOMER, "GET", "/api/auth/me/delete-preview").status_code == 503
        assert delete_account(client, NEWCOMER).status_code == 503
        assert sign_in_service == [] and team_storage.team_exists(TEAM_C)
        assert delete_account(client, VIEWER_A).status_code == 200  # Takes no team along

        stray.unlink()
        assert delete_account(client, NEWCOMER).status_code == 200
        assert not team_storage.team_exists(TEAM_C)

    def test_one_of_a_team_that_is_gone_goes_with_the_account(self, client, world, sign_in_service):
        from storage import membership_storage
        file = world.file(membership_storage.create_membership(TEAM_C, NEWCOMER["id"], "coach"))
        DAMAGE["is torn"](file)

        assert delete_account(client, NEWCOMER).status_code == 200
        assert not file.exists()

    def test_an_invite_the_account_made_goes_also_if_it_lacks_something(self, client, world, sign_in_service):
        """An invite lets somebody in on the word of who made it."""
        from storage import membership_storage
        membership_storage.create_membership(TEAM_A, COACH_B["id"], "coach")
        file = world.file(world.i["a"])
        record = json.loads(file.read_text())
        del record["uses"]
        file.write_text(json.dumps(record))

        previewed = ask(client, COACH_A, "GET", "/api/auth/me/delete-preview").json()
        deleted = delete_account(client, COACH_A).json()

        assert previewed["willErase"]["invites"] == deleted["erased"]["invites"] == 2
        assert not file.exists()


# =============================================================================
# An ID that no file can have as its name
# =============================================================================

@pytest.mark.parametrize("invite_id", [
    "x" * 300, "a%00b", "_index", "inv_000000000000", "inv_" + "0" * 300])
def test_an_invite_id_that_is_none_is_not_found(client, world, invite_id, caplog):
    """...and nothing is said of a damaged record that somebody only made up."""
    stored = tree(world.root)

    assert ask(client, COACH_A, "DELETE", f"/api/invites/{invite_id}").status_code == 404
    assert tree(world.root) == stored
    assert said_in_the_log(caplog) == []
