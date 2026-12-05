# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Centralized error handling for the Multi-Account Quota Agent."""

import asyncio
import logging
import re
import time
from enum import Enum
from dataclasses import dataclass
from typing import Optional, Callable, Any

from errors.bedrock import GENERIC_MESSAGE, classify_model_error

logger = logging.getLogger(__name__)

# Whole phrases only: a bare 'rate' or 'limit' matches 'generate', 'accurate' and every quota error.
_RATE_LIMIT_PATTERN = re.compile(r'rate[ _-]?limit|rate exceeded|too many requests|throttl', re.IGNORECASE)


class ErrorCategory(Enum):
    """Categories of errors that can occur in the agent."""
    TRANSIENT = "transient"
    NOT_FOUND = "not_found"
    PERMISSION = "permission"
    VALIDATION = "validation"
    MODEL = "model"
    MODEL_CONFIG = "model_config"
    RATE_LIMIT = "rate_limit"
    UNKNOWN = "unknown"


@dataclass
class AgentError:
    """Structured error for agent operations."""
    category: ErrorCategory
    message: str
    user_message: str
    retryable: bool
    details: Optional[dict] = None


class AgentOperationError(Exception):
    """Exception raised when an agent operation fails after retries."""
    
    def __init__(self, agent_error: AgentError):
        self.agent_error = agent_error
        super().__init__(agent_error.message)


class ErrorHandler:
    """Centralized error handling for the agent.
    
    Provides error classification, retry logic, and user-friendly error messages.
    """
    
    RETRY_DELAYS = [1, 2, 4]  # Exponential backoff in seconds
    
    USER_MESSAGES = {
        ErrorCategory.TRANSIENT: "I'm experiencing a brief delay. Let me try again...",
        ErrorCategory.NOT_FOUND: "I couldn't find that resource. Could you check the name?",
        ErrorCategory.PERMISSION: "I don't have access to that resource.",
        ErrorCategory.VALIDATION: "I didn't understand that input. Could you rephrase?",
        ErrorCategory.MODEL: "I'm having trouble processing that. Please try again.",
        ErrorCategory.MODEL_CONFIG: GENERIC_MESSAGE,
        ErrorCategory.RATE_LIMIT: "I'm handling many requests. Yours is queued.",
        ErrorCategory.UNKNOWN: "Something unexpected happened. Please try again."
    }
    
    def classify_error(self, exception: Exception) -> AgentError:
        """Classify exception into error category.
        
        Args:
            exception: The exception to classify
        
        Returns:
            AgentError with category, messages, and retry information
        """
        error_name = type(exception).__name__
        error_message = str(exception)

        # A Bedrock failure is decided by the Error.Code of its ClientError, which is the same class whatever went wrong,
        # so the class-name branches below only see the exceptions that are not Bedrock failures.
        problem = classify_model_error(exception)
        if problem is not None:
            category = ErrorCategory(problem.category)
            return AgentError(
                category=category,
                message=error_message,
                user_message=self.USER_MESSAGES[category],
                retryable=problem.transient,
                details={'error_type': error_name, 'reason': problem.reason,
                         'bedrock_error_code': problem.error_code, 'http_status': problem.http_status}
            )

        # Bedrock throttling: Strands has already backed off and retried inside the model call, so
        # retrying again here would only push the request past the API Gateway timeout.
        if error_name == 'ModelThrottledException':
            return AgentError(
                category=ErrorCategory.RATE_LIMIT,
                message=error_message,
                user_message=self.USER_MESSAGES[ErrorCategory.RATE_LIMIT],
                retryable=False,
                details={'error_type': error_name}
            )

        # Transient AWS errors (retryable)
        elif error_name in [
            'ProvisionedThroughputExceededException',
            'ThrottlingException',
            'RequestLimitExceeded',
            'TooManyRequestsException'
        ]:
            return AgentError(
                category=ErrorCategory.TRANSIENT,
                message=error_message,
                user_message=self.USER_MESSAGES[ErrorCategory.TRANSIENT],
                retryable=True,
                details={'error_type': error_name}
            )
        
        # Resource not found errors
        elif error_name in [
            'ResourceNotFoundException',
            'ServiceNotFoundException',
            'NoSuchEntityException',
            'QuotaNotFoundException'
        ]:
            return AgentError(
                category=ErrorCategory.NOT_FOUND,
                message=error_message,
                user_message=self.USER_MESSAGES[ErrorCategory.NOT_FOUND],
                retryable=False,
                details={'error_type': error_name}
            )
        
        # Permission errors
        elif error_name in [
            'AccessDeniedException',
            'UnauthorizedException',
            'ForbiddenException',
            'InsufficientPermissionsException'
        ]:
            return AgentError(
                category=ErrorCategory.PERMISSION,
                message=error_message,
                user_message=self.USER_MESSAGES[ErrorCategory.PERMISSION],
                retryable=False,
                details={'error_type': error_name}
            )
        
        # Validation errors
        elif error_name in [
            'ValidationException',
            'InvalidParameterException',
            'InvalidRequestException',
            'ValueError',
            'TypeError'
        ]:
            return AgentError(
                category=ErrorCategory.VALIDATION,
                message=error_message,
                user_message=self.USER_MESSAGES[ErrorCategory.VALIDATION],
                retryable=False,
                details={'error_type': error_name}
            )
        
        # Model/Bedrock errors (retryable)
        elif error_name in [
            'ModelTimeoutException',
            'ModelNotReadyException',
            'ModelErrorException',
            'ThrottlingException'
        ] or 'bedrock' in error_message.lower():
            return AgentError(
                category=ErrorCategory.MODEL,
                message=error_message,
                user_message=self.USER_MESSAGES[ErrorCategory.MODEL],
                retryable=True,
                details={'error_type': error_name}
            )
        
        # Rate limiting
        elif _RATE_LIMIT_PATTERN.search(error_message):
            return AgentError(
                category=ErrorCategory.RATE_LIMIT,
                message=error_message,
                user_message=self.USER_MESSAGES[ErrorCategory.RATE_LIMIT],
                retryable=True,
                details={'error_type': error_name}
            )
        
        # Unknown errors
        else:
            logger.error(f"Unclassified error: {error_name} - {error_message}")
            return AgentError(
                category=ErrorCategory.UNKNOWN,
                message=error_message,
                user_message=self.USER_MESSAGES[ErrorCategory.UNKNOWN],
                retryable=False,
                details={'error_type': error_name}
            )
    
    async def execute_with_retry(
        self,
        operation: Callable[[], Any],
        max_retries: int = 3,
        operation_name: str = "operation"
    ) -> Any:
        """Execute operation with retry logic.
        
        Args:
            operation: Async callable to execute
            max_retries: Maximum number of retry attempts
            operation_name: Name of operation for logging
        
        Returns:
            Result of the operation
        
        Raises:
            AgentOperationError: If operation fails after all retries
        """
        last_error = None
        
        for attempt in range(max_retries):
            try:
                logger.info(f"Executing {operation_name} (attempt {attempt + 1}/{max_retries})")
                result = await operation()
                
                if attempt > 0:
                    logger.info(f"{operation_name} succeeded after {attempt + 1} attempts")
                
                return result
                
            except Exception as e:
                error = self.classify_error(e)
                last_error = error
                
                logger.warning(
                    f"{operation_name} failed (attempt {attempt + 1}/{max_retries}): "
                    f"{error.category.value} - {error.message}"
                )
                
                # Don't retry if not retryable or last attempt
                if not error.retryable or attempt == max_retries - 1:
                    logger.error(f"{operation_name} failed permanently: {error.message}")
                    break
                
                # Wait before retry with exponential backoff
                delay = self.RETRY_DELAYS[min(attempt, len(self.RETRY_DELAYS) - 1)]
                logger.info(f"Retrying {operation_name} in {delay} seconds...")
                await asyncio.sleep(delay)
        
        # All retries exhausted
        raise AgentOperationError(last_error)
    
    def execute_with_retry_sync(
        self,
        operation: Callable[[], Any],
        max_retries: int = 3,
        operation_name: str = "operation",
        may_retry: Optional[Callable[[], bool]] = None
    ) -> Any:
        """Synchronous version of execute_with_retry.
        
        Args:
            operation: Callable to execute
            max_retries: Maximum number of retry attempts
            operation_name: Name of operation for logging
            may_retry: Optional gate asked before each retry; a False answer ends the retries at once
                (used by callers with a wall-clock deadline, so a retry never replays a long turn)
        
        Returns:
            Result of the operation
        
        Raises:
            AgentOperationError: If operation fails after all retries
        """
        last_error = None
        
        for attempt in range(max_retries):
            try:
                logger.info(f"Executing {operation_name} (attempt {attempt + 1}/{max_retries})")
                result = operation()
                
                if attempt > 0:
                    logger.info(f"{operation_name} succeeded after {attempt + 1} attempts")
                
                return result
                
            except Exception as e:
                error = self.classify_error(e)
                last_error = error
                
                logger.warning(
                    f"{operation_name} failed (attempt {attempt + 1}/{max_retries}): "
                    f"{error.category.value} - {error.message}"
                )
                
                # Don't retry if not retryable or last attempt
                if not error.retryable or attempt == max_retries - 1:
                    logger.error(f"{operation_name} failed permanently: {error.message}")
                    break
                if may_retry is not None and not may_retry():
                    logger.error(f"{operation_name} not retried: out of time budget")
                    break
                
                # Wait before retry with exponential backoff
                delay = self.RETRY_DELAYS[min(attempt, len(self.RETRY_DELAYS) - 1)]
                logger.info(f"Retrying {operation_name} in {delay} seconds...")
                time.sleep(delay)
        
        # All retries exhausted
        raise AgentOperationError(last_error)
    
    def get_user_friendly_message(self, exception: Exception) -> str:
        """Get user-friendly error message for an exception.
        
        Args:
            exception: The exception to get message for
        
        Returns:
            User-friendly error message
        """
        error = self.classify_error(exception)
        return error.user_message
