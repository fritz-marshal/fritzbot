"""Fritz / SkyPortal API client for fritzbot.

Ported from lionsbot's fritz_api.py and extended with the scanning-page reads a
multi-program bot needs (candidates, filters, groups, source listing, cone
search). All public functions take kwargs, return the parsed `data` field on
success, and raise FritzError on a non-success response.

Auth + base URL come from fritzbot.config (env / .env). There is NO global
group id — group/filter ids are passed per call so any program can use it.
"""

from __future__ import annotations

import time
from typing import Any

import requests

from .config import FRITZ_BASE, require_token

_API_BASE = f"{FRITZ_BASE}/api"
_SESSION = requests.Session()
_AUTH_READY = False

# Polite rate-limit: every successful call sleeps this long before returning.
_RATE_DELAY_S = 0.12


class FritzError(RuntimeError):
    pass


def _ensure_auth() -> None:
    """Attach the token header on first API call (lazy so the module imports
    without a token, e.g. for pure-logic self-tests)."""
    global _AUTH_READY
    if not _AUTH_READY:
        _SESSION.headers.update({"Authorization": f"token {require_token()}"})
        _AUTH_READY = True


def _call(method: str, path: str, *, params: dict | None = None,
          json_body: dict | None = None, timeout: float = 30.0) -> Any:
    _ensure_auth()
    url = f"{_API_BASE}/{path.lstrip('/')}"
    for attempt in range(3):
        try:
            r = _SESSION.request(method, url, params=params, json=json_body,
                                 timeout=timeout)
        except requests.RequestException as e:
            if attempt == 2:
                raise FritzError(f"{method} {url} network error: {e}") from e
            time.sleep(1.5 * (attempt + 1))
            continue
        if r.status_code in (429, 502, 503, 504) and attempt < 2:
            time.sleep(2.0 * (attempt + 1))
            continue
        try:
            body = r.json()
        except ValueError:
            raise FritzError(f"{method} {url}: non-JSON response ({r.status_code})")
        if r.status_code >= 400 or body.get("status") != "success":
            raise FritzError(f"{method} {url} failed [{r.status_code}]: {body}")
        time.sleep(_RATE_DELAY_S)
        return body.get("data")
    raise FritzError(f"{method} {url}: exhausted retries")


# ── Profile / config reads ────────────────────────────────────────────────────

def get_user_profile() -> dict:
    return _call("GET", "user")


def list_groups() -> list[dict]:
    data = _call("GET", "groups")
    if isinstance(data, dict):
        # /api/groups returns {user_groups, user_accessible_groups, all_groups}
        seen: dict[int, dict] = {}
        for key in ("user_accessible_groups", "user_groups", "all_groups"):
            for g in data.get(key) or []:
                if g.get("id") is not None:
                    seen.setdefault(g["id"], g)
        return list(seen.values())
    return data if isinstance(data, list) else []


def list_filters() -> list[dict]:
    """All filters accessible to this token. Each has id, name, group_id, stream_id."""
    data = _call("GET", "filters")
    return data if isinstance(data, list) else (data or {}).get("filters", [])


def list_allocations(*, group_id: int | None = None) -> list[dict]:
    params = {"group_id": group_id} if group_id is not None else None
    data = _call("GET", "allocation", params=params)
    return data if isinstance(data, list) else (data or {}).get("data", [])


# ── Candidate (scanning-page) reads ───────────────────────────────────────────

def get_candidates(*, filter_ids: list[int] | None = None,
                   group_ids: list[int] | None = None,
                   saved_status: str = "all",
                   start_date: str | None = None,
                   end_date: str | None = None,
                   first_detection_after: str | None = None,
                   last_detection_before: str | None = None,
                   classifications: str | None = None,
                   min_redshift: float | None = None,
                   max_redshift: float | None = None,
                   annotation_filter_list: str | None = None,
                   num_per_page: int = 100,
                   max_pages: int = 50) -> list[dict]:
    """Query the scanning page (/api/candidates), paginating through all matches.

    `saved_status` matches the SkyPortal vocabulary, e.g.:
      "all", "notSavedToAnySelected" (new, un-saved), "savedToAnySelected".
    `start_date`/`end_date` bound when the candidate passed the filter (ISO).
    `annotation_filter_list` is a comma-joined list of JSON filter objects (see
    SkyPortal docs) for ML-score cuts.
    """
    base: dict[str, Any] = {
        "numPerPage": min(num_per_page, 500),
        "savedStatus": saved_status,
    }
    if filter_ids:
        base["filterIDs"] = ",".join(str(i) for i in filter_ids)
    if group_ids:
        base["groupIDs"] = ",".join(str(i) for i in group_ids)
    if start_date:
        base["startDate"] = start_date
    if end_date:
        base["endDate"] = end_date
    if first_detection_after:
        base["firstDetectionAfter"] = first_detection_after
    if last_detection_before:
        base["lastDetectionBefore"] = last_detection_before
    if classifications:
        base["classifications"] = classifications
    if min_redshift is not None:
        base["minRedshift"] = min_redshift
    if max_redshift is not None:
        base["maxRedshift"] = max_redshift
    if annotation_filter_list:
        base["annotationFilterList"] = annotation_filter_list

    out: list[dict] = []
    page = 1
    while page <= max_pages:
        params = {**base, "pageNumber": page}
        data = _call("GET", "candidates", params=params) or {}
        batch = data.get("candidates", []) or []
        out.extend(batch)
        total = data.get("totalMatches", len(out))
        if not batch or len(out) >= total:
            break
        page += 1
    return out


# ── Source reads ──────────────────────────────────────────────────────────────

def list_sources(*, group_ids: list[int] | None = None, saved_only: bool = True,
                 num_per_page: int = 100, max_pages: int = 200,
                 extra_params: dict | None = None) -> list[dict]:
    """Paginate through sources saved to the given group(s).

    Returns full source dicts (id is the real obj_id, e.g. ZTF26aayysdx).
    Note: we deliberately do NOT pass saveSummary=true — that mode returns
    opaque numeric internal ids and minimal payloads, which break per-source
    enrichment.
    """
    out: list[dict] = []
    page = 1
    while page <= max_pages:
        params: dict[str, Any] = {
            "numPerPage": num_per_page,
            "pageNumber": page,
        }
        if group_ids:
            params["group_ids"] = ",".join(str(i) for i in group_ids)
        if extra_params:
            params.update(extra_params)
        data = _call("GET", "sources", params=params) or {}
        batch = data.get("sources", []) or []
        if saved_only:
            batch = [s for s in batch if s.get("active", True)]
        out.extend(batch)
        total = data.get("totalMatches", len(out))
        if not batch or len(out) >= total:
            break
        page += 1
    return out


def cone_search(*, ra: float, dec: float, radius_deg: float,
                group_ids: list[int] | None = None,
                num_per_page: int = 100) -> list[dict]:
    params: dict[str, Any] = {
        "ra": ra, "dec": dec, "radius": radius_deg,
        "numPerPage": num_per_page, "pageNumber": 1,
    }
    if group_ids:
        params["group_ids"] = ",".join(str(i) for i in group_ids)
    data = _call("GET", "sources", params=params) or {}
    return data.get("sources", []) or []


def get_source(obj_id: str, *, include_thumbnails: bool = True,
               include_comments: bool = False,
               include_classifications: bool = False,
               include_detection_stats: bool = True) -> dict:
    params = {
        "includeRequested": "true",
        "includeThumbnails": str(include_thumbnails).lower(),
        "includeComments": str(include_comments).lower(),
        "includeClassifications": str(include_classifications).lower(),
        "includeDetectionStats": str(include_detection_stats).lower(),
    }
    return _call("GET", f"sources/{obj_id}", params=params)


def get_photometry(obj_id: str) -> list[dict]:
    return _call("GET", f"sources/{obj_id}/photometry") or []


def get_spectra(obj_id: str) -> list[dict]:
    data = _call("GET", f"sources/{obj_id}/spectra") or {}
    return data.get("spectra", []) if isinstance(data, dict) else data


def get_annotations(obj_id: str) -> list[dict]:
    return _call("GET", f"sources/{obj_id}/annotations") or []


def get_thumbnails(obj_id: str) -> list[dict]:
    src = get_source(obj_id)
    return src.get("thumbnails", []) or []


def get_comments(obj_id: str) -> list[dict]:
    return _call("GET", f"sources/{obj_id}/comments") or []


def get_classifications(obj_id: str) -> list[dict]:
    data = _call("GET", f"sources/{obj_id}/classifications") or []
    return data if isinstance(data, list) else (data or {}).get("classifications", [])


def get_followup_requests(obj_id: str) -> list[dict]:
    data = _call("GET", "followup_request", params={"sourceID": obj_id}) or {}
    return data.get("followup_requests", []) if isinstance(data, dict) else data


def get_followup_request(request_id: int) -> dict | None:
    try:
        return _call("GET", f"followup_request/{int(request_id)}")
    except FritzError:
        return None


# ── Observing runs / assignments ──────────────────────────────────────────────

def list_observing_runs() -> list[dict]:
    data = _call("GET", "observing_run") or []
    return data if isinstance(data, list) else (data or {}).get("observing_runs", [])


def list_assignments(run_id: int) -> list[dict]:
    run = _call("GET", f"observing_run/{run_id}") or {}
    return run.get("assignments") or []


def submit_assignment(*, run_id: int, obj_id: str, priority: int,
                      comment: str | None = None) -> dict:
    body: dict[str, Any] = {
        "obj_id": obj_id,
        "run_id": run_id,
        "priority": str(int(priority)),   # Fritz expects string priority here
    }
    if comment:
        body["comment"] = comment
    return _call("POST", "assignment", json_body=body)


def update_assignment(assignment_id: int, *, priority: int | None = None,
                      comment: str | None = None) -> dict:
    body: dict[str, Any] = {}
    if priority is not None:
        body["priority"] = str(int(priority))
    if comment is not None:
        body["comment"] = comment
    if not body:
        raise ValueError("update_assignment: nothing to update")
    return _call("PUT", f"assignment/{assignment_id}", json_body=body) or {}


def delete_assignment(assignment_id: int) -> dict:
    return _call("DELETE", f"assignment/{assignment_id}") or {}


# ── Followup requests ─────────────────────────────────────────────────────────

def submit_followup(*, allocation_id: int, obj_id: str, payload: dict,
                    target_group_ids: list[int] | None = None) -> dict:
    body: dict[str, Any] = {
        "allocation_id": allocation_id,
        "obj_id": obj_id,
        "payload": payload,
    }
    if target_group_ids:
        body["target_group_ids"] = target_group_ids
    return _call("POST", "followup_request", json_body=body)


def delete_followup_request(request_id: int) -> dict:
    return _call("DELETE", f"followup_request/{int(request_id)}") or {}


# ── Writes: classifications / comments / saves ────────────────────────────────

DEFAULT_TAXONOMY_ID = 1018   # Sitewide Taxonomy v0.1.7


def submit_classification(*, obj_id: str, classification: str,
                          probability: float = 0.7,
                          taxonomy_id: int = DEFAULT_TAXONOMY_ID,
                          group_ids: list[int] | None = None,
                          origin: str = "fritzbot") -> dict:
    body: dict[str, Any] = {
        "obj_id": obj_id,
        "classification": classification,
        "taxonomy_id": int(taxonomy_id),
        "probability": float(probability),
        "origin": origin,
    }
    if group_ids:
        body["group_ids"] = group_ids
    return _call("POST", "classification", json_body=body)


def post_comment(obj_id: str, text: str, *, group_ids: list[int] | None = None) -> dict:
    body: dict[str, Any] = {"text": text}
    if group_ids:
        body["group_ids"] = group_ids
    return _call("POST", f"sources/{obj_id}/comments", json_body=body)


def save_source(*, obj_id: str, group_ids: list[int]) -> dict:
    """Save an existing candidate to one or more groups."""
    body = {"id": obj_id, "group_ids": group_ids}
    return _call("POST", "sources", json_body=body)


# ── Helpers ──────────────────────────────────────────────────────────────────

def find_sedm_allocation(*, preferred_group_id: int | None = None,
                         preferred_pis: set[str] | None = None) -> dict | None:
    """Pick an SEDM allocation to submit under.

    Prefers an allocation whose group_id matches `preferred_group_id`, then one
    whose PI is in `preferred_pis`, else any SEDM allocation.
    """
    allocs = list_allocations()
    sedm = [a for a in allocs
            if (a.get("instrument") or {}).get("name") == "SEDM"
            or a.get("instrument_id") == 2]
    if not sedm:
        return None
    if preferred_group_id is not None:
        match = [a for a in sedm if a.get("group_id") == preferred_group_id]
        if match:
            return match[0]
    if preferred_pis:
        match = [a for a in sedm if a.get("pi") in preferred_pis]
        if match:
            return match[0]
    return sedm[0]


if __name__ == "__main__":
    prof = get_user_profile()
    uname = prof.get("username") if isinstance(prof, dict) else "?"
    print(f"authenticated as: {uname}")
    print(f"{len(list_groups())} accessible groups, "
          f"{len(list_filters())} filters, "
          f"{len(list_allocations())} allocations")
