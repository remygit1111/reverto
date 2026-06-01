"""PT-v4-AZ-005 follow-up: query-param validation on deals.py routes.

Pre-fix: bot_slug / timeframe / status / limit on four read-side
endpoints in web/routes/deals.py accepted any string / int with no
Pydantic boundary. AZ-005 (PR #260) bounded the body-side
``AnnotationBody`` fields; EERST LEZEN at that time surfaced that the
query params on the same routes were still unbounded. That was out of
scope for AZ-005 itself — this is the class-of-issue follow-up that
closes the auditor's observation.

Not known exploitable today (DB columns are TEXT, JSON consumers don't
render verbatim). Defence-in-depth hygiene matching the same
bounded-field convention used by AnnotationBody.
"""

from __future__ import annotations

import os
import sys

os.environ.setdefault("REVERTO_SECRET_KEY", "testkey-for-pytest-secret")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from core import database, user_store  # noqa: E402
from web import app as webapp  # noqa: E402


def _seed_user(username: str = "alice", role: str = "user") -> int:
    conn = database.get_db()
    conn.execute(
        "INSERT INTO users (username, role, active) VALUES (?, ?, 1)",
        (username, role),
    )
    conn.commit()
    row = conn.execute(
        "SELECT id FROM users WHERE username = ?", (username,),
    ).fetchone()
    return int(row["id"])


@pytest.fixture
def client():
    """Authenticated TestClient for a freshly-seeded user.

    Mirrors the session-cookie pattern from
    tests/test_cross_tenant_isolation.py — the autouse
    ``_isolate_reverto_db`` fixture in conftest gives a fresh DB per
    test, and the conftest TestClient patch seeds the matching CSRF
    cookie/header automatically.
    """
    uid = _seed_user()
    user = user_store.get_user_by_id(uid)
    assert user is not None
    prev_secure = webapp._COOKIE_SECURE
    prev_samesite = webapp._COOKIE_SAMESITE
    webapp._COOKIE_SECURE = False
    webapp._COOKIE_SAMESITE = "lax"
    c = TestClient(webapp.app)
    c.cookies.set("reverto_session", webapp._create_session_cookie(user))
    try:
        yield c
    finally:
        webapp._COOKIE_SECURE = prev_secure
        webapp._COOKIE_SAMESITE = prev_samesite


class TestAZ005FollowUpQueryParamValidation:
    """Pydantic Query() bounds on the four affected endpoints."""

    @pytest.mark.parametrize("bad_slug", [
        "with space",            # space rejected by regex
        "with.dot",              # dot rejected
        "../etc/passwd",         # path traversal
        "a" * 65,                # exceeds max_length=64
        "",                      # below min_length=1
        "with%2Fslash",          # encoded slash decodes to '/'
    ])
    def test_api_db_deals_rejects_bad_bot_slug(self, client, bad_slug):
        r = client.get("/api/db/deals", params={"bot_slug": bad_slug})
        assert r.status_code == 422, (
            f"Expected 422 for bad_slug={bad_slug!r}, got {r.status_code}"
        )

    @pytest.mark.parametrize("bad_slug", [
        "with space", "a" * 65, "../path-traversal",
    ])
    def test_api_db_stats_rejects_bad_bot_slug(self, client, bad_slug):
        r = client.get("/api/db/stats", params={"bot_slug": bad_slug})
        assert r.status_code == 422

    @pytest.mark.parametrize("bad_slug", [
        "with space", "a" * 65, "",
    ])
    def test_api_db_annotations_list_rejects_bad_bot_slug(
        self, client, bad_slug,
    ):
        r = client.get("/api/db/annotations", params={"bot_slug": bad_slug})
        assert r.status_code == 422

    def test_api_db_annotations_list_rejects_missing_bot_slug(self, client):
        # bot_slug is required (Query(...)) — absence must 422, not 500.
        r = client.get("/api/db/annotations")
        assert r.status_code == 422

    @pytest.mark.parametrize("bad_tf", [
        "a" * 9,    # exceeds max_length=8
        "",         # below min_length=1
    ])
    def test_api_db_annotations_list_rejects_bad_timeframe(
        self, client, bad_tf,
    ):
        r = client.get(
            "/api/db/annotations",
            params={"bot_slug": "valid-slug", "timeframe": bad_tf},
        )
        assert r.status_code == 422

    def test_api_db_annotations_delete_all_rejects_bad_bot_slug(self, client):
        r = client.delete(
            "/api/db/annotations/all", params={"bot_slug": "with space"},
        )
        assert r.status_code == 422

    @pytest.mark.parametrize("bad_tf", ["a" * 9, ""])
    def test_api_db_annotations_delete_all_rejects_bad_timeframe(
        self, client, bad_tf,
    ):
        r = client.delete(
            "/api/db/annotations/all",
            params={"bot_slug": "valid-slug", "timeframe": bad_tf},
        )
        assert r.status_code == 422

    @pytest.mark.parametrize("bad_limit", [
        0,        # below ge=1
        1001,     # above le=1000
        -1,       # negative
    ])
    def test_api_db_deals_rejects_out_of_range_limit(self, client, bad_limit):
        r = client.get("/api/db/deals", params={"limit": bad_limit})
        assert r.status_code == 422

    def test_api_db_deals_rejects_bad_status_length(self, client):
        r = client.get(
            "/api/db/deals", params={"status": "a" * 33},  # exceeds 32
        )
        assert r.status_code == 422

    # ── Happy path: legitimate values still pass through ──────────────

    def test_api_db_deals_accepts_canonical_params(self, client):
        r = client.get(
            "/api/db/deals",
            params={"bot_slug": "rsi-test", "status": "open", "limit": 50},
        )
        # 200 ok (empty DB → empty list). What matters is NOT 422.
        assert r.status_code != 422

    @pytest.mark.parametrize("good_limit", [1, 1000])
    def test_api_db_deals_accepts_limit_boundaries(self, client, good_limit):
        r = client.get("/api/db/deals", params={"limit": good_limit})
        assert r.status_code != 422

    def test_api_db_stats_accepts_canonical_bot_slug(self, client):
        r = client.get("/api/db/stats", params={"bot_slug": "rsi-test"})
        assert r.status_code != 422

    def test_api_db_annotations_list_accepts_canonical_params(self, client):
        r = client.get(
            "/api/db/annotations",
            params={"bot_slug": "rsi-test", "timeframe": "1h"},
        )
        assert r.status_code != 422
