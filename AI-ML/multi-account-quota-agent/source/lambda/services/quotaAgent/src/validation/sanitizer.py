# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Response sanitization for security."""

import re
import logging
from typing import Any, Dict

logger = logging.getLogger(__name__)


class ResponseSanitizer:
    """Sanitizes responses to remove sensitive data.
    
    Ensures that sensitive information like account IDs, credentials,
    and internal details are not exposed in user-facing responses.
    """
    
    # Pattern for AWS account IDs (12 digits)
    ACCOUNT_ID_PATTERN = re.compile(r'\b\d{12}\b')
    
    # Pattern for AWS access keys (also covers ASIA temporary creds)
    ACCESS_KEY_PATTERN = re.compile(r'\b(?:AKIA|ASIA)[0-9A-Z]{16}\b')

    # Pattern for AWS secret keys: only flag when paired with an explicit context marker
    SECRET_KEY_PATTERN = re.compile(
        r'(?:secret(?:[_-]?access[_-]?key)?|aws[_-]?secret[_-]?access[_-]?key)\s*[=:]\s*["\']?([A-Za-z0-9/+=]{40})',
        re.IGNORECASE
    )

    # Pattern for ARNs: covers aws / aws-cn / aws-us-gov partitions
    ARN_PATTERN = re.compile(r'arn:[a-z0-9\-]+:[a-z0-9\-]+:[a-z0-9\-]*:\d{12}:[a-zA-Z0-9\-_/:.@]+')
    
    # Sensitive field names to mask in JSON
    SENSITIVE_FIELDS = {
        'password', 'secret', 'token', 'key', 'credential',
        'access_key', 'secret_key', 'api_key', 'auth_token'
    }
    
    @classmethod
    def sanitize_text(cls, text: str, mask_account_ids: bool = True) -> str:
        """Sanitize text by removing or masking sensitive data.
        
        Args:
            text: Text to sanitize
            mask_account_ids: Whether to mask account IDs
        
        Returns:
            Sanitized text
        """
        if not text:
            return text
        
        sanitized = text

        # Mask AWS access keys (AKIA, ASIA)
        if cls.ACCESS_KEY_PATTERN.search(sanitized):
            logger.warning("Detected AWS access key in response, masking")
            sanitized = cls.ACCESS_KEY_PATTERN.sub('[ACCESS_KEY_REDACTED]', sanitized)

        # Mask AWS secret keys when context is present
        if cls.SECRET_KEY_PATTERN.search(sanitized):
            logger.warning("Detected AWS secret key context in response, masking")
            sanitized = cls.SECRET_KEY_PATTERN.sub(
                lambda m: m.group(0).replace(m.group(1), '[SECRET_REDACTED]'), sanitized
            )
        
        # Mask account IDs if requested
        if mask_account_ids:
            sanitized = cls.ACCOUNT_ID_PATTERN.sub('[ACCOUNT_ID]', sanitized)
        
        # Mask ARNs (but keep service and resource type visible)
        sanitized = cls._mask_arns(sanitized)
        
        return sanitized
    
    @classmethod
    def _mask_arns(cls, text: str) -> str:
        """Mask account IDs in ARNs while keeping structure visible.
        
        Args:
            text: Text containing ARNs
        
        Returns:
            Text with masked ARNs
        """
        def mask_arn(match):
            arn = match.group(0)
            # Replace account ID in ARN with placeholder
            return cls.ACCOUNT_ID_PATTERN.sub('[ACCOUNT_ID]', arn)
        
        return cls.ARN_PATTERN.sub(mask_arn, text)
    
    @classmethod
    def sanitize_dict(cls, data: Dict[str, Any], mask_account_ids: bool = True) -> Dict[str, Any]:
        """Sanitize dictionary by removing or masking sensitive fields.
        
        Args:
            data: Dictionary to sanitize
            mask_account_ids: Whether to mask account IDs
        
        Returns:
            Sanitized dictionary
        """
        if not isinstance(data, dict):
            return data
        
        sanitized = {}
        
        for key, value in data.items():
            # Check if field name is sensitive
            if any(sensitive in key.lower() for sensitive in cls.SENSITIVE_FIELDS):
                sanitized[key] = '[REDACTED]'
                logger.warning(f"Redacted sensitive field: {key}")
                continue
            
            # Recursively sanitize nested dicts
            if isinstance(value, dict):
                sanitized[key] = cls.sanitize_dict(value, mask_account_ids)
            
            # Sanitize lists
            elif isinstance(value, list):
                sanitized[key] = [
                    cls.sanitize_dict(item, mask_account_ids) if isinstance(item, dict)
                    else cls.sanitize_text(str(item), mask_account_ids) if isinstance(item, str)
                    else item
                    for item in value
                ]
            
            # Sanitize string values
            elif isinstance(value, str):
                sanitized[key] = cls.sanitize_text(value, mask_account_ids)
            
            # Keep other types as-is
            else:
                sanitized[key] = value
        
        return sanitized
    
    @classmethod
    def sanitize_error_message(cls, error_message: str) -> str:
        """Sanitize error message for user display.
        
        Removes technical details and sensitive information from error messages.
        
        Args:
            error_message: Error message to sanitize
        
        Returns:
            Sanitized error message
        """
        # First apply standard text sanitization
        sanitized = cls.sanitize_text(error_message, mask_account_ids=True)
        
        # Remove stack traces
        if 'Traceback' in sanitized or 'File "' in sanitized:
            # Extract just the error message, not the stack trace
            lines = sanitized.split('\n')
            # Get the last line which usually contains the actual error
            sanitized = lines[-1] if lines else sanitized
        
        # Remove internal paths
        sanitized = re.sub(r'/[a-zA-Z0-9_\-/]+\.py', '[internal_path]', sanitized)
        
        # Remove IP addresses
        sanitized = re.sub(
            r'\b(?:\d{1,3}\.){3}\d{1,3}\b',
            '[IP_ADDRESS]',
            sanitized
        )
        
        return sanitized
    
    @classmethod
    def mask_account_id_in_logs(cls, log_message: str) -> str:
        """Mask account IDs in log messages.
        
        Args:
            log_message: Log message to mask
        
        Returns:
            Masked log message
        """
        return cls.ACCOUNT_ID_PATTERN.sub('[ACCOUNT_ID]', log_message)
