"""Who a request is from: a caller's own token, a person's sign-in, or the shared token that says nothing."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException
from fastapi.testclient import TestClient
from jwt.algorithms import RSAAlgorithm
from pydantic import ValidationError

from helm.app import create_app
from helm.bus import MemoryBus
from helm.config import Config
from helm.db import Database
from helm.mcp_server import agent_name, build_server
from helm.service import HelmService
from helm.signin import SignIn, SignInConfig, SignInError

from .conftest import config

ISSUER = "https://id.example.net"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)
DOOR = {"target": "ent_DOOR", "action": "lock.unlock"}
CALLERS = [{"name": "agent:seer", "token": "seer-t"}, {"name": "service:conn", "token": "conn-t", "may": []}]
SIGN_IN = {"issuer": ISSUER, "audience": ["conn"], "roles": {"house": ["owners"]}}


def signed(name: str | None = "bea", key: Any = KEY, kid: str = "k1", alg: str = "RS256", **over: Any) -> str:
    t = int(time.time())
    claims: dict[str, Any] = {"iss": ISSUER, "aud": "conn", "sub": f"id-{name}", "iat": t, "exp": t + 3600,
                              "preferred_username": name, "groups": ["house"]} | over
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, key, algorithm=alg, headers={"kid": kid})


class Provider:
    """Pocket ID's two public documents, and how often they were read."""

    def __init__(self) -> None:
        self.reads, self.down, self.issuer = 0, False, ISSUER

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("down")
        if request.url.path == "/.well-known/openid-configuration":
            self.reads += 1
            return httpx.Response(200, json={"issuer": self.issuer, "jwks_uri": f"{ISSUER}/jwks.json"})
        return httpx.Response(200, json={"keys": [json.loads(RSAAlgorithm.to_jwk(KEY.public_key())) | {"kid": "k1"},
                                                  {"kty": "AKP", "kid": "future"}]})


@pytest.fixture
def provider() -> Provider:
    return Provider()


Client = Callable[..., TestClient]


@pytest.fixture
def client(provider: Provider) -> Iterator[Client]:
    made: list[TestClient] = []

    def make(sign_in: dict[str, Any] | None = SIGN_IN, **http: Any) -> TestClient:
        cfg = config(http={"token": "shared", "callers": CALLERS} | http, sign_in=sign_in)
        app = create_app(cfg, HelmService(cfg, Database("memory"), MemoryBus()), transport=httpx.MockTransport(provider))
        c = TestClient(app)
        c.__enter__()
        made.append(c)
        return c

    yield make
    for c in made:
        c.__exit__(None, None, None)


def as_(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def ask(c: TestClient, token: str, **body: Any) -> httpx.Response:
    return c.post("/commands", headers=as_(token), json=DOOR | body)


def decide(c: TestClient, cid: str, token: str, verb: str = "approve", **body: Any) -> httpx.Response:
    return c.post(f"/commands/{cid}/{verb}", headers=as_(token), json=body)


def test_a_signed_in_person_approves_as_themselves(client: Client, provider: Provider) -> None:
    c = client()
    assert c.get("/api/me", headers=as_(signed())).json() == {
        "name": "bea", "kind": "person", "roles": ["owners"], "may": ["decide", "request"]}
    r = ask(c, "seer-t")
    assert r.status_code == 201 and r.json()["requested_by"] == "agent:seer"
    cid = r.json()["id"]
    out = decide(c, cid, signed(), note="ok").json()
    assert out["approvals"][0] | {"at": ""} == {"by": "bea", "by_id": "id-bea", "at": "", "note": "ok", "checked": []}
    # roles come from the sign-in alone: adam owns the house in the config file, but not in his groups
    refused = decide(c, cid, signed("adam", groups=["guests"]))
    assert refused.status_code == 409 and "roles" in refused.json()["detail"]
    assert decide(c, cid, signed("adam", groups=None)).status_code == 409
    assert provider.reads == 1  # the keys are kept


def test_nobody_acts_as_someone_else(client: Client) -> None:
    c = client()
    assert ask(c, signed(), requested_by="adam").status_code == 403
    assert ask(c, "seer-t", requested_by="adam").status_code == 403
    cid = ask(c, signed()).json()["id"]
    r = decide(c, cid, signed("dee"), by="adam")
    assert r.status_code == 403 and r.json()["detail"] == "this token is dee's, so it can't act as adam"
    # the same sign-in under a new name is still the requester
    own = decide(c, cid, signed("beatrix", sub="id-bea"))
    assert own.status_code == 409 and "own command" in own.json()["detail"]


def test_rejecting_goes_by_the_sign_ins_roles(client: Client) -> None:
    c = client()
    cid = ask(c, "seer-t").json()["id"]
    refused = decide(c, cid, signed("adam", groups=["guests"]), "reject", note="no")
    assert refused.status_code == 409 and "roles" in refused.json()["detail"]
    assert decide(c, cid, signed(), "reject", note="no").json()["state"] == "rejected"


def test_own_approval_goes_by_the_sign_in(client: Client) -> None:
    c = client()
    door = c.app.state.service.policies.policies[0]  # type: ignore[attr-defined]
    door.approvals, door.approvers, door.own_approval = 1, ["owners"], ["ent_DOOR"]
    mine = ask(c, signed("adam", groups=["guests"])).json()["id"]  # an owner in the config file, but not in the sign-in
    assert "roles" in decide(c, mine, signed("adam", groups=["guests"])).json()["detail"]
    seers = ask(c, "seer-t").json()["id"]
    assert decide(c, seers, "seer-t").status_code == 403
    beas = ask(c, signed()).json()["id"]
    assert decide(c, beas, signed("dee", groups=["guests"]), by="bea").status_code == 403
    assert decide(c, beas, signed()).json()["approvals"][0]["by_id"] == "id-bea"


def test_an_agents_token_never_decides(client: Client) -> None:
    c = client()
    cid = ask(c, signed()).json()["id"]
    for verb in ("approve", "reject"):
        r = decide(c, cid, "seer-t", verb)
        assert r.status_code == 403 and r.json()["detail"] == "agent:seer may not decide commands"
    with pytest.raises(ValidationError, match="only a person may decide"):
        config(http={"callers": [{"name": "agent:seer", "token": "x", "may": ["decide"]}]})


def test_with_sign_in_the_shared_token_only_reads(client: Client) -> None:
    c = client()
    assert c.get("/commands", headers=as_("shared")).status_code == 200
    r = ask(c, "shared", requested_by="adam")
    assert r.status_code == 403 and "sign in" in r.json()["detail"]
    assert ask(c, "conn-t").status_code == 403 and c.get("/commands", headers=as_("conn-t")).status_code == 200


def test_without_sign_in_the_shared_token_names_its_actor_as_before(client: Client) -> None:
    c = client(sign_in=None)
    cid = ask(c, "shared", requested_by="adam").json()["id"]
    assert ask(c, "shared").status_code == 422
    assert decide(c, cid, "shared", by="bea").json()["approvals"][0]["by"] == "bea"
    assert ask(c, "seer-t").json()["requested_by"] == "agent:seer"
    assert c.get("/commands").status_code == 401
    assert c.get("/commands", headers=as_(signed())).status_code == 401


def test_with_nothing_configured_everything_is_open(client: Client) -> None:
    c = client(sign_in=None, token=None, callers=[])
    assert c.post("/commands", json=DOOR | {"requested_by": "adam"}).status_code == 201


def _hmac_with_the_public_key() -> str:
    pem = KEY.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    head, body, _ = signed().split(".")
    import base64
    import hashlib
    import hmac

    head = base64.urlsafe_b64encode(b'{"alg":"HS256","kid":"k1"}').rstrip(b"=").decode()
    mac = hmac.new(pem, f"{head}.{body}".encode(), hashlib.sha256).digest()
    return f"{head}.{body}." + base64.urlsafe_b64encode(mac).rstrip(b"=").decode()


@pytest.mark.parametrize("token", [
    signed(exp=int(time.time()) - 3600), signed(aud="another-app"), signed(iss="https://evil.example"), signed(key=OTHER),
    signed(kid="nope"), signed(None), signed("agent:seer"), signed("service:conn"), signed(sub=None), signed(exp=None),
    _hmac_with_the_public_key(), jwt.encode({"sub": "x"}, None, algorithm="none", headers={"kid": "k1"}), "garbage", "",
], ids=["expired", "audience", "issuer", "signature", "unknown key", "no name", "agent name", "service name", "no sub",
        "no expiry", "hmac", "unsigned", "garbage", "empty"])
def test_a_token_that_proves_nothing_is_refused(client: Client, token: str) -> None:
    assert client().get("/commands", headers=as_(token)).status_code == 401


def test_a_provider_that_is_down_or_wrong_lets_nobody_in(
    client: Client, provider: Provider, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("helm.id_token.RETRY", 0)
    c = client()
    provider.down = True
    assert c.get("/commands", headers=as_(signed())).status_code == 503
    assert c.get("/commands", headers=as_("seer-t")).status_code == 200  # others don't need it
    provider.down, provider.issuer = False, "https://evil.example"
    assert c.get("/commands", headers=as_(signed())).status_code == 503
    provider.issuer = ISSUER
    assert c.get("/commands", headers=as_(signed())).status_code == 200
    provider.down = True
    assert c.get("/commands", headers=as_(signed())).status_code == 200  # the keys are kept
    reads = provider.reads
    assert c.get("/commands", headers=as_(signed(kid="nope"))).status_code == 401
    assert provider.reads == reads  # and made-up key ids don't make Helm ask again and again


@pytest.mark.parametrize("doc", [[], {"issuer": ISSUER}, {"issuer": ISSUER, "jwks_uri": f"{ISSUER}/odd"}])
def test_an_odd_provider_is_a_503(client: Client, doc: Any) -> None:
    cfg = config(sign_in=SIGN_IN)
    odd = httpx.MockTransport(lambda q: httpx.Response(200, json={"keys": ["x"]} if q.url.path == "/odd" else doc))
    with TestClient(create_app(cfg, HelmService(cfg, Database("memory"), MemoryBus()), transport=odd)) as c:
        assert c.get("/commands", headers=as_(signed())).status_code == 503


async def test_a_known_key_never_waits_and_a_withdrawn_one_stops_counting(monkeypatch: pytest.MonkeyPatch) -> None:
    provider, slow = Provider(), asyncio.Event()

    async def answer(request: httpx.Request) -> httpx.Response:
        if provider.down:
            await slow.wait()
        return provider(request)

    s = SignIn(SignInConfig.model_validate(SIGN_IN), httpx.MockTransport(answer))
    assert (await s.person(signed())).name == "bea"
    provider.down = True
    monkeypatch.setattr("helm.id_token.REFETCH", 0)
    s.provider._next = 0
    stuck = asyncio.create_task(s.person(signed(kid="made-up")))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert s.provider._lock.locked()
    assert (await asyncio.wait_for(s.person(signed()), 1)).name == "bea"
    slow.set()
    with pytest.raises(HTTPException):
        await stuck
    s.provider._read = s.provider._next = float("-inf")  # an hour on, still down: the keys it has go on working
    assert (await s.person(signed())).name == "bea"
    provider.down, s.provider._next = False, 0
    monkeypatch.setattr(RSAAlgorithm, "to_jwk", lambda key: "{\"kty\": \"AKP\"}")  # withdrawn
    with pytest.raises(SignInError):
        await s.person(signed())


def test_an_unset_shared_token_is_an_error_not_an_open_door(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HELM_T", "s3")
    assert config(http={"token": "${HELM_T}"}).http.token == "s3"
    monkeypatch.delenv("HELM_T")
    with pytest.raises(ValidationError, match="isn't set"):
        config(http={"token": "${HELM_T}"})
    with pytest.raises(ValidationError, match="needs a name"):
        config(http={"callers": [{"name": " ", "token": "x"}]})


def test_tokens_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SEER_T", "s3")
    monkeypatch.delenv("MISSING_T", raising=False)
    cfg = config(http={"callers": [{"name": "agent:seer", "token": "${SEER_T}"}, {"name": "agent:x", "token": "${MISSING_T}"}]})
    assert [c.token for c in cfg.http.callers] == ["s3", None]
    for same in ([CALLERS[0], CALLERS[0] | {"token": "other"}], [CALLERS[0], CALLERS[1] | {"token": "seer-t"}]):
        with pytest.raises(ValidationError, match="same"):
            config(http={"callers": same})


async def test_over_mcp_everyone_is_an_agent() -> None:
    from fastmcp import Client as McpClient

    assert [agent_name(n) for n in ("adam", "agent:seer", "agent", "")] == ["agent:adam", "agent:seer", "agent", "agent"]
    cfg: Config = config()
    svc = HelmService(cfg, Database("memory"), MemoryBus())
    async with McpClient(build_server(svc)) as c:
        await c.call_tool("request_command", DOOR | {"reason": "x", "requested_by": "adam"})
    assert svc.commands()[0].requested_by == "agent:adam"


async def test_over_mcp_http_an_agent_needs_its_own_token() -> None:
    cfg = config(http={"callers": [*CALLERS, {"name": "adam", "token": "adam-t"},
                                       {"name": "agent:drill", "token": "drill-t", "exercises": ["pad7"]}]})
    svc = HelmService(cfg, Database("memory"), MemoryBus())
    app = build_server(svc).http_app(stateless_http=True, json_response=True)

    async def call(token: str, tool: str = "request_command", **args: Any) -> httpx.Response:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://127.0.0.1") as http:
            return await http.post("/mcp", headers=as_(token) | {"Accept": "application/json, text/event-stream"}, json={
                "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}})

    async with app.router.lifespan_context(app):
        for bad in ("nope", "adam-t", "drill-t"):  # a person's own token isn't an agent's, and one for exercises has HTTP only
            assert (await call(bad, "policies")).status_code == 401
        ok = await call("seer-t", **DOOR, reason="x")
        assert ok.status_code == 200 and not ok.json()["result"].get("isError"), ok.text
        assert (await call("seer-t", **DOOR, reason="x", requested_by="agent:other")).json()["result"]["isError"]
        assert (await call("conn-t", **DOOR, reason="x")).json()["result"]["isError"]
    assert [c.requested_by for c in svc.commands()] == ["agent:seer"]
