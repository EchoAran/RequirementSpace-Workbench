"""B01 round 8: shared result revision consistency and HTTP 204 replay boundaries."""

from __future__ import annotations

import json
import asyncio
import socket
import sqlite3
import threading
import uuid

import httpx
import pytest
import uvicorn

from backend.tests.b01.test_b01_round7_typed_single import (
    ACTION_CASES,
    Harness,
    _action_id,
    _case,
    _project,
)


def _first_body(via: str, result) -> dict | None:
    if via == "http":
        if result.status_code == 204:
            return None
        return result.json()
    return result["body"]


def _assert_result_revision(body: dict, expected: int, label: str) -> None:
    assert body["model_revision"] == expected, (label, body)
    assert body["read_ref"]["model_revision"] == expected, (label, body)


@pytest.mark.asyncio
@pytest.mark.parametrize("case_action", ACTION_CASES)
@pytest.mark.parametrize("first", ["http", "mcp"])
async def test_typed_single_revision_matches_response_readref_receipt_and_db(
    mcp_env, case_action, first
):
    h = await _project(mcp_env)
    spec = await _case(case_action, h)
    revision = await h.revision()
    key = f"r8-rev-{case_action}-{first}-{uuid.uuid4().hex}"
    expected_action = _action_id(case_action)
    async def http_call():
        return await h.http(
            spec.http_method, spec.http_path, spec.http_body, key, revision
        )

    async def mcp_call():
        return await h.mcp(spec.mcp_tool, spec.mcp_args, key, revision)

    first_result = await (http_call() if first == "http" else mcp_call())
    if first == "http":
        assert first_result.status_code == spec.expected_status, first_result.text
    else:
        assert first_result["ok"] is True, first_result
        assert first_result["replay"] in (None, False), first_result
    body_first = _first_body(first, first_result)
    after_first = h.snapshot(key, spec.table)
    db_revision = after_first["workspace_revision"]
    receipt = after_first["receipts"][0]
    assert receipt[0] == expected_action, case_action
    assert receipt[1] == spec.expected_status, case_action
    assert receipt[3] == db_revision, (case_action, receipt, db_revision)
    receipt_body = json.loads(receipt[2]) if receipt[2] else None
    if spec.expected_status != 204:
        assert body_first is not None
        _assert_result_revision(body_first, db_revision, f"{case_action}:{first}:first")
        assert receipt_body is not None
        _assert_result_revision(receipt_body, db_revision, f"{case_action}:receipt")
        if first == "http":
            assert first_result.headers["x-model-revision"] == str(db_revision)
    elif first == "http":
        assert first_result.content == b""
        assert "content-length" not in first_result.headers
        assert first_result.headers["x-model-revision"] == str(db_revision)
        assert receipt_body is None
    else:
        assert body_first is not None
        _assert_result_revision(body_first, db_revision, f"{case_action}:mcp-first")
        assert receipt_body is not None
        _assert_result_revision(receipt_body, db_revision, f"{case_action}:mcp-receipt")

    same = await (http_call() if first == "http" else mcp_call())
    if first == "http":
        assert same.status_code == spec.expected_status, same.text
        if spec.expected_status == 204:
            assert same.content == b""
            assert "content-length" not in same.headers
        else:
            _assert_result_revision(same.json(), db_revision, f"{case_action}:same-http")
        assert same.headers["x-model-revision"] == str(db_revision)
    else:
        assert same["ok"] is True and same["replay"] is True, same
        if spec.expected_status == 204:
            assert body_first is not None and same["body"]["model_revision"] == db_revision
            assert (
                same["body"]["read_ref"]["model_revision"] == db_revision
            )
        else:
            _assert_result_revision(
                same["body"], db_revision, f"{case_action}:same-mcp"
            )

    other = "mcp" if first == "http" else "http"
    cross = await (mcp_call() if other == "mcp" else http_call())
    if other == "http":
        assert cross.status_code == spec.expected_status, cross.text
        if spec.expected_status == 204:
            assert cross.content == b""
            assert "content-length" not in cross.headers
        else:
            _assert_result_revision(
                cross.json(), db_revision, f"{case_action}:cross-http"
            )
        assert cross.headers["x-model-revision"] == str(db_revision)
    else:
        assert cross["ok"] is True and cross["replay"] is True, cross
        if spec.expected_status == 204 and first == "http":
            # HTTP first 204 stored no business body; MCP recovery keeps that
            # empty-result contract and does not invent current state.
            assert cross["body"].get("model_revision") is None
            assert cross["body"].get("read_ref") is None
            assert cross["body"].get("affected") is None
        else:
            _assert_result_revision(
                cross["body"], db_revision, f"{case_action}:cross-mcp"
            )
    assert h.snapshot(key, spec.table) == after_first, case_action


def _error_code(via: str, result) -> str | None:
    if via == "http":
        detail = json.loads(result.text).get("detail")
        return detail.get("code") if isinstance(detail, dict) else None
    error = result.get("error")
    return error.get("code") if isinstance(error, dict) else None


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["actor", "feature"])
@pytest.mark.parametrize("first", ["http", "mcp"])
async def test_read_ref_followup_new_key_and_original_replay_after_later_write(
    mcp_env, kind, first
):
    h = await _project(mcp_env)
    revision = await h.revision()
    table = "actors" if kind == "actor" else "features"
    path = "/actors" if kind == "actor" else "/features"
    tool = "write_actor" if kind == "actor" else "write_feature"
    prefix = "Actor" if kind == "actor" else "Feature"
    first_fields = {"name": f"{prefix} first", "description": "basis"}
    second_fields = {"name": f"{prefix} second", "description": "continuation"}
    key1 = f"r8-basis-{kind}-{first}-{uuid.uuid4().hex}"
    key2 = f"r8-continue-{kind}-{first}-{uuid.uuid4().hex}"
    key3 = f"r8-stale-{kind}-{first}-{uuid.uuid4().hex}"

    async def http_create(fields: dict, key: str, expected: int):
        return await h.http("POST", path, fields, key, expected)

    async def mcp_create(fields: dict, key: str, expected: int):
        return await h.mcp(
            tool,
            {"operation": "create", "fields": fields},
            key,
            expected,
        )

    if first == "http":
        first_result = await http_create(first_fields, key1, revision)
        assert first_result.status_code == 200, first_result.text
        first_body = first_result.json()
    else:
        first_result = await mcp_create(first_fields, key1, revision)
        assert first_result["ok"] is True, first_result
        first_body = first_result["body"]
    basis_revision = first_body["model_revision"]
    read_ref_revision = first_body["read_ref"]["model_revision"]
    assert basis_revision == read_ref_revision == revision + 1
    after_first = h.snapshot(key1, table)
    assert after_first["workspace_revision"] == basis_revision

    if first == "http":
        recovery = await mcp_create(first_fields, key1, revision)
        assert recovery["ok"] is True and recovery["replay"] is True
        assert recovery["body"]["model_revision"] == basis_revision
        assert recovery["body"]["read_ref"]["model_revision"] == read_ref_revision
    else:
        recovery = await http_create(first_fields, key1, revision)
        assert recovery.status_code == 200, recovery.text
        assert recovery.json()["model_revision"] == basis_revision
        assert (
            recovery.json()["read_ref"]["model_revision"] == read_ref_revision
        )

    if first == "http":
        second = await mcp_create(second_fields, key2, read_ref_revision)
        assert second["ok"] is True, second
        second_body = second["body"]
    else:
        second = await http_create(second_fields, key2, read_ref_revision)
        assert second.status_code == 200, second.text
        second_body = second.json()
    later_revision = basis_revision + 1
    assert second_body["model_revision"] == later_revision
    assert second_body["read_ref"]["model_revision"] == later_revision
    after_second = h.snapshot(key1, table)
    assert after_second["workspace_revision"] == later_revision

    if first == "http":
        stale = await http_create(second_fields, key3, read_ref_revision)
        assert stale.status_code == 409, stale.text
        assert _error_code("http", stale) == "revision_conflict"
    else:
        stale = await mcp_create(second_fields, key3, read_ref_revision)
        assert stale["ok"] is False, stale
        assert _error_code("mcp", stale) == "revision_conflict"
    assert h.snapshot(key1, table) == after_second

    http_replay = await http_create(first_fields, key1, revision)
    assert http_replay.status_code == 200, http_replay.text
    assert http_replay.json()["model_revision"] == basis_revision
    assert http_replay.json()["read_ref"]["model_revision"] == read_ref_revision
    assert http_replay.headers["x-model-revision"] == str(basis_revision)
    mcp_replay = await mcp_create(first_fields, key1, revision)
    assert mcp_replay["ok"] is True and mcp_replay["replay"] is True
    assert mcp_replay["body"]["model_revision"] == basis_revision
    assert (
        mcp_replay["body"]["read_ref"]["model_revision"] == read_ref_revision
    )
    assert h.snapshot(key1, table) == after_second


async def _raw_response(reader) -> tuple[str, dict[str, str], bytes]:
    header = await reader.readuntil(b"\r\n\r\n")
    lines = header.split(b"\r\n")
    status_line = lines[0].decode("latin-1")
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if not line:
            continue
        key, value = line.split(b":", 1)
        headers[key.decode("latin-1").lower()] = value.strip().decode("latin-1")
    if "content-length" in headers:
        body = await reader.readexactly(int(headers["content-length"]))
    else:
        body = b""
    return status_line, headers, body


def _raw_request(
    method: str,
    path: str,
    *,
    port: int,
    cookie: str,
    body: bytes = b"",
    headers: dict[str, str] | None = None,
) -> bytes:
    request_headers = {
        "Host": f"127.0.0.1:{port}",
        "Cookie": f"auth_session={cookie}",
        "Connection": "keep-alive",
        **(headers or {}),
    }
    if method in {"POST", "PUT", "PATCH"}:
        request_headers["Content-Type"] = "application/json"
        request_headers["Content-Length"] = str(len(body))
    raw = [f"{method} {path} HTTP/1.1\r\n"]
    raw.extend(f"{key}: {value}\r\n" for key, value in request_headers.items())
    raw.append("\r\n")
    return "".join(raw).encode("latin-1") + body


@pytest.mark.asyncio
async def test_http_204_replay_keeps_raw_keepalive_stream_clean(mcp_env):
    from backend.main import app

    h = await _project(mcp_env)
    rule1 = await h.create(
        "/rules", {"title": "Rule 1", "statement": "Rule one"}, "r8-rule1"
    )
    flow1 = await h.create("/flows", {"name": "Flow 1"}, "r8-flow1")
    rule2 = await h.create(
        "/rules", {"title": "Rule 2", "statement": "Rule two"}, "r8-rule2"
    )
    flow2 = await h.create("/flows", {"name": "Flow 2"}, "r8-flow2")
    revision = await h.revision()
    key_mcp = f"r8-wire-mcp-{uuid.uuid4().hex}"
    first = await h.mcp(
        "manage_rule_links",
        {
            "operation": "replace_target",
            "target_ref": f"flow:{flow1['logical_uuid']}",
            "target_rule_refs": [f"rule:{rule1['logical_uuid']}"],
        },
        key_mcp,
        revision,
    )
    assert first["ok"] is True, first
    expected_revision = revision + 1

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    uvicorn_server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            lifespan="off",
        )
    )
    thread = threading.Thread(target=uvicorn_server.run, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{port}"
    try:
        async with httpx.AsyncClient(base_url=base_url, trust_env=False) as client:
            for _ in range(100):
                try:
                    health = await client.get("/api/health", timeout=2.0)
                    if health.status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.05)
            else:
                raise AssertionError("local uvicorn did not start")
        cookie = h.client.cookies.get("auth_session")
        assert cookie
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            replay_body = json.dumps(
                {
                    "targetKind": "flow",
                    "targetLogicalUuid": flow1["logical_uuid"],
                    "ruleIds": [rule1["id"]],
                }
            ).encode()
            replay = _raw_request(
                "PUT",
                f"/api/projects/{h.project_id}/rules/associations?branch={h.branch_id}",
                port=port,
                cookie=cookie,
                body=replay_body,
                headers={
                    "Idempotency-Key": key_mcp,
                    "X-Model-Revision": str(revision),
                },
            )
            writer.write(replay)
            await writer.drain()
            status, headers, body = await _raw_response(reader)
            assert status.startswith("HTTP/1.1 204"), status
            assert body == b""
            assert "content-length" not in headers
            assert headers["x-model-revision"] == str(expected_revision)
            get_request = _raw_request(
                "GET",
                f"/api/projects/{h.project_id}/hydrate?branch={h.branch_id}",
                port=port,
                cookie=cookie,
            )
            writer.write(get_request)
            await writer.drain()
            status, headers, body = await _raw_response(reader)
            assert status.startswith("HTTP/1.1 200"), status
            assert json.loads(body)["modelRevision"] == expected_revision

            key_http = f"r8-wire-http-{uuid.uuid4().hex}"
            first_body = json.dumps(
                {
                    "targetKind": "flow",
                    "targetLogicalUuid": flow2["logical_uuid"],
                    "ruleIds": [rule2["id"]],
                }
            ).encode()
            first_request = _raw_request(
                "PUT",
                f"/api/projects/{h.project_id}/rules/associations?branch={h.branch_id}",
                port=port,
                cookie=cookie,
                body=first_body,
                headers={
                    "Idempotency-Key": key_http,
                    "X-Model-Revision": str(expected_revision),
                },
            )
            writer.write(first_request)
            await writer.drain()
            status, headers, body = await _raw_response(reader)
            assert status.startswith("HTTP/1.1 204"), status
            assert body == b""
            assert "content-length" not in headers
            second_revision = expected_revision + 1
            assert headers["x-model-revision"] == str(second_revision)
            writer.write(first_request)
            await writer.drain()
            status, headers, body = await _raw_response(reader)
            assert status.startswith("HTTP/1.1 204"), status
            assert body == b""
            assert "content-length" not in headers
            assert headers["x-model-revision"] == str(second_revision)
            writer.write(get_request)
            await writer.drain()
            status, headers, body = await _raw_response(reader)
            assert status.startswith("HTTP/1.1 200"), status
            assert json.loads(body)["modelRevision"] == second_revision
        finally:
            writer.close()
            await writer.wait_closed()

        with sqlite3.connect(f"file:{h.db_path}?mode=ro", uri=True) as conn:
            project_db_id = conn.execute(
                "select id from projects where public_id=?", (h.project_id,)
            ).fetchone()[0]
            receipts = conn.execute(
                "select idempotency_key, response_status, model_revision, response_body "
                "from operation_receipts where idempotency_key in (?, ?) order by id",
                (key_mcp, key_http),
            ).fetchall()
            links = conn.execute(
                "select count(*) from rule_links where project_id=?",
                (project_db_id,),
            ).fetchone()[0]
        assert [(row[0], row[1], row[2]) for row in receipts] == [
            (key_mcp, 204, expected_revision),
            (key_http, 204, second_revision),
        ]
        assert receipts[1][3] == ""
        assert links == 2
    finally:
        uvicorn_server.should_exit = True
        thread.join(timeout=15)
