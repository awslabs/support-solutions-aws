# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for input validators."""

import pytest

from src.validation.validators import InputValidator, ValidationError


class TestServiceCodeValidation:
    """Test service code validation."""
    
    def test_valid_service_code(self):
        """Test validation of valid service codes."""
        assert InputValidator.validate_service_code('ec2') == 'ec2'
        assert InputValidator.validate_service_code('lambda') == 'lambda'
        assert InputValidator.validate_service_code('elasticloadbalancing') == 'elasticloadbalancing'
    
    def test_service_code_case_normalization(self):
        """Test service code is converted to lowercase."""
        assert InputValidator.validate_service_code('EC2') == 'ec2'
        assert InputValidator.validate_service_code('Lambda') == 'lambda'
    
    def test_service_code_whitespace_trimming(self):
        """Test whitespace is trimmed."""
        assert InputValidator.validate_service_code('  ec2  ') == 'ec2'
    
    def test_invalid_service_code_format(self):
        """Test invalid service code format."""
        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_service_code('EC2!')
        
        assert 'invalid service code format' in str(exc_info.value).lower()
    
    def test_service_code_too_short(self):
        """Test service code too short."""
        with pytest.raises(ValidationError):
            InputValidator.validate_service_code('a')
    
    def test_service_code_too_long(self):
        """Test service code too long."""
        with pytest.raises(ValidationError):
            InputValidator.validate_service_code('a' * 51)
    
    def test_service_code_optional(self):
        """Test optional service code."""
        assert InputValidator.validate_service_code(None, required=False) is None
    
    def test_service_code_required(self):
        """Test required service code."""
        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_service_code(None, required=True)
        
        assert 'required' in str(exc_info.value).lower()


class TestAccountIdValidation:
    """Test account ID validation."""
    
    def test_valid_account_id(self):
        """Test validation of valid account IDs."""
        assert InputValidator.validate_account_id('123456789012') == '123456789012'
    
    def test_account_id_whitespace_trimming(self):
        """Test whitespace is trimmed."""
        assert InputValidator.validate_account_id('  123456789012  ') == '123456789012'
    
    def test_invalid_account_id_too_short(self):
        """Test account ID too short."""
        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_account_id('12345')
        
        assert 'exactly 12 digits' in str(exc_info.value).lower()
    
    def test_invalid_account_id_too_long(self):
        """Test account ID too long."""
        with pytest.raises(ValidationError):
            InputValidator.validate_account_id('1234567890123')
    
    def test_invalid_account_id_non_numeric(self):
        """Test account ID with non-numeric characters."""
        with pytest.raises(ValidationError):
            InputValidator.validate_account_id('12345678901a')
    
    def test_account_id_optional(self):
        """Test optional account ID."""
        assert InputValidator.validate_account_id(None, required=False) is None
    
    def test_account_id_required(self):
        """Test required account ID."""
        with pytest.raises(ValidationError):
            InputValidator.validate_account_id(None, required=True)


class TestRegionValidation:
    """Test region validation."""
    
    def test_valid_regions(self):
        """Test validation of valid regions."""
        assert InputValidator.validate_region('us-east-1') == 'us-east-1'
        assert InputValidator.validate_region('eu-west-2') == 'eu-west-2'
        assert InputValidator.validate_region('ap-south-1') == 'ap-south-1'
    
    def test_region_case_normalization(self):
        """Test region is converted to lowercase."""
        assert InputValidator.validate_region('US-EAST-1') == 'us-east-1'
    
    def test_invalid_region_format(self):
        """Test invalid region format."""
        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_region('invalid-region')
        
        assert 'invalid region format' in str(exc_info.value).lower()
    
    def test_region_optional(self):
        """Test optional region."""
        assert InputValidator.validate_region(None, required=False) is None


class TestQuotaCodeValidation:
    """Test quota code validation."""
    
    def test_valid_quota_code(self):
        """Test validation of valid quota codes."""
        assert InputValidator.validate_quota_code('L-1216C47A') == 'L-1216C47A'
        assert InputValidator.validate_quota_code('L-ABCD1234') == 'L-ABCD1234'
    
    def test_quota_code_case_normalization(self):
        """Test quota code is converted to uppercase."""
        assert InputValidator.validate_quota_code('l-1216c47a') == 'L-1216C47A'
    
    def test_invalid_quota_code_format(self):
        """Test invalid quota code format."""
        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_quota_code('INVALID')
        
        assert 'invalid quota code format' in str(exc_info.value).lower()
    
    def test_quota_code_optional(self):
        """Test optional quota code."""
        assert InputValidator.validate_quota_code(None, required=False) is None


class TestStatusValidation:
    """Test status validation."""
    
    def test_valid_statuses(self):
        """Test validation of valid statuses."""
        assert InputValidator.validate_status('OK') == 'OK'
        assert InputValidator.validate_status('WARN') == 'WARN'
        assert InputValidator.validate_status('ERROR') == 'ERROR'
    
    def test_status_case_normalization(self):
        """Test status is converted to uppercase."""
        assert InputValidator.validate_status('ok') == 'OK'
        assert InputValidator.validate_status('warn') == 'WARN'
    
    def test_invalid_status(self):
        """Test invalid status."""
        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_status('INVALID')
        
        assert 'invalid status' in str(exc_info.value).lower()
    
    def test_status_optional(self):
        """Test optional status."""
        assert InputValidator.validate_status(None, required=False) is None


class TestPositiveNumberValidation:
    """Test positive number validation."""
    
    def test_valid_positive_number(self):
        """Test validation of valid positive numbers."""
        assert InputValidator.validate_positive_number(10.5, 'value') == 10.5
        assert InputValidator.validate_positive_number(0, 'value') == 0
    
    def test_number_below_minimum(self):
        """Test number below minimum."""
        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_positive_number(-5, 'value', min_value=0)
        
        assert 'at least' in str(exc_info.value).lower()
    
    def test_number_above_maximum(self):
        """Test number above maximum."""
        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_positive_number(150, 'value', max_value=100)
        
        assert 'at most' in str(exc_info.value).lower()
    
    def test_non_numeric_value(self):
        """Test non-numeric value."""
        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_positive_number('abc', 'value')
        
        assert 'must be a number' in str(exc_info.value).lower()
    
    def test_positive_number_optional(self):
        """Test optional positive number."""
        assert InputValidator.validate_positive_number(None, 'value', required=False) is None


class TestDaysValidation:
    """Test days validation."""
    
    def test_valid_days(self):
        """Test validation of valid days."""
        assert InputValidator.validate_days(7) == 7
        assert InputValidator.validate_days(30) == 30
        assert InputValidator.validate_days(365) == 365
    
    def test_days_too_small(self):
        """Test days too small."""
        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_days(0)
        
        assert 'at least 1' in str(exc_info.value).lower()
    
    def test_days_too_large(self):
        """Test days too large."""
        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_days(366)
        
        assert 'cannot exceed 365' in str(exc_info.value).lower()
    
    def test_days_non_integer(self):
        """Test non-integer days."""
        with pytest.raises(ValidationError):
            InputValidator.validate_days('abc')
    
    def test_days_optional(self):
        """Test optional days."""
        assert InputValidator.validate_days(None, required=False) is None


class TestDatetimeValidation:
    """Test ISO datetime validation."""
    
    def test_valid_iso_datetime(self):
        """Test validation of valid ISO datetimes."""
        assert InputValidator.validate_iso_datetime('2024-01-15T10:30:00Z') == '2024-01-15T10:30:00Z'
        assert InputValidator.validate_iso_datetime('2024-01-15T10:30:00+00:00') == '2024-01-15T10:30:00+00:00'
    
    def test_invalid_datetime_format(self):
        """Test invalid datetime format."""
        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_iso_datetime('invalid-date')
        
        assert 'invalid datetime format' in str(exc_info.value).lower()
    
    def test_datetime_optional(self):
        """Test optional datetime."""
        assert InputValidator.validate_iso_datetime(None, required=False) is None


class TestLimitValidation:
    """Test limit validation."""
    
    def test_valid_limit(self):
        """Test validation of valid limits."""
        assert InputValidator.validate_limit(10) == 10
        assert InputValidator.validate_limit(100) == 100
        assert InputValidator.validate_limit(1000) == 1000
    
    def test_limit_too_small(self):
        """Test limit too small."""
        with pytest.raises(ValidationError):
            InputValidator.validate_limit(0)
    
    def test_limit_too_large(self):
        """Test limit too large."""
        with pytest.raises(ValidationError):
            InputValidator.validate_limit(1001)
    
    def test_limit_non_integer(self):
        """Test non-integer limit."""
        with pytest.raises(ValidationError):
            InputValidator.validate_limit('abc')
    
    def test_limit_optional(self):
        """Test optional limit."""
        assert InputValidator.validate_limit(None, required=False) is None


class TestReasonValidation:
    """Test reason validation."""
    
    def test_valid_reason(self):
        """Test validation of valid reasons."""
        reason = "Need to increase quota for production workload"
        assert InputValidator.validate_reason(reason) == reason
    
    def test_reason_too_short(self):
        """Test reason too short."""
        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_reason("Too short")
        
        assert 'at least 10 characters' in str(exc_info.value).lower()
    
    def test_reason_too_long(self):
        """Test reason too long."""
        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_reason('a' * 1001)
        
        assert 'cannot exceed 1000 characters' in str(exc_info.value).lower()
    
    def test_reason_optional(self):
        """Test optional reason."""
        assert InputValidator.validate_reason(None, required=False) is None
