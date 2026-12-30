"""
Turn a member's message into a list message.

The one non-obvious requirement: **From must be rewritten.** Yahoo, AOL and
Apple publish DMARC ``p=reject``; if we relay ``From: parent@yahoo.com``
unchanged from our servers, Gmail and everyone else will bounce it, because
Yahoo has said only Yahoo may send Yahoo mail. Google Groups rewrites to
"Name via Group <group@…>"; so do we. The author stays reachable through
Reply-To (or the list does, per list policy).

Everything else passes through. Message-ID / In-Reply-To / References keep
threads intact in every client, and the original From is preserved in
X-Original-From for the audit trail. The body is not read to be relayed: with
its parts, their headers and every attachment it goes out as it came.

What a message costs to read and to relay stays in proportion to its size,
whatever is in it: one program handles all teams' mail, one message at a time.
"""
import base64
import codecs
import hashlib
import html
import re
from email import policy as email_policy
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import make_msgid, parseaddr
from typing import Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote

from .addresses import ADDRESS_MAX, one_line, whole_text

# Headers that must not survive a relay. The original DKIM signature is broken
# by the From rewrite anyway (SES adds ours); Return-Path/Sender are the
# relay's to set; foreign List-* and Precedence would misdescribe the message;
# a Disposition-Notification-To would have every recipient's client offer to
# send the author a read receipt.
STRIP_HEADERS = (
    "DKIM-Signature", "Return-Path", "Sender", "Bcc", "Precedence",
    "List-Id", "List-Post", "List-Unsubscribe", "List-Unsubscribe-Post",
    "List-Help", "List-Archive", "List-Owner", "List-Subscribe",
    "Disposition-Notification-To", "Return-Receipt-To",
    "X-Breakside-List", "X-Original-From", "X-Original-Sender",
)

_REPLY_PREFIX_RE = re.compile(
    r"^((?:\s*(?:re|fwd?|aw|sv|tr|wg)\s*:\s*)+)(.*)$", re.IGNORECASE | re.DOTALL
)

# Subject markers the relay adds to one recipient group's copy of a message:
# mail to a player's alias reaches the guardians as "[Parent copy]" and the
# coaches as "[Coach copy]". Both are stripped from every inbound subject
# first, so a parent replying to "[Parent copy] Practice" does not send the
# player a message labelled as a parent copy.
PARENT_COPY_MARKER = "[Parent copy]"
COACH_COPY_MARKER = "[Coach copy]"
COPY_MARKERS = (PARENT_COPY_MARKER, COACH_COPY_MARKER)
_MARKER_RE = re.compile(
    "|".join(re.escape(m) for m in COPY_MARKERS), re.IGNORECASE
)


# The longest block of headers that is read. Mail has a few kilobytes of
# them; a thread written to hundreds of people, some tens. Common mail
# servers have their limit below this one.
HEADERS_MAX = 100 * 1024
_EMPTY_LINE_RE = re.compile(rb"(?:\r\n|\n|\r(?!\n))(?:\r\n|\n|\r)")
# The longest line a header may have (RFC 5322). What cannot be folded, such
# as a Message-ID, cannot be longer.
_LINE_MAX = 998
# The mail library takes a header apart word by word to read it, in time with
# the square of its length. This much of each is read, which is as much as
# any has that is meant to be read; a subject is relayed to here.
_READ_MAX = 2000


def headers_too_long(raw: bytes) -> bool:
    """Whether a message's headers go on past ``HEADERS_MAX`` bytes. They end
    at the first empty line, whatever its lines end in, as the mail library
    has it."""
    return len(raw) > HEADERS_MAX and _EMPTY_LINE_RE.search(raw, 0, HEADERS_MAX) is None


class _Reading(email_policy.EmailPolicy):
    """How the headers of a message that came in are read: ``_READ_MAX``
    characters of each, and a Content-* header as text. The mail library
    finds the type, the boundary and the character set in that, and need not
    take it apart."""

    def header_fetch_parse(self, name, value):
        value = value[:_READ_MAX]
        return value if name.lower().startswith("content-") else super().header_fetch_parse(name, value)


class _Part(EmailMessage):
    """A message that is taken apart to find its text, or a part of one. Of
    its headers it has only those that say how it is written: the mail
    library asks for them again for every part inside."""

    def set_raw(self, name, value):
        if name.lower() in ("content-type", "content-transfer-encoding"):
            super().set_raw(name, re.sub(r"[\r\n]+", "", value).strip())


_READING, _PARTS = _Reading(), _Reading(message_factory=_Part)
_HEADER_LINE_RE = re.compile(rb"(?:From |[\x21-\x39\x3b-\x7e]*:|[ \t])[^\r\n]*(?:\r\n|\n|\r|\Z)")
_LINE_END_RE = re.compile(rb"\r\n|\n|\r")


def _head_and_body(raw: bytes) -> Tuple[bytes, bytes]:
    """The lines of a message's headers, and its body, divided where the
    mail library divides them: the headers end at the first line that is
    neither one nor the continuation of one, and an empty line there belongs
    to neither side."""
    last = pos = 0
    while pos < len(raw):
        line = _HEADER_LINE_RE.match(raw, pos)
        if line is None:
            break
        last, pos = pos, line.end()
    if last and raw.startswith(b"From ", last):         # words, and no header: the body began without an empty line
        return raw[:last], raw[last:]
    end = _LINE_END_RE.match(raw, pos)
    return raw[:pos], raw[end.end():] if end else raw[pos:]


def _read_headers(head: bytes) -> EmailMessage:
    return BytesParser(policy=_READING).parsebytes(head, headersonly=True)


def parse_message(raw: bytes) -> EmailMessage:
    """The message's own headers, to be read. The body is left out: nothing
    that is decided about a message depends on it."""
    return _read_headers(_head_and_body(raw)[0])


# How much of a message is looked at to find its text, what is in its
# pictures and attachments not counted: what is shown of the text is its
# beginning. Lines are counted too, since the mail library holds every line
# against every part it is inside of.
_TEXT_LOOKED_AT = 256 * 1024
_LINES_LOOKED_AT = 5000
# The top of a part: the line that divides it from the one before it, and its
# headers with the empty line after them. The part goes on to the next line
# that begins like that first one.
_PART_TOP_RE = re.compile(rb"^(--[^\r\n]{1,200})\r?\n((?:(?!--)[^\r\n]+\r?\n){1,50})\r?\n", re.M)
# What one of those headers says when there is no text to be shown in the part.
_ATTACHED_RE = re.compile(rb"^(?:Content-Type:\s*(?!(?:text|multipart)/)[\w.+-]+/|Content-Disposition:\s*attachment)", re.I | re.M)
# What its dividing line is, without the two hyphens before it, where a header
# names one. Another line of hyphens with a header below it is text.
_BOUNDARY_RE = re.compile(rb'boundary\s*=\s*"?([^";\r\n]+)', re.I)
# Two ways of writing the names of hosts, which can be given as the character
# set of a text. To read a long one as such takes time with its square.
_NO_CHARSETS = frozenset({"punycode", "idna"})


def _beginning(raw: bytes) -> bytes:
    """The message as far as its text is looked for, with nothing in its
    pictures and attachments (``_ATTACHED_RE``)."""
    head, body = _head_and_body(raw)
    boundaries = set(map(bytes.rstrip, _BOUNDARY_RE.findall(head)))
    looked_at, pos, left = [], 0, _TEXT_LOOKED_AT
    while left > 0 and pos < len(body):
        top = _PART_TOP_RE.search(body, pos, pos + left)
        end = top.end() if top else pos + left
        looked_at.append(body[pos:end])
        left -= end - pos
        pos = end
        if not top or top[1][2:].rstrip() not in boundaries:
            continue
        boundaries.update(map(bytes.rstrip, _BOUNDARY_RE.findall(top[2])))
        if _ATTACHED_RE.search(top[2]):
            line_end = body.find(b"\n" + top[1].rstrip(), end - 1)
            pos = line_end + 1 if line_end >= 0 else len(body)
    return head + b"\r\n" + b"".join(b"".join(looked_at).splitlines(keepends=True)[:_LINES_LOOKED_AT])


def _texts(message: EmailMessage) -> List[EmailMessage]:
    """The parts of a message that are there to be read, in their order; of
    one text in several forms the plain one first. What stands in a message
    inside this one is not; and in a file beside the text there is nothing
    left to read (``_beginning``)."""
    found, todo = [], [message]
    while todo:
        part = todo.pop()
        if part.get_content_maintype() == "multipart" and part.is_multipart():
            inside = part.get_payload()
            if part.get_content_subtype() == "alternative":
                inside = sorted(inside, key=lambda form: form.get_content_type() != "text/plain")
            todo += reversed(inside)
        elif part.get_content_type() in ("text/plain", "text/html"):
            found.append(part)
    return found


_NOT_TEXT_RE = re.compile(r"<(script|style)\b", re.I)


def _without_tags(markup: str) -> str:
    """The text of a piece of HTML: what stands between the tags, except in
    a script or a style sheet. One pass from the front to the end."""
    out: List[str] = []
    pos = 0
    while True:
        start = markup.find("<", pos)
        end = markup.find(">", start) if start >= 0 else -1
        if end < 0:                                     # no more tags
            out.append(markup[pos:])
            return " ".join(out)
        out.append(markup[pos:start])
        pos = end + 1
        opened = _NOT_TEXT_RE.match(markup, start)
        if opened:
            closed = re.compile(f"</{opened[1]}", re.I).search(markup, pos)
            end = markup.find(">", closed.end()) if closed else -1
            if end < 0:                                 # it goes on to the end
                return " ".join(out)
            pos = end + 1


def _text_of(part: EmailMessage) -> str:
    """What a part says, HTML with tags stripped and entities decoded; ""
    when it cannot be read, such as one in a character set that nobody
    knows: another part may say something."""
    try:
        charset = codecs.lookup(part.get_content_charset("ascii")).name
        if charset in _NO_CHARSETS:
            return ""
        text = part.get_payload(decode=True).decode(charset, "replace")
        if part.get_content_type() == "text/html":
            text = re.sub(r"\s+", " ", html.unescape(_without_tags(text)))
        return whole_text(text).strip()
    except Exception:  # noqa: BLE001 — the mail library raises several kinds of error
        return ""


def body_text(raw: bytes) -> str:
    """The message's readable text: the first part that has any (``_texts``),
    else "". (A program that puts a picture first may leave an empty text
    above it.) Never raises. Looked for in the beginning of the message
    (``_beginning``)."""
    try:
        texts = _texts(BytesParser(policy=_PARTS).parsebytes(_beginning(raw)))
        return next(filter(None, map(_text_of, texts)), "")
    except Exception:  # noqa: BLE001 — a preview must never break the queue view or a notice
        return ""


def text_preview(raw: bytes, limit: int = 2000) -> str:
    """The first ``limit`` characters of the readable text (the in-app
    preview of a held message). Never raises."""
    return body_text(raw)[:limit]


# A line that starts the part of a reply the author did not write: the
# quote header Gmail and Apple Mail put on one line, Outlook's separators,
# or a signature delimiter. Matched after rstrip, so "-- " is "--".
_QUOTE_START = re.compile(r"^(?:On .{0,300}wrote:|-+\s*Original Message\s*-+|_{8,}|--)$")


def excerpt(raw: bytes, limit: int = 300) -> str:
    """The opening of the author's own text, whitespace-collapsed and cut at a
    word boundary with an ellipsis: what the held-mail notice shows so a
    coach can tell who the message concerns without opening the app.

    Quoted lines (``> ``) and everything from a reply's quote header or a
    signature delimiter on are dropped first, so a short reply on top of a
    long thread yields the reply. Never raises; "" when there is no text.
    """
    try:
        lines = []
        for line in body_text(raw).splitlines():
            if _QUOTE_START.match(line.rstrip()):
                break
            if line.lstrip().startswith(">"):
                continue
            lines.append(line)
        text = one_line(re.sub(r"\s+", " ", " ".join(lines)))
    except Exception:  # noqa: BLE001
        return ""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    if " " in cut[limit // 2:]:
        cut = cut[:cut.rfind(" ")]
    return cut.rstrip(" ,;:.") + "…"


def _as_it_stands(msg: EmailMessage, name: str) -> str:
    """The first ``name`` header, undecoded and whole; "" when there is none."""
    return next((value for key, value in msg.raw_items() if key.lower() == name.lower()), "")


def header_text(msg: EmailMessage, name: str) -> str:
    """The first ``name`` header as one line of text; "" when there is none.

    Never raises. The mail library refuses to hand over an address header
    whose display name decodes to a line break, so when it does, the header
    is decoded here from the text as it stands in the message."""
    try:
        return one_line(msg.get(name, "") or "")
    except Exception:  # noqa: BLE001
        value = _as_it_stands(msg, name)[:_READ_MAX]
    try:
        return one_line(str(make_header(decode_header(value))))
    except Exception:  # noqa: BLE001
        return one_line(value)


def sender_of(msg: EmailMessage) -> Tuple[str, str]:
    """(display name, address) of the From header; tolerant of junk."""
    try:
        header = msg["From"]
        addresses = getattr(header, "addresses", ()) if header is not None else ()
        if addresses:
            first = addresses[0]
            spec = one_line(first.addr_spec).lower()
            if "@" in spec:
                return (one_line(first.display_name), spec)
    except Exception:  # noqa: BLE001 — a malformed header must not stop the relay
        pass
    try:
        name, addr = parseaddr(header_text(msg, "From"))
    except Exception:  # noqa: BLE001 — comments in comments, deeper than can be followed
        return ("", "")
    addr = (addr or "").strip().lower()
    if "@" not in addr:
        addr = ""
    return (name or "", addr)


def header_map(msg: EmailMessage) -> Dict[str, str]:
    """Lowercased header name → first value, as one line and as it stands in
    the message, for policy.loop_reason. One pass over the headers, so the
    work grows with their number and not with its square."""
    out: Dict[str, str] = {}
    for key, value in msg.raw_items():
        lower = key.lower()
        if lower not in out:
            out[lower] = one_line(value)
    return out


def message_key(raw: bytes, msg: EmailMessage, author_email: str = "") -> str:
    """A short name for this message, the same for every copy of it.

    A sender's mail server may hand one message over in several deliveries,
    and the provider then stores several copies that differ only in the
    lines each delivery added on top; the queue may also hand the same
    stored copy over twice. All of them are one message: the one with this
    Message-ID, author, date and subject. A message without a Message-ID is
    named by its bytes. The relay keeps this name with every send, so a
    second attempt at a message knows who already has it.
    """
    message_id = header_text(msg, "Message-ID")
    if message_id:
        basis = "\n".join([message_id, author_email or "", header_text(msg, "Date"),
                           header_text(msg, "Subject")]).encode("utf-8", "replace")
    else:
        basis = raw
    return hashlib.sha256(basis).hexdigest()[:24]


def _header_block(raw: bytes):
    """The lines of the header block, up to and with the empty line that
    ends it: each as its text and the line end it had (CRLF, LF, or nothing
    for a last line the message stops in)."""
    pos, size = 0, len(raw)
    while pos < size:
        end = raw.find(b"\n", pos)
        if end < 0:
            yield raw[pos:], b""
            return
        crlf = end > pos and raw[end - 1:end] == b"\r"
        line = raw[pos:end - 1] if crlf else raw[pos:end]
        pos = end + 1
        yield line, b"\r\n" if crlf else b"\n"
        if not line:
            return


_HEADER_NAME_RE = re.compile(rb"[\x21-\x39\x3b-\x7e]+:")
_ADDRESS = r"""([^\s<>@,;:"\\()\[\]]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?)"""
_COMMENT = r"""\([^()<>@"\\]*\)"""
_QUOTED = r'"(?:[^"\\]|\\.)*"'
# The ways of writing a From line that leave one address to read: a name and
# the address in angle brackets, the address alone, and the address as its
# own name. A name is quoted, or free of the characters that mean something
# in an address line; a comment holds no address; and nothing but comments
# follows an address, since some readers take a word there for more of it.
_ONE_AUTHOR = [re.compile(shape) for shape in (
    rf"""(?:{_QUOTED}|{_COMMENT}|[^<>()@,;:"\\])*<[ \t]*{_ADDRESS}[ \t]*>(?:[ \t]|{_COMMENT})*""",
    rf"""(?:[ \t]|{_COMMENT})*{_ADDRESS}(?:[ \t]|{_COMMENT})*""",
    rf"""[ \t]*{_ADDRESS}[ \t]*<[ \t]*{_ADDRESS}[ \t]*>[ \t]*""")]
# An encoded word is a name, and some programs leave a comma or a colon in
# one as it is.
_ENCODED_WORD_RE = re.compile(r"=\?[A-Za-z0-9*_-]+\?[bBqQ]\?[^?\s]*\?=")
_NOT_IN_A_FROM_RE = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")
# A From line longer than this is not a plain one (and is not looked at
# closely: the work stays in proportion whatever a message carries).
_PLAIN_FROM_MAX = 1000


def _only_address(value: str) -> str:
    """The address in a From line's value, lowercased, when the line leaves
    only one to read (``_ONE_AUTHOR``); "" otherwise."""
    if _NOT_IN_A_FROM_RE.search(value):
        return ""
    value = _ENCODED_WORD_RE.sub(lambda m: re.sub("[,;:]", "_", m.group()), value)
    for shape in _ONE_AUTHOR:
        match = shape.fullmatch(value)
        if match:
            found = {address.lower() for address in match.groups()}
            return found.pop() if len(found) == 1 else ""
    return ""


def plain_author(raw: bytes) -> str:
    """The address in the From line, when the message's headers are written
    so plainly that every program reads them alike; "" when they are not.

    The receiving service's checks are about the message as that service
    read it, and the sender is looked up by the From line as this server
    reads it. The two are one reading only for plain headers:

    - every line of the header block is ``Name: value`` or the continuation
      of one, with something in it besides blanks and with no stray carriage
      return or NUL; and every one of them ends in CRLF, as mail does on its
      way here, the empty line after them included (or every one in a line
      feed, in a message with no carriage return anywhere: mail on its way
      always has some, so that one was given other line ends, all alike,
      when it was stored);
    - there is one From line;
    - it holds one address and nothing beside it that could be taken for
      another (``_only_address``).

    Mail from the mail programs in use looks like this. What does not
    leaves room for two readings: a second address beside the bracketed
    one or in a comment, a header name with a space before its colon (a
    header to some readers and the end of the headers to others). The mail
    library reads such a message without complaint, and picks one reading;
    this says whether there was only one to pick (``policy.sender_check``).
    """
    value: Optional[bytes] = None            # the From line, as it is being gathered
    gathering = False
    lines = 0
    ends_in = b"\r\n" if b"\r" in raw else b"\n"
    for line, end in _header_block(raw):
        if end != ends_in:
            return ""                        # where a line ends is itself in doubt
        if not line:
            break
        lines += 1
        if b"\r" in line or b"\x00" in line:
            return ""
        if line[:1] in (b" ", b"\t"):
            if lines == 1 or not line.strip(b" \t"):
                return ""                    # an end of the headers, to some
            if gathering:
                value += line
                if len(value) > _PLAIN_FROM_MAX:
                    return ""
            continue
        if not _HEADER_NAME_RE.match(line):
            return ""
        name, _, rest = line.partition(b":")
        gathering = name.lower() == b"from"
        if gathering:
            if value is not None or len(rest) > _PLAIN_FROM_MAX:
                return ""                    # a second From line, or an endless one
            value = rest
    if value is None:
        return ""
    return _only_address(value.decode("utf-8", "replace"))


# A signature is a list of tags, ``name=value`` between semicolons, with
# blanks and folds allowed around both and nothing else.
_DKIM_DOMAIN_RE = re.compile(r"(?:^|;)[ \t\r\n]*[dD][ \t\r\n]*=([^;]*)")
_DOMAIN_RE = re.compile(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+")


def dkim_domains(msg: EmailMessage) -> List[str]:
    """The signing domain (``d=``) of every DKIM-Signature on the message,
    lowercased, in order; "" for a signature that does not name one domain
    and only one: without the tag, with the tag twice, or with anything in
    it that is not a domain name (one with a blank inside is one name to
    some readers and another to others)."""
    out: List[str] = []
    try:
        for key, value in msg.raw_items():
            if key.lower() != "dkim-signature":
                continue
            named = [tag.strip(" \t\r\n").lower() for tag in _DKIM_DOMAIN_RE.findall(str(value))]
            out.append(named[0] if len(named) == 1 and _DOMAIN_RE.fullmatch(named[0]) else "")
    except Exception:  # noqa: BLE001
        return ["", ""]      # unreadable: more than one, so nothing rests on it
    return out


def tagged_subject(subject: str, tag: str) -> str:
    """Prepend ``[Tag]`` unless the subject already carries it, keeping any
    Re:/Fwd: prefixes in front so clients thread and sort as usual."""
    subject = (subject or "").strip()
    tag = (tag or "").strip()
    if not tag:
        return subject
    if tag.lower() in subject.lower():
        return subject
    match = _REPLY_PREFIX_RE.match(subject)
    if match:
        prefix, rest = match.group(1), match.group(2)
        return f"{prefix.strip()} {tag} {rest}".strip()
    return f"{tag} {subject}".strip()


def strip_markers(subject: str) -> str:
    """Remove any copy marker from a subject and tidy the spacing."""
    cleaned = _MARKER_RE.sub("", subject or "")
    return re.sub(r"[ \t]{2,}", " ", cleaned).strip()


def marked_subject(subject: str, tag: str, marker: str = "") -> str:
    """Tag the subject, then place ``marker`` right after the tag.

    ``[Offline] Practice`` → ``[Offline] [Parent copy] Practice``;
    ``Re: [Offline] Practice`` → ``Re: [Offline] [Parent copy] Practice``.
    With no tag the marker goes where the tag would have gone (after any
    Re:/Fwd: prefixes). Existing markers are always stripped first.
    """
    tagged = tagged_subject(strip_markers(subject), tag)
    marker = (marker or "").strip()
    if not marker:
        return tagged
    tag = (tag or "").strip()
    if tag:
        at = tagged.lower().find(tag.lower())
        if at >= 0:
            end = at + len(tag)
            return f"{tagged[:end]} {marker}{tagged[end:]}".strip()
    return tagged_subject(tagged, marker)


def rewrite_message(raw: bytes, *, list_address: str, list_display: str,
                    subject_tag: str, reply_to_mode: str,
                    coaches_address: Optional[str] = None,
                    coaches_display: Optional[str] = None,
                    author: Optional[Tuple[str, str]] = None,
                    subject_marker: str = "",
                    also_reply_to: Optional[Tuple[str, str]] = None,
                    reply_to_lists: Optional[Sequence[Tuple[str, str]]] = None,
                    list_key: Optional[str] = None,
                    list_id_domain: Optional[str] = None,
                    list_headers: bool = True) -> bytes:
    """Return the relayed form of ``raw``.

    Args:
        list_address: ``parents-cudo@team.breakside.pro`` — or the subdomain
            spelling, ``parents@cudo.breakside.pro``; whatever the deployment
            shows, this is what From and List-Post carry.
        list_key: the list's canonical local part (``parents-cudo``) when it
            differs from ``list_address``'s: it goes into ``X-Breakside-List``,
            the RFC 2369 subjects and ``List-Id``, so those stay the same
            whichever spelling is in use. Defaults to the address's local part.
        list_id_domain: the domain ``List-Id`` ends in (the list domain,
            ``team.breakside.pro``). Parents filter on List-Id, so it must
            not change when the preferred spelling does. Defaults to the
            address's domain.
        list_headers: False for a system forward (``help@``): keep the From
            rewrite, Reply-To and our own ``X-Breakside-List`` loop marker,
            but add none of the List-* headers or ``Precedence: list``, so
            a support inbox does not file it under lists or offer to
            unsubscribe.
        list_display: ``CUDO Parents`` — appears in "Name via CUDO Parents"
            and the List-Id display name.
        subject_tag: ``[CUDO Parents]`` or empty for none.
        reply_to_mode: ``author`` (the person who wrote it; honours their own
            Reply-To if they set one), ``list``, or ``coaches``.
        coaches_address: needed for ``coaches`` mode; and where ``author``
            mode has no address to give, answers go there, since without a
            Reply-To they would go to the list.
        coaches_display: display name for that address ("Coaches CUDO F26");
            defaults to "Coaches <list_display>".
        author: (name, email) if the caller already parsed it.
        subject_marker: e.g. ``[Parent copy]`` for one recipient group's copy;
            placed after the tag (see ``marked_subject``).
        also_reply_to: (name, email) added to Reply-To in ``list`` and
            ``coaches`` modes — the relay passes the author when they are not
            among the list's recipients, so a reply reaches them as well as
            the list. Ignored in ``author`` mode, where they already are.
        reply_to_lists: (display, address) pairs that Reply-To names in
            ``list`` mode instead of the list itself — the relay passes every
            player alias a grouped copy covers, so a reply from a coach's
            single copy reaches every family. Defaults to the list.
    """
    head, body = _head_and_body(raw)
    msg = _read_headers(head)
    name, addr = author or sender_of(msg)
    name, list_display = one_line(name), one_line(list_display)
    display = name or (addr.split("@", 1)[0] if addr else "Someone")
    local, _, domain = list_address.partition("@")
    key = list_key or local
    id_domain = list_id_domain or domain
    replaced = {header.lower() for header in STRIP_HEADERS} | {"from", "reply-to", "subject"}

    ours: List[Tuple[str, str]] = [
        ("X-Original-From", header_text(msg, "From")),
        ("X-Original-Sender", addr),
        ("From", _mailbox(f"{display} via {list_display}", list_address)),
        ("Sender", list_address),
    ]

    coaches = (coaches_display or f"Coaches {list_display}", coaches_address or "")
    if reply_to_mode == "coaches" and coaches_address:
        reply_to = [coaches]
    elif reply_to_mode == "list":
        reply_to = [(d, a) for d, a in reply_to_lists or [] if a] or [(list_display, list_address)]
    else:
        reply_to = []
    if reply_to:
        if also_reply_to and all(also_reply_to[1].lower() != a.lower() for _d, a in reply_to):
            reply_to.append(also_reply_to)
        ours.append(("Reply-To", _mailboxes(reply_to)))
    else:
        ours.append(("Reply-To", _mailboxes(_addresses_in(msg, "Reply-To")) or _mailbox(name, addr) or _mailbox(*coaches)))

    ours.append(("Subject", _text(marked_subject(header_text(msg, "Subject"), one_line(subject_tag), subject_marker))))

    if not header_text(msg, "Message-ID") or len(_as_it_stands(msg, "Message-ID")) >= _LINE_MAX:
        replaced.add("message-id")
        ours.append(("Message-ID", make_msgid(domain=domain or None)))

    if list_headers:
        # RFC 2369 contact headers. Membership is managed by the coaches, so the
        # unsubscribe and help addresses are the coaches list; Gmail and friends
        # weigh the presence of these on anything that carries List-Id.
        owner = coaches_address or list_address
        ours += [
            ("List-Id", f"{_quote_display(list_display)} <{key}.{id_domain}>"),
            ("List-Post", f"<mailto:{list_address}>"),
            ("List-Unsubscribe", f"<mailto:{owner}?subject=unsubscribe%20{key}>"),
            ("List-Help", f"<mailto:{owner}?subject=help%20{key}>"),
            ("List-Owner", f"<mailto:{owner}>"),
            ("Precedence", "list"),
        ]
    ours.append(("X-Breakside-List", key))

    came = []
    for header, value in msg.raw_items():
        key = header.lower()
        if key not in replaced:
            if key in ("to", "cc"):
                value = ",\r\n ".join(filter(str.strip, (v for k, v in msg.raw_items() if k.lower() == key)))
            came.append(_as_it_came(header, value))
            replaced |= {key} & _ONCE
    return b"".join(came) + _headers(ours) + b"\n" + body.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


# =============================================================================
# Writing headers
#
# Done here and not by the mail library, which takes a header apart to write
# it, in time with the square of its length; turns a word longer than a line
# into an encoded word, a Message-ID among them; and writes some names so that
# what follows them reads as something else.
# =============================================================================

# What a message has once (RFC 5322 § 3.6, RFC 2045), beside what the relay
# sets. Some mail servers take no message that has one of them twice. Where
# one that came in does, the first goes out, which is the one that was read;
# and the addresses of several To or Cc headers go out in one.
_ONCE = frozenset(("date", "to", "cc", "message-id", "in-reply-to", "references", "mime-version", "content-type",
                   "content-transfer-encoding", "content-disposition", "content-id", "content-description"))
# A header that has to be broken into lines has them filled to here. It is as
# long as a line with an encoded word may be (RFC 2047).
_LINE_FILLED = 76
# Text of our own longer than this goes out as encoded words, which can be
# broken anywhere. Up to here it fits on one line, be it a single word with a
# backslash before each of its characters (_mailbox).
_PLAIN_MAX = 450
# A mailbox name with dots only between other characters, at a domain: what
# every program takes as an address without quotes.
_ATOM = r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+"
_MAILBOX_RE = re.compile(rf"{_ATOM}(?:\.{_ATOM})*@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*")
_ATOMS_RE = re.compile(rf"{_ATOM}(?: +{_ATOM})*")
# What can become an encoded word in any header: a quoted name, or words with
# blanks between them up to the next sign that means something in an address.
_WORD = r'[^\s"(),:;<>@\\]+'
_PHRASE_RE = re.compile(rf'"(?:[^"\\]|\\.){{0,200}}"|{_WORD}(?: +{_WORD})*')


def _encoded_words(text: str) -> str:
    """``text`` as encoded words (RFC 2047), the form in which a header has
    letters outside ASCII. A reader puts them together again without the
    blanks between them. Some leave those in, so a text is cut only where
    it has to be (each word holds 39 bytes, which leaves room for the name
    of the header on its line) and at a blank of its own if there is one."""
    words, at = [], 0
    while at < len(text):
        piece = text[at:at + 39].encode()[:39].decode(errors="ignore")
        if at + len(piece) < len(text):
            piece = piece[:piece.rfind(" ") + 1] or piece
        words.append(f"=?utf-8?b?{base64.b64encode(piece.encode()).decode()}?=")
        at += len(piece)
    return " ".join(words)


def _text(text: str) -> str:
    """Text of our own as a header takes it. Text that has the look of an
    encoded word is made one, so that it reads as what it is."""
    text = one_line(text)
    return text if text.isascii() and "=?" not in text and len(text) <= _PLAIN_MAX else _encoded_words(text)


def _mailbox(name: str, address: str) -> str:
    """``Name <address>`` as a header takes it; "" when the address is one
    that no mail could be sent to."""
    if len(address) > ADDRESS_MAX or not _MAILBOX_RE.fullmatch(address):
        return ""
    name = _text(name)
    if name and not _ATOMS_RE.fullmatch(name):
        name = '"' + re.sub(r'(["\\])', r"\\\1", name) + '"'
    return f"{name} <{address}>" if name else address


def _mailboxes(pairs: Sequence[Tuple[str, str]]) -> str:
    """A list of ``(name, address)`` as a header takes it."""
    return ", ".join(filter(None, (_mailbox(name, address) for name, address in pairs)))


def _addresses_in(msg: EmailMessage, header: str) -> List[Tuple[str, str]]:
    """``(name, address)`` for each address in a header of a message that
    came in; none when it cannot be read, or not to its end."""
    if len(_as_it_stands(msg, header)) > _READ_MAX:
        return []
    try:
        return [(a.display_name, one_line(a.addr_spec)) for a in getattr(msg[header], "addresses", ())]
    except Exception:  # noqa: BLE001 — the mail library raises several kinds of error
        return []


def _in_ascii(text: str) -> str:
    """One line of any header, with each name or phrase in it that has
    letters outside ASCII made encoded words."""
    def encoded(phrase: "re.Match") -> str:
        words = phrase.group()
        if words.isascii():
            return words
        return _encoded_words(re.sub(r"\\(.)", r"\1", words[1:-1]) if words[0] == '"' else words)

    return text if text.isascii() else _PHRASE_RE.sub(encoded, re.sub(r"\s", " ", text))


# A parameter of a Content-* header, its value in quotes or not. One that ends
# in an asterisk is in the form for letters outside ASCII already (RFC 2231).
_PARAMETER_RE = re.compile(r';[ \t]*([^\s;="]+)[ \t]*=[ \t]*("(?:[^"\\]|\\.)*"?|[^;"]*)')


def _with_parameters(value: str) -> str:
    """The value of a Content-Type or Content-Disposition, with each
    parameter that has letters outside ASCII, such as the name of a file, in
    the form for those, which it may be there in already. A parameter longer
    than a line is left out: the message keeps its type whatever its file is
    called."""
    value = re.sub(r"[\x00-\x1f\x7f]", " ", value)
    out = [value.partition(";")[0].strip()]
    found = _PARAMETER_RE.findall(value)
    names = {name.lower() for name, _ in found}
    for name, given in found:
        given = given.strip()
        if not given.isascii():
            if f"{name.lower()}*" in names:
                continue
            text = one_line(re.sub(r"\\(.)", r"\1", given[1:].removesuffix('"')) if given[0] == '"' else given)
            done = name.endswith("*")
            name = name.rstrip("*") + "*"
            given = quote(text, safe="'%") if done else "utf-8''" + quote(text, safe="")
        if len(name) + len(given) < _LINE_MAX - 2:      # with an equals sign, a semicolon and a blank before it
            out.append(f"{name}={given}")
    return "; ".join(out)


def _filled(text: str) -> str:
    """A header of one line, broken at blanks into lines of ``_LINE_FILLED``
    characters. A word is never broken: it may be an id or an address."""
    name, _, value = text.partition(":")
    lines, most = [f"{name}:"], _LINE_MAX           # the first word stands beside the name if it can
    for word in re.findall(r"[ \t]*[^ \t]+", value):
        if len(lines[-1]) + len(word) > most:
            lines.append("")
        lines[-1] += word
        most = _LINE_FILLED
    return "\n".join(lines)


def _lines(text: str) -> bytes:
    """A header as it is sent, when it can go out with the lines it has:
    ASCII, no control character but a tab, every line after the first a
    continuation, and none longer than mail allows; b"" when that cannot be
    said of it. A line with nothing but blanks on it, which some readers
    take for the end of the headers, is dropped."""
    lines = [line for line in re.split(r"\r?\n", text) if line.strip()]
    if (any(line[:1] not in (" ", "\t") for line in lines[1:]) or any(len(line) > _LINE_MAX for line in lines)
            or any(re.search(r"[^\t\x20-\x7e]", line) for line in lines)):
        return b""
    return "".join(f"{line}\n" for line in lines).encode("ascii")


def _headers(ours: Sequence[Tuple[str, str]]) -> bytes:
    """The headers set here, each on lines of its own; one with nothing to
    say is left out."""
    return b"".join(_lines(_filled(_in_ascii(f"{name}: {one_line(value)}"))) for name, value in ours if value)


def _as_it_came(name: str, value: str) -> bytes:
    """A header that a message came with. It goes out as it came, its lines
    broken where they were: ids, addresses and signatures are not text to
    be rearranged. One that may not go that way (``_lines``) goes as one
    line of readable text broken into lines that may, and one that cannot
    be sent that way either, for a word longer than a line, is left out.
    So the message goes, whatever its headers hold, and every line of them
    is a header or the continuation of one."""
    as_it_is = _lines(f"{name}: {value}")
    if as_it_is:
        return as_it_is
    value = re.sub(r"\r?\n(?=[ \t])", "", value)
    if name.lower() in ("content-type", "content-disposition"):
        value = _with_parameters(value)
    return _headers([(name, value)])


def _quote_display(text: str) -> str:
    cleaned = re.sub(r'[\r\n"\\]', "", text or "").strip()
    return f'"{cleaned}"' if cleaned else '""'


def build_notice(*, from_address: str, from_display: str, to_address: str,
                 subject: str, body: str, list_local: str) -> bytes:
    """A small system-generated message (quarantine digest, test message).

    Marked auto-generated and given our list header so a reply or a forward
    of it can never be relayed back through a list.
    """
    content = EmailMessage()
    content.set_content(whole_text(body))
    return _headers([
        ("From", _mailbox(from_display, from_address)),
        ("To", _mailbox("", to_address)),
        ("Subject", _text(subject)),
        ("Message-ID", make_msgid(domain=from_address.partition("@")[2] or None)),
        ("Auto-Submitted", "auto-generated"),
        ("Precedence", "list"),
        ("X-Breakside-List", list_local),
    ]) + content.as_bytes()
