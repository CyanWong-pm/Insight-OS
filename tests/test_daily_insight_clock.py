from datetime import date, datetime

import pytest

from insight_os.app import daily_insights, daily_insight_clock
from insight_os.app.daily_brief import BEIJING, BOARDS, DailyBrief
from insight_os.app.daily_insight_clock import InsightClock
from insight_os.app.store import AppStore


def test_precollect_then_start_domains_at_six_and_publish_at_six_thirty(tmp_path, monkeypatch):
    current = [datetime(2026,11,24,4,44,tzinfo=BEIJING)]
    calls = []
    def collect(key, *_):
        calls.append(key)
        return {"status":"ok", "sources":[], "method":"public feed", "items":[{"id":key, "title":key}]}
    store = AppStore(tmp_path)
    brief = DailyBrief(store,dict,clock=lambda:current[0],collect=collect)
    clock = InsightClock(brief)
    def run(store, root, day, boards, **options):
        return {"date":day,"boards":list(boards)}
    monkeypatch.setattr(daily_insights,"prepare_insights",run)
    assert brief.prepare()["state"] == "not_due"
    current[0] = current[0].replace(minute=45)
    assert set(brief.prepare()["updated"]) == {"blogs","paper"}
    assert not brief.view()["boards"]
    current[0] = current[0].replace(hour=5,minute=30)
    assert brief.prepare()["state"] == "prepared"
    assert sorted(calls) == sorted(BOARDS)
    current[0] = current[0].replace(minute=59)
    assert clock.run_morning()["state"] == "not_due"
    current[0] = current[0].replace(hour=6,minute=0)
    assert clock.run_morning() == {"date":"2026-11-24","boards":list(BOARDS)}
    with pytest.raises(KeyError):
        clock.request(date(2026,11,24),"paper","paper")
    current[0] = current[0].replace(minute=30)
    assert brief.published_item(current[0].date(),"paper","paper")["title"] == "paper"
    clock.request(current[0].date(),"paper","paper")
    clock.request(current[0].date(),"paper","paper")
    assert clock.detail(current[0].date(),"paper","paper")["requested"]
    assert clock.run_request()
    assert not clock.run_request()


def test_manual_long_article_continues_after_restart_without_repeated_clicks(tmp_path, monkeypatch):
    current = datetime(2026, 11, 24, 7, tzinfo=BEIJING)
    store = AppStore(tmp_path)
    brief = DailyBrief(store, dict, clock=lambda: current)
    monkeypatch.setattr(brief, "published_item", lambda *args, **kwargs: {"id": "article", "title": "Article"})
    clock = InsightClock(brief)
    day = date(2026, 11, 23)
    current_epoch = [1000]
    attempts = []
    def run(*args, **kwargs):
        assert kwargs["continue_translation"]
        attempts.append(1)
        return {"blogs": {"partial" if len(attempts) == 1 else "ready": 1}}
    def report(*args):
        return {"translation": {"translated": len(attempts), "pending": len(attempts) < 2}, "next_retry_at": 1060}
    monkeypatch.setattr(daily_insights, "prepare_insights", run)
    monkeypatch.setattr(daily_insights, "get_insight", report)
    monkeypatch.setattr(daily_insight_clock, "time", lambda: current_epoch[0])
    clock.request(day, "blogs", "article")
    assert clock.run_request()
    clock = InsightClock(brief)
    clock.request(day, "blogs", "article")
    assert not clock.run_request()
    assert clock.detail(day, "blogs", "article")["requested"]
    current_epoch[0] = 1060
    assert clock.run_request()
    assert len(attempts) == 2
    assert not clock.detail(day, "blogs", "article")["requested"]
