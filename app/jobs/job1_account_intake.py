"""
Job 1 — Account Intake & Notification
Trigger: EventBridge daily at 08:00 SAST

Flow per account in TERMINATION_QUEUE:
  1. Fetch LendFusion contract data.
  2. Re-validate live Swordfish state (payments, PTP, substatus).
  3. Check DPD meets minimum threshold.
  4. Upsert into TERMINATION_ACCOUNTS as CANDIDATE.
  5. Generate + email termination letter via SES.
  6. Transition → NOTIFICATION_SENT.
  7. Mark TERMINATION_QUEUE row as picked_up.

Accounts that fail steps 2-4 → ON_HOLD or CANCELLED (not emailed).
"""
import asyncio
import os
from datetime import datetime, timezone
from typing import Optional

from app.clients.lendfusion_client import LendFusionClient
from app.clients.snowflake_client import SnowflakeClient
from app.clients.swordfish_client import SwordfishClient
from app.config import Config
from app.models.account import AccountState, HoldReason
from app.services.state_machine import StateMachine
from app.services.termination_letter import TerminationLetterService
from app.utils.logging_config import CustomLogger

logger = CustomLogger('Job1')

QUEUE_TABLE = 'PLANET42_LIVE_DB.RECOVERIES.TERMINATION_QUEUE'

DRY_RUN = os.getenv('JOB1_DRY_RUN', '0') == '1'


async def run():
    logger.log_info("Job 1 started", dry_run=DRY_RUN, min_dpd=Config.TERMINATION_MIN_DPD)
    sf_db      = SnowflakeClient()
    lendfusion = LendFusionClient()
    letter_svc = TerminationLetterService()
    counts     = {'processed': 0, 'notified': 0, 'on_hold': 0, 'cancelled': 0, 'errors': 0}

    async with SwordfishClient() as swf:
        sm = StateMachine(sf_db)

        queue_rows = await sf_db.execute_query(f"""
            SELECT CONTRACT_NUMBER, SOURCE, QUEUED_AT
            FROM {QUEUE_TABLE}
            WHERE PICKED_UP = FALSE
            ORDER BY QUEUED_AT ASC
        """)

        if not queue_rows:
            logger.log_info("TERMINATION_QUEUE is empty — nothing to do")
            await _slack(counts, 0)
            return

        logger.log_info(f"{len(queue_rows)} accounts to process")

        for row in queue_rows:
            contract  = _f(row, 'CONTRACT_NUMBER')
            source    = _f(row, 'SOURCE') or 'DAILY_VIEW'
            queued_at = str(_f(row, 'QUEUED_AT') or datetime.now(timezone.utc))
            counts['processed'] += 1

            try:
                outcome = await _process(contract, source, queued_at,
                                         sf_db, lendfusion, swf, sm, letter_svc)
                counts[outcome] = counts.get(outcome, 0) + 1
            except Exception as e:
                logger.log_error("Unhandled error", contract=contract, error=str(e))
                counts['errors'] += 1
            finally:
                if not DRY_RUN:
                    await sf_db.execute_query(f"""
                        UPDATE {QUEUE_TABLE}
                        SET PICKED_UP = TRUE, PICKED_UP_AT = CURRENT_TIMESTAMP()
                        WHERE CONTRACT_NUMBER = '{contract}'
                    """)

    await _slack(counts, len(queue_rows))
    logger.log_info("Job 1 done", **counts)


async def _process(contract: str, source: str, queued_at: str,
                   sf_db: SnowflakeClient, lendfusion: LendFusionClient,
                   swf: SwordfishClient, sm: StateMachine,
                   letter_svc: TerminationLetterService) -> str:

    # 1. LendFusion contract data
    data = await lendfusion.get_contract_info(contract)
    if not data:
        logger.log_error("LendFusion returned nothing", contract=contract)
        await sm.upsert_from_queue(contract, source, queued_at)
        await sm.to_on_hold(contract, AccountState.CANDIDATE, HoldReason.CONDITIONS_NO_LONGER_MET)
        return 'on_hold'

    swordfish_id = _resolve_swf_id(data)
    queued_date  = queued_at[:10]

    # 2. Re-validate live Swordfish state
    if swordfish_id:
        hold_reason = await _revalidate(swf, swordfish_id, queued_date)
        if hold_reason:
            await sm.upsert_from_queue(contract, source, queued_at, swordfish_id)
            await sm.to_on_hold(contract, AccountState.CANDIDATE, hold_reason)
            logger.log_info("ON_HOLD (validation)", contract=contract, reason=hold_reason)
            return 'on_hold'

    # 3. DPD threshold
    dpd     = int(_f(data, 'DPD') or _f(data, 'Dpd') or 0)
    balance = float(_f(data, 'OutstandingBalance') or _f(data, 'Balance') or 0)
    if dpd < Config.TERMINATION_MIN_DPD:
        await sm.upsert_from_queue(contract, source, queued_at, swordfish_id)
        await sm.to_cancelled(contract, AccountState.CANDIDATE,
                              f'dpd_{dpd}_below_threshold_{Config.TERMINATION_MIN_DPD}')
        logger.log_info("CANCELLED — DPD below threshold", contract=contract, dpd=dpd)
        return 'cancelled'

    # 4. Upsert as CANDIDATE
    await sm.upsert_from_queue(contract, source, queued_at, swordfish_id)
    await sm.to_candidate(contract, dpd, balance, swordfish_id or 0, source)

    # 5. Email check
    client_email = _f(data, 'Email') or _f(data, 'ClientEmail') or _f(data, 'EmailAddress')
    if not client_email:
        logger.log_warning("No client email — cannot send letter", contract=contract)
        await sm.to_on_hold(contract, AccountState.CANDIDATE, HoldReason.MISSING_CLIENT_EMAIL)
        return 'on_hold'

    client_name = _client_name(data)
    vehicle     = _vehicle(data)

    # 6. Send letter
    sent = await letter_svc.send(
        client_email=client_email,
        client_name=client_name,
        contract_number=contract,
        vehicle_make=vehicle['make'],
        vehicle_model=vehicle['model'],
        vehicle_year=vehicle['year'],
        registration=vehicle['registration'],
        outstanding_balance=balance,
        dry_run=DRY_RUN,
    )
    if not sent:
        logger.log_warning("Letter send failed", contract=contract)
        return 'errors'

    # 7. Transition
    await sm.to_notification_sent(contract, AccountState.CANDIDATE)
    logger.log_info("Notified", contract=contract, email=client_email)
    return 'notified'


async def _revalidate(swf: SwordfishClient, swordfish_id: int, queued_date: str) -> Optional[str]:
    """Check live Swordfish state. Returns a HoldReason or None if clear."""
    if await swf.has_payment_since(swordfish_id, queued_date):
        return HoldReason.PAYMENT_RECEIVED
    if await swf.has_active_ptp(swordfish_id):
        return HoldReason.ACTIVE_PTP
    substatus = await swf.get_current_substatus(swordfish_id)
    if substatus and substatus in Config.AGENT_OWNED_SUBSTATUSES:
        return HoldReason.SUBSTATUS_CHANGED
    return None


def _resolve_swf_id(data: dict) -> Optional[int]:
    v = _f(data, 'AcquireAccountNumber') or _f(data, 'AccountNumber') or _f(data, 'SwordfishId')
    return int(v) if v and str(v).isdigit() else None


def _client_name(data: dict) -> str:
    first = _f(data, 'FirstName') or _f(data, 'DebtorFirstName') or ''
    last  = _f(data, 'LastName')  or _f(data, 'Surname') or _f(data, 'DebtorSurname') or ''
    full  = _f(data, 'FullName')  or _f(data, 'DebtorName') or ''
    return f"{first} {last}".strip() or full or 'Valued Client'


def _vehicle(data: dict) -> dict:
    return {
        'make':         _f(data, 'Make') or '',
        'model':        _f(data, 'Model') or '',
        'year':         str(_f(data, 'Year') or _f(data, 'YearOfManufacture') or ''),
        'registration': _f(data, 'RegistrationNumber') or _f(data, 'Registration') or '',
    }


def _f(d: dict, *keys) -> Optional[str]:
    for k in keys:
        v = d.get(k) or d.get(k.lower()) or d.get(k.upper())
        if v is not None:
            return v
    return None


async def _slack(counts: dict, total: int):
    try:
        from app.clients.slack_client import SlackClient
        await SlackClient().post_message(
            message=(
                f"*[{Config.ENVIRONMENT}] Job 1 — Account Intake*\n"
                f"Queue: {total} | Notified: {counts.get('notified', 0)} | "
                f"On Hold: {counts.get('on_hold', 0)} | "
                f"Cancelled: {counts.get('cancelled', 0)} | "
                f"Errors: {counts.get('errors', 0)}"
            )
        )
    except Exception as e:
        logger.log_warning("Slack failed", error=str(e))


if __name__ == '__main__':
    asyncio.run(run())
