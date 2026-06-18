"""
Termination letter service.

Generates a PDF termination letter from a template and sends it to the client
via AWS SES. This automates what was previously a manual Swordfish campaign step.

Required env vars:
  SES_SENDER_EMAIL  — verified sender address in AWS SES
  SES_REPLY_TO_EMAIL — optional reply-to (defaults to sender)
  AWS_REGION
"""
import base64
import os
from datetime import datetime
from io import BytesIO
from typing import Optional

from app.config import Config
from app.utils.logging_config import CustomLogger

logger = CustomLogger('TerminationLetter')


class TerminationLetterService:

    def __init__(self):
        self._ses = None  # lazy init

    def _get_ses(self):
        if self._ses is None:
            import boto3
            self._ses = boto3.client('ses', region_name=Config.AWS_REGION)
        return self._ses

    def build_html(self, client_name: str, contract_number: str,
                   vehicle_make: str, vehicle_model: str, vehicle_year: str,
                   registration: str, outstanding_balance: Optional[float] = None) -> str:
        today = datetime.now().strftime('%d %B %Y')
        balance_line = (
            f"<p>Your outstanding balance as at {today} is <strong>R {outstanding_balance:,.2f}</strong>.</p>"
            if outstanding_balance else ""
        )
        return f"""<!DOCTYPE html>
<html>
<head>
  <meta charset="UTF-8">
  <style>
    body {{ font-family: Arial, sans-serif; font-size: 11pt; line-height: 1.6; color: #000; margin: 2cm; }}
    .header {{ border-bottom: 2px solid #0056b3; padding-bottom: 8px; margin-bottom: 20px; }}
    .company {{ font-weight: bold; color: #0056b3; font-size: 13pt; }}
    table {{ border-collapse: collapse; width: 100%; margin: 15px 0; }}
    td {{ padding: 6px 10px; border: 1px solid #ccc; }}
    tr:nth-child(odd) {{ background: #f4f7ff; }}
    .footer {{ margin-top: 40px; font-size: 9pt; color: #666; border-top: 1px solid #ccc; padding-top: 8px; }}
  </style>
</head>
<body>
  <div class="header">
    <span class="company">Planet42 — Inclusion South Africa (Pty) Ltd</span><br>
    <small>15 Typical Street, Cape Town CBD, 8001 | collections@planet42.co.za | +27 21 876 5432</small>
  </div>

  <p><strong>Date:</strong> {today}</p>
  <p>Dear <strong>{client_name}</strong>,</p>
  <p><strong>RE: Notice of Vehicle Recovery — Contract {contract_number}</strong></p>

  <p>We refer to your vehicle rental agreement with Planet42. Due to non-payment of your
  monthly instalments, we have been left with no alternative but to proceed with the
  recovery of the vehicle detailed below.</p>

  <table>
    <tr><td><strong>Contract Number</strong></td><td>{contract_number}</td></tr>
    <tr><td><strong>Vehicle</strong></td><td>{vehicle_year} {vehicle_make} {vehicle_model}</td></tr>
    <tr><td><strong>Registration</strong></td><td>{registration}</td></tr>
  </table>

  {balance_line}

  <p>You have <strong>48 hours</strong> from the date of this letter to settle your account
  in full or contact us to make alternative arrangements. Should you fail to do so, our
  appointed recovery agent (Gomo / Mobalyz) will collect the vehicle without further notice.</p>

  <p>To avoid recovery, please contact us immediately:</p>
  <ul>
    <li>Email: collections@planet42.co.za</li>
    <li>Phone: +27 21 876 5432</li>
  </ul>

  <p>Note: this action does not release you from your contractual obligations. Any remaining
  balance will remain due and recoverable.</p>

  <p>Yours sincerely,<br><br>
  <strong>Candice Duminy</strong><br>
  Recoveries Department<br>
  Inclusion South Africa (Pty) Ltd t/a Planet42</p>

  <div class="footer">
    This is an automated notice. Do not reply to this email. For queries: collections@planet42.co.za
  </div>
</body>
</html>"""

    def build_pdf(self, html: str) -> bytes:
        """Convert HTML to PDF. Uses xhtml2pdf if available, falls back to ReportLab."""
        if os.getenv('LETTER_USE_REPORTLAB_ONLY', '0') != '1':
            try:
                from xhtml2pdf import pisa
                buf = BytesIO()
                status = pisa.CreatePDF(html, dest=buf)
                if not status.err:
                    return buf.getvalue()
            except Exception:
                pass
        return self._reportlab_pdf(html)

    def _reportlab_pdf(self, html: str) -> bytes:
        import re
        import textwrap
        from html import unescape
        from reportlab.pdfgen import canvas
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.units import mm

        text = re.sub(r'<\s*br\s*/?>', '\n', html, flags=re.IGNORECASE)
        text = unescape(re.sub(r'<[^>]+>', ' ', text))
        text = re.sub(r'\s+', ' ', text).strip()

        buf = BytesIO()
        c = canvas.Canvas(buf, pagesize=A4)
        pw, ph = A4
        mx, my, lh = 20 * mm, 20 * mm, 13
        c.setFont("Helvetica-Bold", 14)
        c.drawString(mx, ph - my, "Termination Notice — Planet42")
        c.setFont("Helvetica", 10)
        y = ph - my - 22
        wrapper = textwrap.TextWrapper(width=110)
        for para in text.split('\n'):
            for line in wrapper.wrap(para) or ['']:
                if y < my:
                    c.showPage()
                    c.setFont("Helvetica", 10)
                    y = ph - my
                c.drawString(mx, y, line)
                y -= lh
            y -= lh
        c.showPage()
        c.save()
        return buf.getvalue()

    async def send(self, client_email: str, client_name: str, contract_number: str,
                   vehicle_make: str, vehicle_model: str, vehicle_year: str,
                   registration: str, outstanding_balance: Optional[float] = None,
                   dry_run: bool = False) -> bool:
        """
        Generate and email the termination letter.
        Returns True if sent (or dry_run), False on failure.
        """
        try:
            html      = self.build_html(client_name, contract_number, vehicle_make,
                                        vehicle_model, vehicle_year, registration, outstanding_balance)
            pdf_bytes = self.build_pdf(html)
            subject   = f"Important Notice: Vehicle Recovery — Contract {contract_number}"

            if dry_run:
                logger.log_info("DRY RUN — letter not sent",
                                contract=contract_number, email=client_email, size=len(pdf_bytes))
                return True

            import email.mime.multipart as mp
            import email.mime.text       as mt
            import email.mime.application as ma

            msg = mp.MIMEMultipart('mixed')
            msg['Subject']  = subject
            msg['From']     = Config.SES_SENDER_EMAIL
            msg['To']       = client_email
            msg['Reply-To'] = Config.SES_REPLY_TO_EMAIL

            body = mp.MIMEMultipart('alternative')
            body.attach(mt.MIMEText(
                f"Dear {client_name},\n\nPlease find attached your termination notice "
                f"for contract {contract_number}.\n\nPlanet42 Collections", 'plain'))
            body.attach(mt.MIMEText(html, 'html'))
            msg.attach(body)

            att = ma.MIMEApplication(pdf_bytes, _subtype='pdf')
            att.add_header('Content-Disposition', 'attachment',
                           filename=f"Termination_Notice_{contract_number}.pdf")
            msg.attach(att)

            self._get_ses().send_raw_email(
                Source=Config.SES_SENDER_EMAIL,
                Destinations=[client_email],
                RawMessage={'Data': msg.as_string()},
            )
            logger.log_info("Termination letter sent", contract=contract_number, email=client_email)
            return True

        except Exception as e:
            logger.log_error("Failed to send termination letter",
                             contract=contract_number, email=client_email, error=str(e))
            return False
