"""SQL connect retry: transient connect failures are retried, everything else fails fast."""
import mssql_python
import pytest

from biddesk import db


@pytest.fixture
def sleeps(monkeypatch):
    calls = []
    monkeypatch.setattr(db, "_sleep", calls.append)
    return calls


def test_retries_a_resuming_database_then_connects(monkeypatch, sleeps):
    attempts = iter([mssql_python.OperationalError("TCP Provider: Timeout error [258]", "ddbc"),
                     mssql_python.OperationalError("Database is not currently available (40613)", "ddbc"),
                     "conn"])

    def fake():
        a = next(attempts)
        if isinstance(a, Exception):
            raise a
        return a
    monkeypatch.setattr(db, "_connect_once", fake)
    assert db.connect() == "conn"
    assert sleeps == [2, 4]


def test_gives_up_after_the_backoff_budget(monkeypatch, sleeps):
    def fake():
        raise mssql_python.OperationalError("timeout", "ddbc")
    monkeypatch.setattr(db, "_connect_once", fake)
    with pytest.raises(mssql_python.OperationalError):
        db.connect()
    assert sleeps == list(db.CONNECT_BACKOFF_S)


def test_does_not_retry_non_transient_errors(monkeypatch, sleeps):
    def fake():
        raise mssql_python.InterfaceError("bad connection string", "ddbc")
    monkeypatch.setattr(db, "_connect_once", fake)
    with pytest.raises(mssql_python.InterfaceError):
        db.connect()
    assert sleeps == []


def test_cost_prices_cached_input_at_the_cached_rate():
    from biddesk.pipeline import estimate_cost
    # 10,000 input of which 8,000 cached, 1,000 output
    assert estimate_cost({"input_token_count": 10_000, "cache_read_input_token_count": 8_000,
                          "output_token_count": 1_000}) == pytest.approx((2_000 * 0.40 + 8_000 * 0.10 + 1_000 * 1.60) / 1e6)
    assert estimate_cost({"input_token_count": 1_000_000}) == pytest.approx(0.40)  # no cache info: list price


def test_cost_is_unknown_for_an_unpriced_model_rather_than_wrong():
    from biddesk.pipeline import estimate_cost
    assert estimate_cost({"input_token_count": 1_000_000}, "some-candidate-model") is None
