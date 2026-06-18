import aiohttp
import json
from datetime import datetime
from typing import Dict, List, Optional
from app.config import Config
from app.utils.logging_config import CustomLogger

logger = CustomLogger('SlackClient')

class SlackClient:
    """Client for handling Slack API interactions."""

    def __init__(self):
        """Initialize the Slack client."""
        self.bot_token = Config.SLACK_BOT_TOKEN
        self.channel_id = Config.SLACK_CHANNEL_ID
        self.webhook_url = Config.SLACK_WEBHOOK_URL
        # Env/safety settings
        self.env = getattr(Config, 'ENVIRONMENT', 'DEV')
        self.enable_notifications = getattr(Config, 'SLACK_ENABLE_NOTIFICATIONS', False)
        self.allowed_channel_ids = set(getattr(Config, 'SLACK_ALLOWED_CHANNEL_IDS', []) or [])
        self.allowed_channel_names = set(getattr(Config, 'SLACK_ALLOWED_CHANNEL_NAMES', []) or [])
        self.allow_in_prod = getattr(Config, 'SLACK_ALLOW_IN_PROD', False)
        # Optional auto-join behavior (requires channels:join scope). Disabled by default
        self.enable_auto_join = getattr(Config, 'SLACK_ENABLE_AUTO_JOIN', False)
        # Emoji and test prefix controls (avoid emojis in code/messages by default)
        self.emoji_enabled = getattr(Config, 'EMOJI_ENABLED', False)
        self.use_test_prefix = getattr(Config, 'SLACK_ADD_TEST_PREFIX', False)

    async def upload_file(self, file_path: str, *, title: str | None = None, initial_comment: str | None = None, channel: str | None = None) -> bool:
        """
        Upload a file (e.g., CSV/XLSX) to a Slack channel using the new files API.
        Returns True on success.
        """
        try:
            if not channel:
                channel = self.channel_id
            if not channel:
                logger.log_error("No Slack channel configured for file upload")
                return False
            if not self.bot_token:
                logger.log_error("No Slack bot token configured for file upload")
                return False
            import os
            if not os.path.exists(file_path):
                logger.log_error(f"File not found for Slack upload: {file_path}")
                return False
            
            filename = os.path.basename(file_path)
            file_size = os.path.getsize(file_path)
            
            # Step 1: Get upload URL
            from aiohttp import ClientSession
            async with ClientSession() as session:
                # Request upload URL - use form data, not JSON
                from aiohttp import FormData
                upload_form = FormData()
                upload_form.add_field('filename', filename)
                upload_form.add_field('length', str(file_size))
                
                async with session.post(
                    'https://slack.com/api/files.getUploadURLExternal',
                    headers={
                        "Authorization": f"Bearer {self.bot_token}"
                    },
                    data=upload_form
                ) as resp:
                    if resp.status != 200:
                        logger.log_error(f"Slack upload URL request failed: HTTP {resp.status}")
                        return False
                    
                    url_response = await resp.json()
                    if not url_response.get('ok'):
                        logger.log_error(f"Slack upload URL failed: {url_response}")
                        return False
                    
                    upload_url = url_response['upload_url']
                    file_id = url_response['file_id']
                
                # Step 2: Upload file to the URL
                with open(file_path, 'rb') as f:
                    file_content = f.read()
                
                async with session.post(upload_url, data=file_content) as resp:
                    if resp.status not in [200, 201]:
                        logger.log_error(f"File upload to Slack URL failed: HTTP {resp.status}")
                        return False
                
                # Step 3: Complete the upload
                complete_data = {
                    'files': [
                        {
                            'id': file_id,
                            'title': title or filename
                        }
                    ],
                    'channel_id': channel
                }
                
                if initial_comment:
                    complete_data['initial_comment'] = initial_comment
                
                async with session.post(
                    'https://slack.com/api/files.completeUploadExternal',
                    headers={
                        "Authorization": f"Bearer {self.bot_token}",
                        "Content-Type": "application/json"
                    },
                    json=complete_data
                ) as resp:
                    if resp.status != 200:
                        logger.log_error(f"Slack complete upload failed: HTTP {resp.status}")
                        return False
                    
                    complete_response = await resp.json()
                    if not complete_response.get('ok'):
                        logger.log_error(f"Slack complete upload failed: {complete_response}")
                        return False
                    
                    logger.log_info("Slack file uploaded successfully", filename=filename, file_id=file_id)
                    return True
                    
        except Exception as e:
            logger.log_error(f"Exception uploading file to Slack: {str(e)}")
            return False
    
    async def send_message(self, message: str, channel: str = None, *, disable_prefix: bool = False) -> bool:
        """
        Send a simple text message to Slack.

        Args:
            message: The message to send
            channel: Optional channel ID (defaults to configured channel)

        Returns:
            bool: True if successful, False otherwise
        """
        try:
            if not channel:
                channel = self.channel_id

            if not channel and not self.webhook_url:
                logger.log_error("No Slack channel configured")
                return False

            # Optional test prefix (no emoji by default)
            if not disable_prefix and self.use_test_prefix:
                prefix = "[TEST-RECOVERY-EDC] "
                if self.emoji_enabled:
                    prefix = "🧪 " + prefix
                if not message.startswith(prefix):
                    message = f"{prefix}{message}"

            # If no bot token but webhook exists, use webhook fallback
            if not self.bot_token and self.webhook_url:
                return await self.send_webhook_message(message, disable_prefix=disable_prefix)

            async with aiohttp.ClientSession() as session:
                # Attempt to post via chat.postMessage first when token present
                if self.bot_token and channel:
                    # Resolve channel name like '#terminations' to a channel ID if needed
                    chan = channel
                    if isinstance(chan, str) and chan.startswith('#'):
                        resolved = await self._resolve_channel_id(session, chan.lstrip('#'))
                        if resolved:
                            chan = resolved
                        else:
                            logger.log_warning(f"Slack channel '{channel}' not found or not resolvable; will use webhook if available")
                            chan = None

                    payload = {"channel": chan, "text": message} if chan else None
                    async with session.post(
                        "https://slack.com/api/chat.postMessage",
                        headers={
                            "Authorization": f"Bearer {self.bot_token}",
                            "Content-Type": "application/json"
                        },
                        json=payload or {}
                    ) as response:
                        result = await response.json() if response.status == 200 else {"ok": False, "error": f"http_{response.status}"}
                        if result.get('ok'):
                            logger.log_info("Successfully sent message to Slack")
                            return True

                        # Try to self-join channel if not in channel and retry once (optional)
                        err = result.get('error')
                        if self.enable_auto_join and err in {"channel_not_found", "not_in_channel"}:
                            try:
                                async with session.post(
                                    "https://slack.com/api/conversations.join",
                                    headers={"Authorization": f"Bearer {self.bot_token}", "Content-Type": "application/json"},
                                    json={"channel": channel}
                                ) as join_resp:
                                    join_data = await join_resp.json()
                                    if join_resp.status == 200 and join_data.get('ok'):
                                        # retry post once
                                        async with session.post(
                                            "https://slack.com/api/chat.postMessage",
                                            headers={
                                                "Authorization": f"Bearer {self.bot_token}",
                                                "Content-Type": "application/json"
                                            },
                                            json=payload
                                        ) as retry_resp:
                                            retry_data = await retry_resp.json() if retry_resp.status == 200 else {"ok": False, "error": f"http_{retry_resp.status}"}
                                            if retry_data.get('ok'):
                                                logger.log_info("Successfully sent message to Slack after join")
                                                return True
                                            else:
                                                logger.log_error(f"Slack API error after join: {retry_data.get('error')}")
                                    else:
                                        logger.log_error(f"Failed to join channel: {join_data}")
                            except Exception as je:
                                logger.log_error(f"Exception joining Slack channel: {str(je)}")
                        else:
                            # If webhook exists, we'll try fallback; log at warning to reduce noise
                            if err in {"channel_not_found", "not_in_channel"}:
                                if self.webhook_url:
                                    logger.log_warning(f"Slack channel issue ({err}); attempting webhook fallback")
                                else:
                                    logger.log_error(f"Slack channel issue and no webhook fallback configured: {err}")
                            else:
                                logger.log_error(f"Slack API error: {err}")

                # Fallback to webhook if configured
                if self.webhook_url:
                    return await self.send_webhook_message(message, disable_prefix=disable_prefix)

                return False
        except Exception as e:
            logger.log_error(f"Exception sending message to Slack: {str(e)}")
            return False
    
    async def send_webhook_message(self, message: str, *, disable_prefix: bool = False) -> bool:
        """
        Send a message using Slack webhook (if configured).
        
        Args:
            message: The message to send
            
        Returns:
            bool: True if successful, False otherwise
        """
        try:
            if not self.webhook_url:
                logger.log_error("No Slack webhook URL configured")
                return False

            # Optional test prefix (no emoji by default)
            if not disable_prefix and self.use_test_prefix:
                prefix = "[TEST-RECOVERY-EDC] "
                if self.emoji_enabled:
                    prefix = "🧪 " + prefix
                if not message.startswith(prefix):
                    message = f"{prefix}{message}"

            payload = {"text": message}
            
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    self.webhook_url,
                    json=payload
                ) as response:
                    if response.status == 200:
                        logger.log_info("Successfully sent webhook message to Slack")
                        return True
                    else:
                        logger.log_error(f"Failed to send webhook message: {response.status}")
                        return False
                        
        except Exception as e:
            logger.log_error(f"Exception sending webhook message to Slack: {str(e)}")
            return False
    
    async def send_upliftment_summary(self, summary_data: Dict) -> bool:
        """
        Send a formatted upliftment processing summary to Slack.
        
        Args:
            summary_data: Dictionary containing summary information
            
        Returns:
            bool: True if successful, False otherwise
        """
        try:
            # Create a formatted message
            message = self._format_upliftment_summary(summary_data)
            
            # Try webhook first, then fallback to API
            if self.webhook_url:
                return await self.send_webhook_message(message)
            else:
                return await self.send_message(message)
                
        except Exception as e:
            logger.log_error(f"Exception sending upliftment summary: {str(e)}")
            return False
    
    async def send_error_notification(self, error_message: str, context: Dict = None) -> bool:
        """
        Send an error notification to Slack.

        Args:
            error_message: The error message
            context: Optional context information

        Returns:
            bool: True if successful, False otherwise
        """
        try:
            # Add test environment prefix
            message = f"**[TEST-RECOVERY-EDC]** *Error Alert*\n{error_message}"

            if context:
                context_str = "\n".join([f"{k}: {v}" for k, v in context.items()])
                message += f"\n\n*Context:*\n{context_str}"

            return await self.send_message(message)

        except Exception as e:
            logger.log_error(f"Exception sending error notification: {str(e)}")
            return False
    
    async def send_success_notification(self, success_message: str, details: Dict = None) -> bool:
        """
        Send a success notification to Slack.
        
        Args:
            success_message: The success message
            details: Optional details information
            
        Returns:
            bool: True if successful, False otherwise
        """
        try:
            message = f"*Success*\n{success_message}"
            
            if details:
                details_str = "\n".join([f"{k}: {v}" for k, v in details.items()])
                message += f"\n\n*Details:*\n{details_str}"
            
            return await self.send_message(message)
            
        except Exception as e:
            logger.log_error(f"Exception sending success notification: {str(e)}")
            return False
    
    def _format_upliftment_summary(self, summary_data: Dict) -> str:
        """
        Format termination batch results into a clear, consistent Slack message.
        """
        try:
            # Core counts
            total_accounts = summary_data.get('total_accounts', 0)
            completed = summary_data.get('successful', 0)
            partial = summary_data.get('partial', 0)
            in_progress = summary_data.get('in_progress', 0)
            failed = summary_data.get('failed', 0)
            
            # Step-by-step breakdown
            vehicle_success = summary_data.get('vehicle_success', 0)
            vehicle_failed = summary_data.get('vehicle_failed', 0)
            files_success = summary_data.get('files_success', 0)
            files_failed = summary_data.get('files_failed', 0)
            swordfish_success = summary_data.get('swordfish_success', 0)
            swordfish_failed = summary_data.get('swordfish_failed', 0)
            poa_success = summary_data.get('poa_success', 0)
            poa_failed = summary_data.get('poa_failed', 0)
            
            # Performance
            duration = summary_data.get('duration', 'Unknown')
            duration_seconds = summary_data.get('duration_seconds', 0)
            avg_duration = duration_seconds / total_accounts if total_accounts > 0 else 0
            
            # Success contract list if available
            success_contracts = summary_data.get('success_contracts') or []
            
            # Build enhanced message
            message = f"*Processing Batch Completed*\n"
            message += f"Date: {summary_data.get('processing_date', 'Unknown')}\n\n"
            
            message += f"*Overall Results:*\n"
            message += f"Total processed: {total_accounts}\n"
            message += f"• Completed: {completed} ({completed/total_accounts*100 if total_accounts > 0 else 0:.1f}%)\n"
            message += f"• Partial: {partial} ({partial/total_accounts*100 if total_accounts > 0 else 0:.1f}%)\n"
            message += f"• In Progress: {in_progress} ({in_progress/total_accounts*100 if total_accounts > 0 else 0:.1f}%)\n"
            message += f"• Failed: {failed} ({failed/total_accounts*100 if total_accounts > 0 else 0:.1f}%)\n"
            
            message += f"\n*Step-by-Step Breakdown:*\n"
            message += f"• Vehicle Details: {vehicle_success}/{total_accounts} ({vehicle_success/total_accounts*100 if total_accounts > 0 else 0:.1f}%)\n"
            message += f"• Documents Submitted: {files_success}/{total_accounts} ({files_success/total_accounts*100 if total_accounts > 0 else 0:.1f}%)\n"
            message += f"• Swordfish Updates: {swordfish_success}/{total_accounts} ({swordfish_success/total_accounts*100 if total_accounts > 0 else 0:.1f}%)\n"
            message += f"• POA Generated: {poa_success}/{total_accounts} ({poa_success/total_accounts*100 if total_accounts > 0 else 0:.1f}%)\n"
            
            message += f"\n*Performance:*\n"
            message += f"• Total duration: {duration}\n"
            message += f"• Average per account: {avg_duration:.1f}s\n"
            
            # Show successful accounts if available
            if success_contracts:
                if len(success_contracts) <= 10:
                    # Show all if 10 or fewer
                    message += f"\n*Successfully Processed:*\n{', '.join(success_contracts)}"
                else:
                    # Show first 10 + count
                    first_10 = ', '.join(success_contracts[:10])
                    message += f"\n*Successfully Processed ({len(success_contracts)} total):*\n{first_10}... (+{len(success_contracts)-10} more)"
            
            message += f"\n\n_Complete processing report attached as CSV file (shows all accounts with status and failure reasons)_"
            
            return message
            
        except Exception as e:
            logger.log_error(f"Error formatting upliftment summary: {str(e)}")
            return f"Processing Batch Summary\nError formatting summary: {str(e)}"

    async def _resolve_channel_id(self, session: aiohttp.ClientSession, name: str) -> Optional[str]:
        """
        Resolve a Slack channel name to channel ID using conversations.list.
        Requires channels:read scope.
        """
        try:
            if not self.bot_token:
                return None
            cursor = None
            for _ in range(5):  # paginate up to ~5 pages
                params = {"limit": 200}
                if cursor:
                    params["cursor"] = cursor
                async with session.get(
                    "https://slack.com/api/conversations.list",
                    headers={"Authorization": f"Bearer {self.bot_token}"},
                    params=params
                ) as resp:
                    if resp.status != 200:
                        return None
                    data = await resp.json()
                    if not data.get('ok'):
                        return None
                    for ch in data.get('channels', []) or []:
                        if ch.get('name') == name.lstrip('#'):
                            return ch.get('id')
                    cursor = data.get('response_metadata', {}).get('next_cursor')
                    if not cursor:
                        break
            return None
        except Exception:
            return None
    
    async def send_test_message(self) -> bool:
        """
        Send a test message to verify Slack integration.
        
        Returns:
            bool: True if successful, False otherwise
        """
        try:
            message = "*Test Message*\nThis is a test message from the Termination Service to verify Slack integration."
            return await self.send_message(message)
        except Exception as e:
            logger.log_error(f"Exception sending test message: {str(e)}")
            return False
    
    async def send_poa_notification(self, poa_data: Dict) -> bool:
        """
        Send POA document generation notification to Slack.
        
        Args:
            poa_data: POA generation data
            
        Returns:
            bool: True if successful, False otherwise
        """
        try:
            account_id = poa_data.get('account_id', 'Unknown')
            client_ref = poa_data.get('client_ref', 'Unknown')
            status = poa_data.get('status', 'Unknown')
            document_url = poa_data.get('document_url', '')
            
            if status == 'success':
                message = f"*POA Document Generated Successfully*\n"
                message += f"Account ID: {account_id}\n"
                message += f"Client Reference: {client_ref}\n"
                if document_url:
                    message += f"Document: Available in S3\n"
                message += f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
            else:
                message = f"*POA Document Generation Failed*\n"
                message += f"Account ID: {account_id}\n"
                message += f"Client Reference: {client_ref}\n"
                message += f"Error: {poa_data.get('message', 'Unknown error')}\n"
                message += f"Time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
            
            return await self.send_message(message)
            
        except Exception as e:
            logger.log_error(f"Exception sending POA notification: {str(e)}")
            return False
    
    async def send_queue_status_notification(self, queue_stats: Dict) -> bool:
        """
        Send queue processing status notification to Slack.
        
        Args:
            queue_stats: Queue statistics
            
        Returns:
            bool: True if successful, False otherwise
        """
        try:
            queue_name = queue_stats.get('queue_name', 'Unknown')
            messages_processed = queue_stats.get('messages_processed', 0)
            messages_failed = queue_stats.get('messages_failed', 0)
            processing_time = queue_stats.get('processing_time', 0)
            
            message = f"*Queue Processing Status - {queue_name}*\n"
            message += f"Messages Processed: {messages_processed}\n"
            message += f"Messages Failed: {messages_failed}\n"
            message += f"Processing Time: {processing_time:.2f}s\n"
            message += f"Status: {'Healthy' if messages_failed == 0 else 'Issues Detected'}\n"
            message += f"Timestamp: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
            
            return await self.send_message(message)
            
        except Exception as e:
            logger.log_error(f"Exception sending queue status notification: {str(e)}")
            return False 