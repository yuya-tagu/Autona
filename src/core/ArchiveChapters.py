"""The archive clipper's YouTube chapters of the whole stream (ADR-006): the
chapter text an operator pastes into the description of the stream's archive,
made from a job's confirmed sets (ArchiveReview.ExportSets) -- one chapter at
each set's IN, named "<round> <p1> vs <p2>" (never the score or the
characters: the archive's viewers have not seen the sets yet).

Pure: nothing is read at import and no Qt. YouTube takes the chapters of a
description when the first one is 0:00, there are at least 3, they ascend and
each one lasts at least 10 seconds (MIN_GAP); ``valid`` says whether the text
meets them and ``problems`` why not / what was changed:

- ``no_confirmed``: no confirmed set (no chapters);
- ``too_few``: fewer than 3 chapters (the text is still given);
- ``merged``: a chapter closer than MIN_GAP to the one before it, or to the
  end of the video, was left out (it belongs to the chapter before it);
- ``too_long``: the text is over TEXT_MAX characters (a YouTube description's
  limit; the text is still given, whole).

An angle bracket is not taken in a description: ``<`` and ``>`` in a name
are written as the full-width ``＜`` and ``＞``.
"""

MIN_GAP = 10
MIN_CHAPTERS = 3
OPENING_DEFAULT = "Opening"
OPENING_MAX = 60
TEXT_MAX = 5000

NO_CONFIRMED = "no_confirmed"
TOO_FEW = "too_few"
MERGED = "merged"
TOO_LONG = "too_long"


def FormatClock(seconds, withHours):
    """YouTube's time: ``M:SS`` (minutes not padded), or ``H:MM:SS`` with
    `withHours`; the seconds truncated to a whole number."""
    total = max(0, int(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if withHours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{total // 60}:{secs:02d}"


def _Line(value):
    """`value` as one line of text: line breaks and runs of blanks become one
    space, the ends are trimmed, an angle bracket is made full-width ("" for
    what is not text)."""
    if not isinstance(value, str):
        return ""
    return " ".join(value.split()).replace("<", "＜").replace(">", "＞")


def _Opening(opening):
    text = _Line(opening)[:OPENING_MAX].strip()
    return text or OPENING_DEFAULT


def _Label(row):
    """The chapter's name for confirmed set `row` (ExportSets' shape)."""
    result = row.get("set")
    result = result if isinstance(result, dict) else {}
    p1, p2 = _Line(result.get("p1")), _Line(result.get("p2"))
    if not p1 and not p2:
        return f"Set {row.get('no')}"
    # One name given: just that one, not "Kappa vs ".
    versus = f"{p1} vs {p2}" if p1 and p2 else p1 or p2
    round_ = _Line(result.get("round"))
    return f"{round_} {versus}" if round_ else versus


def _Seconds(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) \
        and value == value and value not in (float("inf"), float("-inf"))


def Build(sets, duration=None, opening=OPENING_DEFAULT):
    """The chapters of `sets` (ExportSets' return: the confirmed sets as
    reviewed) -> {"chapters": [{"at": whole seconds, "label"}], "text": the
    lines "<time> <label>" joined by a line feed (no trailing one; "" for no
    chapter), "valid": whether YouTube takes it, "problems": [codes]}.
    `duration` is the video's length when known (a chapter too near its end
    is left out); `opening` names the chapter at 0:00 the first set leaves
    room for."""
    problems = []

    def note(code):
        if code not in problems:
            problems.append(code)

    rows = [row for row in sets or [] if isinstance(row, dict)
            and _Seconds(row.get("start"))]
    if not rows:
        return {"chapters": [], "text": "", "valid": False,
                "problems": [NO_CONFIRMED]}

    adopted = []
    for row in sorted(rows, key=lambda r: r["start"]):
        at = max(0, int(row["start"]))
        # The first set near the start is 0:00 itself: the ones after it
        # are measured from there.
        if not adopted and at < MIN_GAP:
            at = 0
        if adopted and at - adopted[-1]["at"] < MIN_GAP:
            note(MERGED)
            continue
        adopted.append({"at": at, "label": _Label(row)})

    setCount = len(adopted)
    if adopted[0]["at"] > 0:
        adopted.insert(0, {"at": 0, "label": _Opening(opening)})

    # The end's guard counts the sets' chapters (the opening is not one).
    if _Seconds(duration) and duration > 0 and setCount > 1 \
            and adopted[-1]["at"] > duration - MIN_GAP:
        adopted.pop()
        note(MERGED)

    withHours = any(chapter["at"] >= 3600 for chapter in adopted)
    text = "\n".join(f"{FormatClock(chapter['at'], withHours)} "
                     f"{chapter['label']}" for chapter in adopted)
    if len(adopted) < MIN_CHAPTERS:
        note(TOO_FEW)
    if len(text) > TEXT_MAX:
        note(TOO_LONG)
    ascending = all(later["at"] - earlier["at"] >= MIN_GAP
                    for earlier, later in zip(adopted, adopted[1:]))
    valid = len(adopted) >= MIN_CHAPTERS and adopted[0]["at"] == 0 \
        and ascending and len(text) <= TEXT_MAX
    return {"chapters": adopted, "text": text, "valid": valid,
            "problems": problems}
