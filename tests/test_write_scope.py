"""工具边界的门 K 写闸（zhengxin 的 SEP 实时缓存写）。

`concept_lookup` 的 SEP 实时路径是唯一写库点（`DELETE FROM concepts` +
`INSERT`）。line:read 票必须仍可读，但 MUST NOT 落缓存——不执行 DELETE/INSERT。
共享钥匙/无门路径行为不变。
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from fd_zhengxin_reference import auth, sep_politics, tools_placeholder
from fd_zhengxin_reference.line_token import (
    ENV_ISSUER,
    ENV_LINE,
    ENV_PEM,
    LINE_NAME,
    LineTokenIdentity,
)
from fd_zhengxin_reference.sep_politics import SepHit
from tests.test_line_token import ISSUER, _PUB, mint


def _ident(scope: tuple[str, ...]) -> LineTokenIdentity:
    return LineTokenIdentity(
        subject="caller-1", email=None, scope=scope, source=LINE_NAME,
        expires_at=1, jti="j-1",
    )


class _Conn:
    def execute(self, *a, **k):
        return SimpleNamespace(fetchall=lambda: [])

    def close(self):
        pass


def _settings() -> SimpleNamespace:
    return SimpleNamespace(sep_base="x", connect=lambda: _Conn())


def _patch_live_path(monkeypatch, writes: list[int]):
    monkeypatch.setattr(sep_politics, "_read_cache", lambda conn, term: ([], ""))
    monkeypatch.setattr(
        sep_politics, "_write_cache", lambda conn, term, hits: writes.append(1) or "ts"
    )
    monkeypatch.setattr(sep_politics, "schema", SimpleNamespace(init=lambda conn: None))
    monkeypatch.setattr(
        sep_politics, "parse_search_results",
        lambda html, base_url, limit: [SepHit(title="t", url="https://x/entries/t", snippet="s")],
    )
    monkeypatch.setattr(
        sep_politics, "apply_hard_map", lambda term, hits, base_url: hits
    )

    async def _fake_fetch(query, base_url):
        return "<html></html>"

    monkeypatch.setattr(sep_politics, "fetch_search_html", _fake_fetch)


def test_read_token_reads_without_writing_cache(monkeypatch):
    writes: list[int] = []
    _patch_live_path(monkeypatch, writes)
    monkeypatch.setattr(auth, "current_identity", lambda: _ident(("line:read",)))

    result = asyncio.run(sep_politics.query_concept("自由", settings=_settings()))
    assert result["results"], "read 票仍应能读"
    assert writes == [], "line:read 票 MUST NOT 执行 DELETE/INSERT concepts"


def test_write_token_persists_cache(monkeypatch):
    writes: list[int] = []
    _patch_live_path(monkeypatch, writes)
    monkeypatch.setattr(auth, "current_identity", lambda: _ident(("line:read", "line:write")))

    asyncio.run(sep_politics.query_concept("自由", settings=_settings()))
    assert writes == [1]


def test_no_identity_persists_cache(monkeypatch):
    """共享钥匙/无门路径恒为 None，行为不变。"""
    writes: list[int] = []
    _patch_live_path(monkeypatch, writes)
    monkeypatch.setattr(auth, "current_identity", lambda: None)

    asyncio.run(sep_politics.query_concept("自由", settings=_settings()))
    assert writes == [1]


# ------------------------------------------------- 真链路：中间件 → 工具边界


def _run_middleware(token: str, downstream):
    sent: list[dict] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "path": "/mcp",
        "headers": [(b"authorization", f"Bearer {token}".encode())],
    }
    asyncio.run(auth.BearerAuthMiddleware(downstream)(scope, receive, send))
    return sent


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv(auth.ENV_TOKEN, raising=False)
    for env in (ENV_ISSUER, ENV_LINE, ENV_PEM):
        monkeypatch.delenv(env, raising=False)
    yield


def test_real_read_ticket_does_not_write_cache(monkeypatch):
    monkeypatch.setenv(ENV_ISSUER, ISSUER)
    monkeypatch.setenv(ENV_LINE, LINE_NAME)
    monkeypatch.setenv(ENV_PEM, _PUB)
    writes: list[int] = []
    _patch_live_path(monkeypatch, writes)
    seen: dict = {}

    async def downstream(scope, receive, send):
        seen["identity"] = auth.current_identity()
        seen["result"] = await tools_placeholder._sep_concept_leg("自由", _settings())
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    _run_middleware(mint(scope="line:read"), downstream)

    assert seen["identity"] is not None, "中间件没把身份交给工具边界 = 接线断"
    assert seen["result"]["results"]
    assert writes == [], "真实 line:read 票不得写缓存"
