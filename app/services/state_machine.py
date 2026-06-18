"""
Termination account state machine.

Every state transition:
  1. Validates the current state permits the move.
  2. Writes the new state + timestamp to Snowflake TERMINATION_ACCOUNTS.

Snowflake table: PLANET42_LIVE_DB.RECOVERIES.TERMINATION_ACCOUNTS
"""
from datetime import datetime, timezone
from typing import List, Optional

from app.models.account import AccountState
from app.clients.snowflake_client import SnowflakeClient
from app.utils.logging_config import CustomLogger

logger = CustomLogger('StateMachine')

TABLE = 'PLANET42_LIVE_DB.RECOVERIES.TERMINATION_ACCOUNTS'

# Valid transitions: current_state → [allowed next states]
TRANSITIONS = {
    AccountState.CANDIDATE:         [AccountState.NOTIFICATION_SENT, AccountState.ON_HOLD, AccountState.CANCELLED],
    AccountState.NOTIFICATION_SENT: [AccountState.OUTSOURCED, AccountState.ON_HOLD, AccountState.CANCELLED, AccountState.REINSTATED],
    AccountState.OUTSOURCED:        [AccountState.VEHICLE_SECURED, AccountState.REINSTATED, AccountState.ABSCONDED, AccountState.COMPLETED],
    AccountState.VEHICLE_SECURED:   [AccountState.COMPLETED],
    AccountState.ON_HOLD:           [AccountState.CANDIDATE, AccountState.NOTIFICATION_SENT, AccountState.CANCELLED],
    # Terminal states
    AccountState.REINSTATED:  [],
    AccountState.ABSCONDED:   [],
    AccountState.CANCELLED:   [],
    AccountState.COMPLETED:   [],
}


def _now() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')


def _esc(v) -> str:
    """Escape a value for a Snowflake string literal."""
    return str(v).replace("'", "''")


class StateMachine:
    def __init__(self, snowflake: SnowflakeClient):
        self.sf = snowflake

    def _validate(self, current: str, next_state: str) -> None:
        allowed = TRANSITIONS.get(current, [])
        if next_state not in allowed:
            raise ValueError(f"Invalid transition {current} → {next_state}. Allowed: {allowed}")

    async def _update(self, contract_number: str, fields: dict) -> None:
        fields['UPDATED_AT'] = _now()
        set_clause = ', '.join(
            f'"{k}" = \'{_esc(v)}\'' if v is not None else f'"{k}" = NULL'
            for k, v in fields.items()
        )
        sql = f"UPDATE {TABLE} SET {set_clause} WHERE CONTRACT_NUMBER = '{_esc(contract_number)}'"
        await self.sf.execute_query(sql)

    # ─────────────────── TRANSITIONS ─────────────────────────────────────────

    async def to_candidate(self, contract_number: str, dpd: int, balance: float,
                           swordfish_id: int, source: str = 'DAILY_VIEW') -> None:
        await self._update(contract_number, {
            'STATE': AccountState.CANDIDATE,
            'SWORDFISH_ACCOUNT_ID': swordfish_id,
            'DPD': dpd,
            'OUTSTANDING_BALANCE': balance,
            'SOURCE': source,
            'HOLD_REASON': None,
        })
        logger.log_info("→ CANDIDATE", contract=contract_number)

    async def to_notification_sent(self, contract_number: str, current_state: str) -> None:
        self._validate(current_state, AccountState.NOTIFICATION_SENT)
        await self._update(contract_number, {
            'STATE': AccountState.NOTIFICATION_SENT,
            'NOTIFICATION_SENT_AT': _now(),
        })
        logger.log_info("→ NOTIFICATION_SENT", contract=contract_number)

    async def to_outsourced(self, contract_number: str, current_state: str,
                            mobalyz_deal_number: str) -> None:
        self._validate(current_state, AccountState.OUTSOURCED)
        await self._update(contract_number, {
            'STATE': AccountState.OUTSOURCED,
            'OUTSOURCED_AT': _now(),
            'MOBALYZ_DEAL_NUMBER': mobalyz_deal_number,
        })
        logger.log_info("→ OUTSOURCED", contract=contract_number)

    async def to_vehicle_secured(self, contract_number: str, current_state: str,
                                 in_bond_s3_key: str) -> None:
        self._validate(current_state, AccountState.VEHICLE_SECURED)
        await self._update(contract_number, {
            'STATE': AccountState.VEHICLE_SECURED,
            'SECURED_AT': _now(),
            'IN_BOND_S3_KEY': in_bond_s3_key,
        })
        logger.log_info("→ VEHICLE_SECURED", contract=contract_number)

    async def to_on_hold(self, contract_number: str, current_state: str, reason: str) -> None:
        self._validate(current_state, AccountState.ON_HOLD)
        await self._update(contract_number, {
            'STATE': AccountState.ON_HOLD,
            'HOLD_REASON': reason,
        })
        logger.log_info("→ ON_HOLD", contract=contract_number, reason=reason)

    async def to_cancelled(self, contract_number: str, current_state: str, reason: str) -> None:
        self._validate(current_state, AccountState.CANCELLED)
        await self._update(contract_number, {
            'STATE': AccountState.CANCELLED,
            'HOLD_REASON': reason,
        })
        logger.log_info("→ CANCELLED", contract=contract_number, reason=reason)

    async def to_reinstated(self, contract_number: str, current_state: str) -> None:
        self._validate(current_state, AccountState.REINSTATED)
        await self._update(contract_number, {'STATE': AccountState.REINSTATED})
        logger.log_info("→ REINSTATED", contract=contract_number)

    async def to_completed(self, contract_number: str, current_state: str) -> None:
        self._validate(current_state, AccountState.COMPLETED)
        await self._update(contract_number, {'STATE': AccountState.COMPLETED})
        logger.log_info("→ COMPLETED", contract=contract_number)

    # ─────────────────── QUERIES ──────────────────────────────────────────────

    async def get_accounts_in_state(self, state: str) -> List[dict]:
        sql = f"SELECT * FROM {TABLE} WHERE STATE = '{_esc(state)}' ORDER BY QUEUED_AT ASC"
        return await self.sf.execute_query(sql)

    async def get_account(self, contract_number: str) -> Optional[dict]:
        sql = f"SELECT * FROM {TABLE} WHERE CONTRACT_NUMBER = '{_esc(contract_number)}' LIMIT 1"
        rows = await self.sf.execute_query(sql)
        return rows[0] if rows else None

    async def upsert_from_queue(self, contract_number: str, source: str, queued_at: str,
                                swordfish_id: Optional[int] = None) -> None:
        """Insert into TERMINATION_ACCOUNTS only if not already tracked."""
        existing = await self.get_account(contract_number)
        if existing:
            return
        sid = str(swordfish_id) if swordfish_id else 'NULL'
        sql = f"""
        INSERT INTO {TABLE}
          (CONTRACT_NUMBER, STATE, SOURCE, QUEUED_AT, SWORDFISH_ACCOUNT_ID, UPDATED_AT)
        VALUES
          ('{_esc(contract_number)}', '{AccountState.CANDIDATE}', '{_esc(source)}',
           '{_esc(queued_at)}', {sid}, '{_now()}')
        """
        await self.sf.execute_query(sql)
        logger.log_info("Inserted CANDIDATE", contract=contract_number, source=source)
