"""Shared HTTP helper: one retry, never raises."""
import logging

import requests

log = logging.getLogger("vocab")

_session = requests.Session()
_session.headers.update({"User-Agent": "VocabTrainer/1.0 (personal study app)"})


def get_json(url: str, params: dict | None = None, timeout: int = 8):
    """GET a JSON endpoint. Returns None on 404, failure, or bad payload."""
    for attempt in range(2):  # try once, retry once
        try:
            resp = _session.get(url, params=params, timeout=timeout)
            if resp.status_code == 404:
                return None
            resp.raise_for_status()
            return resp.json()
        except Exception as exc:  # noqa: BLE001 - external service, never crash
            if attempt:
                log.warning("GET %s failed after retry: %s", url, exc)
                return None
    return None
