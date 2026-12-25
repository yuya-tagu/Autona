"""Validate vodsplit's candidate games with the fixed, top-right game clock.

Read only the tiny timer patches of the worker's cached 320x180 frames.
No video decoding, general OCR, or recognition of tournament transitions.
All times outside _Games are seconds. Inside it one sample is two seconds.
"""
import json
import math
import mmap
import os
import re
from itertools import combinations

STEP = 2
BRIDGE = 6
MIN_GAME = 40
RESET = 20
SIMILARITY = 0.70
FRAME = 320 * 180

# Small quantized contrast profiles (0..8, row major) for the fixed HUD
# after downsampling. The two seconds digits have different subpixel
# positions. The minute shares the tens grid. No hundredths are needed.
_COLON = ("43343873265322241872",)
_TENS = (
    "256663236436424632652463265246326523654642",
    "325743326774333457433423743343374334337433",
    "356664235436523224652425653335642233665542",
    "366663224346424246623426663332236523645642",
    "323662232666222544623363563246666523445642",
    "366663236433223656523355464222226523654642",
)
_UNITS = (
    "366642562562551363551363551462464551",
    "236624366624256624315624425624425623",
    "366662462463222562236642365212465552",
    "466652342662235642336642221562564662",
    "315642246642263642542641666663334652",
    "466652463322565532454562120363564562",
    "366662551231555531564562550263463462",
    "566663334652315623326424246334256243",
    "365641461451265641365651551462553462",
    "466642651462651462466662133462442551",
)
_MINUTES = _TENS + (
    "256663246324225655422565564146226523644641",
    "377774324466324237432526624343753433474232",
)


def _Profiles(patterns):
    # Center the references once. Their zero sum removes the background
    # level from the dot product without normalizing every input pixel.
    profiles = []
    for pattern in patterns:
        values = list(map(int, pattern))
        total = sum(values)
        centered = tuple(v * len(values) - total for v in values)
        profiles.append((centered, math.sqrt(math.sumprod(centered, centered))))
    return profiles


COLON = _Profiles(_COLON)
TENS = _Profiles(_TENS)
UNITS = _Profiles(_UNITS)
MINUTES = _Profiles(_MINUTES)


def _Match(pixels, profiles):
    """Highest normalized correlation above the threshold, or None."""
    energy = math.sumprod(pixels, pixels) - sum(pixels) ** 2 / len(pixels)
    if energy <= 0:
        return None
    best = SIMILARITY * math.sqrt(energy)
    digit = None
    for index, (pattern, magnitude) in enumerate(profiles):
        score = math.sumprod(pixels, pattern) / magnitude
        if score >= best:
            best, digit = score, index
    return digit


def _Patch(frames, base, x, width, height=6):
    return b"".join(frames[i:i + width] for i in
                    range(base + x, base + x + height * 320, 320))


def _Seconds(frames, base):
    # Within the worker's x=272..317, y=3..14 region. Read the small
    # colon first so most camera frames cost only one correlation.
    if _Match(_Patch(frames, base + 320, 283, 4, 5), COLON) is None:
        return None
    tens = _Match(_Patch(frames, base, 287, 7), TENS)
    units = _Match(_Patch(frames, base, 294, 6), UNITS)
    if tens is None or units is None:
        return None
    return tens * 10 + units


def _Countdown(seconds):
    """Mark only the inliers of a 3-of-4 countdown, including 02, 00, 58.

    Remaining seconds + elapsed time is constant modulo 60. Allow one
    second of spread, not a one-second drift at every successive step.
    """
    phase = [None if v is None else (v + i * STEP) % 60
             for i, v in enumerate(seconds)]
    valid = [False] * len(phase)
    for i, a in enumerate(phase):
        if a is None:
            continue
        for j, k in combinations(range(i + 1, min(i + 4, len(phase))), 2):
            b, c = phase[j], phase[k]
            if b is None or c is None:
                continue
            # Unwrap relative to a, including the 59/00 boundary.
            x, y = (b - a + 30) % 60 - 30, (c - a + 30) % 60 - 30
            if max(0, x, y) - min(0, x, y) <= 1:
                valid[i] = valid[j] = valid[k] = True
    return valid


def _EdgeTime(frames, base, seconds, edge, direction):
    """Read minutes only around a possible split. Estimate the clock at
    the edge from at least three consistent readings on that side."""
    estimates = []
    for offset in range(4):
        i = edge + direction * offset
        if seconds[i] is not None:
            minute = _Match(_Patch(frames, base + i * FRAME, 277, 7), MINUTES)
            if minute is not None:
                estimates.append(60 * minute + seconds[i] + direction * offset * STEP)
    for a, b, c in combinations(sorted(estimates), 3):
        if c - a <= 2:
            return b
    return None


def _Games(frames, header, start, end, stopped):
    """Return validated game ranges within a single worker candidate."""
    base = header + (start // STEP) * FRAME + 9 * 320
    seconds = []
    for i in range((end - start) // STEP):
        if i % 128 == 0 and stopped():
            return []
        seconds.append(_Seconds(frames, base + i * FRAME))

    runs = []
    for i, tick in enumerate(_Countdown(seconds)):
        if tick:
            if not runs or (i - runs[-1][1]) * STEP > BRIDGE:
                runs.append([i, i + 1])
            else:
                runs[-1][1] = i + 1

    games = []
    for left, right in runs:
        if (right - left) * STEP < MIN_GAME:
            continue
        if games:
            # A camera cut, pause or obscured clock alone never splits a
            # game. Require a positive jump in the full minute:second clock.
            before = _EdgeTime(frames, base, seconds, games[-1][1] - 1, -1)
            after = _EdgeTime(frames, base, seconds, left, 1)
            if before is None or after is None or after - before < RESET:
                games[-1][1] = right
                continue
        games.append([left, right])
    return [[start + left * STEP, start + right * STEP] for left, right in games]


def _Header(file):
    """Accept only the worker's uncompressed, row-major uint8 NPY v1.
    Never evaluate the header or load object arrays."""
    prefix = file.read(10)
    if len(prefix) != 10 or prefix[:8] != b"\x93NUMPY\x01\x00":
        raise ValueError("unknown frame format")
    size = int.from_bytes(prefix[8:], "little")
    shape = re.fullmatch(
        rb"\{'descr': '\|u1', 'fortran_order': False, 'shape': \(([0-9]{1,9}), 180, 320\), \} *\n",
        file.read(size))
    if not shape:
        raise ValueError("unknown frame layout")
    count = int(shape[1])
    if not count or os.fstat(file.fileno()).st_size != 10 + size + count * FRAME:
        raise ValueError("incomplete frame cache")
    return 10 + size, count


def Detect(cache, sets, stopped):
    """One list of validated ranges per original game, or None on cancel."""
    with open(os.path.join(cache, "meta.json"), encoding="utf-8") as file:
        meta = json.loads(file.read(65536))
    if (meta.get("version"), meta.get("step"), meta.get("w"), meta.get("h"),
            meta.get("source")) != (2, STEP, 320, 180, sets["source"]):
        raise ValueError("incompatible frame cache")
    with open(os.path.join(cache, "p1.npy"), "rb") as file:
        header, count = _Header(file)
        previous = 0
        found = []
        with mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as frames:
            for start, end in sets["games"]:
                if (not previous <= start < end <= count * STEP
                        or start % STEP or end % STEP):
                    raise ValueError("invalid game span")
                found.append(_Games(frames, header, int(start), int(end), stopped))
                if stopped():
                    return None
                previous = end
        return found


def _UpdateRow(row, replacements, duration, unused):
    """Preserve the set number (reviews are keyed by it) and remap the
    one-based scoreboard corrections, including splits and removals."""
    spans = []
    corrected = []
    for number, old in enumerate(row["game_spans"], 1):
        for game in replacements[tuple(old)]:
            spans.append(game)
            if number in (row.get("corrected_games") or []):
                corrected.append(len(spans))
    result = row.get("set")
    if not spans:
        if result:
            unused.append(result)
        return None
    if spans == row["game_spans"]:
        return row

    # Use the worker's normal 10 s lead / 15 s tail before commentary.
    updated = dict(row, games=len(spans), game_spans=spans,
                   game_starts=[s for s, _ in spans],
                   start=max(0, spans[0][0] - 10),
                   end=min(duration, spans[-1][1] + 15))
    if "corrected_games" in row:
        updated["corrected_games"] = corrected
    if row.get("thumb_time") is not None and not any(
            a <= row["thumb_time"] < b for a, b in spans):
        updated.pop("thumb", None)
        updated.pop("thumb_time")

    # The worker aligned the original count to the tournament. If that
    # count changed, don't present an impossible score as a confirmed
    # match. Return it to the pool so either client can offer it again.
    if result and len(spans) != row["games"]:
        total = result["s1"] + result["s2"]
        if len(spans) != total:
            unused.append(result)
            updated.update(matched=False, set=None, title=None, description=None,
                           needs_review=True, reason=(
                               f"タイマーで検出したゲーム数（{len(spans)}）と"
                               f"スコア合計（{total}）が異なります。対戦結果を選び直してください。"))
            updated.pop("name_match", None)
        elif row.get("matched") and (row.get("reason") or "").startswith("ゲーム数不一致"):
            updated.update(needs_review=False, reason="")
    return updated


def Apply(sets, detected):
    """Rebuild the two parallel game lists and the set rows together.
    Do not mutate the worker output if validation or writing later fails."""
    games = sets["games"]
    rows = sets["sets"]
    if [g for row in rows for g in row["game_spans"]] != games:
        raise ValueError("inconsistent game ranges")
    replacements = dict(zip(map(tuple, games), detected, strict=True))
    unused = list(sets.get("unused_sets", []))
    revised = [_UpdateRow(row, replacements, sets["duration"], unused) for row in rows]
    output = dict(sets, sets=[row for row in revised if row is not None],
                  games=[game for group in detected for game in group], unused_sets=unused)
    if "games_ocr" in sets:
        # The name shares summarize the original game. Share them between
        # its parts for the timeline but don't multiply OCR sample counts.
        output["games_ocr"] = [
            reading if len(group) == 1 else {"names": reading["names"]}
            for reading, group in zip(sets["games_ocr"], detected, strict=True)
            for _ in group]
    return output
