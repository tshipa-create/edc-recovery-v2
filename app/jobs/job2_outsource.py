"""
Job 2 — Re-validate & Outsource
Trigger: EventBridge daily at 09:00 SAST (after Job 1)

Picks up every account in NOTIFICATION_SENT state where the 2-day
notification window has elapsed.

Flow per account:
  1. Re-validate live Swordfish state (payments, PTP, substatus).
     → Conditions changed: ON_HOLD
  2. Fetch LendFusion contract for doc assembly.
  3. Build 6-doc pack (S3 + generate).
     → Client ID missing: ON_HOLD (if BLOCK_ON_MISSING_CLIENT_ID=1)
  4. POST vehicle details to Mobalyz API.
  5. POST document pack to Mobalyz API.
  6. POST /api/outsource/ to Swordfish.
  7. Add Swordfish comment + log EDC action.
  8. Transition → OUTSOURCED.
  9. Post Slack summary + upload CSV of outsourced accounts to S3.
"""
import asyncio
import csv
import io
import os
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from app.clients.lendfusion_client import LendFusionClient
from app.clients.mobalyz_client import MobalyzClient
from app.clients.s3_client import S3Client
from app.clients.snowflake_client import SnowflakeClient
from app.clients.swordfish_client import SwordfishClient
from app.config import Config
from app.models.account import AccountState, HoldReason, OutsourceReason
from app.services.doc_builder import DocBuilder  # no longer needs s3 param
from app.services.state_machine import StateMachine
from app.utils.logging_config import CustomLogger

logger = CustomLogger('Job2')

DRY_RUN = os.getenv('JOB2_DRY_RUN', '0') == '1'


async def run():
    logger.log_info("Job 2 started", dry_run=DRY_RUN,
                    window_days=Config.NOTIFICATION_WINDOW_DAYS,
                    edc_id=Config.MOBALYZ_SWORDFISH_EDC_ID)

    sf_db      = SnowflakeClient()
    lendfusion = LendFusionClient()
    mobalyz    = MobalyzClient()
    s3         = S3Client()
    counts     = {'processed': 0, 'outsourced': 0, 'on_hold': 0, 'errors': 0}
    csv_rows: List[Dict] = []

    async with SwordfishClient() as swf:
        sm          = StateMachine(sf_db)
        doc_builder = DocBuilder(swf)  # LendFusionDocs handles S3 internally

        accounts = await sm.get_accounts_in_state(AccountState.NOTIFICATION_SENT)
        eligible = [a for a in accounts
                    if _days_since(a.get('NOTIFICATION_SENT_AT')) >= Config.NOTIFICATION_WINDOW_DAYS]

        logger.log_info(f"{len(accounts)} NOTIFICATION_SENT, {len(eligible)} past window")

        for account in eligible:
            contract     = account.get('CONTRACT_NUMBER')
            swordfish_id = account.get('SWORDFISH_ACCOUNT_ID')
            counts['processed'] += 1

            try:
                outcome, row = await _process(
                    account, contract, swordfish_id,
                    lendfusion, mobalyz, swf, sm, doc_builder
                )
                counts[outcome] = counts.get(outcome, 0) + 1
                if outcome == 'outsourced' and row:
                    csv_rows.append(row)
            except Exception as e:
                logger.log_error("Unhandled error", contract=contract, error=str(e))
                counts['errors'] += 1

    await _post_results(counts, csv_rows, s3)
    logger.log_info("Job 2 done", **counts)


async def _process(
    account: Dict, contract: str, swordfish_id: Optional[int],
    lendfusion: LendFusionClient, mobalyz: MobalyzClient,
    swf: SwordfishClient, sm: StateMachine, doc_builder: DocBuilder,
) -> Tuple[str, Optional[Dict]]:

    queued_date = str(account.get('QUEUED_AT') or '')[:10]

    # 1. Re-validate
    if swordfish_id:
        hold_reason = await _revalidate(swf, swordfish_id, queued_date)
        if hold_reason:
            await sm.to_on_hold(contract, AccountState.NOTIFICATION_SENT, hold_reason)
            logger.log_info("ON_HOLD (re-validation)", contract=contract, reason=hold_reason)
            return 'on_hold', None

    # 2. LendFusion data
    data = await lendfusion.get_contract_info(contract)
    if not data:
        await sm.to_on_hold(contract, AccountState.NOTIFICATION_SENT,
                            HoldReason.CONDITIONS_NO_LONGER_MET)
        return 'on_hold', None

    loan_number  = _f(data, 'LoanNumber') or contract
    client_name  = _client_name(data)
    vehicle      = _vehicle(data)
    client       = _client(data)
    balance      = float(account.get('OUTSTANDING_BALANCE') or 0)

    # 3. Build document pack
    docs, missing = await doc_builder.build_pack(
        contract_number=contract,
        loan_number=loan_number,
        swordfish_account_id=swordfish_id or 0,
        client_name=client_name,
        client_phone=client['phone'],
        client_address=client['address'],
        make=vehicle['make'],
        model=vehicle['model'],
        year=vehicle['year'],
        vin=vehicle['chassis'],
        registration=vehicle['registration'],
        outstanding_balance=balance,
    )

    if Config.BLOCK_ON_MISSING_CLIENT_ID and 'Client ID' in missing:
        await sm.to_on_hold(contract, AccountState.NOTIFICATION_SENT, HoldReason.MISSING_CLIENT_ID)
        logger.log_warning("ON_HOLD — Client ID missing", contract=contract)
        return 'on_hold', None

    if not docs:
        await sm.to_on_hold(contract, AccountState.NOTIFICATION_SENT, 'no_docs_assembled')
        return 'on_hold', None

    # 4. Send vehicle to Mobalyz
    vehicle_payload = _mobalyz_vehicle(contract, client_name, client, vehicle)
    if not DRY_RUN:
        v_result = await mobalyz.send_vehicle_details(vehicle_payload)
        if not v_result.get('truly_successful'):
            logger.log_warning("Mobalyz vehicle send failed — continuing", contract=contract)
    else:
        logger.log_info("DRY RUN: skip Mobalyz vehicle send", contract=contract)

    await asyncio.sleep(Config.MOBALYZ_VEHICLE_TO_DOCS_DELAY)

    # 5. Send documents to Mobalyz
    chassis = vehicle['chassis']
    if not DRY_RUN:
        d_result = await mobalyz.send_documents(docs, deal_number=contract, chassis_number=chassis)
        if not d_result.get('IsSuccess'):
            logger.log_warning("Mobalyz docs send failed — continuing", contract=contract)
    else:
        logger.log_info("DRY RUN: skip Mobalyz docs send", contract=contract)

    # 6. Outsource in Swordfish
    if swordfish_id and Config.MOBALYZ_SWORDFISH_EDC_ID and not DRY_RUN:
        ok = await swf.outsource_to_edc(
            edc_id=Config.MOBALYZ_SWORDFISH_EDC_ID,
            account_ids=[swordfish_id],
            reason=OutsourceReason.REFUSES_TO_PAY,
        )
        if not ok:
            logger.log_warning("Swordfish outsource call failed — state updated anyway", contract=contract)

        # 7. Comment + EDC action
        await swf.add_comment(
            swordfish_id,
            f"Outsourced to Mobalyz (Gomo) on {datetime.now().strftime('%d %b %Y')}. "
            f"Contract: {contract}. Documents: {len(docs)} submitted. "
            f"Missing: {', '.join(missing) or 'none'}.",
            is_main=1,
        )
        await swf.log_edc_action(
            account_id=swordfish_id,
            edc_id=Config.MOBALYZ_SWORDFISH_EDC_ID,
            action='Outsourced',
            notes=f"Docs submitted: {len(docs)}. Missing: {missing}.",
        )

    # 8. Transition
    await sm.to_outsourced(contract, AccountState.NOTIFICATION_SENT,
                           mobalyz_deal_number=contract)
    logger.log_info("OUTSOURCED", contract=contract, docs=len(docs), missing=missing)

    return 'outsourced', {
        'contract_number': contract,
        'client_name':     client_name,
        'vehicle':         f"{vehicle['year']} {vehicle['make']} {vehicle['model']}",
        'registration':    vehicle['registration'],
        'chassis':         chassis,
        'balance':         balance,
        'docs_submitted':  len(docs),
        'docs_missing':    '|'.join(missing),
        'outsourced_at':   datetime.now(timezone.utc).isoformat(),
    }


async def _revalidate(swf: SwordfishClient, swordfish_id: int, queued_date: str) -> Optional[str]:
    if await swf.has_payment_since(swordfish_id, queued_date):
        return HoldReason.PAYMENT_RECEIVED
    if await swf.has_active_ptp(swordfish_id):
        return HoldReason.ACTIVE_PTP
    substatus = await swf.get_current_substatus(swordfish_id)
    if substatus and substatus in Config.AGENT_OWNED_SUBSTATUSES:
        return HoldReason.SUBSTATUS_CHANGED
    return None


def _days_since(ts) -> int:
    if ts is None:
        return 0
    try:
        dt = ts if hasattr(ts, 'year') else datetime.fromisoformat(str(ts))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt).days
    except Exception:
        return 0


def _mobalyz_vehicle(contract: str, client_name: str, client: Dict, vehicle: Dict) -> Dict:
    parts = client_name.split(' ', 1)
    return {
        'ChassisNumber':         vehicle['chassis'],
        'AcquireAccountNumber':  contract,
        'EngineNumber':          vehicle['engine'],
        'RegistrationNumber':    vehicle['registration'],
        'VehicleType':           vehicle['vehicle_type'],
        'Model':                 vehicle['model'],
        'Make':                  vehicle['make'],
        'Colour':                vehicle['colour'],
        'YearOfManufature':      vehicle['year'],
        'VehicleOwnerFirstName': parts[0] if parts else '',
        'VehicleOwnerLastName':  parts[1] if len(parts) > 1 else '',
        'OwnerTelephoneM':       client['phone'],
        'AddressLine1':          client['address'],
        'ZipCode':               client['zip_code'],
    }


def _vehicle(data: Dict) -> Dict:
    return {
        'chassis':      _f(data, 'ChassisNumber') or _f(data, 'Vin') or _f(data, 'VIN') or '',
        'registration': _f(data, 'RegistrationNumber') or _f(data, 'Registration') or '',
        'make':         _f(data, 'Make') or '',
        'model':        _f(data, 'Model') or '',
        'year':         str(_f(data, 'Year') or _f(data, 'YearOfManufacture') or ''),
        'colour':       _f(data, 'Colour') or _f(data, 'Color') or '',
        'engine':       _f(data, 'EngineNumber') or '',
        'vehicle_type': _f(data, 'VehicleType') or 'Sedan',
    }


def _client(data: Dict) -> Dict:
    return {
        'phone':    _f(data, 'CellNumber') or _f(data, 'Mobile') or '',
        'address':  _f(data, 'Address') or _f(data, 'AddressLine1') or '',
        'zip_code': _f(data, 'PostalCode') or _f(data, 'ZipCode') or '0000',
    }


def _client_name(data: Dict) -> str:
    first = _f(data, 'FirstName') or _f(data, 'DebtorFirstName') or ''
    last  = _f(data, 'LastName')  or _f(data, 'Surname') or ''
    full  = _f(data, 'FullName')  or _f(data, 'DebtorName') or ''
    return f"{first} {last}".strip() or full or 'Unknown'


def _f(d: Dict, *keys) -> Optional[str]:
    for k in keys:
        v = d.get(k) or d.get(k.lower()) or d.get(k.upper())
        if v is not None:
            return v
    return None


async def _post_results(counts: Dict, csv_rows: List[Dict], s3: S3Client):
    try:
        from app.clients.slack_client import SlackClient
        msg = (
            f"*[{Config.ENVIRONMENT}] Job 2 — Outsource*\n"
            f"Processed: {counts.get('processed', 0)} | "
            f"Outsourced: {counts.get('outsourced', 0)} | "
            f"On Hold: {counts.get('on_hold', 0)} | "
            f"Errors: {counts.get('errors', 0)}"
        )
        await SlackClient().post_message(message=msg)

        if csv_rows:
            buf = io.StringIO()
            writer = csv.DictWriter(buf, fieldnames=csv_rows[0].keys())
            writer.writeheader()
            writer.writerows(csv_rows)
            date_str = datetime.now().strftime('%Y-%m-%d')
            key = f"termination-reports/{date_str}_outsourced.csv"
            await s3.upload_document(buf.getvalue().encode(), key=key, content_type='text/csv')
            await SlackClient().post_message(
                message=f"CSV uploaded: s3://{Config.REPORTS_S3_BUCKET_NAME}/{key}"
            )
    except Exception as e:
        logger.log_warning("Slack/S3 post failed", error=str(e))


if __name__ == '__main__':
    asyncio.run(run())
