"""
Account state model for the termination pipeline.

States:
  CANDIDATE         — In queue, re-validation passed. Awaiting notification.
  NOTIFICATION_SENT — Termination letter emailed. Waiting 2-day window.
  OUTSOURCED        — Sent to Mobalyz + outsourced in Swordfish.
  VEHICLE_SECURED   — In Bond PDF confirmed. DEF SEC process started.
  REINSTATED        — Client paid / PTP set after outsource. Returned from EDC.
  ABSCONDED         — Client cannot be located. Debtor flag applied.
  ON_HOLD           — Conditions changed while in queue. Needs agent review.
  CANCELLED         — No longer eligible (paid, PTP, DPD dropped).
  COMPLETED         — Full cycle resolved.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional


class AccountState:
    CANDIDATE         = 'CANDIDATE'
    NOTIFICATION_SENT = 'NOTIFICATION_SENT'
    OUTSOURCED        = 'OUTSOURCED'
    VEHICLE_SECURED   = 'VEHICLE_SECURED'
    REINSTATED        = 'REINSTATED'
    ABSCONDED         = 'ABSCONDED'
    ON_HOLD           = 'ON_HOLD'
    CANCELLED         = 'CANCELLED'
    COMPLETED         = 'COMPLETED'


class HoldReason:
    PAYMENT_RECEIVED         = 'payment_received'
    ACTIVE_PTP               = 'active_ptp'
    SUBSTATUS_CHANGED        = 'substatus_changed'
    CONDITIONS_NO_LONGER_MET = 'conditions_no_longer_met'
    MISSING_CLIENT_ID        = 'missing_client_id'
    MISSING_CLIENT_EMAIL     = 'missing_client_email'


class OutsourceReason:
    REFUSES_TO_PAY = 'Refuses to Pay'
    NO_TRACE       = 'No Trace'
    ABSCONDED      = 'Absconded'


@dataclass
class TerminationAccount:
    contract_number: str
    swordfish_account_id: Optional[int] = None
    state: str = AccountState.CANDIDATE
    hold_reason: Optional[str] = None

    queued_at: Optional[datetime] = None
    notification_sent_at: Optional[datetime] = None
    outsourced_at: Optional[datetime] = None
    secured_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    client_name: Optional[str] = None
    client_email: Optional[str] = None
    client_phone: Optional[str] = None
    client_address: Optional[str] = None

    chassis_number: Optional[str] = None
    registration_number: Optional[str] = None
    make: Optional[str] = None
    model: Optional[str] = None
    colour: Optional[str] = None
    year: Optional[str] = None
    engine_number: Optional[str] = None

    mobalyz_deal_number: Optional[str] = None
    source: str = 'DAILY_VIEW'
    dpd: Optional[int] = None
    outstanding_balance: Optional[float] = None

    def days_since_notification(self) -> Optional[int]:
        if not self.notification_sent_at:
            return None
        ts = self.notification_sent_at
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - ts).days

    def notification_window_elapsed(self, days: int = 2) -> bool:
        d = self.days_since_notification()
        return d is not None and d >= days
