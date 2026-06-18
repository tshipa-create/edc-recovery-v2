import aiohttp
import base64
import json
import asyncio
import os
import random
from typing import Dict, List, Optional
from datetime import datetime, timedelta
from app.config import Config
from app.utils.logging_config import CustomLogger
from app.utils.rate_limiter import RateLimiter

logger = CustomLogger('MobalyzClient')
rate_limiter = RateLimiter(max_requests=20)

class MobalyzClientError(Exception):
    """Base exception class for Mobalyz client errors."""
    def __init__(self, message: str, details: Dict = None):
        self.message = message
        self.details = details or {}
        super().__init__(self.message)

class MobalyzAuthenticationError(MobalyzClientError):
    """Raised when there are authentication issues with the Mobalyz API."""
    pass

class MobalyzAPIError(MobalyzClientError):
    """Raised when the Mobalyz API returns an error response."""
    pass

class MobalyzValidationError(MobalyzClientError):
    """Raised when there are validation issues with the request data."""
    pass

class MobalyzClient:
    """Client for handling Mobalyz API interactions."""
    
    def __init__(self):
        """Initialize the Mobalyz client.

        Adds defensive configuration validation so a missing MOBALYZ_BASE_URL
        produces a clear error instead of an AttributeError on None.rstrip().
        Also replaces incorrect use of str.rstrip('/recoveryvehicles') (which
        treats the argument as a character set) with a proper suffix removal.
        """
        self.dry_run = Config.MOBALYZ_DRY_RUN
        self.dry_run_log_dir = Config.MOBALYZ_DRY_RUN_LOG_DIR

        raw_base_url = Config.MOBALYZ_BASE_URL
        if not raw_base_url and self.dry_run:
            raw_base_url = os.getenv('MOBALYZ_DRY_RUN_BASE_URL', 'dry-run://mobalyz')
        if not raw_base_url:
            # Fail fast with a clear message to simplify Lambda debugging
            raise ValueError(
                "Configuration error: environment variable MOBALYZ_BASE_URL is not set. "
                "Set MOBALYZ_BASE_URL (e.g. https://api.mobalyz.example.com) in the Lambda configuration or .env file, "
                "or enable MOBALYZ_DRY_RUN=1 for offline testing."
            )

        # Properly remove the specific suffix if present
        suffix = '/recoveryvehicles'
        if raw_base_url.endswith(suffix):
            raw_base_url = raw_base_url[: -len(suffix)]

        # Trim any trailing slashes for consistent joining
        self.base_url = raw_base_url.rstrip('/')
        self.access_token_url = Config.MOBALYZ_ACCESS_TOKEN_URL
        self.client_id = Config.MOBALYZ_CLIENT_ID
        self.client_secret = Config.MOBALYZ_CLIENT_SECRET
        self.subscription_key = Config.MOBALYZ_SUBSCRIPTION_KEY
        self.scope = Config.MOBALYZ_SCOPE

        if self.dry_run:
            # Provide safe fallbacks for optional configuration in test mode
            self.subscription_key = self.subscription_key or 'dry-run-subscription-key'
            self.client_id = self.client_id or 'dry-run-client-id'
            self.client_secret = self.client_secret or 'dry-run-client-secret'
            self.scope = self.scope or 'dry-run-scope'
            self.access_token_url = self.access_token_url or 'dry-run://token'
        
        # Initialize token state
        self._access_token = None
        self._refresh_token = None
        self._token_expiry = None
        
        # Try to load persisted tokens
        token_data = Config.load_persisted_tokens()
        if token_data:
            self._access_token = token_data['access_token']
            self._refresh_token = token_data['refresh_token']
            self._token_expiry = datetime.fromisoformat(token_data['expiry'])
            logger.log_info(
                "Loaded persisted tokens",
                token_prefix=self._access_token[:10] if self._access_token else None,
                expires_in=f"{(self._token_expiry - datetime.now()).total_seconds():.0f}s"
            )
        
        # Add locks for concurrent access
        self._token_lock = asyncio.Lock()
        self._request_semaphore = asyncio.Semaphore(10)
        
        # Improved retry configuration
        self.MAX_REQ_COUNT = 5
        self.REQ_TIMEOUT_SEC = 60
        self.INITIAL_RETRY_DELAY = 1
        self.MAX_RETRY_DELAY = 30
        self.RETRY_JITTER = 0.1
        
        # Token refresh threshold
        self.TOKEN_REFRESH_THRESHOLD_SEC = 300
        
        # Delay between vehicle send and document upload (to allow Mobalyz to process)
        self.VEHICLE_TO_DOCS_DELAY_SECONDS = int(os.getenv('MOBALYZ_VEHICLE_TO_DOCS_DELAY_SECONDS', '5'))

        # Initialize base headers without dynamic values
        sub_key = self.subscription_key or ''
        if not sub_key and not self.dry_run:
            raise ValueError("Configuration error: MOBALYZ_SUBSCRIPTION_KEY is not set")

        self.base_headers = {
            'Ocp-Apim-Subscription-Key': sub_key if sub_key else 'dry-run-subscription-key',
            'CHANNEL': 'Planet42',
            'UserID': 'Planet42_User',
            'Content-Type': 'application/json'
        }

        documents_endpoint = Config.MOBALYZ_DOCUMENTS_ENDPOINT or '/recoveryvehicles/UploadVehicleDocs'
        if not documents_endpoint.startswith('/'):
            documents_endpoint = f"/{documents_endpoint.lstrip('/')}"
        self.documents_endpoint = documents_endpoint
        logger.log_info(
            "Configured Mobalyz documents endpoint",
            documents_endpoint=self.documents_endpoint
        )

    def _generate_tracking_id(self) -> str:
        """Generate a unique tracking ID."""
        return f"P42-{datetime.now().strftime('%Y%m%d%H%M%S')}-{random.randint(1000, 9999)}"

    async def _get_headers(self) -> Dict[str, str]:
        """Get headers with valid access token."""
        headers = self.base_headers.copy()
        headers['TrackingID'] = self._generate_tracking_id()
        headers['RequestDateTime'] = datetime.now().isoformat()

        if self.dry_run:
            headers['Authorization'] = 'Bearer dry-run-token'
            headers['X-Mobalyz-Dry-Run'] = 'true'
        elif 'localhost' in self.base_url:
            logger.log_info("Using mock environment - skipping authentication")
            headers['Authorization'] = 'Bearer mock_token_for_testing'
        else:
            token = await self._get_valid_token()
            headers['Authorization'] = f'Bearer {token}'

        return headers

        if self.dry_run:
            logger.log_info(
                "Mobalyz client initialised in dry-run mode; API calls will be simulated",
                base_url=self.base_url
            )

    def _generate_tracking_id(self) -> str:
        """Generate a unique tracking ID."""
        return f"P42-{datetime.now().strftime('%Y%m%d%H%M%S')}-{random.randint(1000, 9999)}"

    def _is_unauthorized(self, response_data: Dict) -> bool:
        """Check if response indicates unauthorized access."""
        return response_data.get('code') == '401' or response_data.get('status') == 401
    
    def _is_internal_error(self, response_data: Dict) -> bool:
        """Check if response indicates internal server error."""
        return response_data.get('code') == '500' or response_data.get('status') == 500
    
    def _is_duplicate_record(self, response_data: Dict) -> bool:
        """Check if response indicates a duplicate record."""
        message = response_data.get('Message', '').lower()
        return 'duplicate' in message or 'already exists' in message

    def _resolve_log_dir(self) -> str:
        """Determine log directory, respecting dry-run overrides."""
        if self.dry_run:
            if self.dry_run_log_dir:
                return self.dry_run_log_dir
        env_dir = os.environ.get('MOBALYZ_LOG_DIR')
        if env_dir:
            return env_dir
        if os.path.isdir('/tmp'):
            return '/tmp/logs'
        return 'logs'
    
    def _should_refresh_token(self) -> bool:
        """Check if the token should be refreshed based on expiry time."""
        if self.dry_run:
            return False
        if not self._token_expiry:
            return True
        
        time_remaining = (self._token_expiry - datetime.now()).total_seconds()
        should_refresh = time_remaining < self.TOKEN_REFRESH_THRESHOLD_SEC
        
        if should_refresh:
            logger.log_info(
                "Token approaching expiry",
                time_remaining_seconds=time_remaining,
                threshold_seconds=self.TOKEN_REFRESH_THRESHOLD_SEC
            )
        
        return should_refresh
    
    async def _refresh_access_token(self) -> bool:
        """Refresh the access token using the refresh token."""
        if self.dry_run:
            return False
        try:
            if not self._refresh_token:
                logger.log_info("No refresh token available, cannot refresh access token")
                return False

            auth_string = f"{self.client_id}:{self.client_secret}"
            auth_bytes = auth_string.encode('ascii')
            base64_auth = base64.b64encode(auth_bytes).decode('ascii')

            headers = {
                'Authorization': f'Basic {base64_auth}',
                'Content-Type': 'application/x-www-form-urlencoded'
            }

            data = {
                'grant_type': 'refresh_token',
                'refresh_token': self._refresh_token,
                'scope': self.scope
            }

            logger.log_info(
                "Attempting to refresh access token",
                refresh_token_prefix=self._refresh_token[:10] if self._refresh_token else None,
                scope=self.scope
            )

            async with aiohttp.ClientSession() as session:
                async with session.post(
                    self.access_token_url,
                    headers=headers,
                    data=data
                ) as response:
                    response_data = await response.json()
                    
                    if response.status != 200:
                        logger.log_error(
                            "Failed to refresh access token",
                            status=response.status,
                            response=response_data
                        )
                        # Clear refresh token only if it's invalid
                        if response.status == 400 and 'invalid_grant' in str(response_data):
                            logger.log_info("Refresh token is invalid, clearing it")
                            self._refresh_token = None
                            Config.save_tokens("", "", datetime.now())  # Clear persisted tokens
                        return False
                    
                    # Update tokens and expiry
                    self._access_token = response_data.get('access_token')
                    new_refresh_token = response_data.get('refresh_token')
                    if new_refresh_token:  # Only update refresh token if a new one is provided
                        self._refresh_token = new_refresh_token
                    self._token_expiry = datetime.now() + timedelta(seconds=response_data.get('expires_in', 3600))
                    
                    # Persist the new tokens
                    Config.save_tokens(
                        self._access_token,
                        self._refresh_token,
                        self._token_expiry
                    )
                    
                    logger.log_info(
                        "Successfully refreshed access token",
                        expires_in=f"{response_data.get('expires_in')}s",
                        new_refresh_token_received=bool(new_refresh_token)
                    )
                    return True

        except Exception as e:
            logger.log_error(f"Exception during token refresh: {str(e)}")
            return False
    
    async def _get_new_token(self) -> None:
        """Get a new access token using client credentials."""
        if self.dry_run:
            self._access_token = 'dry-run-token'
            self._refresh_token = 'dry-run-refresh-token'
            self._token_expiry = datetime.now() + timedelta(hours=1)
            return
        try:
            auth_string = f"{self.client_id}:{self.client_secret}"
            auth_bytes = auth_string.encode('ascii')
            base64_auth = base64.b64encode(auth_bytes).decode('ascii')

            headers = {
                'Authorization': f'Basic {base64_auth}',
                'Content-Type': 'application/x-www-form-urlencoded'
            }

            data = {
                'grant_type': 'client_credentials',
                'scope': self.scope
            }

            logger.log_info(
                "Attempting to get new access token",
                scope=self.scope
            )

            async with aiohttp.ClientSession() as session:
                async with session.post(
                    self.access_token_url,
                    headers=headers,
                    data=data
                ) as response:
                    response_data = await response.json()
                    
                    if response.status != 200:
                        logger.log_error(
                            "Failed to get new access token",
                            status=response.status,
                            response=response_data
                        )
                        raise MobalyzAuthenticationError(
                            f"Failed to get new access token: {response_data.get('error_description', 'Unknown error')}",
                            response_data
                        )
                    
                    # Update tokens and expiry
                    self._access_token = response_data.get('access_token')
                    self._refresh_token = response_data.get('refresh_token')
                    self._token_expiry = datetime.now() + timedelta(seconds=response_data.get('expires_in', 3600))
                    
                    # Persist the tokens
                    Config.save_tokens(
                        self._access_token,
                        self._refresh_token,
                        self._token_expiry
                    )
                    
                    logger.log_info(
                        "Successfully obtained new access token",
                        expires_in=f"{response_data.get('expires_in')}s",
                        refresh_token_received=bool(self._refresh_token)
                    )

        except Exception as e:
            logger.log_error(f"Exception getting new token: {str(e)}")
            raise
    
    async def _get_valid_token(self) -> str:
        """Get a valid access token, refreshing if necessary."""
        if self.dry_run:
            return 'dry-run-token'
        async with self._token_lock:
            if self._should_refresh_token():
                if self._refresh_token:
                    # Try to refresh the token
                    if not await self._refresh_access_token():
                        # If refresh fails, get a new token
                        await self._get_new_token()
                else:
                    # No refresh token, get a new token
                    await self._get_new_token()
            
            if not self._access_token:
                raise MobalyzAuthenticationError("No valid access token available")
            
            return self._access_token
    
    async def _get_headers(self) -> Dict[str, str]:
        """Get headers with valid access token."""
        headers = self.base_headers.copy()
        headers['TrackingID'] = self._generate_tracking_id()
        headers['RequestDateTime'] = datetime.now().isoformat()

        if self.dry_run:
            headers['Authorization'] = 'Bearer dry-run-token'
            headers['X-Mobalyz-Dry-Run'] = 'true'
        elif 'localhost' in self.base_url:
            logger.log_info("Using mock environment - skipping authentication")
            headers['Authorization'] = 'Bearer mock_token_for_testing'
        else:
            token = await self._get_valid_token()
            headers['Authorization'] = f'Bearer {token}'

        return headers
    
    def _calculate_retry_delay(self, attempt: int) -> float:
        """Calculate exponential backoff delay with jitter."""
        delay = min(
            self.INITIAL_RETRY_DELAY * (2 ** (attempt - 1)),
            self.MAX_RETRY_DELAY
        )
        
        # Add jitter to prevent thundering herd
        jitter = delay * self.RETRY_JITTER * (2 * random.random() - 1)
        return max(0, delay + jitter)
    
    async def _make_api_request(self, method: str, endpoint: str, json_data: Dict = None, req_count: int = 0) -> Dict:
        """Make an API request with retry logic and token management."""
        async with self._request_semaphore:
            try:
                headers = await self._get_headers()
                
                if self.dry_run:
                    logger.log_info(
                        "Mobalyz dry-run: skipping API request",
                        method=method,
                        endpoint=endpoint,
                        payload_keys=list((json_data or {}).keys())
                    )
                    return {
                        'status': 'success',
                        'IsSuccess': True,
                        'Message': f'Dry-run: {method} {endpoint} skipped',
                        'code': '200',
                        'dry_run': True,
                        'endpoint': endpoint,
                        'timestamp': datetime.now().isoformat()
                    }

                async with aiohttp.ClientSession() as session:
                    async with session.request(
                        method,
                        f"{self.base_url}{endpoint}",
                        json=json_data,
                        headers=headers,
                        timeout=self.REQ_TIMEOUT_SEC
                    ) as response:
                        response_data = await response.json()
                        
                        # Handle unauthorized responses
                        if self._is_unauthorized(response_data):
                            if req_count < self.MAX_REQ_COUNT:
                                logger.log_info("Token expired, refreshing and retrying")
                                self._access_token = None  # Force token refresh
                                await asyncio.sleep(self._calculate_retry_delay(req_count + 1))
                                return await self._make_api_request(method, endpoint, json_data, req_count + 1)
                            else:
                                raise MobalyzAuthenticationError("Max retry attempts reached for unauthorized request")
                        
                        # Handle internal server errors
                        if self._is_internal_error(response_data):
                            if req_count < self.MAX_REQ_COUNT:
                                logger.log_info("Internal server error, retrying")
                                await asyncio.sleep(self._calculate_retry_delay(req_count + 1))
                                return await self._make_api_request(method, endpoint, json_data, req_count + 1)
                            else:
                                raise MobalyzAPIError("Max retry attempts reached for internal server error")
                        
                        # Handle duplicate records
                        if self._is_duplicate_record(response_data):
                            logger.log_warning("Duplicate record detected", response=response_data)
                            return response_data
                        
                        return response_data
                        
            except asyncio.TimeoutError:
                if req_count < self.MAX_REQ_COUNT:
                    logger.log_info("Request timeout, retrying")
                    await asyncio.sleep(self._calculate_retry_delay(req_count + 1))
                    return await self._make_api_request(method, endpoint, json_data, req_count + 1)
                else:
                    raise MobalyzAPIError("Max retry attempts reached for timeout")
            except Exception as e:
                if req_count < self.MAX_REQ_COUNT:
                    logger.log_info(f"Request failed, retrying: {str(e)}")
                    await asyncio.sleep(self._calculate_retry_delay(req_count + 1))
                    return await self._make_api_request(method, endpoint, json_data, req_count + 1)
                else:
                    raise
    
    @rate_limiter
    async def verify_chassis_exists(self, chassis_number: str, deal_number: str) -> bool:
        """Lightweight verification that a chassis can be resolved by Mobalyz.

        NOTE: The Mobalyz API does not expose a dedicated "chassis lookup" endpoint.
        This implementation sends a syntactically valid minimal document upload using the
        REAL deal/contract number with a tiny placeholder file. This allows us to distinguish a genuine
        "Chassis Number Is Not Exist" business rejection from transport / auth issues
        without polluting logs with malformed requests.

        Args:
            chassis_number: The vehicle chassis number to probe.
            deal_number: The real contract / deal number (required by API).

        Returns:
            True if the response does NOT explicitly state the chassis is missing.
            False if the API returns a business message that the chassis does not exist
            or if a hard failure occurs (conservative fail = False so caller can retry later).
        """
        try:
            # Minimal but valid payload (single tiny text file with base64("Test"))
            payload = {
                "DealNumber": deal_number,
                "ChassisNumber": chassis_number,
                "FileDetails": [
                    {
                        "FileName": "chassis_probe.txt",
                        "DocumentType": "DealDoc",
                        "FileContent": "VGVzdA=="  # "Test"
                    }
                ]
            }

            result = await self._make_api_request(
                "POST",
                self.documents_endpoint,
                json_data=payload
            )

            # Parse business messages safely
            response_body = result.get('ResponseBody') or {}
            messages = []
            if isinstance(response_body, dict):
                raw_messages = response_body.get('message') or []
                if isinstance(raw_messages, list):
                    messages = raw_messages

            missing_chassis = False
            for msg in messages:
                if isinstance(msg, dict):
                    text = (msg.get('responseMessage') or '').lower()
                    if 'chassis number is not exist' in text:
                        missing_chassis = True
                        break

            if missing_chassis:
                logger.log_warning(
                    "Chassis verification failed - chassis not found",
                    chassis_number=chassis_number,
                    deal_number=deal_number,
                    api_messages=messages
                )
                return False

            logger.log_info(
                "Chassis verification succeeded (no missing chassis message)",
                chassis_number=chassis_number,
                deal_number=deal_number,
                api_messages=len(messages)
            )
            return True

        except Exception as e:  # Broad catch so we never crash main flow on probe
            logger.log_warning(
                "Chassis verification error (treating as not verified)",
                chassis_number=chassis_number,
                deal_number=deal_number,
                error=str(e)
            )
            return False

    async def send_vehicle_details(self, vehicle_details: Dict, account_id: str = None, use_test_table: bool = False) -> Dict:
        """
        Send vehicle details to Mobalyz.
        
        Args:
            vehicle_details: Dictionary containing vehicle information
            account_id: Optional account ID for status updates
            use_test_table: Whether to use test table for status updates
            
        Returns:
            Dict: API response with additional 'truly_successful' key indicating real success
        """
        try:
            # Transform YearOfManufacture to YearOfManufature if needed
            if 'YearOfManufacture' in vehicle_details and 'YearOfManufature' not in vehicle_details:
                vehicle_details['YearOfManufature'] = vehicle_details.pop('YearOfManufacture')

            # Validate required fields
            required_fields = [
                'ChassisNumber', 'AcquireAccountNumber', 'EngineNumber',
                'RegistrationNumber', 'VehicleType', 'Model', 'Make',
                'Colour', 'YearOfManufature', 'VehicleOwnerFirstName', 'VehicleOwnerLastName',
                'OwnerTelephoneM', 'AddressLine1', 'ZipCode'
            ]
            
            missing_fields = [field for field in required_fields if field not in vehicle_details]
            if missing_fields:
                raise MobalyzValidationError(
                    "Missing required vehicle details",
                    {"missing_fields": missing_fields}
                )

            # Construct the request payload
            payload = {
                "RecoveryVehicleDetails": [
                    {
                        "ChassisNumber": vehicle_details['ChassisNumber'],
                        "AcquireAccountNumber": vehicle_details['AcquireAccountNumber'],
                        "Company": "Planet 42",
                        "EngineNumber": vehicle_details['EngineNumber'],
                        "RegistrationNumber": vehicle_details['RegistrationNumber'],
                        "VehicleType": vehicle_details['VehicleType'],
                        "Model": vehicle_details['Model'],
                        "Make": vehicle_details['Make'],
                        "Colour": vehicle_details['Colour'],
                        "YearOfManufature": vehicle_details.get('YearOfManufature') or vehicle_details.get('YearOfManufacture') or "Unknown",
                        "VehicleOwnerFirstName": vehicle_details['VehicleOwnerFirstName'],
                        "VehicleOwnerLastName": vehicle_details['VehicleOwnerLastName'],
                        "OwnerTelephoneW": vehicle_details.get('OwnerTelephoneW', ''),
                        "OwnerTelephoneF": vehicle_details.get('OwnerTelephoneF', ''),
                        "OwnerTelephoneM": vehicle_details['OwnerTelephoneM'],
                        "OwnerTelephoneH": vehicle_details.get('OwnerTelephoneH', ''),
                        "AddressLine1": vehicle_details['AddressLine1'],
                        "AddressLine2": vehicle_details.get('AddressLine2', ''),
                        "AddressLine3": vehicle_details.get('AddressLine3', ''),
                        "AddressLine4": vehicle_details.get('AddressLine4', ''),
                        "Province": vehicle_details.get('Province', '') or '',
                        "ZipCode": vehicle_details['ZipCode'],
                        "PostCode": vehicle_details.get('PostCode', '')
                    }
                ]
            }

            # Make the API request
            result = await self._make_api_request(
                "POST",
                "/recoveryvehicles/PushVehicleInfo",
                json_data=payload
            )
            
            # Log success
            success_log = {
                'timestamp': datetime.now().isoformat(),
                'status': 'success',
                'vehicle_details': vehicle_details,
                'response': result
            }
            
            # Write to /tmp in Lambda; fall back gracefully if unavailable
            try:
                log_dir = self._resolve_log_dir()
                os.makedirs(log_dir, exist_ok=True)
                with open(os.path.join(log_dir, 'uplift_accounts.log'), 'a', encoding='utf-8') as f:
                    f.write(json.dumps(success_log) + '\n')
            except Exception:
                pass
            
            # Check for TRUE success - must have IsSuccess=True AND statusCode=200
            # Don't accept partial success or just statusCode alone
            is_success = result.get('IsSuccess') is True and result.get('statusCode') == 200
            
            # Add the success indicator to the result
            result['truly_successful'] = is_success
            
            if is_success:
                logger.log_info(
                    "Vehicle details successfully accepted by Mobalyz",
                    chassis_number=vehicle_details['ChassisNumber'],
                    account_number=vehicle_details['AcquireAccountNumber'],
                    status_code=result.get('statusCode')
                )
            else:
                logger.log_error(
                    "Mobalyz rejected vehicle details",
                    chassis_number=vehicle_details['ChassisNumber'],
                    account_number=vehicle_details['AcquireAccountNumber'],
                    error_message=result.get('message') or result.get('Message'),
                    status_code=result.get('statusCode'),
                    is_success_flag=result.get('IsSuccess'),
                    response=result
                )
            return result

        except MobalyzClientError as e:
            # Log error
            error_log = {
                'timestamp': datetime.now().isoformat(),
                'status': 'error',
                'vehicle_details': vehicle_details,
                'error': str(e),
                'error_type': type(e).__name__
            }
            
            try:
                log_dir = self._resolve_log_dir()
                os.makedirs(log_dir, exist_ok=True)
                with open(os.path.join(log_dir, 'uplift_accounts.log'), 'a', encoding='utf-8') as f:
                    f.write(json.dumps(error_log) + '\n')
            except Exception:
                pass
            
            logger.log_error(
                "Failed to send vehicle details to Mobalyz",
                error=str(e),
                vehicle_details=vehicle_details
            )
            raise

    @rate_limiter
    async def send_documents(self, documents: List[Dict], deal_number: str, chassis_number: str, account_id: str = None, use_test_table: bool = False) -> Dict:
        """
        Send documents to Mobalyz.
        
        Args:
            documents: List of document dictionaries
            deal_number: The deal/contract number
            chassis_number: The vehicle chassis number
            account_id: Optional account ID for status updates
            use_test_table: Whether to use test table for status updates
            
        Returns:
            Dict: API response
        """
        try:
            if not documents:
                raise MobalyzValidationError(
                    "No documents provided for submission",
                    {"documents": [{
                        "FileName": "N/A",
                        "DocumentType": "N/A",
                        "FileContent": "N/A"
                    }]}
                )

            if not deal_number or not chassis_number:
                raise MobalyzValidationError(
                    "Missing required document identifiers",
                    {
                        "contract_number": deal_number,
                        "chassis_number": chassis_number
                    }
                )

            # Log the start of document submission
            logger.log_info(
                "Starting document submission",
                contract_number=deal_number,
                chassis_number=chassis_number,
                document_count=len(documents)
            )

            # Construct the request payload in the exact format required
            payload = {
                "DealNumber": deal_number,
                "ChassisNumber": chassis_number,
                "FileDetails": []
            }

            # Process each document
            for doc in documents:
                if not isinstance(doc, dict):
                    logger.log_error(
                        "Invalid document format",
                        document_type=type(doc).__name__
                    )
                    continue

                # Validate required fields
                required_fields = ['FileName', 'DocumentType', 'FileContent']
                if not all(key in doc for key in required_fields):
                    missing_fields = [field for field in required_fields if field not in doc]
                    logger.log_error(
                        "Document missing required fields",
                        document_name=doc.get('FileName', 'Unknown'),
                        document_type=doc.get('DocumentType', 'Unknown'),
                        missing_fields=missing_fields
                    )
                    continue

                # Validate field types
                if not all(isinstance(doc[key], str) for key in required_fields):
                    invalid_types = {
                        key: type(doc[key]).__name__ 
                        for key in required_fields 
                        if not isinstance(doc[key], str)
                    }
                    logger.log_error(
                        "Document fields must be strings",
                        document_name=doc.get('FileName', 'Unknown'),
                        document_type=doc.get('DocumentType', 'Unknown'),
                        invalid_types=invalid_types
                    )
                    continue

                # Validate FileContent is a valid base64 string
                try:
                    # Try to decode the base64 string to validate it
                    base64.b64decode(doc['FileContent'])
                except Exception as e:
                    logger.log_error(
                        "Invalid base64 content in FileContent",
                        document_name=doc.get('FileName', 'Unknown'),
                        document_type=doc.get('DocumentType', 'Unknown'),
                        error=str(e)
                    )
                    continue

                # Add the document to the payload
                payload["FileDetails"].append({
                    "FileName": doc['FileName'],
                    "DocumentType": doc['DocumentType'],
                    "FileContent": doc['FileContent']
                })

            if not payload["FileDetails"]:
                raise MobalyzValidationError("No valid documents to submit after filtering.")

            # Log what we're about to send
            logger.log_info(
                "Starting document submission",
                contract_number=deal_number,
                chassis_number=chassis_number,
                document_count=len(payload["FileDetails"]),
                file_names=[doc['FileName'] for doc in payload["FileDetails"]]
            )
            
            # Make the API request to the configured documents endpoint
            result = await self._make_api_request(
                "POST",
                self.documents_endpoint,
                json_data=payload
            )

            # Log success
            success_log = {
                'timestamp': datetime.now().isoformat(),
                'status': 'success',
                'deal_number': deal_number,
                'chassis_number': chassis_number,
                'document_count': len(documents),
                'response': result
            }
            
            try:
                log_dir = self._resolve_log_dir()
                os.makedirs(log_dir, exist_ok=True)
                with open(os.path.join(log_dir, 'uplift_accounts.log'), 'a', encoding='utf-8') as f:
                    f.write(json.dumps(success_log) + '\n')
            except Exception:
                pass
            
            # Log the actual result - don't lie about success
            is_success = result.get('IsSuccess') is True
            if is_success:
                logger.log_info(
                    "Documents successfully accepted by Mobalyz",
                    deal_number=deal_number,
                    chassis_number=chassis_number,
                    document_count=len(documents)
                )
            else:
                logger.log_error(
                    "Mobalyz rejected documents",
                    deal_number=deal_number,
                    chassis_number=chassis_number,
                    document_count=len(documents),
                    error_message=result.get('Message'),
                    response_body=result.get('ResponseBody'),
                    response=result
                )
            return result

        except MobalyzClientError as e:
            # Log error
            error_log = {
                'timestamp': datetime.now().isoformat(),
                'status': 'error',
                'deal_number': deal_number,
                'chassis_number': chassis_number,
                'document_count': len(documents),
                'error': str(e),
                'error_type': type(e).__name__
            }
            
            try:
                log_dir = self._resolve_log_dir()
                os.makedirs(log_dir, exist_ok=True)
                with open(os.path.join(log_dir, 'uplift_accounts.log'), 'a', encoding='utf-8') as f:
                    f.write(json.dumps(error_log) + '\n')
            except Exception:
                pass
            
            logger.log_error(
                "Failed to send documents to Mobalyz",
                error=str(e),
                deal_number=deal_number,
                chassis_number=chassis_number
            )
            raise 