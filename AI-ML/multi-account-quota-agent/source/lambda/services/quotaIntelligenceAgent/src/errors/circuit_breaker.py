# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Circuit breaker pattern for external service calls."""

import logging
from datetime import datetime, timedelta
from enum import Enum
from typing import Optional

logger = logging.getLogger(__name__)


class CircuitState(Enum):
    """States of the circuit breaker."""
    CLOSED = "closed"          # Normal operation
    OPEN = "open"              # Failing, reject requests
    HALF_OPEN = "half_open"    # Testing recovery


class CircuitBreaker:
    """Circuit breaker for external service calls.
    
    Implements the circuit breaker pattern to prevent cascading failures
    when external services are unavailable.
    
    States:
    - CLOSED: Normal operation, all requests allowed
    - OPEN: Service is failing, requests are rejected
    - HALF_OPEN: Testing recovery, limited requests allowed
    """
    
    def __init__(
        self,
        failure_threshold: int = 5,
        recovery_timeout: int = 60,
        half_open_requests: int = 3,
        name: str = "default"
    ):
        """Initialize circuit breaker.
        
        Args:
            failure_threshold: Number of failures before opening circuit
            recovery_timeout: Seconds to wait before attempting recovery
            half_open_requests: Number of successful requests needed to close circuit
            name: Name of the circuit breaker for logging
        """
        self.failure_threshold = failure_threshold
        self.recovery_timeout = timedelta(seconds=recovery_timeout)
        self.half_open_requests = half_open_requests
        self.name = name
        
        self.state = CircuitState.CLOSED
        self.failure_count = 0
        self.last_failure_time: Optional[datetime] = None
        self.half_open_successes = 0
        
        logger.info(
            f"Initialized circuit breaker '{name}' with "
            f"failure_threshold={failure_threshold}, "
            f"recovery_timeout={recovery_timeout}s"
        )
    
    def can_execute(self) -> bool:
        """Check if request should be allowed.
        
        Returns:
            True if request can proceed, False if circuit is open
        """
        if self.state == CircuitState.CLOSED:
            return True
        
        if self.state == CircuitState.OPEN:
            # Check if recovery timeout has elapsed
            if self.last_failure_time and \
               datetime.now() - self.last_failure_time > self.recovery_timeout:
                logger.info(f"Circuit breaker '{self.name}' transitioning to HALF_OPEN")
                self.state = CircuitState.HALF_OPEN
                self.half_open_successes = 0
                return True
            
            logger.warning(f"Circuit breaker '{self.name}' is OPEN, rejecting request")
            return False
        
        # HALF_OPEN: allow limited requests to test recovery
        return True
    
    def record_success(self) -> None:
        """Record successful operation."""
        if self.state == CircuitState.HALF_OPEN:
            self.half_open_successes += 1
            logger.info(
                f"Circuit breaker '{self.name}' recorded success "
                f"({self.half_open_successes}/{self.half_open_requests})"
            )
            
            if self.half_open_successes >= self.half_open_requests:
                logger.info(f"Circuit breaker '{self.name}' transitioning to CLOSED")
                self.state = CircuitState.CLOSED
                self.failure_count = 0
                self.half_open_successes = 0
        
        elif self.state == CircuitState.CLOSED:
            # Reset failure count on success
            if self.failure_count > 0:
                logger.info(f"Circuit breaker '{self.name}' resetting failure count")
                self.failure_count = 0
    
    def record_failure(self) -> None:
        """Record failed operation."""
        self.failure_count += 1
        self.last_failure_time = datetime.now()
        
        logger.warning(
            f"Circuit breaker '{self.name}' recorded failure "
            f"({self.failure_count}/{self.failure_threshold})"
        )
        
        if self.state == CircuitState.HALF_OPEN:
            # Failure during recovery, reopen circuit
            logger.warning(f"Circuit breaker '{self.name}' reopening due to failure during recovery")
            self.state = CircuitState.OPEN
            self.half_open_successes = 0
        
        elif self.failure_count >= self.failure_threshold:
            logger.error(
                f"Circuit breaker '{self.name}' opening due to "
                f"{self.failure_count} consecutive failures"
            )
            self.state = CircuitState.OPEN
    
    def reset(self) -> None:
        """Manually reset the circuit breaker to CLOSED state."""
        logger.info(f"Circuit breaker '{self.name}' manually reset")
        self.state = CircuitState.CLOSED
        self.failure_count = 0
        self.half_open_successes = 0
        self.last_failure_time = None
    
    def get_state(self) -> CircuitState:
        """Get current state of the circuit breaker.
        
        Returns:
            Current CircuitState
        """
        return self.state
    
    def get_stats(self) -> dict:
        """Get circuit breaker statistics.
        
        Returns:
            Dictionary with current statistics
        """
        return {
            'name': self.name,
            'state': self.state.value,
            'failure_count': self.failure_count,
            'last_failure_time': self.last_failure_time.isoformat() if self.last_failure_time else None,
            'half_open_successes': self.half_open_successes if self.state == CircuitState.HALF_OPEN else None
        }
