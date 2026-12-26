"""SOAP adapter behaviour against a fake core: sessions, retries, idempotency."""
import re

import httpx
import pytest

from app.core import soap

NS = soap.NS


def ok(op: str, inner: str) -> httpx.Response:
    return httpx.Response(200, text=(f'<soapenv:Envelope xmlns:soapenv="{soap.SOAP_NS}" xmlns:core="{NS}"><soapenv:Body>'
                                     f"<core:{op}Response>{inner}</core:{op}Response></soapenv:Body></soapenv:Envelope>"))


def fault(code: str) -> httpx.Response:
    return httpx.Response(500, text=(f'<soapenv:Envelope xmlns:soapenv="{soap.SOAP_NS}" xmlns:core="{NS}"><soapenv:Body>'
                                     f"<soapenv:Fault><faultcode>soapenv:Client</faultcode><faultstring>{code}</faultstring>"
                                     f"<detail><core:ErrorCode>{code}</core:ErrorCode></detail></soapenv:Fault>"
                                     "</soapenv:Body></soapenv:Envelope>"))


class FakeCore:
    def __init__(self, busy_first=0, expire_after=25):
        self.tokens: dict[str, int] = {}
        self.n = 0
        self.busy_left = busy_first
        self.expire_after = expire_after
        self.submissions: dict[str, str] = {}
        self.created = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = request.content.decode()
        op = request.headers["SOAPAction"].strip('"').rsplit("/", 1)[1]
        if op == "Login":
            self.n += 1
            tok = f"t{self.n}"
            self.tokens[tok] = 0
            return ok(op, f"<core:SessionToken>{tok}</core:SessionToken>")
        tok = re.search(r"<c:SessionToken>(.*?)</c:SessionToken>", body).group(1)
        if tok not in self.tokens or self.tokens[tok] >= self.expire_after:
            return fault("SESSION_EXPIRED")
        self.tokens[tok] += 1
        if self.busy_left:
            self.busy_left -= 1
            return fault("SYSTEM_BUSY")
        if op == "SubmitClaimDecision":
            rid = re.search(r"<c:RequestId>(.*?)</c:RequestId>", body).group(1)
            if rid not in self.submissions:
                self.created += 1
                self.submissions[rid] = f"REF{self.created}"
            return ok(op, f"<core:ReferenceNumber>{self.submissions[rid]}</core:ReferenceNumber><core:Status>RECEIVED</core:Status>")
        if op == "GetPolicy":
            if "NOPE" in body:
                return fault("POLICY_NOT_FOUND")
            return ok(op, "<core:Policy><core:PolicyNumber>P1</core:PolicyNumber><core:Plan>SMART</core:Plan>"
                          "<core:Age>50</core:Age><core:SumInsured>500000</core:SumInsured></core:Policy>")
        return ok(op, "<core:Status>PENDING</core:Status>")


@pytest.fixture
def make_client(monkeypatch):
    monkeypatch.setattr(soap.time, "sleep", lambda s: None)

    def make(fake: FakeCore) -> soap.CoreClient:
        c = soap.CoreClient()
        c._http = httpx.Client(transport=httpx.MockTransport(fake))
        return c

    return make


def test_relogin_when_server_expires_session(make_client):
    fake = FakeCore(expire_after=2)
    c = make_client(fake)
    c.s = c.s.model_copy(update={"core_session_max_calls": 100})  # disable proactive refresh to exercise the fault path
    for _ in range(5):
        assert c.get_policy("P1")["plan"] == "SMART"
    assert c.stats.logins >= 2 and c.stats.retries >= 1


def test_proactive_refresh_before_25_calls(make_client):
    fake = FakeCore(expire_after=25)
    c = make_client(fake)
    for _ in range(30):
        c.get_claim_status("C1")
    assert c.stats.session_refreshes >= 1
    assert c.stats.retries == 0  # never hit SESSION_EXPIRED


def test_system_busy_is_retried(make_client):
    c = make_client(FakeCore(busy_first=2))
    assert c.get_policy("P1")["plan"] == "SMART"
    assert c.stats.retries == 2


def test_policy_not_found_is_not_retried(make_client):
    c = make_client(FakeCore())
    with pytest.raises(soap.PolicyNotFound):
        c.get_policy("NOPE")
    assert c.stats.retries == 0


def test_submit_is_idempotent_by_request_id(make_client):
    fake = FakeCore()
    c = make_client(fake)
    a = c.submit_decision("C1", "partial", 100.0, "r", "REQ-1")
    b = c.submit_decision("C1", "partial", 100.0, "r", "REQ-1")  # e.g. retry after a lost response
    assert a["reference_number"] == b["reference_number"] and fake.created == 1
