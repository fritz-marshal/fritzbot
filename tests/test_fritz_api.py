"""Tests for fritzbot.fritz_api — request building, response parsing, error
handling, and retry logic. A fake requests.Session is injected; NO network."""

from __future__ import annotations

import pytest

from fritzbot import fritz_api as fz


class _FakeResp:
    def __init__(self, status_code=200, body=None, raise_json=False):
        self.status_code = status_code
        self._body = body if body is not None else {"status": "success", "data": {}}
        self._raise_json = raise_json

    def json(self):
        if self._raise_json:
            raise ValueError("not json")
        return self._body


class _FakeSession:
    """Records requests and returns queued responses in order."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.requests: list[dict] = []
        self.headers = {}

    def request(self, method, url, params=None, json=None, timeout=None):
        self.requests.append({"method": method, "url": url, "params": params,
                              "json": json})
        return self._responses.pop(0)


@pytest.fixture
def fz_session(monkeypatch):
    """Install a fake session + a token + no rate-limit sleeps."""
    monkeypatch.setattr(fz, "require_token", lambda: "fake-token")
    monkeypatch.setattr(fz, "_AUTH_READY", False)
    monkeypatch.setattr(fz, "_RATE_DELAY_S", 0.0)
    monkeypatch.setattr(fz.time, "sleep", lambda *a, **k: None)

    def install(responses):
        sess = _FakeSession(responses)
        monkeypatch.setattr(fz, "_SESSION", sess)
        return sess

    return install


def test_call_success_returns_data(fz_session):
    sess = fz_session([_FakeResp(body={"status": "success", "data": {"x": 1}})])
    out = fz._call("GET", "user")
    assert out == {"x": 1}
    assert sess.requests[0]["url"].endswith("/api/user")
    assert sess.headers["Authorization"] == "token fake-token"  # auth attached


def test_call_strips_leading_slash(fz_session):
    sess = fz_session([_FakeResp(body={"status": "success", "data": None})])
    fz._call("GET", "/sources/ZTFx")
    assert sess.requests[0]["url"].endswith("/api/sources/ZTFx")


def test_call_http_error_raises(fz_session):
    fz_session([_FakeResp(status_code=400, body={"status": "error", "message": "bad"})])
    with pytest.raises(fz.FritzError, match=r"\[400\]"):
        fz._call("GET", "user")


def test_call_status_not_success_raises(fz_session):
    fz_session([_FakeResp(status_code=200, body={"status": "error"})])
    with pytest.raises(fz.FritzError):
        fz._call("GET", "user")


def test_call_non_json_raises(fz_session):
    fz_session([_FakeResp(status_code=200, raise_json=True)])
    with pytest.raises(fz.FritzError, match="non-JSON"):
        fz._call("GET", "user")


def test_call_retries_on_429_then_succeeds(fz_session):
    sess = fz_session([
        _FakeResp(status_code=429),
        _FakeResp(body={"status": "success", "data": "ok"}),
    ])
    assert fz._call("GET", "user") == "ok"
    assert len(sess.requests) == 2


def test_call_network_error_retries_then_raises(fz_session, monkeypatch):
    import requests

    class _BoomSession(_FakeSession):
        def request(self, *a, **k):
            self.requests.append(k)
            raise requests.RequestException("down")

    sess = _BoomSession([])
    monkeypatch.setattr(fz, "_SESSION", sess)
    with pytest.raises(fz.FritzError, match="network error"):
        fz._call("GET", "user")
    assert len(sess.requests) == 3  # 3 attempts


# ── request building of public functions ────────────────────────────────────────

def test_get_candidates_builds_params_and_paginates(fz_session):
    page1 = {"status": "success", "data": {
        "candidates": [{"id": "A"}], "totalMatches": 2}}
    page2 = {"status": "success", "data": {
        "candidates": [{"id": "B"}], "totalMatches": 2}}
    sess = fz_session([_FakeResp(body=page1), _FakeResp(body=page2)])
    out = fz.get_candidates(filter_ids=[1219], saved_status="notSavedToAnySelected",
                            start_date="2026-06-01")
    assert [c["id"] for c in out] == ["A", "B"]
    p = sess.requests[0]["params"]
    assert p["filterIDs"] == "1219"
    assert p["savedStatus"] == "notSavedToAnySelected"
    assert p["startDate"] == "2026-06-01"
    assert sess.requests[1]["params"]["pageNumber"] == 2


def test_list_sources_filters_inactive(fz_session):
    # totalMatches==len(batch) so pagination stops after one page even though
    # one source is filtered out by saved_only.
    body = {"status": "success", "data": {
        "sources": [{"id": "A", "active": True}, {"id": "B", "active": False}],
        "totalMatches": 2}}
    fz_session([_FakeResp(body=body), _FakeResp(body={"status": "success", "data": {
        "sources": [], "totalMatches": 2}})])
    out = fz.list_sources(group_ids=[1876], saved_only=True)
    assert [s["id"] for s in out] == ["A"]


def test_list_groups_dedupes(fz_session):
    body = {"status": "success", "data": {
        "user_accessible_groups": [{"id": 1, "name": "G1"}],
        "user_groups": [{"id": 1, "name": "G1-dup"}, {"id": 2, "name": "G2"}],
        "all_groups": [{"id": 3, "name": "G3"}]}}
    fz_session([_FakeResp(body=body)])
    groups = fz.list_groups()
    assert {g["id"] for g in groups} == {1, 2, 3}


def test_submit_assignment_stringifies_priority(fz_session):
    sess = fz_session([_FakeResp(body={"status": "success", "data": {"id": 5}})])
    out = fz.submit_assignment(run_id=10, obj_id="ZTFx", priority=3, comment="hi")
    assert out == {"id": 5}
    body = sess.requests[0]["json"]
    assert body["priority"] == "3"  # Fritz wants string priority
    assert body["run_id"] == 10
    assert body["comment"] == "hi"


def test_update_assignment_requires_something():
    with pytest.raises(ValueError):
        fz.update_assignment(5)


def test_submit_followup_includes_payload(fz_session):
    sess = fz_session([_FakeResp(body={"status": "success", "data": {"id": 9}})])
    fz.submit_followup(allocation_id=2, obj_id="ZTFx",
                       payload={"observation_type": "IFU"}, target_group_ids=[1876])
    body = sess.requests[0]["json"]
    assert body["allocation_id"] == 2
    assert body["payload"] == {"observation_type": "IFU"}
    assert body["target_group_ids"] == [1876]


def test_get_followup_request_swallows_error(fz_session):
    fz_session([_FakeResp(status_code=404, body={"status": "error"})])
    assert fz.get_followup_request(5) is None


def test_find_sedm_allocation_prefers_group(fz_session):
    allocs = [
        {"id": 1, "instrument": {"name": "SEDM"}, "group_id": 999, "pi": "X"},
        {"id": 2, "instrument": {"name": "SEDM"}, "group_id": 1876, "pi": "Y"},
    ]
    fz_session([_FakeResp(body={"status": "success", "data": allocs})])
    alloc = fz.find_sedm_allocation(preferred_group_id=1876)
    assert alloc["id"] == 2


def test_find_sedm_allocation_prefers_pi(fz_session):
    allocs = [
        {"id": 1, "instrument": {"name": "SEDM"}, "group_id": 5, "pi": "X"},
        {"id": 2, "instrument": {"name": "SEDM"}, "group_id": 6, "pi": "Fremling"},
    ]
    fz_session([_FakeResp(body={"status": "success", "data": allocs})])
    alloc = fz.find_sedm_allocation(preferred_pis={"Kulkarni", "Fremling"})
    assert alloc["id"] == 2


def test_find_sedm_allocation_none_when_no_sedm(fz_session):
    fz_session([_FakeResp(body={"status": "success", "data": [
        {"id": 1, "instrument": {"name": "LT"}}]})])
    assert fz.find_sedm_allocation() is None


def test_list_assignments_extracts_from_run(fz_session):
    fz_session([_FakeResp(body={"status": "success", "data": {
        "assignments": [{"obj_id": "A"}]}})])
    assert fz.list_assignments(10) == [{"obj_id": "A"}]
