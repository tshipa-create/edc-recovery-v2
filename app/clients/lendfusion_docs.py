"""
LendFusion S3 document fetcher.

Knows the exact folder structure LendFusion uses in S3:

  {loan_number}/
    contract/
      contract_file_sign_{loan_number}.pdf    ← single deterministic key
    NaTIS/
      {anything}.pdf                          ← list folder, prefer filename with loan_number
    validations/
      {anything}.pdf | .jpg | .png | ...      ← list ALL, classify each with id_classifier

All methods return Mobalyz-format dicts:
  { FileName, DocumentType, FileContent (base64) }

Empty list = document not found in S3.
"""
import base64
from typing import List, Optional

import boto3

from app.config import Config
from app.services.id_classifier import extract_id_pages
from app.utils.logging_config import CustomLogger

logger = CustomLogger('LendFusionDocs')

_SUPPORTED_EXTENSIONS = {'.pdf', '.jpg', '.jpeg', '.png', '.bmp', '.tiff', '.tif', '.webp'}


def _ext(filename: str) -> str:
    return ('.' + filename.rsplit('.', 1)[-1]).lower() if '.' in filename else ''


class LendFusionDocs:
    """
    Fetches contract, NaTIS, and client ID documents from the LendFusion S3 bucket.
    Uses separate LendFusion AWS credentials if configured.
    """

    def __init__(self):
        self._s3 = None  # lazy init

    def _client(self):
        if self._s3 is None:
            self._s3 = boto3.client(
                's3',
                aws_access_key_id=Config.LENDFUSION_AWS_ACCESS_KEY_ID or Config.AWS_ACCESS_KEY_ID,
                aws_secret_access_key=Config.LENDFUSION_AWS_SECRET_ACCESS_KEY or Config.AWS_SECRET_ACCESS_KEY,
                region_name=Config.LENDFUSION_AWS_REGION or Config.AWS_REGION,
            )
        return self._s3

    @property
    def _bucket(self) -> str:
        return Config.LENDFUSION_S3_BUCKET_NAME or Config.S3_BUCKET_NAME

    def _get(self, key: str) -> Optional[bytes]:
        """GET a single S3 object. Returns None if not found."""
        try:
            return self._client().get_object(Bucket=self._bucket, Key=key)['Body'].read()
        except Exception as e:
            err = str(e)
            if 'NoSuchKey' in err or '404' in err:
                return None
            logger.log_error("S3 GET failed", key=key, error=err)
            return None

    def _list(self, prefix: str) -> List[str]:
        """List all S3 object keys under a prefix. Skips folder markers."""
        keys = []
        try:
            pager = self._client().get_paginator('list_objects_v2')
            for page in pager.paginate(Bucket=self._bucket, Prefix=prefix):
                for obj in page.get('Contents', []):
                    key = obj['Key']
                    if not key.endswith('/'):
                        keys.append(key)
        except Exception as e:
            logger.log_error("S3 LIST failed", prefix=prefix, error=str(e))
        return keys

    # ─────────────────────── PUBLIC METHODS ──────────────────────────────────

    def fetch_contract(self, loan_number: str) -> List[dict]:
        """
        Fetch the signed rental agreement.

        Key is deterministic:
          {loan_number}/contract/contract_file_sign_{loan_number}.pdf

        Returns list with one item, or empty list if not found in S3.
        """
        key = f"{loan_number}/contract/contract_file_sign_{loan_number}.pdf"
        raw = self._get(key)
        if raw is None:
            logger.log_warning("Signed contract not found", loan_number=loan_number, key=key)
            return []

        logger.log_info("Fetched signed contract", loan_number=loan_number)
        return [{
            'FileName':     key.split('/')[-1],
            'DocumentType': 'SignedRentalAgreement',
            'FileContent':  base64.b64encode(raw).decode(),
        }]

    def fetch_natis(self, loan_number: str) -> List[dict]:
        """
        Fetch the NaTIS document.

        Folder: {loan_number}/NaTIS/
        Strategy:
          1. List all files in the folder.
          2. Prefer a file whose name contains the loan_number.
          3. Fall back to the first file in the folder.

        Returns list with one item, or empty list if folder is empty.
        """
        prefix = f"{loan_number}/NaTIS/"
        keys   = self._list(prefix)

        if not keys:
            logger.log_warning("NaTIS folder empty", loan_number=loan_number)
            return []

        # Prefer filename containing loan_number; otherwise take first
        target = next((k for k in keys if loan_number in k.split('/')[-1]), keys[0])
        raw    = self._get(target)
        if raw is None:
            return []

        filename = target.split('/')[-1]
        logger.log_info("Fetched NaTIS", loan_number=loan_number, filename=filename)
        return [{
            'FileName':     filename,
            'DocumentType': 'NaTIS',
            'FileContent':  base64.b64encode(raw).decode(),
        }]

    def fetch_client_id(self, loan_number: str) -> List[dict]:
        """
        Identify and fetch the ID document from the validations folder.

        Folder: {loan_number}/validations/

        The folder may contain multiple files — PDFs, images, combined docs.
        Each file is classified using Tesseract OCR + pdfplumber to determine
        whether it is a South African identity document (ID card, passport,
        or driver's licence). Only the identified ID is returned.

        POPIA: no other documents in the folder are forwarded.

        Returns:
          - List with one item  → ID found and classified
          - Empty list          → no ID identified → account goes ON_HOLD
        """
        prefix = f"{loan_number}/validations/"
        keys   = self._list(prefix)

        if not keys:
            logger.log_warning("Validations folder empty", loan_number=loan_number)
            return []

        # Filter to supported file types only
        supported = [k for k in keys if _ext(k.split('/')[-1]) in _SUPPORTED_EXTENSIONS]
        if not supported:
            logger.log_warning("Validations folder has no supported file types",
                               loan_number=loan_number, found=keys)
            return []

        logger.log_info(
            "Classifying validations folder",
            loan_number=loan_number,
            file_count=len(supported),
        )

        for key in supported:
            raw      = self._get(key)
            filename = key.split('/')[-1]

            if raw is None:
                continue

            # extract_id_pages returns ONLY the ID pages from the file.
            # For a combined PDF this strips out all non-ID pages before
            # the document reaches Mobalyz — POPIA compliant.
            id_pdf = extract_id_pages(raw, filename)

            if id_pdf is not None:
                # Use a consistent output filename regardless of source format
                out_filename = filename.rsplit('.', 1)[0] + '_id.pdf'
                logger.log_info(
                    "ID document extracted",
                    loan_number=loan_number,
                    source_file=filename,
                    output_file=out_filename,
                    original_size=len(raw),
                    extracted_size=len(id_pdf),
                )
                return [{
                    'FileName':     out_filename,
                    'DocumentType': 'ClientID',
                    'FileContent':  base64.b64encode(id_pdf).decode(),
                }]

        # No ID pages found across any file in the validations folder
        logger.log_warning(
            "Could not identify ID document in validations folder",
            loan_number=loan_number,
            files_checked=[k.split('/')[-1] for k in supported],
        )
        return []
