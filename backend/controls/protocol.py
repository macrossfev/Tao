"""protocol.py - submit acceptance flow (driver-agnostic core).

Contract terms:
  submit(driver, expected: dict, text: str, journal: pathlib.Path) -> dict with status;
  expected = five non-empty strings page/seat/session/field/button;
  first three must match a foreground read; fill only on empty draft;
  the CORE (not the driver) decides every gate by its own reads:
    pre-fill: empty draft, focus, target;
    post-fill read: identity, control uniqueness, same node, full text, focus;
    pre-click read: same again - any anomaly forbids the click;
  click exception / unclear receipt -> unknown; duplicate request never re-sent.

journal accepts a filesystem path (contract) or an existing Journal instance.
Drivers keep their own final-moment re-checks (web) - the core never relies
on them: a fake/independent driver cannot make the core click into a bad state.
"""

from __future__ import annotations

import hashlib
import os

from .journal import Journal

EXPECTED_KEYS = ("page", "seat", "session", "field", "button")

CONFIRMED = "confirmed"
STOPPED = "stopped"
UNKNOWN = "unknown"


def request_key(expected, text):
    """Mutex key = five-tuple + full text, sha256."""
    payload = "\x00".join([
        str(expected["page"]), str(expected["seat"]), str(expected["session"]),
        str(expected["field"]), str(expected["button"]), text,
    ])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _result(status, reason="", **extra):
    out = {"status": status, "reason": reason}
    out.update(extra)
    return out


def _core_gate(expected, snap, prev_ids=None, want_value=None, require_focus=True):
    """Core-side verification of one foreground read. Returns (field_id, fp) or None-reason."""
    if not snap.get("ok", True):
        return None, None, "unreadable"
    if snap.get("page") != expected["page"]:
        return None, None, "page_mismatch"
    if not snap.get("active"):
        return None, None, "page_inactive"
    if snap.get("seat") != expected["seat"]:
        return None, None, "seat_mismatch"
    if snap.get("session") != expected["session"]:
        return None, None, "session_mismatch"
    if snap.get("session_ambiguous"):
        return None, None, "session_ambiguous"
    if snap.get("reviewing"):
        return None, None, "review_mode"
    fields, buttons = snap.get("fields", 0), snap.get("buttons", 0)
    if fields != 1 or buttons != 1:
        return None, None, "ambiguous_target"
    field_id, button_id = snap.get("field_id", ""), snap.get("button_id", "")
    if not field_id or not button_id:
        return None, None, "control_unidentified"
    if not snap.get("editable"):
        return None, None, "field_not_editable"
    if not snap.get("enabled"):
        return None, None, "button_not_enabled"
    if prev_ids is not None and (field_id, button_id, snap.get("field_fp"), snap.get("button_fp")) \
            != (prev_ids[0], prev_ids[1], prev_ids[2], prev_ids[3]):
        # same id but changed node (fp) or relocated control -> stop
        return None, None, "stale_node"
    if want_value is not None and snap.get("value", "") != want_value:
        return None, None, "draft_mismatch"
    if require_focus and snap.get("focus", "") != field_id:
        return None, None, "focus_lost"
    return (field_id, button_id, snap.get("field_fp"), snap.get("button_fp")), None, None


def submit(driver, expected, text, journal):
    """Submit one message. Core verifies every gate with its own reads."""
    if not isinstance(expected, dict):
        return _result(STOPPED, "expected_not_dict")
    for k in EXPECTED_KEYS:
        v = expected.get(k)
        if not isinstance(v, str) or not v.strip():
            return _result(STOPPED, "expected_" + k + "_empty_or_not_string")
    if not isinstance(text, str) or text == "":
        return _result(STOPPED, "text_empty")
    if text.strip() == "":
        return _result(STOPPED, "text_whitespace_only")

    # journal: contract wants a path; an existing Journal also works
    if isinstance(journal, (str, os.PathLike)):
        journal = Journal(journal)
    if not (hasattr(journal, "claim") and hasattr(journal, "finalize")):
        return _result(STOPPED, "journal_not_supported")

    key = request_key(expected, text)
    claim = journal.claim(key)
    if not claim.get("claimed"):
        return _result(STOPPED, "duplicate_request", request_key=key,
                       prior_status=claim.get("status", ""))

    def finalize(status, reason, **extra):
        journal.finalize(key, status, reason)
        return _result(status, reason, request_key=key, **extra)

    # --- read#1: foreground read + core pre-fill gates (empty draft, focus, target)
    try:
        snap1 = driver.read(expected)
    except Exception as exc:
        return finalize(UNKNOWN, "read_failed:" + type(exc).__name__,
                        detail=str(exc)[:300])
    ids1, _, why = _core_gate(expected, snap1, require_focus=False)
    if why:
        return finalize(STOPPED, why)
    field_id = ids1[0]
    value1 = snap1.get("value", "")
    if value1 != "":
        if value1.strip() == "":
            return finalize(STOPPED, "draft_whitespace")
        return finalize(STOPPED, "draft_not_empty")
    focus1 = snap1.get("focus", "")
    if focus1 not in ("", field_id):
        return finalize(STOPPED, "focus_elsewhere")

    # --- fill: driver acts, but any anomaly forbids the send click
    try:
        if not driver.fill(expected, text):
            return finalize(STOPPED, "fill_refused:" + (driver.fail_reason or "no_reason"))
    except Exception as exc:
        return finalize(STOPPED, "fill_failed:" + type(exc).__name__,
                        detail=str(exc)[:300])

    # --- read#2 (post-fill, core's own read): identity, uniqueness, same node,
    #     full text, focus == field_id
    try:
        snap2 = driver.read(expected)
    except Exception as exc:
        return finalize(STOPPED, "read2_failed:" + type(exc).__name__,
                        detail=str(exc)[:300])
    _, _, why = _core_gate(expected, snap2, prev_ids=ids1, want_value=text)
    if why:
        return finalize(STOPPED, "fill_verify_" + why)

    # --- read#3 (pre-click, core's own read): same gates again;
    #     any anomaly here forbids the click
    try:
        snap3 = driver.read(expected)
    except Exception as exc:
        return finalize(STOPPED, "read3_failed:" + type(exc).__name__,
                        detail=str(exc)[:300])
    _, _, why = _core_gate(expected, snap3, prev_ids=ids1, want_value=text)
    if why:
        return finalize(STOPPED, "preclick_" + why)

    # --- press: re-locate and click exactly once (driver keeps its own final
    #     re-checks; core already verified the state itself)
    try:
        if not driver.press(expected, text):
            return finalize(STOPPED, "press_refused:" + (driver.fail_reason or "no_reason"))
    except Exception as exc:
        return finalize(UNKNOWN, "click_failed:" + type(exc).__name__,
                        detail=str(exc)[:300])

    # --- confirm: same-session new full text + visible assistant reply only
    try:
        if driver.confirm(expected, text):
            return finalize(CONFIRMED, "")
        return finalize(UNKNOWN, "confirm_unresolved",
                        detail=driver.fail_reason or "")
    except Exception as exc:
        return finalize(UNKNOWN, "confirm_failed:" + type(exc).__name__,
                        detail=str(exc)[:300])
