# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for circuit breaker."""

from datetime import datetime, timedelta
from unittest.mock import patch

from src.errors.circuit_breaker import CircuitBreaker, CircuitState


class TestCircuitBreakerStates:
    """Test circuit breaker state transitions."""
    
    def test_initial_state_closed(self):
        """Test circuit breaker starts in CLOSED state."""
        cb = CircuitBreaker(failure_threshold=3)
        
        assert cb.get_state() == CircuitState.CLOSED
        assert cb.can_execute() is True
    
    def test_transition_to_open_after_threshold(self):
        """Test transition to OPEN after failure threshold."""
        cb = CircuitBreaker(failure_threshold=3)
        
        # Record failures
        cb.record_failure()
        assert cb.get_state() == CircuitState.CLOSED
        
        cb.record_failure()
        assert cb.get_state() == CircuitState.CLOSED
        
        cb.record_failure()
        assert cb.get_state() == CircuitState.OPEN
        assert cb.can_execute() is False
    
    def test_transition_to_half_open_after_timeout(self):
        """Test transition to HALF_OPEN after recovery timeout."""
        cb = CircuitBreaker(failure_threshold=2, recovery_timeout=1)
        
        # Open the circuit
        cb.record_failure()
        cb.record_failure()
        assert cb.get_state() == CircuitState.OPEN
        
        # Mock time passage
        with patch('src.errors.circuit_breaker.datetime') as mock_datetime:
            # Set current time to after recovery timeout
            mock_datetime.now.return_value = datetime.now() + timedelta(seconds=2)
            
            # Should transition to HALF_OPEN
            assert cb.can_execute() is True
            assert cb.get_state() == CircuitState.HALF_OPEN
    
    def test_transition_to_closed_from_half_open(self):
        """Test transition to CLOSED from HALF_OPEN after successful requests."""
        cb = CircuitBreaker(failure_threshold=2, recovery_timeout=1, half_open_requests=3)
        
        # Open the circuit
        cb.record_failure()
        cb.record_failure()
        
        # Transition to HALF_OPEN
        with patch('src.errors.circuit_breaker.datetime') as mock_datetime:
            mock_datetime.now.return_value = datetime.now() + timedelta(seconds=2)
            cb.can_execute()
        
        assert cb.get_state() == CircuitState.HALF_OPEN
        
        # Record successful requests
        cb.record_success()
        assert cb.get_state() == CircuitState.HALF_OPEN
        
        cb.record_success()
        assert cb.get_state() == CircuitState.HALF_OPEN
        
        cb.record_success()
        assert cb.get_state() == CircuitState.CLOSED
    
    def test_reopen_from_half_open_on_failure(self):
        """Test circuit reopens from HALF_OPEN on failure."""
        cb = CircuitBreaker(failure_threshold=2, recovery_timeout=1)
        
        # Open the circuit
        cb.record_failure()
        cb.record_failure()
        
        # Transition to HALF_OPEN
        with patch('src.errors.circuit_breaker.datetime') as mock_datetime:
            mock_datetime.now.return_value = datetime.now() + timedelta(seconds=2)
            cb.can_execute()
        
        assert cb.get_state() == CircuitState.HALF_OPEN
        
        # Failure during recovery
        cb.record_failure()
        assert cb.get_state() == CircuitState.OPEN


class TestCircuitBreakerExecution:
    """Test circuit breaker execution control."""
    
    def test_can_execute_when_closed(self):
        """Test requests allowed when circuit is CLOSED."""
        cb = CircuitBreaker()
        
        assert cb.can_execute() is True
    
    def test_cannot_execute_when_open(self):
        """Test requests blocked when circuit is OPEN."""
        cb = CircuitBreaker(failure_threshold=1)
        
        cb.record_failure()
        assert cb.get_state() == CircuitState.OPEN
        assert cb.can_execute() is False
    
    def test_can_execute_when_half_open(self):
        """Test limited requests allowed when circuit is HALF_OPEN."""
        cb = CircuitBreaker(failure_threshold=1, recovery_timeout=1)
        
        # Open the circuit
        cb.record_failure()
        
        # Transition to HALF_OPEN
        with patch('src.errors.circuit_breaker.datetime') as mock_datetime:
            mock_datetime.now.return_value = datetime.now() + timedelta(seconds=2)
            assert cb.can_execute() is True
            assert cb.get_state() == CircuitState.HALF_OPEN


class TestCircuitBreakerReset:
    """Test circuit breaker reset functionality."""
    
    def test_manual_reset(self):
        """Test manual reset of circuit breaker."""
        cb = CircuitBreaker(failure_threshold=2)
        
        # Open the circuit
        cb.record_failure()
        cb.record_failure()
        assert cb.get_state() == CircuitState.OPEN
        
        # Manual reset
        cb.reset()
        assert cb.get_state() == CircuitState.CLOSED
        assert cb.failure_count == 0
        assert cb.can_execute() is True
    
    def test_reset_clears_failure_count(self):
        """Test reset clears failure count."""
        cb = CircuitBreaker(failure_threshold=3)
        
        cb.record_failure()
        cb.record_failure()
        assert cb.failure_count == 2
        
        cb.reset()
        assert cb.failure_count == 0


class TestCircuitBreakerStats:
    """Test circuit breaker statistics."""
    
    def test_get_stats_closed(self):
        """Test statistics when circuit is CLOSED."""
        cb = CircuitBreaker(name="test-circuit")
        
        stats = cb.get_stats()
        
        assert stats['name'] == "test-circuit"
        assert stats['state'] == 'closed'
        assert stats['failure_count'] == 0
        assert stats['last_failure_time'] is None
    
    def test_get_stats_open(self):
        """Test statistics when circuit is OPEN."""
        cb = CircuitBreaker(name="test-circuit", failure_threshold=2)
        
        cb.record_failure()
        cb.record_failure()
        
        stats = cb.get_stats()
        
        assert stats['name'] == "test-circuit"
        assert stats['state'] == 'open'
        assert stats['failure_count'] == 2
        assert stats['last_failure_time'] is not None
    
    def test_get_stats_half_open(self):
        """Test statistics when circuit is HALF_OPEN."""
        cb = CircuitBreaker(name="test-circuit", failure_threshold=1, recovery_timeout=1)
        
        # Open the circuit
        cb.record_failure()
        
        # Transition to HALF_OPEN
        with patch('src.errors.circuit_breaker.datetime') as mock_datetime:
            mock_datetime.now.return_value = datetime.now() + timedelta(seconds=2)
            cb.can_execute()
        
        stats = cb.get_stats()
        
        assert stats['state'] == 'half_open'
        assert stats['half_open_successes'] == 0


class TestCircuitBreakerSuccessRecovery:
    """Test success recording and recovery."""
    
    def test_success_resets_failure_count_when_closed(self):
        """Test success resets failure count in CLOSED state."""
        cb = CircuitBreaker(failure_threshold=3)
        
        cb.record_failure()
        cb.record_failure()
        assert cb.failure_count == 2
        
        cb.record_success()
        assert cb.failure_count == 0
    
    def test_success_increments_half_open_counter(self):
        """Test success increments counter in HALF_OPEN state."""
        cb = CircuitBreaker(failure_threshold=1, recovery_timeout=1, half_open_requests=2)
        
        # Open the circuit
        cb.record_failure()
        
        # Transition to HALF_OPEN
        with patch('src.errors.circuit_breaker.datetime') as mock_datetime:
            mock_datetime.now.return_value = datetime.now() + timedelta(seconds=2)
            cb.can_execute()
        
        cb.record_success()
        assert cb.half_open_successes == 1
        
        cb.record_success()
        assert cb.get_state() == CircuitState.CLOSED
