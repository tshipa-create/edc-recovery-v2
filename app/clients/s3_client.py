import boto3
import base64
from typing import List, Dict, Optional
from app.config import Config
from app.utils.logging_config import CustomLogger

logger = CustomLogger('S3Client')

class S3Client:
    """Client for handling AWS S3 interactions."""
    
    def __init__(self, bucket_name: Optional[str] = None, region_name: Optional[str] = None):
        """Initialize the S3 client."""
        self.s3_client = boto3.client(
            's3',
            aws_access_key_id=Config.AWS_ACCESS_KEY_ID,
            aws_secret_access_key=Config.AWS_SECRET_ACCESS_KEY,
            region_name=region_name or Config.AWS_REGION
        )
        self.bucket_name = bucket_name or Config.S3_BUCKET_NAME
    
    async def get_contract_documents(self, contract_id: str) -> List[Dict]:
        """
        Get contract documents from S3.
        
        Args:
            contract_id: The contract ID to retrieve documents for
            
        Returns:
            List[Dict]: List of document dictionaries with filename and content
        """
        try:
            # List objects with contract_id prefix
            response = self.s3_client.list_objects_v2(
                Bucket=self.bucket_name,
                Prefix=f"contracts/{contract_id}/"
            )

            documents = []
            for obj in response.get('Contents', []):
                file_content = self.s3_client.get_object(
                    Bucket=self.bucket_name,
                    Key=obj['Key']
                )['Body'].read()
                
                base64_content = base64.b64encode(file_content).decode('utf-8')
                documents.append({
                    'filename': obj['Key'].split('/')[-1],
                    'content': base64_content
                })

            logger.log_info(
                "Successfully retrieved documents from S3",
                contract_id=contract_id,
                document_count=len(documents)
            )
            return documents

        except Exception as e:
            logger.log_error(
                "Failed to retrieve documents from S3",
                contract_id=contract_id,
                error=str(e)
            )
            raise
    
    async def upload_file(self, file_path: str, s3_key: str, bucket_name: str = None) -> bool:
        """
        Upload a file to S3.
        
        Args:
            file_path: Local path to the file
            s3_key: S3 key (path) for the file
            bucket_name: Optional bucket name (defaults to configured bucket)
            
        Returns:
            bool: True if successful, False otherwise
        """
        try:
            bucket = bucket_name or self.bucket_name
            
            self.s3_client.upload_file(file_path, bucket, s3_key)
            
            logger.log_info(
                "Successfully uploaded file to S3",
                file_path=file_path,
                s3_key=s3_key,
                bucket=bucket
            )
            return True
            
        except Exception as e:
            logger.log_error(
                "Failed to upload file to S3",
                file_path=file_path,
                s3_key=s3_key,
                error=str(e)
            )
            return False
    
    async def upload_file_content(self, content: bytes, s3_key: str, bucket_name: str = None) -> bool:
        """
        Upload file content directly to S3.
        
        Args:
            content: File content as bytes
            s3_key: S3 key (path) for the file
            bucket_name: Optional bucket name (defaults to configured bucket)
            
        Returns:
            bool: True if successful, False otherwise
        """
        try:
            bucket = bucket_name or self.bucket_name
            
            self.s3_client.put_object(
                Bucket=bucket,
                Key=s3_key,
                Body=content
            )
            
            logger.log_info(
                "Successfully uploaded file content to S3",
                s3_key=s3_key,
                bucket=bucket,
                content_size=len(content)
            )
            return True
            
        except Exception as e:
            logger.log_error(
                "Failed to upload file content to S3",
                s3_key=s3_key,
                error=str(e)
            )
            return False
    
    async def download_file(self, s3_key: str, local_path: str, bucket_name: str = None) -> bool:
        """
        Download a file from S3.
        
        Args:
            s3_key: S3 key (path) for the file
            local_path: Local path to save the file
            bucket_name: Optional bucket name (defaults to configured bucket)
            
        Returns:
            bool: True if successful, False otherwise
        """
        try:
            bucket = bucket_name or self.bucket_name
            
            self.s3_client.download_file(bucket, s3_key, local_path)
            
            logger.log_info(
                "Successfully downloaded file from S3",
                s3_key=s3_key,
                local_path=local_path,
                bucket=bucket
            )
            return True
            
        except Exception as e:
            logger.log_error(
                "Failed to download file from S3",
                s3_key=s3_key,
                local_path=local_path,
                error=str(e)
            )
            return False
    
    async def get_file_content(self, s3_key: str, bucket_name: str = None) -> Optional[bytes]:
        """
        Get file content from S3 as bytes.
        
        Args:
            s3_key: S3 key (path) for the file
            bucket_name: Optional bucket name (defaults to configured bucket)
            
        Returns:
            bytes: File content or None if failed
        """
        try:
            bucket = bucket_name or self.bucket_name
            
            response = self.s3_client.get_object(Bucket=bucket, Key=s3_key)
            content = response['Body'].read()
            
            logger.log_info(
                "Successfully retrieved file content from S3",
                s3_key=s3_key,
                bucket=bucket,
                content_size=len(content)
            )
            return content
            
        except Exception as e:
            logger.log_error(
                "Failed to get file content from S3",
                s3_key=s3_key,
                error=str(e)
            )
            return None
    
    async def list_files(self, prefix: str = "", bucket_name: str = None) -> List[str]:
        """
        List files in S3 bucket with optional prefix.
        
        Args:
            prefix: Optional prefix to filter files
            bucket_name: Optional bucket name (defaults to configured bucket)
            
        Returns:
            List[str]: List of file keys
        """
        try:
            bucket = bucket_name or self.bucket_name
            
            response = self.s3_client.list_objects_v2(
                Bucket=bucket,
                Prefix=prefix
            )
            
            files = [obj['Key'] for obj in response.get('Contents', [])]
            
            logger.log_info(
                "Successfully listed files from S3",
                bucket=bucket,
                prefix=prefix,
                file_count=len(files)
            )
            return files
            
        except Exception as e:
            logger.log_error(
                "Failed to list files from S3",
                bucket=bucket_name or self.bucket_name,
                prefix=prefix,
                error=str(e)
            )
            return []
    
    async def delete_file(self, s3_key: str, bucket_name: str = None) -> bool:
        """
        Delete a file from S3.
        
        Args:
            s3_key: S3 key (path) for the file
            bucket_name: Optional bucket name (defaults to configured bucket)
            
        Returns:
            bool: True if successful, False otherwise
        """
        try:
            bucket = bucket_name or self.bucket_name
            
            self.s3_client.delete_object(Bucket=bucket, Key=s3_key)
            
            logger.log_info(
                "Successfully deleted file from S3",
                s3_key=s3_key,
                bucket=bucket
            )
            return True
            
        except Exception as e:
            logger.log_error(
                "Failed to delete file from S3",
                s3_key=s3_key,
                error=str(e)
            )
            return False

    async def generate_presigned_url(self, s3_key: str, expires_in_seconds: int = 36000, bucket_name: str = None) -> Optional[str]:
        """
        Generate a presigned URL for an object in S3.

        Args:
            s3_key: S3 key (path) for the file
            expires_in_seconds: URL expiry in seconds (default 1 hour)
            bucket_name: Optional bucket name (defaults to configured bucket)

        Returns:
            str | None: The presigned URL, or None if failed
        """
        try:
            bucket = bucket_name or self.bucket_name
            url = self.s3_client.generate_presigned_url(
                'get_object',
                Params={'Bucket': bucket, 'Key': s3_key},
                ExpiresIn=expires_in_seconds
            )
            logger.log_info(
                "Generated presigned URL",
                s3_key=s3_key,
                bucket=bucket,
                expires_in_seconds=expires_in_seconds
            )
            return url
        except Exception as e:
            logger.log_error(
                "Failed to generate presigned URL",
                s3_key=s3_key,
                error=str(e)
            )
            return None
    
    async def file_exists(self, s3_key: str, bucket_name: str = None) -> bool:
        """
        Check if a file exists in S3.
        
        Args:
            s3_key: S3 key (path) for the file
            bucket_name: Optional bucket name (defaults to configured bucket)
            
        Returns:
            bool: True if file exists, False otherwise
        """
        try:
            bucket = bucket_name or self.bucket_name
            
            self.s3_client.head_object(Bucket=bucket, Key=s3_key)
            return True
            
        except self.s3_client.exceptions.NoSuchKey:
            return False
        except Exception as e:
            logger.log_error(
                "Error checking if file exists in S3",
                s3_key=s3_key,
                error=str(e)
            )
            return False
    
    async def get_specific_documents(
        self,
        loan_number: str = None,
        contract_id: str = None,
        is_lendfusion: bool = False,
        bucket_name: str = None
    ) -> List[Dict]:
        """
        Fetch specific documents from S3, supporting LendFusion or general contract logic.
        If is_lendfusion is True, fetches signed contract and NaTIS docs for the loan_number.
        Otherwise, fetches all documents for the contract_id prefix.
        """
        try:
            bucket = bucket_name or self.bucket_name
            documents = []

            if is_lendfusion and loan_number:
                # LendFusion: fetch signed contract and NaTIS
                contract_key = f"{loan_number}/contract/contract_file_sign_{loan_number}.pdf"
                natis_prefix = f"{loan_number}/NaTIS/"
                natis_response = self.s3_client.list_objects_v2(
                    Bucket=bucket,
                    Prefix=natis_prefix
                )
                natis_key = None
                for obj in natis_response.get('Contents', []):
                    filename = obj['Key'].split('/')[-1]
                    if loan_number in filename:
                        natis_key = obj['Key']
                        break
                document_keys = [contract_key]
                if natis_key:
                    document_keys.append(natis_key)
                for key in document_keys:
                    try:
                        file_content = self.s3_client.get_object(
                            Bucket=bucket,
                            Key=key
                        )['Body'].read()
                        base64_content = base64.b64encode(file_content).decode('utf-8')
                        folder_name = key.split('/')[1].upper()  # 'CONTRACT' or 'NATIS'
                        filename = key.split('/')[-1]
                        documents.append({
                            'FileName': filename,
                            'FileContent': base64_content,
                            'DocumentType': folder_name
                        })
                    except self.s3_client.exceptions.NoSuchKey:
                        logger.log_warning(
                            "Document not found in S3",
                            loan_number=loan_number,
                            document_key=key
                        )
                        continue
                if not any(doc['DocumentType'] == 'NATIS' for doc in documents):
                    logger.log_warning(
                        "No NaTIS document found matching the loan number",
                        loan_number=loan_number,
                        natis_folder=natis_prefix
                    )
                logger.log_info(
                    "Successfully retrieved LendFusion-specific documents from S3",
                    loan_number=loan_number,
                    document_count=len(documents)
                )
                return documents
            elif contract_id:
                # General: fetch all documents for contract_id
                return await self.get_contract_documents(contract_id)
            else:
                logger.log_warning(
                    "No valid identifier provided for get_specific_documents",
                    loan_number=loan_number,
                    contract_id=contract_id
                )
                return []
        except Exception as e:
            logger.log_error(
                "Failed to retrieve specific documents from S3",
                loan_number=loan_number,
                contract_id=contract_id,
                error=str(e)
            )
            raise 