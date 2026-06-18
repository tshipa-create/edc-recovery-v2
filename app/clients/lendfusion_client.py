import aiohttp
import boto3
import base64
from typing import Dict, List, Optional
from app.config import Config
from app.utils.logging_config import CustomLogger
from app.clients.s3_client import S3Client

logger = CustomLogger('LendFusionClient')

class LendFusionClient:
    """Client for handling LendFusion API interactions."""
    
    def __init__(self):
        """Initialize the LendFusion client."""
        # Normalize and validate configuration early to avoid InvalidUrl errors
        self.base_url = (Config.LENDFUSION_BASE_URL.strip('/')
                         if Config.LENDFUSION_BASE_URL else None)
        self.api_key = Config.LENDFUSION_API_KEY
        # Build headers only when we have an API key
        self.headers = {
            'Content-Type': 'application/json'
        }
        if self.api_key:
            self.headers['X-Authorization'] = f'Bearer {self.api_key}'
        self.s3_client = S3Client()
        self.bucket_name = Config.LENDFUSION_S3_BUCKET_NAME
    
    async def get_contract_info(self, contract_number: str) -> Optional[Dict]:
        """
        Get contract information from LendFusion API.
        
        Args:
            contract_number: The contract number to retrieve
            
        Returns:
            Dict: Contract information or None if not found
        """
        try:
            # Guardrails for missing configuration (avoid building None/api/... URLs)
            if not self.base_url:
                logger.log_error(
                    "LENDFUSION_BASE_URL is not configured",
                    contract_number=contract_number
                )
                return None
            if not self.api_key:
                logger.log_error(
                    "LENDFUSION_API_KEY (or legacy LENDFUSION_TOKEN) is not configured",
                    contract_number=contract_number
                )
                return None

            async with aiohttp.ClientSession() as session:
                full_url = f"{self.base_url}/api/contract"
                async with session.get(
                    full_url,
                    params={'contract_number': contract_number},
                    headers=self.headers
                ) as response:
                    response.raise_for_status()
                    data = await response.json()
                    
                    # LendFusion API returns PascalCase field names, so we can return the body directly
                    if not data.get('body'):
                        logger.log_warning(
                            "No contract body received from LendFusion",
                            contract_number=contract_number
                        )
                        return None
                    
                    body = data['body']
                    # Add the contract_number to the response as ContractNumber
                    body['ContractNumber'] = contract_number
                    
                    logger.log_info(
                        "Successfully retrieved contract info from LendFusion",
                        contract_number=contract_number
                    )
                    return body
                    
        except Exception as e:
            logger.log_error(
                "Failed to get contract info from LendFusion",
                contract_number=contract_number,
                error=str(e)
            )
            raise
    
    async def get_contract_documents(self, loan_number: str) -> List[Dict]:
        """
        Get specific contract documents (signed contract and NaTIS) from S3 using S3Client abstraction.
        """
        return await self.s3_client.get_specific_documents(loan_number=loan_number, is_lendfusion=True)
    
    async def get_contract_and_documents(self, contract_number: str) -> Dict:
        """
        Get both contract information and documents in one call.
        """
        try:
            contract_info = await self.get_contract_info(contract_number)
            if not contract_info:
                return None
            loan_number = contract_info.get('LoanNumber')
            if not loan_number:
                logger.log_warning(
                    "No loan number found in contract info",
                    contract_number=contract_number
                )
                return contract_info
            documents = await self.get_contract_documents(loan_number)
            contract_info['Documents'] = documents
            return contract_info
        except Exception as e:
            logger.log_error(
                "Failed to get contract and documents",
                contract_number=contract_number,
                error=str(e)
            )
            raise 