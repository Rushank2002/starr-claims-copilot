"""SOAP 1.1 adapter for the Starr Health core system (M6).

Handles: session reuse with proactive refresh (server expires sessions after 5 min or 25 calls),
re-login on SESSION_EXPIRED, retry with backoff on SYSTEM_BUSY / timeouts / 5xx, and idempotent
decision submission via RequestId (safe to retry a submit whose response we never saw).
"""
import logging
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from xml.sax.saxutils import escape

import httpx

from app.config import get_settings

log = logging.getLogger("core.soap")

NS = "http://starrhealth.example/core/v1"
SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"


class CoreError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class PolicyNotFound(CoreError):
    pass


RETRYABLE = {"SYSTEM_BUSY", "TRANSPORT", "HTTP_5XX"}


@dataclass
class CallStats:
    calls: int = 0
    logins: int = 0
    retries: int = 0
    session_refreshes: int = 0
    last_ms: float = 0.0


class CoreClient:
    def __init__(self) -> None:
        self.s = get_settings()
        self._lock = threading.Lock()
        self._token: str | None = None
        self._token_at = 0.0
        self._token_calls = 0
        self.stats = CallStats()
        self._http = httpx.Client(timeout=self.s.core_timeout_s)

    # ------------------------------------------------------------------ transport
    def _envelope(self, op: str, params: dict) -> str:
        body = "".join(f"<c:{k}>{escape(str(v))}</c:{k}>" for k, v in params.items() if v is not None)
        return (f'<?xml version="1.0" encoding="UTF-8"?><soapenv:Envelope xmlns:soapenv="{SOAP_NS}" xmlns:c="{NS}">'
                f"<soapenv:Body><c:{op}>{body}</c:{op}></soapenv:Body></soapenv:Envelope>")

    def _post(self, op: str, params: dict) -> ET.Element:
        t0 = time.monotonic()
        try:
            r = self._http.post(
                self.s.core_url,
                content=self._envelope(op, params).encode(),
                headers={"Content-Type": "text/xml; charset=utf-8", "SOAPAction": f'"{NS}/{op}"'},
            )
        except httpx.TransportError as exc:  # timeouts, resets
            raise CoreError("TRANSPORT", str(exc) or type(exc).__name__) from exc
        finally:
            self.stats.last_ms = (time.monotonic() - t0) * 1000
            self.stats.calls += 1
        try:
            root = ET.fromstring(r.content)
        except ET.ParseError as exc:
            code = "HTTP_5XX" if r.status_code >= 500 else "BAD_RESPONSE"
            raise CoreError(code, f"HTTP {r.status_code}: {r.text[:200]}") from exc
        body = root.find(f"{{{SOAP_NS}}}Body")
        fault = body.find(f"{{{SOAP_NS}}}Fault") if body is not None else None
        if fault is not None:
            code_el = fault.find(f".//{{{NS}}}ErrorCode")
            code = code_el.text if code_el is not None else (fault.findtext("faultcode") or "FAULT")
            msg = fault.findtext("faultstring") or ""
            if code == "POLICY_NOT_FOUND":
                raise PolicyNotFound(code, msg)
            raise CoreError(code, msg)
        if r.status_code >= 500:
            raise CoreError("HTTP_5XX", f"HTTP {r.status_code}")
        resp = body.find(f"{{{NS}}}{op}Response") if body is not None else None
        if resp is None:
            raise CoreError("BAD_RESPONSE", f"no {op}Response in body")
        return resp

    # ------------------------------------------------------------------ session
    def _login(self) -> None:
        resp = self._post("Login", {"Username": self.s.core_username, "Password": self.s.core_password})
        token = resp.findtext(f"{{{NS}}}SessionToken")
        if not token:
            raise CoreError("LOGIN_FAILED", "no SessionToken")
        self._token, self._token_at, self._token_calls = token, time.monotonic(), 0
        self.stats.logins += 1

    def _session(self) -> str:
        too_old = time.monotonic() - self._token_at > self.s.core_session_max_age_s
        too_used = self._token_calls >= self.s.core_session_max_calls
        if self._token is None or too_old or too_used:
            if self._token is not None:
                self.stats.session_refreshes += 1
            self._login()
        self._token_calls += 1
        return self._token  # type: ignore[return-value]

    def call(self, op: str, params: dict) -> ET.Element:
        """Authenticated call with retries. Serialised per process: the session is shared state."""
        attempt = 0
        with self._lock:
            while True:
                try:
                    token = self._session()
                    return self._post(op, {"SessionToken": token, **params})
                except CoreError as e:
                    if e.code == "SESSION_EXPIRED" and attempt < self.s.core_max_retries:
                        self._token = None  # force re-login, retry immediately
                        attempt += 1
                        self.stats.retries += 1
                        continue
                    if e.code in RETRYABLE and attempt < self.s.core_max_retries:
                        delay = min(1.5 * (2 ** attempt), 20)
                        log.info("core %s %s, retry %d in %.1fs", op, e.code, attempt + 1, delay)
                        time.sleep(delay)
                        attempt += 1
                        self.stats.retries += 1
                        continue
                    raise

    # ------------------------------------------------------------------ operations
    def get_policy(self, policy_number: str) -> dict:
        resp = self.call("GetPolicy", {"PolicyNumber": policy_number})
        p = resp.find(f"{{{NS}}}Policy")
        if p is None:
            raise CoreError("BAD_RESPONSE", "no Policy element")
        g = lambda tag: p.findtext(f"{{{NS}}}{tag}")  # noqa: E731
        return {
            "policy_number": g("PolicyNumber"),
            "plan": g("Plan"),
            "member_name": g("MemberName"),
            "age": int(g("Age")) if g("Age") else None,
            "gender": g("Gender"),
            "date_of_birth": g("DateOfBirth"),
            "sum_insured": float(g("SumInsured")) if g("SumInsured") else None,
            "first_policy_start_date": g("FirstPolicyStartDate"),
        }

    def submit_decision(self, claim_id: str, decision: str, amount: float, remarks: str, request_id: str) -> dict:
        resp = self.call("SubmitClaimDecision", {
            "ClaimId": claim_id,
            "Decision": decision.upper(),
            "PayableAmount": f"{amount:.2f}",
            "Remarks": remarks[:1000],
            "RequestId": request_id,
        })
        return {"reference_number": resp.findtext(f"{{{NS}}}ReferenceNumber"), "status": resp.findtext(f"{{{NS}}}Status")}

    def get_claim_status(self, claim_id: str) -> dict:
        resp = self.call("GetClaimStatus", {"ClaimId": claim_id})
        amt = resp.findtext(f"{{{NS}}}PayableAmount")
        return {
            "status": resp.findtext(f"{{{NS}}}Status"),
            "reference_number": resp.findtext(f"{{{NS}}}ReferenceNumber") or None,
            "payable_amount": float(amt) if amt else None,
        }


_client: CoreClient | None = None
_client_lock = threading.Lock()


def client() -> CoreClient:
    global _client
    with _client_lock:
        if _client is None:
            _client = CoreClient()
        return _client
