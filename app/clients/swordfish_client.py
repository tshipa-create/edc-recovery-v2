"""
Swordfish API client — full implementation based on API v4.1 PDF.

Auth: session-based (PHPSESSID cookie), auto-refreshed on 401.
All requests go through _request() which handles retries and session refresh.
"""
import aiohttp
import asyncio
import os
import time
from typing import Dict, List, Optional

from app.config import Config
from app.utils.logging_config import CustomLogger

logger = CustomLogger('SwordfishClient')


class SwordfishClient:
    MAX_REQ_COUNT   = 2
    REQ_TIMEOUT_SEC = 60
    RETRY_DELAY     = 5

    def __init__(self):
        self.base_url  = Config.SWORDFISH_BASE_URL
        self.username  = Config.SWORDFISH_USERNAME
        self.password  = Config.SWORDFISH_PASSWORD
        self.session_id: Optional[str]   = None
        self.session_expiry: Optional[float] = None
        self.session_duration = 900  # 15 minutes
        self._initialized     = False
        self._http: Optional[aiohttp.ClientSession] = None
        self._lock  = asyncio.Lock()
        self.max_unauth_retries = int(os.getenv('SWORDFISH_MAX_UNAUTH_RETRIES', '2'))
        self.retry_delay        = float(os.getenv('SWORDFISH_RETRY_DELAY_SECONDS', str(self.RETRY_DELAY)))

    async def __aenter__(self):
        await self.initialize()
        return self

    async def __aexit__(self, *_):
        await self.close()

    async def initialize(self) -> None:
        if not self._initialized:
            if self._http is None:
                self._http = aiohttp.ClientSession()
            await self._refresh_session()
            self._initialized = True

    async def close(self) -> None:
        if self._http and not self._http.closed:
            await self._http.close()
        self._http = None

    async def _refresh_session(self) -> str:
        current = time.time()
        if self.session_id and self.session_expiry and current <= self.session_expiry:
            return self.session_id
        async with self._lock:
            current = time.time()
            if self.session_id and self.session_expiry and current <= self.session_expiry:
                return self.session_id
            self.session_id = await self._login()
            self.session_expiry = time.time() + self.session_duration
            logger.log_info("Swordfish session refreshed")
            return self.session_id

    async def _login(self) -> str:
        if self._http is None:
            self._http = aiohttp.ClientSession()
        async with self._http.post(
            f"{self.base_url}/api/login",
            json={"sf_username": self.username, "sf_password": self.password},
            timeout=self.REQ_TIMEOUT_SEC,
        ) as resp:
            try:
                data = await resp.json()
            except Exception:
                text = await resp.text()
                raise Exception(f"Swordfish login non-JSON ({resp.status}): {text[:200]}")
            if data.get("code") not in (200, "200"):
                raise Exception(f"Swordfish login failed: code={data.get('code')}")
            # Prefer aiohttp cookie jar
            cookie = resp.cookies.get("PHPSESSID")
            if cookie:
                return cookie.value
            # Fallback: parse Set-Cookie header
            set_cookie = resp.headers.get("Set-Cookie", "")
            if "PHPSESSID=" in set_cookie:
                start = set_cookie.index("PHPSESSID=") + len("PHPSESSID=")
                end   = set_cookie.find(";", start)
                return set_cookie[start:end] if end != -1 else set_cookie[start:]
            raise Exception("No PHPSESSID in Swordfish login response")

    async def _request(self, method: str, endpoint: str, body: Dict = None,
                       params: Dict = None, _req: int = 0, _unauth: int = 0) -> Dict:
        await self.initialize()
        if not endpoint.endswith('/'):
            endpoint += '/'
        headers = {
            'Accept': 'application/json',
            'Content-Type': 'application/json',
            'Cookie': f"PHPSESSID={self.session_id}",
            'X-Requested-With': 'XMLHttpRequest',
        }
        if self._http is None:
            self._http = aiohttp.ClientSession()
        try:
            async with self._http.request(
                method.upper(),
                f"{self.base_url}{endpoint}",
                json=body if method.upper() != 'GET' else None,
                params=params if method.upper() == 'GET' else None,
                headers=headers,
                timeout=self.REQ_TIMEOUT_SEC,
            ) as resp:
                try:
                    data = await resp.json()
                except Exception:
                    text = await resp.text()
                    data = {"code": resp.status, "raw": text[:500]}

                code = data.get("code", resp.status)

                if code in (401, '401', 403, '403') or resp.status in (401, 403):
                    if _unauth < self.max_unauth_retries:
                        self.session_id = None
                        await self._refresh_session()
                        await asyncio.sleep(self.retry_delay * (2 ** _unauth))
                        return await self._request(method, endpoint, body, params, _req + 1, _unauth + 1)
                    raise Exception(f"Swordfish unauthorized after {self.max_unauth_retries} retries")

                if resp.status >= 500:
                    if _req < self.MAX_REQ_COUNT:
                        await asyncio.sleep(self.retry_delay)
                        return await self._request(method, endpoint, body, params, _req + 1, _unauth)
                    raise Exception(f"Swordfish server error {resp.status}")

                return data

        except asyncio.TimeoutError:
            if _req < self.MAX_REQ_COUNT:
                await asyncio.sleep(self.retry_delay)
                return await self._request(method, endpoint, body, params, _req + 1, _unauth)
            raise Exception("Swordfish request timed out after retries")

    def _ok(self, data: Dict) -> bool:
        return data.get("code") in (200, "200")

    # ──────────────────────────── READ ENDPOINTS ─────────────────────────────

    async def get_account(self, account_id: int) -> Optional[Dict]:
        """GET /api/accounts/{id}/ — current status + sub_status."""
        data = await self._request("GET", f"/api/accounts/{account_id}")
        if self._ok(data):
            return data.get("data") or data
        return None

    async def get_payments(self, account_id: int, date_from: str) -> List[Dict]:
        """GET /api/payments/?account_id={id}&date_from={YYYY-MM-DD} — payments after a date."""
        data = await self._request("GET", "/api/payments", params={"account_id": account_id, "date_from": date_from})
        return data.get("data") or [] if self._ok(data) else []

    async def get_ptps(self, account_id: int) -> List[Dict]:
        """GET /api/ptp/?account_id={id} — active promise-to-pay arrangements."""
        data = await self._request("GET", "/api/ptp", params={"account_id": account_id})
        return data.get("data") or [] if self._ok(data) else []

    async def get_transactions(self, account_id: int) -> List[Dict]:
        """GET /api/transactions/{account_id}/ — full transaction history (for account statement)."""
        data = await self._request("GET", f"/api/transactions/{account_id}")
        return data.get("data") or [] if self._ok(data) else []

    async def get_outsourced_accounts(self, edc_id: int) -> List[Dict]:
        """GET /api/outsource/{edc_id}/ — accounts currently outsourced to this EDC."""
        data = await self._request("GET", f"/api/outsource/{edc_id}")
        return data.get("data") or [] if self._ok(data) else []

    async def get_file_categories(self) -> List[Dict]:
        """GET /api/account_file_categories/ — file categories for file registration."""
        data = await self._request("GET", "/api/account_file_categories")
        return data.get("data") or [] if self._ok(data) else []

    # ─────────────────────────── WRITE ENDPOINTS ─────────────────────────────

    async def set_substatus(self, account_id: int, substatus_id: int, comment: str = "") -> bool:
        """PUT /api/account_substatus/ — change account sub-status."""
        data = await self._request("PUT", "/api/account_substatus", {
            "account_id": account_id,
            "sub_status_id": substatus_id,
            "comment": comment,
        })
        code   = data.get("code")
        status = str(data.get("status", "")).lower()
        if code in (200, "200"):
            return True
        # Swordfish sometimes returns 400 with a success-flavoured message
        if code in (400, "400") and ("already has" in status or "sub-status changed" in status):
            return True
        logger.log_warning("set_substatus failed", account_id=account_id, substatus_id=substatus_id, resp=data)
        return False

    async def add_comment(self, account_id: int, comment: str, is_main: int = 0) -> bool:
        """POST /api/comments/ — add a comment. is_main=1 sets it as the main comment."""
        data = await self._request("POST", "/api/comments", {
            "account_id": account_id,
            "comment": comment,
            "is_main": is_main,
        })
        if self._ok(data):
            return True
        logger.log_warning("add_comment failed", account_id=account_id, resp=data)
        return False

    async def register_file(self, account_id: int, filename: str, file_category_id: int,
                            sha1hash: str, filesize: int, mimetype: str, remote_server: str) -> bool:
        """POST /api/account_files/ — register a file reference on the account (visible in Swordfish UI)."""
        data = await self._request("POST", "/api/account_files", {
            "account_id": account_id,
            "filename": filename,
            "file_category_id": file_category_id,
            "sha1hash": sha1hash,
            "filesize": filesize,
            "mimetype": mimetype,
            "remote_server": remote_server,
        })
        if self._ok(data):
            return True
        logger.log_warning("register_file failed", account_id=account_id, filename=filename, resp=data)
        return False

    async def apply_flag(self, account_id: int, flag_id: int) -> bool:
        """POST /api/account_flags/ — apply a flag to an account."""
        data = await self._request("POST", "/api/account_flags", {"account_id": account_id, "flag_id": flag_id})
        return self._ok(data)

    async def remove_flag(self, account_id: int, flag_id: int) -> bool:
        """DELETE /api/account_flags/ — remove a flag from an account."""
        data = await self._request("DELETE", "/api/account_flags", {"account_id": account_id, "flag_id": flag_id})
        return self._ok(data)

    async def apply_debtor_flag(self, debtor_id: int, flag_id: int) -> bool:
        """POST /api/debtor_flags/ — apply a debtor-level flag (e.g. absconded)."""
        data = await self._request("POST", "/api/debtor_flags", {"debtor_id": debtor_id, "flag_id": flag_id})
        return self._ok(data)

    async def set_custom_field(self, account_id: int, custom_fields: Dict) -> bool:
        """PUT /api/custom_field_values/ — set custom field values on an account."""
        data = await self._request("PUT", "/api/custom_field_values", {
            "reference_id": str(account_id),
            "reference": "account",
            "custom_fields": custom_fields,
        })
        code   = data.get("code")
        status = str(data.get("status", "")).lower()
        if code in (200, "200"):
            return True
        if code in (400, "400") and any(w in status for w in ("already", "updated", "exists")):
            return True
        return False

    async def log_edc_action(self, account_id: int, edc_id: int, action: str, notes: str = "") -> bool:
        """POST /api/edc_actions/ — log an EDC action (audit trail only)."""
        data = await self._request("POST", "/api/edc_actions", {
            "account_id": account_id,
            "edc_id": edc_id,
            "action": action,
            "notes": notes,
        })
        return self._ok(data)

    # ──────────────────────────── EDC OUTSOURCE ──────────────────────────────

    async def outsource_to_edc(self, edc_id: int, account_ids: List[int], reason: str) -> bool:
        """
        POST /api/outsource/ — outsource accounts to an EDC (Mobalyz/Gomo).

        Args:
            edc_id:      Mobalyz's registered EDC ID in Swordfish.
            account_ids: List of Swordfish numeric account IDs.
            reason:      e.g. 'Refuses to Pay', 'No Trace', 'Absconded'.
        """
        data = await self._request("POST", "/api/outsource", {
            "edc_id": edc_id,
            "account_ids": account_ids,
            "outsource_reason": reason,
        })
        if self._ok(data):
            logger.log_info("outsource_to_edc succeeded", edc_id=edc_id, accounts=account_ids)
            return True
        logger.log_warning("outsource_to_edc failed", edc_id=edc_id, accounts=account_ids, resp=data)
        return False

    async def return_from_edc(self, edc_id: int, account_ids: List[int], notes: str = "") -> bool:
        """PUT /api/outsource/ — return accounts from EDC back to internal collections."""
        data = await self._request("PUT", "/api/outsource", {
            "edc_id": edc_id,
            "account_ids": account_ids,
            "notes": notes,
        })
        return self._ok(data)

    # ─────────────────────────── VALIDATION HELPERS ──────────────────────────

    async def has_payment_since(self, account_id: int, since_date: str) -> bool:
        """True if any payment received on or after since_date (YYYY-MM-DD)."""
        payments = await self.get_payments(account_id, since_date)
        return len(payments) > 0

    async def has_active_ptp(self, account_id: int) -> bool:
        """True if an active promise-to-pay exists on the account."""
        ptps = await self.get_ptps(account_id)
        return len(ptps) > 0

    async def get_current_substatus(self, account_id: int) -> Optional[str]:
        """Return the current sub_status string, or None."""
        account = await self.get_account(account_id)
        if account:
            return account.get("sub_status") or account.get("substatus")
        return None
