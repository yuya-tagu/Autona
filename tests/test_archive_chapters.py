"""The archive clipper's YouTube chapters (core/ArchiveChapters.py): the
time's format, the chapters of the confirmed sets, YouTube's conditions
(0:00 first, 3 or more, 10 s apart) and the text. Pure: no job, no worker.
The service's and the route's side is tests/test_archive_jobs.py.
"""
import pytest

from src.core import ArchiveChapters as chapters
from src.core.ArchiveChapters import Build, FormatClock


def _set(no, start, p1="A", p2="B", round_="Winners", **extra):
    return {"no": no, "start": start, "end": start + 300.0,
            "set": {"round": round_, "p1": p1, "p2": p2, "s1": 3, "s2": 1,
                    "c1": "Mario", "c2": "Luigi",
                    "games": [{"c1": "Mario", "c2": "Luigi"}]},
            **extra}


def _lines(result):
    return result["text"].split("\n") if result["text"] else []


@pytest.mark.parametrize("seconds, hours, expected", [
    (0, False, "0:00"),
    (5, False, "0:05"),
    (65.9, False, "1:05"),
    (600, False, "10:00"),
    (3599, False, "59:59"),
    (0, True, "0:00:00"),
    (3600, True, "1:00:00"),
    (3725.5, True, "1:02:05"),
    (36000, True, "10:00:00"),
    (-3, False, "0:00"),
])
def test_format_clock(seconds, hours, expected):
    assert FormatClock(seconds, hours) == expected


def test_no_confirmed_sets_gives_nothing():
    for given in ([], None):
        assert Build(given) == {"chapters": [], "text": "", "valid": False,
                                "problems": ["no_confirmed"]}


def test_a_stream_that_starts_late_gets_an_opening_chapter():
    result = Build([_set(1, 120), _set(2, 600), _set(3, 1200, "C", "D")])
    assert _lines(result) == ["0:00 Opening", "2:00 Winners A vs B",
                              "10:00 Winners A vs B",
                              "20:00 Winners C vs D"]
    assert result["valid"] is True and result["problems"] == []
    assert [c["at"] for c in result["chapters"]] == [0, 120, 600, 1200]


def test_the_first_set_near_the_start_takes_0_00():
    result = Build([_set(1, 7.9), _set(2, 600), _set(3, 1200)])
    assert [c["at"] for c in result["chapters"]] == [0, 600, 1200]
    assert _lines(result)[0] == "0:00 Winners A vs B"
    assert result["valid"] is True


def test_sets_are_ordered_by_their_start_and_truncated():
    result = Build([_set(2, 700.9, "C", "D"), _set(1, 100.2, "A", "B"),
                    _set(3, 400.5, "E", "F")])
    assert [c["at"] for c in result["chapters"]] == [0, 100, 400, 700]
    assert [c["label"] for c in result["chapters"]][1:] == [
        "Winners A vs B", "Winners E vs F", "Winners C vs D"]


def test_a_set_under_10_seconds_after_the_one_before_is_merged_into_it():
    result = Build([_set(1, 100), _set(2, 109.9, "C", "D"), _set(3, 200),
                    _set(4, 300)])
    assert [c["at"] for c in result["chapters"]] == [0, 100, 200, 300]
    assert "C vs D" not in result["text"]
    assert result["problems"] == ["merged"]
    # Exactly 10 s is kept.
    kept = Build([_set(1, 100), _set(2, 110), _set(3, 200)])
    assert [c["at"] for c in kept["chapters"]] == [0, 100, 110, 200]
    assert kept["problems"] == []


@pytest.mark.parametrize("duration, last", [
    (None, 1000), (0, 1000), (1005, 800), (1010, 1000), (2000, 1000)])
def test_a_chapter_within_10_seconds_of_the_end_is_left_out(duration, last):
    # (A duration that is not positive or not given is not used.)
    result = Build([_set(1, 400), _set(2, 800), _set(3, 1000)], duration)
    assert result["chapters"][-1]["at"] == last


def test_the_end_does_not_take_the_only_set_s_chapter():
    # One set: its chapter stays whatever the end (with the opening: 2).
    result = Build([_set(1, 95)], duration=100)
    assert [c["at"] for c in result["chapters"]] == [0, 95]
    assert result["problems"] == ["too_few"]
    # Two sets: the one near the end goes.
    near = Build([_set(1, 50), _set(2, 95)], duration=100)
    assert [c["at"] for c in near["chapters"]] == [0, 50]
    assert near["problems"] == ["merged", "too_few"]
    only = Build([_set(1, 5)], duration=8)
    assert [c["at"] for c in only["chapters"]] == [0]
    assert only["problems"] == ["too_few"]


def test_over_an_hour_every_line_has_hours():
    result = Build([_set(1, 100), _set(2, 3600), _set(3, 7325)])
    assert _lines(result) == ["0:00:00 Opening",
                              "0:01:40 Winners A vs B",
                              "1:00:00 Winners A vs B",
                              "2:02:05 Winners A vs B"]
    under = Build([_set(1, 100), _set(2, 3599), _set(3, 3000)])
    assert all(len(line.split(" ")[0].split(":")) == 2
               for line in _lines(under))


def test_a_set_with_no_result_is_named_by_its_number():
    bare = {"no": 7, "start": 300.0, "end": 400.0, "set": None}
    empty = {"no": 8, "start": 500.0, "end": 600.0,
             "set": {"round": "Final", "p1": "", "p2": "  "}}
    result = Build([_set(1, 100), bare, empty])
    assert [c["label"] for c in result["chapters"]] == [
        "Opening", "Winners A vs B", "Set 7", "Set 8"]


def test_the_name_has_no_round_when_there_is_none():
    for round_ in ("", None, "   "):
        result = Build([_set(1, 100, round_=round_)])
        assert result["chapters"][1]["label"] == "A vs B"


def test_the_label_folds_line_breaks_and_blanks():
    result = Build([_set(1, 100, "  Team \n  Red ", "B\t\tC",
                         round_="Grand\r\nFinal")])
    assert result["chapters"][1]["label"] == "Grand Final Team Red vs B C"


def test_the_score_and_the_characters_are_not_in_the_text():
    result = Build([_set(1, 100), _set(2, 500), _set(3, 900)])
    for secret in ("3-1", "Mario", "Luigi"):
        assert secret not in result["text"]


@pytest.mark.parametrize("count, problems, valid", [
    (1, ["too_few"], False), (2, ["too_few"], False),
    (3, [], True), (4, [], True)])
def test_youtube_wants_three_chapters(count, problems, valid):
    # Starting at 0 the sets are the chapters (no opening is added).
    result = Build([_set(n + 1, n * 300) for n in range(count)])
    assert len(result["chapters"]) == count
    assert result["problems"] == problems
    assert result["valid"] is valid
    # Too few still gives its text.
    assert len(_lines(result)) == count


def test_the_opening_counts_toward_the_three():
    result = Build([_set(1, 100), _set(2, 500)])
    assert len(result["chapters"]) == 3 and result["valid"] is True


@pytest.mark.parametrize("given, expected", [
    (None, "Opening"), ("", "Opening"), ("   ", "Opening"),
    (" Stream start ", "Stream start"), ("A\nB", "A B"),
    ("x" * 80, "x" * 60), (5, "Opening")])
def test_the_opening_s_name(given, expected):
    assert Build([_set(1, 100)], opening=given)["chapters"][0]["label"] \
        == expected


def test_the_default_opening_is_the_constant():
    assert chapters.OPENING_DEFAULT == "Opening"
    assert Build([_set(1, 100)])["chapters"][0]["label"] == "Opening"


def test_the_text_has_no_trailing_line_break():
    result = Build([_set(1, 100), _set(2, 500)])
    assert not result["text"].endswith("\n")
    assert result["text"].count("\n") == len(result["chapters"]) - 1


def test_the_first_set_near_the_start_is_the_base_of_the_gaps():
    # 5 s becomes 0:00, and 12 s is 12 s after it: both are kept.
    result = Build([_set(1, 5), _set(2, 12)])
    assert [c["at"] for c in result["chapters"]] == [0, 12]
    assert result["problems"] == ["too_few"]
    # 9 s after the first at 0:00 is still too near.
    merged = Build([_set(1, 5), _set(2, 9)])
    assert [c["at"] for c in merged["chapters"]] == [0]
    assert merged["problems"] == ["merged", "too_few"]


@pytest.mark.parametrize("start", [None, "100", True, False, float("nan"),
                                   float("inf"), [1]])
def test_a_row_with_no_usable_start_is_left_out(start):
    result = Build([_set(1, 100), {"no": 2, "start": start, "set": {}},
                    "not a row", None])
    assert [c["at"] for c in result["chapters"]] == [0, 100]
    assert Build([{"no": 1, "start": start}]) == {
        "chapters": [], "text": "", "valid": False,
        "problems": ["no_confirmed"]}


def test_the_same_start_is_merged_and_a_negative_start_is_0():
    result = Build([_set(1, 100), _set(2, 100.5, "C", "D"), _set(3, 300)])
    assert [c["at"] for c in result["chapters"]] == [0, 100, 300]
    assert result["problems"] == ["merged"]
    negative = Build([_set(1, -30), _set(2, 600), _set(3, 1200)])
    assert [c["at"] for c in negative["chapters"]] == [0, 600, 1200]
    assert negative["valid"] is True


def test_a_problem_is_told_once():
    # Two merges and too few chapters: each code once.
    result = Build([_set(1, 100), _set(2, 101), _set(3, 102)])
    assert result["problems"] == ["merged", "too_few"]


def test_an_angle_bracket_is_made_full_width():
    result = Build([_set(1, 100, "<b>A</b>", "B>C", round_="W<F")],
                   opening="<Start>")
    assert result["text"] == "\n".join([
        "0:00 ＜Start＞", "1:40 W＜F ＜b＞A＜/b＞ vs B＞C"])
    assert "<" not in result["text"] and ">" not in result["text"]


@pytest.mark.parametrize("p1, p2, expected", [
    ("Kappa", "", "Winners Kappa"), ("", "Mu", "Winners Mu"),
    ("Kappa", "Mu", "Winners Kappa vs Mu"), ("", "", "Set 1")])
def test_one_name_given_is_shown_alone(p1, p2, expected):
    assert Build([_set(1, 100, p1, p2)])["chapters"][1]["label"] == expected


def test_a_text_over_5000_characters_is_too_long_and_whole():
    assert chapters.TEXT_MAX == 5000
    name = "x" * 40
    sets = [_set(n + 1, n * 20, name, name) for n in range(70)]
    result = Build(sets)
    assert len(result["text"]) > 5000
    assert result["valid"] is False and "too_long" in result["problems"]
    assert len(_lines(result)) == len(result["chapters"]) == 70
    short = Build(sets[:10])
    assert short["valid"] is True and short["problems"] == []
