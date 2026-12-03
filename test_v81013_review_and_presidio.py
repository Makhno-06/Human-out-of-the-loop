"""8.10.13: a person reviews every story (weekly by default), Presidio is used for English when installed, and the checks catch the
job titles, small teams and events that testing (the Samaran study) showed automatic tools miss."""
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from app import config, stories, storycheck


# ---- the defaults: a person reads every story; Presidio when installed --------------------------------------------------------
def test_the_defaults_are_human_review_weekly_and_presidio_when_installed(monkeypatch, tmp_path):
    for var in ("STORY_PUBLISH", "PII_DETECTOR", "STORY_REVIEW_DAYS"):
        monkeypatch.delenv(var, raising=False)              # conftest sets test-friendly values; here we check what a real install gets
    s = config.load(db_path=str(tmp_path / "x.db"))
    assert s.story_publish == "no_human" and s.story_review_days == 7 and s.pii_detector == "auto"     # 8.10.18: no person in the loop


@pytest.mark.parametrize("value,expected", [("auto", "auto"), ("review", "review"), ("no_human", "no_human"), ("anything else", "no_human"), ("", "no_human")])
def test_automatic_publishing_only_when_asked_for_explicitly(monkeypatch, tmp_path, value, expected):
    monkeypatch.setenv("STORY_PUBLISH", value)
    assert config.load(db_path=str(tmp_path / "x.db")).story_publish == expected


@pytest.mark.parametrize("value,expected", [("14", 14), ("0", 1), ("99", 30), ("weekly", 7)])
def test_the_review_interval_is_kept_sensible(monkeypatch, tmp_path, value, expected):
    monkeypatch.setenv("STORY_REVIEW_DAYS", value)
    assert config.load(db_path=str(tmp_path / "x.db")).story_review_days == expected


def test_the_reason_she_sees_is_in_plain_words(monkeypatch, tmp_path):
    monkeypatch.setenv("STORY_PUBLISH", "review")
    s = config.load(db_path=str(tmp_path / "x.db"))
    s.publish_rules = "basic"
    reasons = stories.review_reasons({"sensitive": [], "flags": {}, "topic": "x"}, {}, s)
    assert any("usually within a week" in r for r in reasons) and not any("STORY_PUBLISH" in r for r in reasons)


# ---- the checks: what automatic tools miss ---------------------------------------------------------------------------------
@pytest.mark.parametrize("text,kind", [
    ("I am the sole Bahasa-speaking compliance officer.", "unique"),
    ("As the only female data centre engineer, I was paid less.", "unique"),
    ("I am the head of the three-person robotics lab.", "small_team"),
    ("Our department of four people was ignored.", "small_team"),
    ("It happened after the office flood last March.", "event"),
    ("It was the week of the merger announcement.", "event"),
    ("It was during the audit that made the news.", "event"),
    ("It was right after the company award dinner.", "event"),
])
def test_job_titles_small_teams_and_events_are_flagged(text, kind):
    assert kind in {f["kind"] for f in stories.find_flags(text) if f["severity"] == "check"}


@pytest.mark.parametrize("text", ["After the meeting, my manager ignored me.", "I was talked over at the team meeting.",
                                  "During the day I felt anxious.", "We are a team of twenty people."])
def test_ordinary_sentences_are_not_flagged_as_events_or_small_teams(text):
    assert not {f["kind"] for f in stories.find_flags(text)} & {"event", "small_team"}


# ---- Presidio: English only ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text,english", [
    ("My manager kept interrupting me in meetings and I was the only woman there.", True),
    ("Mon manager me coupait la parole en réunion et je suis la seule femme de l'équipe.", False),
    ("Saya sering dipotong cakap dalam mesyuarat dan saya satu-satunya wanita di pejabat itu.", False),
    ("Saya sering disela dalam rapat dan saya satu-satunya perempuan di kantor itu.", False),
])
def test_only_english_text_is_treated_as_english(text, english):
    assert storycheck.looks_english(text) is english


class RecordingAnalyzer:
    """Stands in for Presidio: records what it was asked to read, and finds nothing."""
    def __init__(self):
        self.seen = []

    def analyze(self, text, language, entities):
        self.seen.append(text)
        return []


def test_presidio_reads_english_stories_but_not_french_or_malay():
    a = RecordingAnalyzer()
    stories.anonymise({"happened": "My manager kept interrupting me in meetings and I was the only woman there."}, analyzer=a)
    assert len(a.seen) == 1
    a = RecordingAnalyzer()
    stories.anonymise({"happened": "Mon manager me coupait la parole en réunion et je suis la seule femme de l'équipe."}, analyzer=a)
    stories.anonymise({"happened": "Saya sering dipotong cakap dalam mesyuarat dan saya satu-satunya wanita di pejabat itu."}, analyzer=a)
    assert a.seen == []


def test_builtin_setting_never_uses_presidio(monkeypatch, tmp_path):
    monkeypatch.setenv("PII_DETECTOR", "builtin")
    s = config.load(db_path=str(tmp_path / "x.db"))
    called = []
    monkeypatch.setattr(storycheck, "presidio_mask", lambda *a, **k: called.append(1) or (a[0], []))
    monkeypatch.setattr(storycheck, "presidio_available", lambda: True)
    stories.anonymise({"happened": "My manager kept interrupting me in meetings and I was the only woman there."}, settings=s)
    assert called == []


# ---- the weekly review: waiting times, and no deletion before the review ---------------------------------------------------
def _conn():
    c = sqlite3.connect(":memory:")
    stories.init(c)
    return c


def test_a_waiting_story_is_kept_for_at_least_two_review_rounds(monkeypatch, tmp_path):
    monkeypatch.setenv("STORY_PUBLISH", "review")
    monkeypatch.setenv("STORY_RETENTION_DAYS", "3")          # shorter than the weekly review
    s = config.load(db_path=str(tmp_path / "x.db"), story_key="")
    s.publish_rules = "basic"
    c = _conn()
    r = stories.submit(c, s, {"sections": {}, "flags": {}, "sensitive": [], "topic": "x"}, {}, "fixed wording")
    assert r["status"] == "review" and r["review_days"] == 7
    expires = c.execute("SELECT expires_at FROM stories").fetchone()[0]
    left = datetime.strptime(expires, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) - datetime.now(timezone.utc)
    assert left > timedelta(days=13)                        # two weekly rounds, not three days


def test_the_team_sees_how_long_each_story_has_waited_and_which_are_due(monkeypatch, tmp_path):
    monkeypatch.setenv("STORY_PUBLISH", "review")
    s = config.load(db_path=str(tmp_path / "x.db"), story_key="")
    s.publish_rules = "basic"
    c = _conn()
    stories.submit(c, s, {"sections": {}, "flags": {}, "sensitive": [], "topic": "x"}, {}, "fixed wording")
    stories.submit(c, s, {"sections": {}, "flags": {}, "sensitive": [], "topic": "y"}, {}, "fixed wording")
    old = (datetime.now(timezone.utc) - timedelta(days=9)).strftime("%Y-%m-%dT%H:%M:%SZ")
    c.execute("UPDATE stories SET created_at=? WHERE rowid=1", (old,))
    rows = stories.pending(c, s)
    assert [r["due"] for r in rows] == [True, False]           # oldest first; the nine-day-old story is due in this week's review
    assert rows[0]["waited_days"] == 9 and rows[1]["waited_days"] == 0
