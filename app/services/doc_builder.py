"""
Document pack builder.

Assembles the 6-document pack required by Mobalyz:
  1. Signed Rental Agreement  — S3: {loan_number}/contract/contract_file_sign_{loan_number}.pdf
  2. NaTIS                    — S3: {loan_number}/NaTIS/ (first match)
  3. Client ID                — S3: {loan_number}/validations/ (Tesseract-classified)
  4. Proxy Letter (POA)       — generated from template
  5. Account Statement        — generated from Swordfish GET /api/transactions/
  6. Termination Letter       — regenerated PDF (already emailed in Job 1)

Returns:
  (docs: List[dict], missing: List[str])

Each doc: { FileName, DocumentType, FileContent (base64) }
missing:  names of documents that could not be obtained — caller decides whether to hold.
"""
import base64
from datetime import datetime
from io import BytesIO
from typing import Dict, List, Optional, Tuple

from app.clients.lendfusion_docs import LendFusionDocs
from app.clients.swordfish_client import SwordfishClient
from app.services.poa_generator import build_mobalyz_doc as build_poa
from app.services.termination_letter import TerminationLetterService
from app.utils.logging_config import CustomLogger

logger = CustomLogger('DocBuilder')


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


class DocBuilder:
    def __init__(self, swordfish: SwordfishClient):
        self.swf        = swordfish
        self.lf_docs    = LendFusionDocs()
        self.letter_svc = TerminationLetterService()

    async def build_pack(
        self,
        contract_number: str,
        loan_number: str,
        swordfish_account_id: int,
        client_name: str,
        client_phone: str,
        client_address: str,
        make: str,
        model: str,
        year: str,
        vin: str,
        registration: str,
        outstanding_balance: Optional[float] = None,
    ) -> Tuple[List[Dict], List[str]]:
        """
        Build the full 6-document pack.

        Returns (docs, missing) where missing is a list of document names
        that could not be fetched or generated.
        """
        docs:    List[Dict] = []
        missing: List[str]  = []

        # 1. Signed Rental Agreement
        contract_docs = self.lf_docs.fetch_contract(loan_number)
        if contract_docs:
            docs.extend(contract_docs)
        else:
            missing.append('Signed Rental Agreement')

        # 2. NaTIS
        natis_docs = self.lf_docs.fetch_natis(loan_number)
        if natis_docs:
            docs.extend(natis_docs)
        else:
            missing.append('NaTIS')

        # 3. Client ID (Tesseract-classified from validations folder)
        id_docs = self.lf_docs.fetch_client_id(loan_number)
        if id_docs:
            docs.extend(id_docs)
        else:
            missing.append('Client ID')

        # 4. Proxy Letter (POA) — generated
        poa = build_poa(
            client_name=client_name,
            client_ref=contract_number,
            client_phone=client_phone,
            client_address=client_address,
            make=make,
            model=model,
            year=year,
            vin=vin,
            registration=registration,
        )
        if poa:
            docs.append(poa)
        else:
            missing.append('Proxy Letter')

        # 5. Account Statement — generated from Swordfish transactions
        statement = await self._build_statement(swordfish_account_id, contract_number, client_name)
        if statement:
            docs.append(statement)
        else:
            missing.append('Account Statement')

        # 6. Termination Letter — regenerated copy (was already emailed in Job 1)
        docs.append(self._build_letter_doc(
            client_name, contract_number, make, model, year, registration, outstanding_balance
        ))

        logger.log_info(
            "Doc pack assembled",
            contract=contract_number,
            total=len(docs),
            missing=missing,
        )
        return docs, missing

    # ─────────────────────── PRIVATE ─────────────────────────────────────────

    async def _build_statement(self, swordfish_id: int, contract_number: str,
                                client_name: str) -> Optional[Dict]:
        try:
            transactions = await self.swf.get_transactions(swordfish_id)
            if not transactions:
                logger.log_warning("No transactions found", contract=contract_number)
                return None
            pdf = self._render_statement(contract_number, client_name, transactions)
            return {
                'FileName':     f'{contract_number}_account_statement.pdf',
                'DocumentType': 'AccountStatement',
                'FileContent':  _b64(pdf),
            }
        except Exception as e:
            logger.log_error("Statement build failed", contract=contract_number, error=str(e))
            return None

    def _render_statement(self, contract_number: str, client_name: str, txns: list) -> bytes:
        from reportlab.pdfgen import canvas
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.units import mm

        buf = BytesIO()
        c   = canvas.Canvas(buf, pagesize=A4)
        pw, ph = A4
        mx, my = 20 * mm, 20 * mm
        y = ph - my

        c.setFont("Helvetica-Bold", 13)
        c.drawString(mx, y, "Planet42 — Account Statement")
        y -= 16
        c.setFont("Helvetica", 10)
        c.drawString(mx, y, f"Contract: {contract_number}   Client: {client_name}")
        y -= 12
        c.drawString(mx, y, f"Generated: {datetime.now().strftime('%d %B %Y')}")
        y -= 18

        c.setFont("Helvetica-Bold", 9)
        c.drawString(mx,            y, "Date")
        c.drawString(mx + 40 * mm,  y, "Description")
        c.drawString(mx + 120 * mm, y, "Amount (R)")
        c.drawString(mx + 148 * mm, y, "Balance (R)")
        y -= 4
        c.line(mx, y, pw - mx, y)
        y -= 10

        c.setFont("Helvetica", 9)
        for txn in txns:
            if y < my + 15:
                c.showPage()
                c.setFont("Helvetica", 9)
                y = ph - my
            date    = str(txn.get('date') or txn.get('transaction_date') or '')[:10]
            desc    = str(txn.get('description') or txn.get('type') or '')[:45]
            amount  = txn.get('amount') or 0
            balance = txn.get('balance') or txn.get('running_balance') or ''
            c.drawString(mx,            y, date)
            c.drawString(mx + 40 * mm,  y, desc)
            c.drawString(mx + 120 * mm, y,
                f"{amount:,.2f}" if isinstance(amount, (int, float)) else str(amount))
            c.drawString(mx + 148 * mm, y,
                f"{balance:,.2f}" if isinstance(balance, (int, float)) else str(balance))
            y -= 12

        c.showPage()
        c.save()
        return buf.getvalue()

    def _build_letter_doc(self, client_name: str, contract_number: str,
                          make: str, model: str, year: str,
                          registration: str, balance: Optional[float]) -> Dict:
        html = self.letter_svc.build_html(
            client_name, contract_number, make, model, year, registration, balance
        )
        pdf = self.letter_svc.build_pdf(html)
        return {
            'FileName':     f'{contract_number}_termination_letter.pdf',
            'DocumentType': 'TerminationLetter',
            'FileContent':  _b64(pdf),
        }
