"""
POA (Proxy Letter) generator.

Generates a Proxy Letter PDF authorising Gomo/Mobalyz agents to
recover the vehicle on behalf of Planet42.
"""
import base64
import os
from datetime import datetime
from io import BytesIO
from typing import Dict, Optional

from app.config import Config
from app.utils.logging_config import CustomLogger

logger = CustomLogger('POAGenerator')

# Path to assets (logo + signature) relative to repo root
_ASSET_DIR = os.path.join(os.path.dirname(__file__), '../../')


def _asset(name: str) -> str:
    return os.path.abspath(os.path.join(_ASSET_DIR, name))


def generate_html(client_name: str, client_ref: str, client_phone: str,
                  client_address: str, make: str, model: str,
                  year: str, vin: str, registration: str) -> str:
    today = datetime.now().strftime('%d %B %Y')
    logo  = _asset('logo.png')
    sign  = _asset('sign.jpg')
    return f"""<!DOCTYPE html>
<html>
<head>
  <meta charset="UTF-8">
  <style>
    body {{ font-family: Arial, sans-serif; font-size: 10pt; line-height: 1.4;
           color: #000; margin: 1.2cm; }}
    .header {{ display: flex; justify-content: space-between; align-items: flex-start;
               border-bottom: 1px solid #ccc; padding-bottom: 8px; margin-bottom: 20px; }}
    .company {{ font-size: 8pt; text-align: right; }}
    ul {{ margin: 8px 0 8px 20px; }}
    .sig {{ margin-top: 30px; }}
  </style>
</head>
<body>
  <div class="header">
    <img src="{logo}" style="height:70px;">
    <div class="company">
      <strong>Inclusion South Africa (Pty) Ltd t/a Planet42</strong><br>
      15 Typical Street, Cape Town CBD, 8001<br>
      Tel: +27 21 876 5432 | info@planet42.co.za<br>
      Reg: 2015/123456/07
    </div>
  </div>

  <p>To whom it may concern</p>
  <p><strong>Date:</strong> {today}</p>

  <p>Inclusion South Africa (PTY) Ltd hereby confirms that <strong>Gomo</strong> is our
  appointed repossession specialist and proxy, acting on our behalf for the purpose of
  recovering vehicle assets owned by Inclusion SA t/a Planet42.</p>

  <p>This proxy specifically pertains to the vehicle and customer detailed below:</p>
  <ul>
    <li>Customer Name: {client_name.title()}</li>
    <li>Customer Account: {client_ref}</li>
    <li>Customer Phone: {client_phone}</li>
    <li>Customer Address: {client_address.title()}</li>
    <li>Vehicle Make: {make}</li>
    <li>Vehicle Model: {model}</li>
    <li>Vehicle Year: {year}</li>
    <li>VIN / Chassis Number: {vin}</li>
    <li>License Plate: {registration}</li>
  </ul>

  <p>The proxy has authority to sign applicable paperwork on behalf of Planet42 and
  transport the vehicle asset to a secure location.</p>

  <p>Appointed agents authorised under this proxy:</p>
  <ul>
    {''.join(f'<li>{a.get("name", "")} — {a.get("id_number", "")}</li>' for a in Config.POA_AUTHORIZED_AGENTS) or '<li>(agents configured via POA_AUTHORIZED_AGENTS env var)</li>'}
  </ul>

  <div class="sig">
    <img src="{sign}" style="width:110px; display:block; margin-bottom:4px;">
    <strong>{Config.POA_SIGNATORY_NAME}</strong><br>
    {Config.POA_SIGNATORY_TITLE}<br>
    Inclusion South Africa (Pty) Ltd t/a Planet42
  </div>
</body>
</html>"""


def generate_pdf(html: str, contract_number: str) -> bytes:
    """Convert HTML to PDF. Uses xhtml2pdf then falls back to ReportLab."""
    if os.getenv('POA_USE_REPORTLAB_ONLY', '0') != '1':
        try:
            from xhtml2pdf import pisa
            buf = BytesIO()
            st  = pisa.CreatePDF(html, dest=buf)
            if not st.err:
                return buf.getvalue()
        except Exception:
            pass
    return _reportlab_fallback(html)


def _reportlab_fallback(html: str) -> bytes:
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
    c.drawString(mx, ph - my, "Proxy Letter — Planet42")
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


def build_mobalyz_doc(client_name: str, client_ref: str, client_phone: str,
                      client_address: str, make: str, model: str, year: str,
                      vin: str, registration: str) -> Optional[Dict]:
    """
    Build the POA as a Mobalyz-format document dict.
    Returns None if generation fails.
    """
    try:
        html      = generate_html(client_name, client_ref, client_phone, client_address,
                                  make, model, year, vin, registration)
        pdf_bytes = generate_pdf(html, client_ref)
        return {
            'FileName':     f'{client_ref}_proxy_letter.pdf',
            'DocumentType': 'ProxyLetter',
            'FileContent':  base64.b64encode(pdf_bytes).decode(),
        }
    except Exception as e:
        logger.log_error("POA generation failed", client_ref=client_ref, error=str(e))
        return None
