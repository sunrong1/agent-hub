"""判分链的夜间折扣感知：22:00-08:00 自动切到阿里云 4 折链。"""
import datetime as dt

from hub import score

TZ = dt.timezone(dt.timedelta(hours=8))


def test_night_window_boundaries():
    assert score._night_window(dt.datetime(2026, 12, 9, 22, 0, tzinfo=TZ))
    assert score._night_window(dt.datetime(2026, 12, 9, 23, 59, tzinfo=TZ))
    assert score._night_window(dt.datetime(2026, 12, 10, 7, 59, tzinfo=TZ))
    assert not score._night_window(dt.datetime(2026, 12, 10, 8, 0, tzinfo=TZ))
    assert not score._night_window(dt.datetime(2026, 12, 9, 21, 59, tzinfo=TZ))


def test_chain_uses_night_spec_inside_window(monkeypatch):
    monkeypatch.setenv("HUB_JUDGE_CHAIN", "minimax:MiniMax-M4,qwen:qwen3.8-max")
    monkeypatch.setenv("HUB_JUDGE_CHAIN_NIGHT", "qwen:qwen3.8-max,minimax:MiniMax-M4")
    monkeypatch.setattr(score, "_night_window", lambda now=None: True)
    assert [c["provider"] for c in score.chain()][:2] == ["qwen", "minimax"]


def test_chain_uses_day_spec_outside_window(monkeypatch):
    monkeypatch.setenv("HUB_JUDGE_CHAIN", "minimax:MiniMax-M4,qwen:qwen3.8-max")
    monkeypatch.setenv("HUB_JUDGE_CHAIN_NIGHT", "qwen:qwen3.8-max,minimax:MiniMax-M4")
    monkeypatch.setattr(score, "_night_window", lambda now=None: False)
    assert [c["provider"] for c in score.chain()][:2] == ["minimax", "qwen"]
