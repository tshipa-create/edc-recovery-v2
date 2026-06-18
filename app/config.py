"""
Configuration for the EDC Recovery v2 service.

All config is read from environment variables. In local development, .env is loaded.
In AWS (ECS / Lambda), variables are injected by the task definition (sourced from Secrets Manager).

Required env vars:
  # Snowflake
  SF_USER, SF_PASSWORD, SF_ACCOUNT, SF_WAREHOUSE, SF_DATABASE, SF_SCHEMA

  # LendFusion
  LENDFUSION_BASE_URL, LENDFUSION_API_KEY (or LENDFUSION_TOKEN)
  LENDFUSION_S3_BUCKET_NAME

  # Swordfish
  SWORDFISH_BASE_URL, SWORDFISH_USERNAME, SWORDFISH_PASSWORD
  MOBALYZ_SWORDFISH_EDC_ID          — Mobalyz's registered EDC ID in Swordfish
  SWORDFISH_DEF_SEC_SUBSTATUS_ID    — substatus ID for "DEF SEC" / vehicle secured
  SWORDFISH_IN_BOND_FILE_CATEGORY_ID — file category ID for In Bond documents

  # Mobalyz
  MOBALYZ_BASE_URL, MOBALYZ_CLIENT_ID, MOBALYZ_CLIENT_SECRET
  MOBALYZ_SUBSCRIPTION_KEY, MOBALYZ_SCOPE, MOBALYZ_ACCESS_TOKEN_URL

  # AWS
  AWS_REGION, AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY
  S3_BUCKET_NAME (or LENDFUSION_S3_BUCKET_NAME)
  REPORTS_S3_BUCKET_NAME            — bucket for CSV reports + In Bond drop zone

  # SES (termination letters)
  SES_SENDER_EMAIL                  — verified sender in AWS SES
  SES_REPLY_TO_EMAIL                — reply-to (defaults to sender)

  # Slack
  SLACK_BOT_TOKEN, SLACK_CHANNEL_ID (or SLACK_CHANNEL)

  # Pipeline tuning
  TERMINATION_MIN_DPD               — minimum DPD to qualify (default 90)
  NOTIFICATION_WINDOW_DAYS          — days after letter before outsourcing (default 2)
  BLOCK_ON_MISSING_CLIENT_ID        — hold outsource if client ID missing (default 1)
  MOBALYZ_DRY_RUN                   — skip Mobalyz API writes (default 0 in prod)
  JOB1_DRY_RUN / JOB2_DRY_RUN / JOB3_DRY_RUN
"""
import json
import os
from datetime import datetime

try:
    from dotenv import load_dotenv
    if not os.getenv('AWS_EXECUTION_ENV', ''):
        load_dotenv(override=True)
except ImportError:
    pass


class Config:
    ENVIRONMENT = (os.getenv('ENVIRONMENT') or os.getenv('STAGE') or 'DEV').upper()

    # ── Snowflake ──────────────────────────────────────────────────────────────
    SF_USER      = os.getenv('SF_USER')
    SF_PASSWORD  = os.getenv('SF_PASSWORD')
    SF_ACCOUNT   = os.getenv('SF_ACCOUNT')
    SF_WAREHOUSE = os.getenv('SF_WAREHOUSE')
    SF_DATABASE  = os.getenv('SF_DATABASE')
    SF_SCHEMA    = os.getenv('SF_SCHEMA')

    # ── LendFusion ────────────────────────────────────────────────────────────
    LENDFUSION_BASE_URL  = os.getenv('LENDFUSION_BASE_URL')
    LENDFUSION_API_KEY   = os.getenv('LENDFUSION_API_KEY') or os.getenv('LENDFUSION_TOKEN')
    LENDFUSION_S3_BUCKET = os.getenv('LENDFUSION_S3_BUCKET_NAME')

    # ── Swordfish ─────────────────────────────────────────────────────────────
    SWORDFISH_BASE_URL = os.getenv('SWORDFISH_BASE_URL')
    SWORDFISH_USERNAME = os.getenv('SWORDFISH_USERNAME')
    SWORDFISH_PASSWORD = os.getenv('SWORDFISH_PASSWORD')

    # These three must be confirmed with Swordfish admin before go-live
    MOBALYZ_SWORDFISH_EDC_ID          = int(os.getenv('MOBALYZ_SWORDFISH_EDC_ID', '0') or '0')
    SWORDFISH_DEF_SEC_SUBSTATUS_ID    = int(os.getenv('SWORDFISH_DEF_SEC_SUBSTATUS_ID', '0') or '0')
    SWORDFISH_IN_BOND_FILE_CATEGORY_ID = int(os.getenv('SWORDFISH_IN_BOND_FILE_CATEGORY_ID', '0') or '0')

    # ── Mobalyz ───────────────────────────────────────────────────────────────
    MOBALYZ_BASE_URL         = os.getenv('MOBALYZ_BASE_URL')
    MOBALYZ_CLIENT_ID        = os.getenv('MOBALYZ_CLIENT_ID')
    MOBALYZ_CLIENT_SECRET    = os.getenv('MOBALYZ_CLIENT_SECRET')
    MOBALYZ_SUBSCRIPTION_KEY = os.getenv('MOBALYZ_SUBSCRIPTION_KEY')
    MOBALYZ_SCOPE            = os.getenv('MOBALYZ_SCOPE')
    MOBALYZ_ACCESS_TOKEN_URL = os.getenv('MOBALYZ_ACCESS_TOKEN_URL')
    MOBALYZ_DOCUMENTS_ENDPOINT = os.getenv('MOBALYZ_DOCUMENTS_ENDPOINT', '/recoveryvehicles/UploadVehicleDocs')
    MOBALYZ_TOKEN_FILE       = os.getenv('MOBALYZ_TOKEN_FILE', '.mobalyz_token')

    _is_non_prod = ENVIRONMENT in {'DEV', 'TEST', 'LOCAL', 'SANDBOX'}
    _dry_run_default = '1' if _is_non_prod else '0'
    MOBALYZ_DRY_RUN = os.getenv('MOBALYZ_DRY_RUN', _dry_run_default).lower() in ('1', 'true', 'yes')
    MOBALYZ_DRY_RUN_LOG_DIR = os.getenv('MOBALYZ_DRY_RUN_LOG_DIR')
    MOBALYZ_PERSIST_TOKENS  = os.getenv('MOBALYZ_PERSIST_TOKENS', 'false' if _is_non_prod else 'true').lower() == 'true'

    # ── AWS / S3 ──────────────────────────────────────────────────────────────
    AWS_REGION             = os.getenv('AWS_REGION', 'af-south-1')
    AWS_ACCESS_KEY_ID      = os.getenv('AWS_ACCESS_KEY_ID')
    AWS_SECRET_ACCESS_KEY  = os.getenv('AWS_SECRET_ACCESS_KEY')
    S3_BUCKET_NAME         = os.getenv('S3_BUCKET_NAME') or os.getenv('LENDFUSION_S3_BUCKET_NAME')
    LENDFUSION_S3_BUCKET_NAME = os.getenv('LENDFUSION_S3_BUCKET_NAME')
    LENDFUSION_AWS_ACCESS_KEY_ID     = os.getenv('LENDFUSION_AWS_ACCESS_KEY_ID')
    LENDFUSION_AWS_SECRET_ACCESS_KEY = os.getenv('LENDFUSION_AWS_SECRET_ACCESS_KEY')
    LENDFUSION_AWS_REGION  = os.getenv('LENDFUSION_AWS_REGION')
    REPORTS_S3_BUCKET_NAME = os.getenv('REPORTS_S3_BUCKET_NAME') or S3_BUCKET_NAME or ''

    # In Bond S3 drop zone (within REPORTS_S3_BUCKET_NAME)
    IN_BOND_BUCKET           = os.getenv('IN_BOND_BUCKET') or REPORTS_S3_BUCKET_NAME
    IN_BOND_PENDING_PREFIX   = os.getenv('IN_BOND_PENDING_PREFIX', 'in-bond-confirmations/pending/')
    IN_BOND_PROCESSED_PREFIX = os.getenv('IN_BOND_PROCESSED_PREFIX', 'in-bond-confirmations/processed/')

    # ── SES ───────────────────────────────────────────────────────────────────
    SES_SENDER_EMAIL  = os.getenv('SES_SENDER_EMAIL', 'noreply@planet42.co.za')
    SES_REPLY_TO_EMAIL = os.getenv('SES_REPLY_TO_EMAIL', SES_SENDER_EMAIL)

    # ── Slack ─────────────────────────────────────────────────────────────────
    SLACK_BOT_TOKEN   = os.getenv('SLACK_BOT_TOKEN')
    SLACK_CHANNEL_ID  = os.getenv('SLACK_CHANNEL_ID') or os.getenv('SLACK_CHANNEL')
    SLACK_WEBHOOK_URL = os.getenv('SLACK_WEBHOOK_URL')
    EMOJI_ENABLED     = os.getenv('EMOJI_ENABLED', '0') == '1'

    # ── Pipeline tuning ───────────────────────────────────────────────────────
    TERMINATION_MIN_DPD          = int(os.getenv('TERMINATION_MIN_DPD', '90') or '90')
    NOTIFICATION_WINDOW_DAYS     = int(os.getenv('NOTIFICATION_WINDOW_DAYS', '2') or '2')
    BLOCK_ON_MISSING_CLIENT_ID   = os.getenv('BLOCK_ON_MISSING_CLIENT_ID', '1') == '1'
    MOBALYZ_VEHICLE_TO_DOCS_DELAY = int(os.getenv('MOBALYZ_VEHICLE_TO_DOCS_DELAY_SECONDS', '5') or '5')

    # ── Pipeline constants ────────────────────────────────────────────────────
    # Swordfish substatuses that mean a recovery agent already owns this account.
    # Accounts in these substatuses are skipped / held by both Job 1 and Job 2.
    AGENT_OWNED_SUBSTATUSES: frozenset = frozenset({'On Radar', 'Positive Investigation', 'Warrant Needed'})

    # ── POA document ──────────────────────────────────────────────────────────
    # JSON array of {"name": "...", "id_number": "..."} objects.
    # Set via POA_AUTHORIZED_AGENTS env var in production.
    POA_AUTHORIZED_AGENTS: list = json.loads(os.getenv('POA_AUTHORIZED_AGENTS', '[]'))
    POA_SIGNATORY_NAME:    str  = os.getenv('POA_SIGNATORY_NAME', '')
    POA_SIGNATORY_TITLE:   str  = os.getenv('POA_SIGNATORY_TITLE', 'Organisation Representative')

    # ── Misc ──────────────────────────────────────────────────────────────────
    RATE_LIMIT = 20

    # ── Token persistence (Mobalyz) ───────────────────────────────────────────
    @classmethod
    def load_persisted_tokens(cls) -> dict:
        if not cls.MOBALYZ_PERSIST_TOKENS:
            return {}
        try:
            import json
            if os.path.exists(cls.MOBALYZ_TOKEN_FILE):
                with open(cls.MOBALYZ_TOKEN_FILE) as f:
                    data = json.load(f)
                if all(k in data for k in ('access_token', 'refresh_token', 'expiry')):
                    if datetime.fromisoformat(data['expiry']) > datetime.now():
                        return data
        except Exception:
            pass
        return {}

    @classmethod
    def save_tokens(cls, access_token: str, refresh_token: str, expiry: datetime) -> None:
        if not cls.MOBALYZ_PERSIST_TOKENS:
            return
        try:
            import json
            data = {'access_token': access_token, 'refresh_token': refresh_token, 'expiry': expiry.isoformat()}
            with open(cls.MOBALYZ_TOKEN_FILE, 'w') as f:
                json.dump(data, f)
            os.chmod(cls.MOBALYZ_TOKEN_FILE, 0o600)
        except Exception:
            pass
