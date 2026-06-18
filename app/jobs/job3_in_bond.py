"""
Job 3 — In Bond Processing
Trigger: EventBridge daily at 10:00 SAST
        (also triggered real-time via S3 event → Lambda when a PDF is uploaded)

Agents upload In Bond confirmation PDFs to the S3 drop zone:
  s3://{IN_BOND_BUCKET}/in-bond-confirmations/pending/{CONTRACT_NUMBER}_*.pdf

This job:
  1. Lists all PDFs in the pending prefix.
  2. Parses the contract number from each filename.
  3. Verifies account is in OUTSOURCED state.
  4. Transitions → VEHICLE_SECURED.
  5. Updates Swordfish:
       - set substatus to DEF SEC (SWORDFISH_DEF_SEC_SUBSTATUS_ID)
       - add main comment
       - register the In Bond PDF as an account file
       - log EDC action
  6. Moves the PDF from pending → processed in S3.
  7. Posts a Slack notification per vehicle secured.

Filename convention (agents must follow this):
  {CONTRACT_NUMBER}_{any description}.pdf
  e.g.  P42-12345_auction_nation_2026-05-03.pdf
"""
import asyncio
import os
from datetime import datetime
from typing import Optional

import boto3

from app.clients.snowflake_client import SnowflakeClient
from app.clients.swordfish_client import SwordfishClient
from app.config import Config
from app.models.account import AccountState
from app.services.state_machine import StateMachine
from app.utils.logging_config import CustomLogger

logger = CustomLogger('Job3')

DRY_RUN = os.getenv('JOB3_DRY_RUN', '0') == '1'


async def run():
    logger.log_info("Job 3 (In Bond) started", dry_run=DRY_RUN,
                    bucket=Config.IN_BOND_BUCKET,
                    prefix=Config.IN_BOND_PENDING_PREFIX)

    sf_db  = SnowflakeClient()
    counts = {'scanned': 0, 'secured': 0, 'skipped': 0, 'errors': 0}

    async with SwordfishClient() as swf:
        sm = StateMachine(sf_db)

        pending = _list_pending()
        counts['scanned'] = len(pending)
        logger.log_info(f"Found {len(pending)} pending In Bond PDFs")

        for key in pending:
            contract = _parse_contract(key)
            if not contract:
                logger.log_warning("Cannot parse contract from filename", key=key)
                counts['skipped'] += 1
                continue

            try:
                ok = await _process(contract, key, swf, sm)
                if ok:
                    counts['secured'] += 1
                    await _slack_secured(contract, key)
                else:
                    counts['skipped'] += 1
            except Exception as e:
                logger.log_error("Error", contract=contract, key=key, error=str(e))
                counts['errors'] += 1

    logger.log_info("Job 3 done", **counts)


async def _process(contract: str, s3_key: str,
                   swf: SwordfishClient, sm: StateMachine) -> bool:

    account = await sm.get_account(contract)
    if not account:
        logger.log_warning("Contract not in TERMINATION_ACCOUNTS", contract=contract)
        return False

    state = account.get('STATE')
    if state != AccountState.OUTSOURCED:
        logger.log_warning("Account not OUTSOURCED — skipping", contract=contract, state=state)
        return False

    swordfish_id = account.get('SWORDFISH_ACCOUNT_ID')

    if not DRY_RUN:
        await sm.to_vehicle_secured(contract, AccountState.OUTSOURCED, s3_key)

        if swordfish_id:
            today = datetime.now().strftime('%d %b %Y')

            if Config.SWORDFISH_DEF_SEC_SUBSTATUS_ID:
                await swf.set_substatus(
                    swordfish_id,
                    Config.SWORDFISH_DEF_SEC_SUBSTATUS_ID,
                    f"Vehicle secured — In Bond confirmed {today}",
                )

            await swf.add_comment(
                swordfish_id,
                f"Vehicle physically secured by Mobalyz/Gomo. "
                f"In Bond PDF confirmed {today}. DEF SEC process initiated.",
                is_main=1,
            )

            if Config.MOBALYZ_SWORDFISH_EDC_ID:
                await swf.log_edc_action(
                    account_id=swordfish_id,
                    edc_id=Config.MOBALYZ_SWORDFISH_EDC_ID,
                    action='Vehicle Secured',
                    notes=f"In Bond PDF: {s3_key}",
                )

            if Config.SWORDFISH_IN_BOND_FILE_CATEGORY_ID:
                filename = s3_key.split('/')[-1]
                await swf.register_file(
                    account_id=swordfish_id,
                    filename=filename,
                    file_category_id=Config.SWORDFISH_IN_BOND_FILE_CATEGORY_ID,
                    sha1hash='',
                    filesize=0,
                    mimetype='application/pdf',
                    remote_server=f"s3://{Config.IN_BOND_BUCKET}/{s3_key}",
                )

        _move_to_processed(s3_key)

    logger.log_info("VEHICLE_SECURED", contract=contract, key=s3_key)
    return True


def _list_pending() -> list:
    try:
        s3     = boto3.client('s3', region_name=Config.AWS_REGION)
        pager  = s3.get_paginator('list_objects_v2')
        keys   = []
        for page in pager.paginate(Bucket=Config.IN_BOND_BUCKET, Prefix=Config.IN_BOND_PENDING_PREFIX):
            for obj in page.get('Contents', []):
                if obj['Key'].lower().endswith('.pdf'):
                    keys.append(obj['Key'])
        return keys
    except Exception as e:
        logger.log_error("Failed to list pending In Bond objects", error=str(e))
        return []


def _parse_contract(s3_key: str) -> Optional[str]:
    """
    Extract contract number from filename.
    Convention: {CONTRACT_NUMBER}_{anything}.pdf
    """
    filename = s3_key.split('/')[-1]
    if '_' in filename:
        return filename.split('_')[0]
    return filename.rsplit('.', 1)[0] or None


def _move_to_processed(source_key: str) -> None:
    try:
        s3       = boto3.client('s3', region_name=Config.AWS_REGION)
        filename = source_key.split('/')[-1]
        dest_key = f"{Config.IN_BOND_PROCESSED_PREFIX}{datetime.now().strftime('%Y/%m/%d/')}{filename}"
        s3.copy_object(
            Bucket=Config.IN_BOND_BUCKET,
            CopySource={'Bucket': Config.IN_BOND_BUCKET, 'Key': source_key},
            Key=dest_key,
        )
        s3.delete_object(Bucket=Config.IN_BOND_BUCKET, Key=source_key)
        logger.log_info("Moved to processed", src=source_key, dst=dest_key)
    except Exception as e:
        logger.log_error("Failed to move In Bond PDF", key=source_key, error=str(e))


async def _slack_secured(contract: str, s3_key: str):
    try:
        from app.clients.slack_client import SlackClient
        await SlackClient().post_message(
            message=(
                f"*[{Config.ENVIRONMENT}] Vehicle Secured*\n"
                f"Contract: `{contract}` — In Bond confirmed.\n"
                f"DEF SEC process initiated. File: `{s3_key.split('/')[-1]}`"
            )
        )
    except Exception as e:
        logger.log_warning("Slack failed", error=str(e))


if __name__ == '__main__':
    asyncio.run(run())
