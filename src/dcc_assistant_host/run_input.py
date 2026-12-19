"""Bounded follow-ups for a single grant-owned CueMesh prompt attempt."""

import re


class Rejected(RuntimeError):
    """A public status without the native error response."""

    def __init__(self, status):
        super().__init__("Run input rejected")
        self.status = status


def valid_scope(session, run, attempt):
    return (
        isinstance(session, str)
        and 0 < len(session) <= 256
        and bool(session.strip())
        and isinstance(run, str)
        and re.fullmatch(r"[A-Za-z0-9_-]{1,100}", run) is not None
        and type(attempt) is int
        and 0 <= attempt < 2**53
    )


def checked_payload(request):
    """Check the web contract. Never accept a caller-selected URL or HTTP method."""
    if type(request) is not dict or request.keys() != {
        "sessionId",
        "runKey",
        "attempt",
        "method",
        "path",
        "body",
    }:
        raise ValueError("Invalid run input request")
    run, session, attempt = request["runKey"], request["sessionId"], request["attempt"]
    body = request["body"]
    if (
        not valid_scope(session, run, attempt)
        or request["method"] != "POST"
        or request["path"] != "/api/v1/runs/{}/inputs".format(run)
        or type(body) is not dict
        or body.keys() != {"content", "idempotency_key"}
    ):
        raise ValueError("Invalid run input route")
    content, key = body["content"], body["idempotency_key"]
    if (
        not isinstance(content, str)
        or len(content) > 65536
        or not content.strip()
        or "\0" in content
        or len(content.encode("utf-16-le")) > 2 * 65536
        or not isinstance(key, str)
        or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", key)
    ):
        raise ValueError("Invalid run input body")
    return {"sessionId": session, "runKey": run, "attempt": attempt, "body": dict(body)}


def receipt(reply, run):
    """Expose only the fields consumed by the embedded composer."""
    if (
        not isinstance(reply, dict)
        or reply.get("run_id") != run
        or reply.get("outcome") not in ("queued", "steered", "refused")
        or not isinstance(reply.get("reason"), str)
        or not re.fullmatch(r"[a-z_]{1,64}", reply["reason"])
    ):
        raise RuntimeError("Unconfirmed run input")
    return {field: reply[field] for field in ("run_id", "outcome", "reason")}
