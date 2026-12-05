# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Input validation for agent tools."""

import re
import logging
from datetime import datetime
from typing import Optional

logger = logging.getLogger(__name__)


class ValidationError(Exception):
    """Exception raised when input validation fails."""
    pass


class InputValidator:
    """Validates inputs for agent tools.
    
    Ensures all user inputs are properly validated before being passed
    to AWS APIs or used in queries.
    """
    
    # AWS service codes pattern (lowercase alphanumeric and hyphens)
    SERVICE_CODE_PATTERN = re.compile(r'^[a-z0-9\-]{2,50}$')
    
    # AWS account ID pattern (12 digits)
    ACCOUNT_ID_PATTERN = re.compile(r'^\d{12}$')
    
    # AWS region pattern (e.g., us-east-1, eu-west-2)
    REGION_PATTERN = re.compile(r'^[a-z]{2}-[a-z]+-\d{1}$')
    
    # Quota code pattern (e.g., L-1216C47A)
    QUOTA_CODE_PATTERN = re.compile(r'^L-[A-Z0-9]{8}$')
    
    # Status values
    VALID_STATUSES = {'OK', 'WARN', 'ERROR'}
    
    # Known AWS service codes (subset for validation)
    KNOWN_SERVICE_CODES = {
        'ec2', 'lambda', 's3', 'dynamodb', 'rds', 'vpc', 'elasticloadbalancing',
        'cloudformation', 'iam', 'cloudwatch', 'sns', 'sqs', 'kinesis',
        'elasticache', 'redshift', 'ecs', 'eks', 'fargate', 'route53',
        'cloudfront', 'apigateway', 'cognito-idp', 'ses', 'autoscaling'
    }
    
    @classmethod
    def validate_service_code(cls, service_code: Optional[str], required: bool = False) -> Optional[str]:
        """Validate AWS service code.
        
        Args:
            service_code: Service code to validate
            required: Whether the field is required
        
        Returns:
            Validated service code (lowercase)
        
        Raises:
            ValidationError: If validation fails
        """
        if service_code is None:
            if required:
                raise ValidationError("Service code is required")
            return None
        
        # Convert to lowercase
        service_code = service_code.lower().strip()
        
        # Check pattern
        if not cls.SERVICE_CODE_PATTERN.match(service_code):
            raise ValidationError(
                f"Invalid service code format: '{service_code}'. "
                "Service codes must be 2-50 characters, lowercase alphanumeric with hyphens."
            )
        
        # Warn if unknown service code (but don't fail)
        if service_code not in cls.KNOWN_SERVICE_CODES:
            logger.warning(f"Unknown service code: '{service_code}'")
        
        return service_code
    
    @classmethod
    def validate_account_id(cls, account_id: Optional[str], required: bool = False) -> Optional[str]:
        """Validate AWS account ID.
        
        Args:
            account_id: Account ID to validate
            required: Whether the field is required
        
        Returns:
            Validated account ID
        
        Raises:
            ValidationError: If validation fails
        """
        if account_id is None:
            if required:
                raise ValidationError("Account ID is required")
            return None
        
        account_id = account_id.strip()
        
        if not cls.ACCOUNT_ID_PATTERN.match(account_id):
            raise ValidationError(
                f"Invalid account ID format: '{account_id}'. "
                "Account IDs must be exactly 12 digits."
            )
        
        return account_id
    
    @classmethod
    def validate_region(cls, region: Optional[str], required: bool = False) -> Optional[str]:
        """Validate AWS region.
        
        Args:
            region: Region to validate
            required: Whether the field is required
        
        Returns:
            Validated region
        
        Raises:
            ValidationError: If validation fails
        """
        if region is None:
            if required:
                raise ValidationError("Region is required")
            return None
        
        region = region.lower().strip()
        
        if not cls.REGION_PATTERN.match(region):
            raise ValidationError(
                f"Invalid region format: '{region}'. "
                "Regions must follow pattern like 'us-east-1' or 'eu-west-2'."
            )
        
        return region
    
    @classmethod
    def validate_quota_code(cls, quota_code: Optional[str], required: bool = False) -> Optional[str]:
        """Validate quota code.
        
        Args:
            quota_code: Quota code to validate
            required: Whether the field is required
        
        Returns:
            Validated quota code
        
        Raises:
            ValidationError: If validation fails
        """
        if quota_code is None:
            if required:
                raise ValidationError("Quota code is required")
            return None
        
        quota_code = quota_code.upper().strip()
        
        if not cls.QUOTA_CODE_PATTERN.match(quota_code):
            raise ValidationError(
                f"Invalid quota code format: '{quota_code}'. "
                "Quota codes must follow pattern 'L-XXXXXXXX' (8 alphanumeric characters)."
            )
        
        return quota_code
    
    @classmethod
    def validate_status(cls, status: Optional[str], required: bool = False) -> Optional[str]:
        """Validate status value.
        
        Args:
            status: Status to validate
            required: Whether the field is required
        
        Returns:
            Validated status
        
        Raises:
            ValidationError: If validation fails
        """
        if status is None:
            if required:
                raise ValidationError("Status is required")
            return None
        
        status = status.upper().strip()
        
        if status not in cls.VALID_STATUSES:
            raise ValidationError(
                f"Invalid status: '{status}'. "
                f"Valid statuses are: {', '.join(cls.VALID_STATUSES)}"
            )
        
        return status
    
    @classmethod
    def validate_positive_number(
        cls,
        value: Optional[float],
        field_name: str,
        required: bool = False,
        min_value: float = 0.0,
        max_value: Optional[float] = None
    ) -> Optional[float]:
        """Validate positive number.
        
        Args:
            value: Value to validate
            field_name: Name of the field for error messages
            required: Whether the field is required
            min_value: Minimum allowed value
            max_value: Maximum allowed value (optional)
        
        Returns:
            Validated value
        
        Raises:
            ValidationError: If validation fails
        """
        if value is None:
            if required:
                raise ValidationError(f"{field_name} is required")
            return None
        
        try:
            value = float(value)
        except (ValueError, TypeError):
            raise ValidationError(f"{field_name} must be a number")
        
        if value < min_value:
            raise ValidationError(f"{field_name} must be at least {min_value}")
        
        if max_value is not None and value > max_value:
            raise ValidationError(f"{field_name} must be at most {max_value}")
        
        return value
    
    @classmethod
    def validate_days(cls, days: Optional[int], required: bool = False) -> Optional[int]:
        """Validate days parameter.
        
        Args:
            days: Number of days to validate
            required: Whether the field is required
        
        Returns:
            Validated days
        
        Raises:
            ValidationError: If validation fails
        """
        if days is None:
            if required:
                raise ValidationError("Days is required")
            return None
        
        try:
            days = int(days)
        except (ValueError, TypeError):
            raise ValidationError("Days must be an integer")
        
        if days < 1:
            raise ValidationError("Days must be at least 1")
        
        if days > 365:
            raise ValidationError("Days cannot exceed 365")
        
        return days
    
    @classmethod
    def validate_iso_datetime(cls, datetime_str: Optional[str], required: bool = False) -> Optional[str]:
        """Validate ISO 8601 datetime string.
        
        Args:
            datetime_str: Datetime string to validate
            required: Whether the field is required
        
        Returns:
            Validated datetime string
        
        Raises:
            ValidationError: If validation fails
        """
        if datetime_str is None:
            if required:
                raise ValidationError("Datetime is required")
            return None
        
        datetime_str = datetime_str.strip()
        
        try:
            # Try parsing as ISO 8601
            datetime.fromisoformat(datetime_str.replace('Z', '+00:00'))
        except ValueError:
            raise ValidationError(
                f"Invalid datetime format: '{datetime_str}'. "
                "Must be ISO 8601 format (e.g., '2024-01-15T10:30:00Z')"
            )
        
        return datetime_str
    
    @classmethod
    def validate_limit(cls, limit: Optional[int], required: bool = False) -> Optional[int]:
        """Validate result limit parameter.
        
        Args:
            limit: Limit to validate
            required: Whether the field is required
        
        Returns:
            Validated limit
        
        Raises:
            ValidationError: If validation fails
        """
        if limit is None:
            if required:
                raise ValidationError("Limit is required")
            return None
        
        try:
            limit = int(limit)
        except (ValueError, TypeError):
            raise ValidationError("Limit must be an integer")
        
        if limit < 1:
            raise ValidationError("Limit must be at least 1")
        
        if limit > 1000:
            raise ValidationError("Limit cannot exceed 1000")
        
        return limit
    
    @classmethod
    def validate_reason(cls, reason: Optional[str], required: bool = False) -> Optional[str]:
        """Validate reason/justification text.
        
        Args:
            reason: Reason text to validate
            required: Whether the field is required
        
        Returns:
            Validated reason
        
        Raises:
            ValidationError: If validation fails
        """
        if reason is None:
            if required:
                raise ValidationError("Reason is required")
            return None
        
        reason = reason.strip()
        
        if len(reason) < 10:
            raise ValidationError("Reason must be at least 10 characters")
        
        if len(reason) > 1000:
            raise ValidationError("Reason cannot exceed 1000 characters")
        
        return reason
