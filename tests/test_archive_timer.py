"""Synthetic worker caches only. No recording, model or worker installation."""
import json

import pytest

from src.core import ArchiveTimer as timer


def _frame(seconds, colon=True):
    # Render the three digits on the downsampled grid, with variable
    # contrast. No scoreboard, game characters or start animation.
    image = bytearray(timer.FRAME)
    minute, sec = divmod(seconds, 60)

    def draw(x, y, width, pattern):
        for i, value in enumerate(pattern):
            image[(y + i // width) * 320 + x + i % width] = (
                20 + (seconds % 10) + int(value) * 26)

    if colon:
        draw(283, 10, 4, timer._COLON[0])
    draw(277, 9, 7, timer._MINUTES[minute])
    draw(287, 9, 7, timer._TENS[sec // 10])
    draw(294, 9, 6, timer._UNITS[sec % 10])
    return image


def _camera(i):
    # Bright, moving right corner, enough to fool the old detector.
    return bytes([255 if i % 2 else 202]) * timer.FRAME


def _cache(folder, values, source="video", step=2):
    folder.mkdir(exist_ok=True)
    meta = {"source": source, "version": 2, "step": step, "w": 320, "h": 180}
    (folder / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    header = ("{'descr': '|u1', 'fortran_order': False, 'shape': "
              f"({len(values)}, 180, 320), }}").ljust(117) + "\n"
    with (folder / "p1.npy").open("wb") as f:
        f.write(b"\x93NUMPY\x01\x00\x76\x00" + header.encode())
        for i, value in enumerate(values):
            f.write(_camera(i) if value is None else _frame(value))
    return {"source": source, "games": [[0, len(values) * 2]]}


def test_clock_needs_colon_digits_and_a_countdown():
    for value in range(60):
        assert timer._Seconds(_frame(360 + value), 9 * 320) == value
    assert timer._Seconds(_frame(392, colon=False), 9 * 320) is None
    assert timer._Seconds(_camera(1), 9 * 320) is None
    assert timer._Countdown([4, 2, 0, 58]) == [True] * 4
    assert timer._Countdown([4, 2, None, 58]) == [True, True, False, True]
    assert timer._Countdown([4, 19, 0, 57]) == [True, False, True, True]
    assert timer._Countdown([2, 0, 57, 55]) == [True] * 4
    for bad in ([59] * 4, [12, 14, 16, 18], [11, 10, 9, 8], [4, 2, 54, 52]):
        assert not any(timer._Countdown(bad))


def test_remove_camera_and_frozen_clock_keep_the_minimum_game(tmp_path):
    values = [None] * 39 + list(range(420, 380, -2)) + [200] * 26
    sets = _cache(tmp_path, values)
    sets["games"] = [[0, 78], [78, 118], [118, 170]]
    assert timer.Detect(tmp_path, sets, lambda: False) == [[], [[78, 118]], []]
    sets = _cache(tmp_path, list(range(420, 382, -2)) + [None] * 10)
    assert timer.Detect(tmp_path, sets, lambda: False) == [[]]


@pytest.mark.parametrize("gap,restart,expected", [
    (3, 420, [[0, 106]]),  # a six-second gap is bridged
    (7, 354, [[0, 114]]),  # camera briefly hid the continuing game
    (7, 372, [[0, 114]]),  # pause
    (7, 391, [[0, 114]]),  # 19 s jump
    (7, 392, [[0, 50], [64, 114]]),  # 20 s jump
    (7, 420, [[0, 50], [64, 114]]),
])
def test_split_only_on_a_verified_reset(tmp_path, gap, restart, expected):
    values = list(range(420, 370, -2)) + [None] * gap + list(range(restart, restart - 50, -2))
    sets = _cache(tmp_path, values)
    assert timer.Detect(tmp_path, sets, lambda: False) == [expected]


def test_cache_compatibility_and_cancellation(tmp_path):
    sets = _cache(tmp_path, [None] * 30, step=4)
    with pytest.raises(ValueError):
        timer.Detect(tmp_path, sets, lambda: False)
    sets = _cache(tmp_path, [None] * 30)
    assert timer.Detect(tmp_path, sets, lambda: True) is None
    with pytest.raises(ValueError):
        timer.Detect(tmp_path, dict(sets, games=[[0, 62]]), lambda: False)
    with pytest.raises(ValueError):
        timer.Detect(tmp_path, dict(sets, source="other"), lambda: False)
    path = tmp_path / "p1.npy"
    with path.open("rb+") as f:
        f.truncate(137)
    with pytest.raises(ValueError):
        timer.Detect(tmp_path, sets, lambda: False)
    path.write_bytes(b"not an NPY file")
    with pytest.raises(ValueError):
        timer.Detect(tmp_path, sets, lambda: False)


def test_rebuild_ranges_without_renumbering_edits_or_losing_results():
    games = [[4, 64], [90, 240], [270, 350]]
    a = {"p1": "A", "p2": "B", "s1": 1, "s2": 0}
    b = {"p1": "C", "p2": "D", "s1": 2, "s2": 1}
    rows = [
        dict(no=1, games=1, game_spans=games[:1], set=a),
        dict(no=2, games=2, game_spans=games[1:], game_starts=[90, 270],
             start=80, end=365, corrected_games=[1, 2], set=b,
             reason="ゲーム数不一致（検出 2 / スコア合計 3）", matched=True, needs_review=True)]
    ocr = [{"names": {name: 0.9}, "samples": 10} for name in "abc"]
    sets = dict(sets=rows, duration=360, games=games, games_ocr=ocr)
    output = timer.Apply(sets, [[], [[96, 156], [180, 240]], [[272, 350]]])
    assert len(output["sets"]) == 1
    row = output["sets"][0]
    assert row["no"] == 2 and row["corrected_games"] == [1, 2, 3]
    assert row["game_starts"] == [96, 180, 272]
    assert row["game_spans"] == output["games"]
    assert (row["start"], row["end"]) == (86, 360)
    assert row["games"] == 3 and not row["needs_review"] and not row["reason"]
    assert output["unused_sets"] == [a]
    assert output["games_ocr"] == [{"names": {"b": 0.9}}] * 2 + [ocr[2]]
    assert rows[1]["games"] == 2
    assert timer.Apply(sets, [[], [], []])["sets"] == []


def test_mc_is_not_used_to_make_the_reported_score_fit():
    games = [[10, 160], [190, 360], [410, 488]]
    result = dict(p1="A", p2="B", s1=2, s2=1)
    row = dict(no=1, games=3, start=0, end=503, game_spans=games, set=result,
               matched=True, thumb="mc.jpg", thumb_time=460, title="A vs B")
    output = timer.Apply(dict(sets=[row], duration=510, games=games),
                         [[games[0]], [games[1]], []])
    updated = output["sets"][0]
    assert updated["end"] == 375 and updated["games"] == 2
    assert updated["needs_review"] and not updated["matched"]
    assert updated["set"] is None and output["unused_sets"] == [result]
    assert not updated["title"] and "thumb" not in updated
