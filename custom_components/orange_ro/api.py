"""Read-only client for My Orange (Orange Romania), using a session opened by the user.

The My Orange login needs Google reCAPTCHA Enterprise, encrypted credentials and an SMS/e-mail
code: only a person can do it. This client NEVER logs in. The user logs in in a browser (the Home
Assistant browser + HA Session Bridge extension, or pastes the Cookie header); this client then
reads the same JSON the My Orange web app reads:

  GET /myaccount/api/v4/userData                      -> {data: {isUserLogged, currentUser}}     (session check)
  GET /myaccount/api/v4/profiles                      -> {profiles: [{id, name, ocn, ...}], lastSelectedSubscriberId}
  GET /myaccount/api/v4/profile/<id>/invoiceInfo      -> {data: {lastBillIssueDate, lastBillIssuedAmount, dueDate,
                                                         nextBillDate, totalBalanceAmount, billDay, reference}}  (ms epochs)
  GET /myaccount/api/v4/profiles/<id>/transactions    -> {currentMsisdn, transactions: [{code AINV, ref1 (invoice),
                                                         ref2 (msisdn), transDate, value, balance (still owed)}]}
  GET /myaccount/api/v4/<msisdn>/cronos               -> {resources: [{name, resourceUnit, remaining, consumed, total, validUntil}]}
  GET /myaccount/api/v4/invoice/download/signed/<ref1>?ocn=<customer number> -> application/pdf
"""
from __future__ import annotations

import base64
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
import json
import logging
from typing import Any

import aiohttp
from yarl import URL

from .const import API, ROOT

_LOGGER = logging.getLogger(__name__)
LOGIN_PATH = "/accounts/login"  # the login form: login-user, login, ...
LOGIN_FORM_MARK = 'type="password"'
_HEADERS = {"Accept": "application/json, text/plain, */*", "Referer": f"{ROOT}/myaccount/reshape/",
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/146.0 Safari/537.36"}


class PpcError(Exception):
    """Network or unexpected payload (name kept from the PPC skeleton)."""


class PpcSessionExpired(PpcError):
    """My Orange no longer accepts the session: log in again in the browser."""


def parse_cookies(text: str) -> dict[str, str]:
    text = text.strip()
    if text.lower().startswith("cookie:"):
        text = text[7:]
    out: dict[str, str] = {}
    for part in text.replace("\n", ";").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            if k.strip():
                out[k.strip()] = v.strip()
    return out


def _ms(v: Any) -> date | None:
    try:
        return datetime.fromtimestamp(int(v) / 1000, timezone.utc).astimezone().date() if v else None
    except (TypeError, ValueError, OSError):
        return None


def _num(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


@dataclass
class Invoice:
    id: str
    number: str
    issued: date | None
    due: date | None
    amount: float
    amount_at_issue: float
    remaining: float

    @property
    def unpaid(self) -> bool:
        return self.remaining > 0.005

    def as_dict(self) -> dict[str, Any]:
        return {"number": self.number, "date": self.issued.isoformat() if self.issued else None,
                "due_date": self.due.isoformat() if self.due else None, "amount": self.amount,
                "amount_at_issue": self.amount_at_issue, "remaining": self.remaining, "unpaid": self.unpaid}


@dataclass
class Payment:  # Orange lists no payments; kept so the shared coordinator code works
    date: date | None
    amount: float
    method: str

    @property
    def key(self) -> str:
        return f"{self.date}|{self.amount}|{self.method}"

    def as_dict(self) -> dict[str, Any]:
        return {"date": self.date.isoformat() if self.date else None, "amount": self.amount, "method": self.method}


@dataclass
class Reading:  # unused for Orange (no meter); kept for the shared cache code
    start: date | None
    end: date | None
    old: float | None
    new: float | None
    kwh: float
    kind: str
    meter: str

    def as_dict(self) -> dict[str, Any]:
        return {}


@dataclass
class PpcData:
    payment_code: str = ""            # customer number (OCN)
    location: dict[str, Any] = field(default_factory=dict)   # profile + msisdn
    balance: float = 0.0              # total to pay
    invoices: list[Invoice] = field(default_factory=list)
    payments: list[Payment] = field(default_factory=list)
    readings: list[Reading] = field(default_factory=list)
    monthly: list[dict[str, Any]] = field(default_factory=list)
    meter: str | None = None
    due: date | None = None
    next_bill: date | None = None
    resources: list[dict[str, Any]] = field(default_factory=list)
    resources_valid_until: date | None = None

    @property
    def amount_due(self) -> float:
        return round(max(self.balance, 0.0), 2)

    @property
    def credit(self) -> float:
        return round(max(-self.balance, 0.0), 2)

    @property
    def sorted_invoices(self) -> list[Invoice]:
        return sorted(self.invoices, key=lambda i: (i.issued or date.min, i.id), reverse=True)

    @property
    def latest(self) -> Invoice | None:
        inv = self.sorted_invoices
        return inv[0] if inv else None

    @property
    def unpaid(self) -> list[Invoice]:
        return [i for i in self.invoices if i.unpaid]

    @property
    def next_due(self) -> date | None:
        d = [i.due for i in self.unpaid if i.due] or ([self.due] if self.due and self.amount_due > 0 else [])
        return min(d) if d else None

    @property
    def last_payment(self) -> Payment | None:
        return None

    def paid_in_year(self, year: int) -> float:
        return round(sum(i.amount for i in self.invoices if i.issued and i.issued.year == year and not i.unpaid), 2)

    def invoiced_in_year(self, year: int) -> float:
        return round(sum(i.amount for i in self.invoices if i.issued and i.issued.year == year), 2)

    @property
    def meter_index(self) -> float | None:
        return None

    @property
    def last_reading(self) -> date | None:
        return None

    def kwh_in_year(self, year: int) -> float | None:
        return None


class PpcClient:
    """Uses the browser's My Orange session cookies. Never logs in."""

    def __init__(self, session: aiohttp.ClientSession, cookies: str, payment_code: str = "") -> None:
        self._session = session
        self.payment_code = (payment_code or "").strip()   # OCN
        self.profile_id: Any = None
        self.msisdn: str | None = None
        self.set_cookies(cookies)

    def set_cookies(self, cookies: str) -> None:
        self._session.cookie_jar.update_cookies(parse_cookies(cookies), URL(ROOT + "/"))

    async def _get(self, path: str, *, raw: bool = False, _retry: bool = True) -> Any:
        url = path if path.startswith("http") else f"{API}/{path}"
        try:
            async with self._session.get(url, headers=_HEADERS, allow_redirects=False) as resp:
                if resp.status in (301, 302, 303, 307, 308) and _retry:
                    location = resp.headers.get("Location", "")
                elif resp.status in (301, 302, 303, 307, 308, 401, 403):
                    raise PpcSessionExpired(f"{path}: HTTP {resp.status}")
                else:
                    location = None
                    if resp.status >= 400:
                        raise PpcError(f"{path}: HTTP {resp.status}")
                    if raw:
                        return await resp.read(), resp.headers.get("Content-Type", "")
                    text = await resp.text()
        except PpcError:
            raise
        except (aiohttp.ClientError, TimeoutError) as err:
            raise PpcError(f"{path}: {err}") from err
        if location is not None:
            # My Orange renews a lapsed account session through its login service (SSO) with
            # redirects, as in a browser. Follow them on www.orange.ro only, keep the renewed
            # cookies, then ask again once. Ending on the login form = really logged out.
            await self._renew(url, location)
            return await self._get(path, raw=raw, _retry=False)
        if text.lstrip().startswith("<"):
            raise PpcSessionExpired(f"{path}: got the login page")
        try:
            return json.loads(text)
        except ValueError as err:
            raise PpcError(f"{path}: not JSON") from err

    async def _renew(self, start: str, location: str) -> None:
        hops: list[str] = []
        current = URL(start)
        for _ in range(8):
            if not location:
                break
            nxt = current.join(URL(location))
            hops.append(nxt.path)
            if nxt.host != URL(ROOT).host:
                raise PpcSessionExpired(f"renewal left www.orange.ro ({nxt.host})")
            if LOGIN_PATH in nxt.path.lower():
                raise PpcSessionExpired("renewal ended on the login form: " + " > ".join(hops))
            try:
                async with self._session.get(nxt, headers={**_HEADERS, "Accept": "text/html,application/json,*/*"},
                                             allow_redirects=False) as resp:
                    body = await resp.text(errors="ignore") if resp.status < 300 else ""
                    location = resp.headers.get("Location", "") if resp.status in (301, 302, 303, 307, 308) else ""
            except (aiohttp.ClientError, TimeoutError) as err:
                raise PpcError(f"renewal: {err}") from err
            if not location and LOGIN_FORM_MARK in body:
                raise PpcSessionExpired("renewal ended on the login form: " + " > ".join(hops))
            current = nxt
        _LOGGER.info("My Orange session renewed through %s", " > ".join(hops) or "-")

    async def check(self) -> dict[str, Any]:
        body = await self._get("userData")
        data = (body or {}).get("data") or {}
        if not data.get("isUserLogged"):
            raise PpcSessionExpired("userData: not logged in")
        return data

    async def balance(self) -> float:
        """Keep-alive + live amount to pay."""
        await self.check()
        if self.profile_id is None:
            await self._select()
        info = (await self._get(f"profile/{self.profile_id}/invoiceInfo") or {}).get("data") or {}
        return _num(info.get("totalBalanceAmount"))

    async def _select(self) -> dict[str, Any]:
        body = await self._get("profiles") or {}
        profiles = body.get("profiles") or []
        sel = [p for p in profiles if not self.payment_code or str(p.get("ocn")) == self.payment_code]
        if len(sel) != 1:
            raise PpcError(f"set a payment code (customer number) that identifies one profile (found {len(sel)})")
        p = sel[0]
        self.profile_id, self.payment_code = p.get("id"), str(p.get("ocn") or "")
        return p

    async def fetch(self) -> PpcData:
        await self.check()
        prof = await self._select()
        info = (await self._get(f"profile/{self.profile_id}/invoiceInfo") or {}).get("data") or {}
        tx = await self._get(f"profiles/{self.profile_id}/transactions") or {}
        self.msisdn = tx.get("currentMsisdn") or self.msisdn
        data = PpcData(payment_code=self.payment_code, balance=_num(info.get("totalBalanceAmount")),
                       due=_ms(info.get("dueDate")), next_bill=_ms(info.get("nextBillDate")))
        data.location = {"customer": prof.get("name"), "customer_number": self.payment_code,
                         "profile_id": self.profile_id, "msisdn": self.msisdn, "bill_day": info.get("billDay")}
        for t in tx.get("transactions") or []:
            if t.get("code") != "AINV":
                continue
            ref = str(t.get("ref1") or "")
            data.invoices.append(Invoice(id=ref, number=ref, issued=_ms(t.get("transDate")), due=None,
                                         amount=_num(t.get("value")), amount_at_issue=_num(t.get("value")),
                                         remaining=_num(t.get("balance"))))
        latest = data.latest
        if latest and latest.unpaid and data.due:  # only the open invoice's due date is known
            latest.due = data.due
        if self.msisdn:
            try:
                cr = await self._get(f"{self.msisdn}/cronos") or {}
                for r in cr.get("resources") or []:
                    data.resources.append({"name": r.get("name"), "unit": r.get("resourceUnit"),
                                           "remaining": r.get("remaining"), "consumed": r.get("consumed"),
                                           "total": r.get("total"), "valid_until": (r.get("validUntil") or "")[:10]})
                vu = [r["valid_until"] for r in data.resources if r.get("valid_until")]
                data.resources_valid_until = date.fromisoformat(min(vu)) if vu else None
            except PpcSessionExpired:
                raise
            except PpcError as err:
                _LOGGER.debug("Orange cronos failed: %s", err)
        return data

    async def download_invoice(self, ref: str) -> bytes:
        # needs the customer number: ?ocn=<OCN> (else HTTP 400 "Required String parameter 'ocn'")
        body, ctype = await self._get(f"invoice/download/signed/{ref}?ocn={self.payment_code}", raw=True)
        if body.startswith(b"%PDF"):
            return body
        text = body.decode("utf-8", "ignore").strip()
        try:
            j = json.loads(text)
        except ValueError:
            j = text.strip('"')
        cand = []
        def walk(o):
            if isinstance(o, dict):
                for v in o.values(): walk(v)
            elif isinstance(o, list):
                for v in o: walk(v)
            elif isinstance(o, str):
                cand.append(o)
        walk(j)
        for s in cand:
            if s.startswith("JVBER"):
                return base64.b64decode(s)
            if s.startswith("http"):
                pdf, _ = await self._get(s, raw=True)
                if pdf.startswith(b"%PDF"):
                    return pdf
        raise PpcError("invoice download did not give a PDF")
