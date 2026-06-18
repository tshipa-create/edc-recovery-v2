import logging
from logging.handlers import RotatingFileHandler
import os
from contextvars import ContextVar
from typing import Optional, Dict, Any
import boto3
from botocore.exceptions import ClientError


_logger_cache: Dict[str, "CustomLogger"] = {}

# Context variable for correlation ID (thread-safe)
correlation_id_var: ContextVar[Optional[str]] = ContextVar('correlation_id', default=None)


class CloudWatchLogsHandler(logging.Handler):
    """Custom CloudWatch Logs handler for EC2 environments."""
    
    def __init__(self, log_group: str, log_stream: str):
        super().__init__()
        self.log_group = log_group
        self.log_stream = log_stream
        self.client = None
        self.sequence_token = None
        self.enabled = False
        
        # Initialize CloudWatch Logs client if possible
        try:
            self.client = boto3.client('logs', region_name=os.getenv('AWS_DEFAULT_REGION', 'us-east-1'))
            self._ensure_log_group_exists()
            self._ensure_log_stream_exists()
            self.enabled = True
        except (ClientError, Exception) as e:
            # Silently fail if CloudWatch is not available (local dev)
            print(f"CloudWatch Logs not available: {e}")
            self.enabled = False
    
    def _ensure_log_group_exists(self):
        """Create log group if it doesn't exist."""
        try:
            self.client.create_log_group(logGroupName=self.log_group)
        except ClientError as e:
            if e.response['Error']['Code'] != 'ResourceAlreadyExistsException':
                raise
    
    def _ensure_log_stream_exists(self):
        """Create log stream if it doesn't exist."""
        try:
            self.client.create_log_stream(
                logGroupName=self.log_group,
                logStreamName=self.log_stream
            )
        except ClientError as e:
            if e.response['Error']['Code'] != 'ResourceAlreadyExistsException':
                raise
    
    def emit(self, record):
        """Send log record to CloudWatch Logs."""
        if not self.enabled:
            return
            
        try:
            log_event = {
                'timestamp': int(record.created * 1000),
                'message': self.format(record)
            }
            
            put_log_events_kwargs = {
                'logGroupName': self.log_group,
                'logStreamName': self.log_stream,
                'logEvents': [log_event]
            }
            
            if self.sequence_token:
                put_log_events_kwargs['sequenceToken'] = self.sequence_token
            
            response = self.client.put_log_events(**put_log_events_kwargs)
            self.sequence_token = response.get('nextSequenceToken')
            
        except Exception as e:
            # Don't let CloudWatch logging failures break the application
            print(f"Failed to send log to CloudWatch: {e}")


class CustomLogger:
    def __init__(self, service_name: str):
        self.logger = logging.getLogger(service_name)
        self.service_name = service_name
        self.logger.setLevel(logging.INFO)
        
        # Prevent duplicate handlers
        if self.logger.handlers:
            return

        # Create logs directory if it doesn't exist
        if not os.path.exists('logs'):
            os.makedirs('logs')

        # Professional file handler - clean readable logs
        file_handler = RotatingFileHandler(
            'logs/app.log',
            maxBytes=10485760,  # 10MB
            backupCount=5,
            encoding='utf-8'
        )
        
        # Professional format: timestamp | level | service | message
        file_formatter = logging.Formatter(
            '%(asctime)s | %(levelname)-5s | %(name)-20s | %(message)s',
            datefmt='%Y-%m-%d %H:%M:%S'
        )
        file_handler.setFormatter(file_formatter)
        self.logger.addHandler(file_handler)
        
        # Console handler - same format
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(file_formatter)
        self.logger.addHandler(console_handler)
        
        # CloudWatch handler for EC2 deployment
        environment = os.getenv('ENVIRONMENT', 'development')
        log_group = f"/aws/ec2/service-recovery-edc/{environment}"
        log_stream = f"{service_name}-{os.getenv('HOSTNAME', 'unknown')}"
        
        cloudwatch_handler = CloudWatchLogsHandler(log_group, log_stream)
        cloudwatch_handler.setFormatter(file_formatter)
        self.logger.addHandler(cloudwatch_handler)

    def set_correlation_id(self, correlation_id: str):
        """Set correlation ID for current context."""
        correlation_id_var.set(correlation_id)

    def clear_correlation_id(self):
        """Clear correlation ID for the current context."""
        correlation_id_var.set(None)

    def _add_correlation_context(self, kwargs: Dict[str, Any]) -> None:
        """Add correlation ID to log context if present."""
        correlation_id = correlation_id_var.get()
        if correlation_id and 'correlation_id' not in kwargs:
            kwargs['correlation_id'] = correlation_id

    def log_info(self, message: str, **kwargs) -> None:
        """Log info with clean format."""
        self._format_and_log('info', message, kwargs)

    def log_warning(self, message: str, **kwargs) -> None:
        """Log warning with clean format."""
        self._format_and_log('warning', message, kwargs)

    def log_error(self, message: str, **kwargs) -> None:
        """Log error with clean format."""
        self._format_and_log('error', message, kwargs)

    def _format_and_log(self, level: str, message: str, kwargs: Dict[str, Any]) -> None:
        """Format message with key details for clean logs."""
        import json

        self._add_correlation_context(kwargs)

        details = []
        important_fields = [
            'account_id', 'contract_number', 'chassis_number', 'deal_number',
            'error', 'error_message', 'status_code', 'duration', 'document_count'
        ]

        for field in important_fields:
            if field in kwargs:
                value = kwargs[field]
                if value:
                    details.append(f"{field}={value}")

        if 'response_body' in kwargs and kwargs['response_body']:
            response_body = kwargs['response_body']
            if isinstance(response_body, dict):
                if 'message' in response_body:
                    details.append(f"api_error={response_body['message']}")
                elif 'isSuccess' in response_body and not response_body['isSuccess']:
                    if 'data' in response_body and isinstance(response_body['data'], list) and response_body['data']:
                        first_error = response_body['data'][0]
                        if isinstance(first_error, dict) and 'responseMessage' in first_error:
                            details.append(f"api_error={first_error['responseMessage']}")

        if 'response' in kwargs and kwargs['response']:
            response_str = json.dumps(kwargs['response'])
            if len(response_str) > 500:
                details.append(f"response={response_str[:500]}...")
            else:
                details.append(f"response={response_str}")

        if details:
            formatted_message = f"{message} [{', '.join(details)}]"
        else:
            formatted_message = message

        getattr(self.logger, level)(formatted_message)

    def log_success(self, operation: str, **kwargs) -> None:
        """Log successful operation with details."""
        kwargs['operation_status'] = 'SUCCESS'
        self._add_correlation_context(kwargs)
        self.logger.info(f"✓ {operation} completed successfully", extra=kwargs)

    def log_failure(self, operation: str, error: str, **kwargs) -> None:
        """Log failed operation with details."""
        kwargs['operation_status'] = 'FAILED'
        kwargs['error'] = error
        self._add_correlation_context(kwargs)
        self.logger.error(f"✗ {operation} failed", extra=kwargs)

    def log_duration(self, operation: str, duration_ms: float, **kwargs) -> None:
        """Log operation duration."""
        kwargs['duration_ms'] = round(duration_ms, 2)
        kwargs['duration_seconds'] = round(duration_ms / 1000, 2)
        self._add_correlation_context(kwargs)

        if duration_ms < 1000:
            indicator = "⚡ FAST"
        elif duration_ms < 5000:
            indicator = "✓ OK"
        elif duration_ms < 10000:
            indicator = "⚠ SLOW"
        else:
            indicator = "🐌 VERY SLOW"

        kwargs['performance'] = indicator
        self.logger.info(f"{operation} took {round(duration_ms / 1000, 2)}s [{indicator}]", extra=kwargs)

    def log_checkpoint(self, contract_number: str, checkpoint: str, status: bool, **kwargs) -> None:
        """Log checkpoint progress."""
        kwargs['checkpoint'] = checkpoint
        kwargs['checkpoint_status'] = 'COMPLETED' if status else 'PENDING'
        kwargs['contract_number'] = contract_number
        self._add_correlation_context(kwargs)

        symbol = "✓" if status else "○"
        self.logger.info(f"  {symbol} Checkpoint: {checkpoint}", extra=kwargs)

    def log_contract_summary(self, contract_number: str, result: Dict[str, Any]) -> None:
        """Log comprehensive contract processing summary."""
        correlation_id = correlation_id_var.get()

        vehicle_status = "✓" if result.get('vehicle_details_sent') else "✗"
        docs_status = "✓" if result.get('documents_sent') else "✗"
        sf_ss_status = "✓" if result.get('swordfish_substatus') else "✗"
        sf_cf_status = "✓" if result.get('swordfish_custom_field') else "✗"

        overall_status = result.get('status', 'UNKNOWN')
        status_emoji = {
            'COMPLETED': '✅',
            'PARTIAL': '⚠️',
            'IN_PROGRESS': '🔄',
            'FAILED': '❌'
        }.get(overall_status, '❓')

        errors_section = ''
        if result.get('errors'):
            errors_section = '\n        Errors:\n' + '\n'.join([f'          - {e}' for e in result.get('errors', [])])

        summary_message = f"""
        {status_emoji} CONTRACT SUMMARY: {contract_number}
        ═══════════════════════════════════════════════════════════
        Status: {overall_status}
        Duration: {result.get('duration_seconds', 0):.2f}s
        Account ID: {result.get('account_id', 'N/A')}
        
        Checkpoints:
          {vehicle_status} Vehicle Details: {'Sent' if result.get('vehicle_details_sent') else 'Failed'}
          {docs_status} Documents: {'Sent (%s)' % result.get('documents_selected', 0) if result.get('documents_sent') else 'Failed'}
          {sf_ss_status} Swordfish Substatus: {'Updated' if result.get('swordfish_substatus') else 'Failed'}
          {sf_cf_status} Swordfish Custom Field: {'Updated' if result.get('swordfish_custom_field') else 'Failed'}
        
        POA Generated: {'Yes' if result.get('poa_generated') else 'No'}
        Missing Docs: {', '.join(result.get('missing_document_types', [])) or 'None'}{errors_section}
        ═══════════════════════════════════════════════════════════
        """

        self.logger.info(summary_message, extra={
            'correlation_id': correlation_id,
            'contract_number': contract_number,
            'summary': True,
            **result
        })

    def exception(self, message: str, **kwargs) -> None:
        """Log an exception with traceback."""
        self._add_correlation_context(kwargs)
        self.logger.exception(message, extra=kwargs)


def get_logger(service_name: str) -> "CustomLogger":
    """Retrieve a cached logger instance for the given service."""
    if service_name not in _logger_cache:
        _logger_cache[service_name] = CustomLogger(service_name)
    return _logger_cache[service_name]