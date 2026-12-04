# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for error handler."""

import pytest
from unittest.mock import Mock, AsyncMock

from src.errors.handler import (
    ErrorHandler, ErrorCategory, AgentOperationError
)


# Custom exception classes for testing
class ProvisionedThroughputExceededException(Exception):
    pass

class ResourceNotFoundException(Exception):
    pass

class AccessDeniedException(Exception):
    pass

class ModelTimeoutException(Exception):
    pass

class ThrottlingException(Exception):
    pass


class TestErrorClassification:
    """Test error classification."""
    
    @pytest.fixture
    def handler(self):
        return ErrorHandler()
    
    def test_classify_transient_error(self, handler):
        """Test classification of transient errors."""
        exception = ProvisionedThroughputExceededException("Throughput exceeded")
        
        error = handler.classify_error(exception)
        
        assert error.category == ErrorCategory.TRANSIENT
        assert error.retryable is True
        assert "brief delay" in error.user_message.lower()
    
    def test_classify_not_found_error(self, handler):
        """Test classification of not found errors."""
        exception = ResourceNotFoundException("Resource not found")
        
        error = handler.classify_error(exception)
        
        assert error.category == ErrorCategory.NOT_FOUND
        assert error.retryable is False
        assert "couldn't find" in error.user_message.lower()
    
    def test_classify_permission_error(self, handler):
        """Test classification of permission errors."""
        exception = AccessDeniedException("Access denied")
        
        error = handler.classify_error(exception)
        
        assert error.category == ErrorCategory.PERMISSION
        assert error.retryable is False
        assert "access" in error.user_message.lower()
    
    def test_classify_validation_error(self, handler):
        """Test classification of validation errors."""
        exception = ValueError("Invalid parameter")
        
        error = handler.classify_error(exception)
        
        assert error.category == ErrorCategory.VALIDATION
        assert error.retryable is False
        assert "didn't understand" in error.user_message.lower()
    
    def test_classify_model_error(self, handler):
        """Test classification of model errors."""
        exception = ModelTimeoutException("Model timeout")
        
        error = handler.classify_error(exception)
        
        assert error.category == ErrorCategory.MODEL
        assert error.retryable is True
        assert "trouble processing" in error.user_message.lower()
    
    def test_classify_unknown_error(self, handler):
        """Test classification of unknown errors."""
        exception = Exception("Something weird happened")
        
        error = handler.classify_error(exception)
        
        assert error.category == ErrorCategory.UNKNOWN
        assert error.retryable is False
        assert "unexpected" in error.user_message.lower()


class TestRetryLogic:
    """Test retry logic."""
    
    @pytest.fixture
    def handler(self):
        return ErrorHandler()
    
    @pytest.mark.asyncio
    async def test_execute_with_retry_success_first_attempt(self, handler):
        """Test successful operation on first attempt."""
        operation = AsyncMock(return_value="success")
        
        result = await handler.execute_with_retry(operation)
        
        assert result == "success"
        assert operation.call_count == 1
    
    @pytest.mark.asyncio
    async def test_execute_with_retry_success_after_retries(self, handler):
        """Test successful operation after retries."""
        call_count = 0
        
        async def operation_with_retries():
            nonlocal call_count
            call_count += 1
            if call_count <= 2:
                raise ThrottlingException("Throttled")
            return "success"
        
        result = await handler.execute_with_retry(operation_with_retries, max_retries=3)
        
        assert result == "success"
        assert call_count == 3
    
    @pytest.mark.asyncio
    async def test_execute_with_retry_non_retryable_error(self, handler):
        """Test non-retryable error fails immediately."""
        async def raise_not_found():
            raise ResourceNotFoundException("Not found")
        
        with pytest.raises(AgentOperationError) as exc_info:
            await handler.execute_with_retry(raise_not_found, max_retries=3)
        
        assert exc_info.value.agent_error.category == ErrorCategory.NOT_FOUND
    
    @pytest.mark.asyncio
    async def test_execute_with_retry_exhausted(self, handler):
        """Test all retries exhausted."""
        async def raise_throttle():
            raise ThrottlingException("Throttled")
        
        with pytest.raises(AgentOperationError) as exc_info:
            await handler.execute_with_retry(raise_throttle, max_retries=3)
        
        assert exc_info.value.agent_error.category == ErrorCategory.TRANSIENT
    
    def test_execute_with_retry_sync_success(self, handler):
        """Test synchronous retry with success."""
        operation = Mock(return_value="success")
        
        result = handler.execute_with_retry_sync(operation)
        
        assert result == "success"
        assert operation.call_count == 1
    
    def test_execute_with_retry_sync_failure(self, handler):
        """Test synchronous retry with failure."""
        def raise_error():
            raise ResourceNotFoundException("Not found")
        
        operation = Mock(side_effect=raise_error)
        
        with pytest.raises(AgentOperationError):
            handler.execute_with_retry_sync(operation, max_retries=2)
        
        assert operation.call_count == 1  # Non-retryable


class TestUserFriendlyMessages:
    """Test user-friendly error messages."""
    
    @pytest.fixture
    def handler(self):
        return ErrorHandler()
    
    def test_get_user_friendly_message_transient(self, handler):
        """Test user-friendly message for transient error."""
        exc = ThrottlingException("Throttled")
        
        message = handler.get_user_friendly_message(exc)
        
        assert "brief delay" in message.lower()
        assert "try again" in message.lower()
    
    def test_get_user_friendly_message_not_found(self, handler):
        """Test user-friendly message for not found error."""
        exc = ResourceNotFoundException("Not found")
        
        message = handler.get_user_friendly_message(exc)
        
        assert "couldn't find" in message.lower()
    
    def test_get_user_friendly_message_validation(self, handler):
        """Test user-friendly message for validation error."""
        exc = ValueError("Invalid input")
        
        message = handler.get_user_friendly_message(exc)
        
        assert "didn't understand" in message.lower()
        assert "rephrase" in message.lower()


class TestThrottlingAndRateLimitClassification:
    """Regressions: bare 'rate'/'limit' substrings classified ordinary errors as rate limiting."""

    def test_model_throttling_is_rate_limit_and_not_retryable(self):
        error = ErrorHandler().classify_error(type('ModelThrottledException', (Exception,), {})('slow down'))

        assert error.category is ErrorCategory.RATE_LIMIT
        assert error.retryable is False

    @pytest.mark.parametrize('message', [
        'could not generate the report', 'accurate to the nearest unit', 'the limit for EC2 instances is 100',
    ])
    def test_ordinary_messages_are_not_rate_limits(self, message):
        assert ErrorHandler().classify_error(Exception(message)).category is ErrorCategory.UNKNOWN

    @pytest.mark.parametrize('message', ['Rate exceeded', 'too many requests', 'request was throttled', 'rate limit hit'])
    def test_real_rate_limit_phrases_are_detected(self, message):
        error = ErrorHandler().classify_error(Exception(message))

        assert error.category is ErrorCategory.RATE_LIMIT and error.retryable


class TestRetryGate:
    def test_may_retry_false_stops_retries_without_sleeping(self, monkeypatch):
        handler = ErrorHandler()
        sleeps = []
        monkeypatch.setattr('time.sleep', sleeps.append)
        calls = []

        def operation():
            calls.append(1)
            raise Exception('bedrock down')

        with pytest.raises(AgentOperationError):
            handler.execute_with_retry_sync(operation, max_retries=3, may_retry=lambda: False)
        assert len(calls) == 1 and sleeps == []
