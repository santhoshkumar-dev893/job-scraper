"""Builds the real postgrest queries (no network) and checks their filters."""
from urllib.parse import unquote

from postgrest import SyncPostgrestClient

import job_manager


class _Resp:
    data = [{"job_id": "a"}, {"job_id": "b"}]


class _Client:
    """Wraps a real postgrest client; records each query's filters instead of sending it."""

    def __init__(self):
        self._pg = SyncPostgrestClient("http://db.invalid")
        self.params = []

    def table(self, name):
        builder = self._pg.table(name)
        recorder = self

        class _Table:
            def update(self, values):
                q = builder.update(values)
                q.execute = lambda: (recorder.params.append(unquote(str(q.request.params))), _Resp())[1]
                return q
        return _Table()


def test_close_unseen_feed_jobs_builds_a_valid_update():
    client = _Client()
    assert job_manager.close_unseen_feed_jobs(client) == 2
    p = client.params[0]
    assert "is_active=eq.true" in p
    assert "provider=in.(greenhouse,lever,ashby,workday)" in p
    assert "last_seen_at=lt." in p
    assert "or=(status.is.null,status.not.in.(applied,offer,interviewing))" in p


def test_expire_old_search_jobs_builds_a_valid_update():
    client = _Client()
    assert job_manager.expire_old_search_jobs(client) == 2
    p = client.params[0]
    assert "provider=not.in.(greenhouse,lever,ashby,workday)" in p
    assert "scraped_at=lt." in p


def test_expire_stale_jobs_uses_7_days_for_search_and_30_for_boards():
    from datetime import datetime, timedelta, timezone
    client = _Client()
    assert job_manager.expire_stale_jobs(client) == 4
    search, boards = client.params
    for p in (search, boards):
        assert "is_active=eq.true" in p
        assert "or=(posted_at.lt." in p and "and(posted_at.is.null,scraped_at.lt." in p
    assert "provider=not.in.(greenhouse,lever,ashby,workday)" in search
    assert "provider=in.(greenhouse,lever,ashby,workday)" in boards

    def cutoff(p):
        return datetime.strptime(p.split("posted_at.lt.")[1][:20], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    assert abs((now - cutoff(search)) - timedelta(days=7)) < timedelta(minutes=1)
    assert abs((now - cutoff(boards)) - timedelta(days=30)) < timedelta(minutes=1)
