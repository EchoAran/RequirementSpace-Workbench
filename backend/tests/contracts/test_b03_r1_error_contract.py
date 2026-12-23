"""B03 R1: only the recognized write-contention contract survives 5xx masking."""

from types import SimpleNamespace

from backend.main import _safe_write_contention_content


def test_safe_write_contention_keeps_stable_code_retryable_and_request_id():
    exc = SimpleNamespace(
        detail={
            "code": "write_contention",
            "retryable": True,
            "workspace_id": 12,
            "current_model_revision": 9,
            "internal": "must-not-leak",
        }
    )
    content = _safe_write_contention_content(exc, "request-123")
    assert content == {
        "detail": {
            "code": "write_contention",
            "retryable": True,
            "workspace_id": 12,
            "current_model_revision": 9,
        },
        "code": "write_contention",
        "retryable": True,
        "request_id": "request-123",
        "message": "write_contention",
    }


def test_unknown_internal_error_detail_remains_masked():
    exc = SimpleNamespace(detail={"code": "internal_error", "secret": "do-not-leak"})
    assert _safe_write_contention_content(exc, "request-123") is None
    assert _safe_write_contention_content(SimpleNamespace(detail="Internal Server Error"), "request-123") is None
