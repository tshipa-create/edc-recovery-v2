"""
Real Snowflake client for production database connectivity.
Handles authentication, connection management, and query execution with real customer data.
"""

import asyncio
import os
from typing import List, Dict, Optional, Any, Union
from datetime import datetime, timedelta
from app.config import Config  
from app.utils.logging_config import CustomLogger
import snowflake.connector

logger = CustomLogger('SnowflakeClient')

class SnowflakeClient:
    """Real Snowflake client for production database operations."""
    
    def __init__(self):
        """Initialize the Snowflake client with production configuration."""
        self.user = Config.SF_USER
        self.password = Config.SF_PASSWORD 
        self.account = Config.SF_ACCOUNT
        self.warehouse = Config.SF_WAREHOUSE
        self.database = Config.SF_DATABASE
        self.schema = Config.SF_SCHEMA
        self.role = getattr(Config, 'SF_ROLE', None)
        self._connection = None
        self._engine = None
        
        # Validate required configuration
        required_configs = [self.user, self.password, self.account, self.warehouse, self.database, self.schema]
        if not all(required_configs):
            missing = [name for name, val in zip(['SF_USER', 'SF_PASSWORD', 'SF_ACCOUNT', 'SF_WAREHOUSE', 'SF_DATABASE', 'SF_SCHEMA'], required_configs) if not val]
            raise ValueError(f"Missing required Snowflake configuration: {missing}")

    async def _get_connection(self):
        """Get or create a Snowflake connection."""
        if self._connection is None:
            try:
                connection_params = {
                    'user': self.user,
                    'password': self.password,
                    'account': self.account,
                    'warehouse': self.warehouse,
                    'database': self.database,
                    'schema': self.schema
                }
                
                if self.role:
                    connection_params['role'] = self.role
                
                self._connection = snowflake.connector.connect(**connection_params)
                logger.log_info("Successfully connected to Snowflake")
                
            except Exception as e:
                logger.log_error(f"Failed to connect to Snowflake: {str(e)}")
                raise
                
        return self._connection

    async def execute_query(self, query: str, params: Optional[Union[List, Dict]] = None) -> List[Dict[str, Any]]:
        """Backward compatible method expected by services; returns all rows."""
        return await self.fetch_all(query, params)
    
    async def execute(self, query: str, params: Optional[Union[List, Dict]] = None) -> None:
        """Execute a SQL query without returning results (for INSERT/UPDATE/DELETE)."""
        cursor = None
        try:
            connection = await self._get_connection()
            cursor = connection.cursor()
            
            if params:
                # Debug logging to help identify parameter binding issues
                logger.log_info("Executing query with parameters", query=query[:100], params=params)
                cursor.execute(query, params)
            else:
                logger.log_info("Executing query without parameters", query=query[:100])
                cursor.execute(query)
                
            connection.commit()
            logger.log_info("Query executed successfully")
            
        except Exception as e:
            logger.log_error(f"Failed to execute query: {str(e)}", query=query[:100], params=params)
            raise
        finally:
            if cursor:
                cursor.close()
        
    async def fetch_one(self, query: str, params: Optional[Union[Dict, List]] = None) -> Optional[Dict[str, Any]]:
        """Execute a SQL query and return the first result as a dictionary."""
        cursor = None
        try:
            connection = await self._get_connection()
            cursor = connection.cursor(snowflake.connector.DictCursor)
            
            if params:
                # Debug logging to help identify parameter binding issues
                logger.log_info("Executing query with parameters", query=query[:100], params=params)
                cursor.execute(query, params)
            else:
                logger.log_info("Executing query without parameters", query=query[:100])
                cursor.execute(query)
            
            result = cursor.fetchone()
            logger.log_info("Query executed successfully", has_result=bool(result))
            return result
            
        except Exception as e:
            logger.log_error(f"Failed to fetch one result: {str(e)}", query=query[:100], params=params)
            raise
        finally:
            if cursor:
                cursor.close()

    async def fetch_all(self, query: str, params: Optional[Union[List, Dict]] = None) -> List[Dict[str, Any]]:
        """Execute a SQL query and return all results as a list of dictionaries."""
        cursor = None
        try:
            connection = await self._get_connection()
            cursor = connection.cursor(snowflake.connector.DictCursor)
            
            if params:
                cursor.execute(query, params)
            else:
                cursor.execute(query)
            
            results = cursor.fetchall()
            logger.log_info(f"Query executed successfully", row_count=len(results))
            return results
            
        except Exception as e:
            logger.log_error(f"Failed to fetch all results: {str(e)}")
            raise
        finally:
            if cursor:
                cursor.close()

    async def insert_records(self, table: str, records: List[Dict[str, Any]], *, chunk_size: int = 200) -> int:
        """Bulk insert dictionaries into a Snowflake table."""
        if not records:
            logger.log_info("No records provided for insert", table=table)
            return 0
        
        cursor = None
        try:
            connection = await self._get_connection()
            cursor = connection.cursor()
            
            # Get column names from first record
            columns = list(records[0].keys())
            column_str = ', '.join(columns)
            placeholder_str = ', '.join(['%s'] * len(columns))
            
            insert_query = f"INSERT INTO {table} ({column_str}) VALUES ({placeholder_str})"
            
            total_inserted = 0
            
            # Process in chunks
            for i in range(0, len(records), chunk_size):
                chunk = records[i:i + chunk_size]
                values = [tuple(record[col] for col in columns) for record in chunk]
                
                cursor.executemany(insert_query, values)
                total_inserted += len(chunk)
                
            connection.commit()
            logger.log_info("Records inserted successfully", table=table, count=total_inserted)
            return total_inserted
            
        except Exception as e:
            logger.log_error(f"Failed to insert records into {table}: {str(e)}")
            raise
        finally:
            if cursor:
                cursor.close()

    def create_engine(self):
        """Create SQLAlchemy engine for Snowflake connection."""
        try:
            from sqlalchemy import create_engine
            
            connection_string = (
                f"snowflake://{self.user}:{self.password}@{self.account}/"
                f"{self.database}/{self.schema}?warehouse={self.warehouse}"
            )
            
            if self.role:
                connection_string += f"&role={self.role}"
            
            self._engine = create_engine(connection_string)
            logger.log_info("SQLAlchemy engine created successfully")
            return self._engine
            
        except Exception as e:
            logger.log_error(f"Failed to create SQLAlchemy engine: {str(e)}")
            raise

    async def get_overdue_accounts(self, limit: int = None) -> List[Dict[str, Any]]:
        """Fetch overdue accounts from Snowflake TERMINATION_ACCOUNTS table."""
        try:
            query = """
            SELECT 
                CONTRACT_NO,
                CUSTOMER_NO,
                INSTALLMENTS_IN_ARREARS,
                TOTAL_BALANCE_DUE,
                DAYS_IN_ARREARS,
                LAST_COMMUNICATION_DATE,
                NEXT_COMMUNICATION_DUE,
                TERMINATION_STAGE,
                STAGE_PROGRESSION
            FROM PLANET42_LIVE_DB.RECOVERIES.TERMINATION_ACCOUNTS
            WHERE DAYS_IN_ARREARS > 0
            ORDER BY DAYS_IN_ARREARS DESC, TOTAL_BALANCE_DUE DESC
            """
            
            if limit:
                query += f" LIMIT {limit}"
            
            results = await self.fetch_all(query)
            logger.log_info(f"Retrieved overdue accounts", count=len(results))
            return results
            
        except Exception as e:
            logger.log_error(f"Failed to get overdue accounts: {str(e)}")
            raise

    async def close(self):
        """Close the Snowflake connection."""
        try:
            if self._connection:
                self._connection.close()
                self._connection = None
                logger.log_info("Snowflake connection closed")
        except Exception as e:
            logger.log_warning(f"Error closing Snowflake connection: {str(e)}")