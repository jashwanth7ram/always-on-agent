import pytest

from assistant.runtime.runs import calculate_retry_delay


@pytest.mark.parametrize(
    "attempt, seconds",
    [(1, 5), (2, 10), (3, 20), (4, 40), (5, 80), (6, 160), (7, 300), (8, 300), (100_000, 300)],
)
def test_backoff_and_cap(attempt, seconds):
    assert calculate_retry_delay(attempt) == seconds


@pytest.mark.parametrize("attempt", [0, -1])
def test_nonpositive_attempt(attempt):
    with pytest.raises(ValueError):
        calculate_retry_delay(attempt)


def test_jitter_uses_capped_window(monkeypatch):
    from assistant.runtime import runs

    monkeypatch.setattr(runs.random, "uniform", lambda low, high: (low, high))
    assert runs.retry_delay_with_jitter(1) == (4, 5)
    assert runs.retry_delay_with_jitter(1000) == (240, 300)
