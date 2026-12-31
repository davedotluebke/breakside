#!/usr/bin/env python3
"""Write the hashes of breakside_server/requirements.lock, or check them.

    python3 scripts/lock-hashes.py            # rewrite the hash lines
    python3 scripts/lock-hashes.py --check    # change nothing; exit 1 if they differ

The lock names one exact version of every package the server runs. This
script adds, under each of those lines, the SHA-256 of every wheel that PyPI
lists for that version: all platforms, so the same file serves a Linux server
and a developer's Mac. It lists no source archive. Installed with
`pip install --require-hashes --only-binary :all:`, pip then takes a file only
if its hash is in the lock, so what is installed is one of the files that were
listed here, and nothing is built from source on the machine.

It does not choose versions. To move a package, change its `name==version`
line by hand, run this, and run the backend suite on the result
(breakside_server/README.md, "Installing the packages").

What it leaves alone: comments, blank lines, the order of the lines and the
spelling of each name. What it refuses: a line that is not `name==version`
(a range, an extra, a marker, an address, an option such as --index-url), a
name listed twice, a version PyPI does not have, and a version with no wheel.
Nothing is written unless every line could be answered.

`--check` is for a pinned version that gains a wheel later (a new platform or
a new Python): the lock then lacks a file that pip may pick, and the install
would refuse it. Exit status: 0 the same, 1 different, 2 could not tell.

The hashes come from PyPI's JSON API over HTTPS, and from nowhere else:
https://pypi.org/pypi/<name>/<version>/json, the sha256 of each entry of
`urls` whose packagetype is bdist_wheel. `--from-dir` reads saved answers
from files instead (<dir>/<name>/<version>.json, the name lower-cased with
dashes); the tests use it.

Standard library only, and it runs on Python 3.9.
"""
import argparse
import json
import os
import re
import ssl
import stat
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

API = "https://pypi.org/pypi"
DEFAULT_LOCK = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "breakside_server", "requirements.lock")

REQUIREMENT = re.compile(r"^([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)==([0-9A-Za-z][0-9A-Za-z.!+_-]*)[ \t]*(\\?)$")
HASH_LINE = re.compile(r"^[ \t]+--hash=sha256:([0-9a-f]{64})[ \t]*(\\?)$")
DIGEST = re.compile(r"^[0-9a-f]{64}$")

# A Python from python.org on a Mac comes without a list of certificate
# authorities. These are where the system keeps its own.
SYSTEM_CA_FILES = ("/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt")


class Refused(Exception):
    """The lock, or an answer about it, is not what this script works with."""


def normalized(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def read_lock(text):
    """The lock as a list of parts: a str is a line kept as it is, a dict a requirement."""
    parts, seen = [], {}
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    at = 0
    while at < len(lines):
        line, number = lines[at], at + 1
        at += 1
        if line.strip() == "" or line.startswith("#"):
            parts.append(line)
            continue
        found = REQUIREMENT.match(line)
        if not found:
            raise Refused("line %d is not `name==version`: %s" % (number, line.strip()))
        name, version, more = found.group(1), found.group(2), found.group(3)
        if normalized(name) in seen:
            raise Refused("line %d: %s is already on line %d" % (number, name, seen[normalized(name)]))
        seen[normalized(name)] = number
        digests = []
        while more:
            if at == len(lines):
                raise Refused("line %d: %s ends with a backslash and nothing follows" % (at, name))
            found = HASH_LINE.match(lines[at])
            if not found:
                raise Refused("line %d: expected a `--hash=sha256:` line for %s: %s" % (at + 1, name, lines[at].strip()))
            digests.append(found.group(1))
            more = found.group(2)
            at += 1
        parts.append({"name": name, "version": version, "line": number, "digests": digests})
    if not seen:
        raise Refused("no requirement in the file")
    return parts


def write_lock(parts, digests_of):
    out = []
    for part in parts:
        if isinstance(part, str):
            out.append(part)
            continue
        digests = sorted(digests_of[part["line"]])
        out.append("%s==%s \\" % (part["name"], part["version"]))
        out.extend("    --hash=sha256:%s%s" % (digest, " \\" if digest != digests[-1] else "") for digest in digests)
    return "\n".join(out) + "\n"


def tls_context():
    context = ssl.create_default_context()
    for path in SYSTEM_CA_FILES:
        if os.path.isfile(path):
            context.load_verify_locations(cafile=path)
            break
    return context


def answer_from_pypi(name, version, context):
    url = "%s/%s/%s/json" % (API, urllib.parse.quote(normalized(name)), urllib.parse.quote(version))
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "lock-hashes (Python-urllib)"})
    try:
        with urllib.request.urlopen(request, timeout=30, context=context) as response:
            if not response.geturl().startswith(API + "/"):
                raise Refused("%s==%s: the answer came from %s" % (name, version, response.geturl()))
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        if error.code == 404:
            raise Refused("%s==%s: PyPI has no such version" % (name, version))
        raise Refused("%s==%s: PyPI answered %d" % (name, version, error.code))
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise Refused("%s==%s: no answer from PyPI (%s)" % (name, version, getattr(error, "reason", error)))


def answer_from_dir(folder, name, version):
    path = os.path.join(folder, normalized(name), version + ".json")
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        raise Refused("%s==%s: PyPI has no such version (no %s)" % (name, version, path))
    except (OSError, ValueError) as error:
        raise Refused("%s==%s: %s cannot be read (%s)" % (name, version, path, error))


def wheels(name, version, answer):
    """{sha256: filename} for the wheels of one version. Refused if there is none."""
    info = answer.get("info") or {}
    if normalized(str(info.get("name", ""))) != normalized(name):
        raise Refused("%s==%s: the answer is about %r" % (name, version, info.get("name")))
    files = answer.get("urls") or []
    found = {}
    for entry in files:
        if entry.get("packagetype") != "bdist_wheel":
            continue
        digest = (entry.get("digests") or {}).get("sha256", "")
        filename = str(entry.get("filename", ""))
        if not DIGEST.match(digest) or not filename.endswith(".whl"):
            raise Refused("%s==%s: a wheel entry without a sha256 or a .whl name: %r" % (name, version, filename))
        found[digest] = filename
    if not found:
        others = ", ".join(str(entry.get("filename")) for entry in files) or "no file at all"
        raise Refused("%s==%s has no wheel on PyPI (%s). A source archive is not listed: "
                      "choose a version that has a wheel." % (name, version, others))
    if info.get("yanked"):
        print("note: %s==%s is withdrawn on PyPI (yanked): %s" % (name, version, info.get("yanked_reason") or "no reason given"),
              file=sys.stderr)
    return found


def main(argv=None):
    parser = argparse.ArgumentParser(description="Write, or check, the wheel hashes of the requirements lock.")
    parser.add_argument("lock", nargs="?", default=DEFAULT_LOCK, help="the lock file (default: breakside_server/requirements.lock)")
    parser.add_argument("--check", action="store_true", help="change nothing; exit 1 if the hashes differ from PyPI's list")
    parser.add_argument("--from-dir", metavar="DIR", help="read saved answers from DIR/<name>/<version>.json instead of asking PyPI")
    args = parser.parse_args(argv)

    try:
        with open(args.lock, encoding="utf-8", newline="") as handle:
            text = handle.read()
        if "\r" in text:
            raise Refused("the file has carriage returns; it is written with plain line feeds")
        parts = read_lock(text)
        requirements = [part for part in parts if not isinstance(part, str)]
        context = None if args.from_dir else tls_context()
        listed = {}
        for part in requirements:
            answer = (answer_from_dir(args.from_dir, part["name"], part["version"]) if args.from_dir
                      else answer_from_pypi(part["name"], part["version"], context))
            listed[part["line"]] = wheels(part["name"], part["version"], answer)
    except Refused as refusal:
        print("lock-hashes: %s" % refusal, file=sys.stderr)
        return 2
    except OSError as error:
        print("lock-hashes: %s" % error, file=sys.stderr)
        return 2

    different = 0
    for part in requirements:
        have, want = set(part["digests"]), listed[part["line"]]
        missing, extra = sorted(set(want) - have), sorted(have - set(want))
        if not missing and not extra:
            continue
        different += 1
        if not args.check:
            print("%s==%s: %d hash(es) added, %d taken out" % (part["name"], part["version"], len(missing), len(extra)))
            continue
        print("%s==%s" % (part["name"], part["version"]))
        for digest in missing:
            print("    listed by PyPI, not in the lock: %s  %s" % (digest, want[digest]))
        for digest in extra:
            print("    in the lock, not listed by PyPI: %s" % digest)

    new_text = write_lock(parts, listed)
    total = sum(len(found) for found in listed.values())
    summary = "%d requirements, %d wheel hashes" % (len(requirements), total)
    if args.check:
        if new_text == text:
            print("%s: the lock has exactly the hashes PyPI lists" % summary)
            return 0
        if not different:
            print("the hashes are PyPI's, but the lines are not written as this script writes them")
        print("%s: the lock DIFFERS from PyPI's list (nothing was changed)" % summary)
        return 1
    if new_text == text:
        print("%s: nothing to change" % summary)
        return 0
    folder = os.path.dirname(os.path.abspath(args.lock))
    handle, temporary = tempfile.mkstemp(dir=folder, prefix=".requirements.lock.")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="") as out:
            out.write(new_text)
        os.chmod(temporary, stat.S_IMODE(os.stat(args.lock).st_mode))
        os.replace(temporary, args.lock)
    except BaseException:
        if os.path.exists(temporary):
            os.unlink(temporary)
        raise
    print("%s: %s rewritten (%d requirement(s) changed)" % (summary, args.lock, different))
    return 0


if __name__ == "__main__":
    sys.exit(main())
