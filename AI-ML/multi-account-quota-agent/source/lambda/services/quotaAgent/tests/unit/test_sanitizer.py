# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for response sanitizer."""


from src.validation.sanitizer import ResponseSanitizer


class TestTextSanitization:
    """Test text sanitization."""
    
    def test_sanitize_account_id(self):
        """Test account ID masking."""
        text = "Account 123456789012 has high usage"
        
        result = ResponseSanitizer.sanitize_text(text)
        
        assert '123456789012' not in result
        assert '[ACCOUNT_ID]' in result
    
    def test_sanitize_multiple_account_ids(self):
        """Test multiple account IDs masked."""
        text = "Accounts 123456789012 and 987654321098 are affected"
        
        result = ResponseSanitizer.sanitize_text(text)
        
        assert '123456789012' not in result
        assert '987654321098' not in result
        assert result.count('[ACCOUNT_ID]') == 2
    
    def test_sanitize_access_key(self):
        """Test AWS access key masking."""
        text = "Access key AKIAIOSFODNN7EXAMPLE found"  # pragma: allowlist secret  # gitleaks:allow
        
        result = ResponseSanitizer.sanitize_text(text)
        
        assert 'AKIAIOSFODNN7EXAMPLE' not in result  # pragma: allowlist secret  # gitleaks:allow
        assert '[ACCESS_KEY_REDACTED]' in result
    
    def test_sanitize_arn(self):
        """Test ARN masking."""
        text = "Resource arn:aws:lambda:us-east-1:123456789012:function:my-function"
        
        result = ResponseSanitizer.sanitize_text(text)
        
        assert '123456789012' not in result
        assert '[ACCOUNT_ID]' in result
        assert 'lambda' in result  # Service name preserved
    
    def test_no_masking_when_disabled(self):
        """Test account ID not masked when disabled."""
        text = "Account 123456789012 has high usage"
        
        result = ResponseSanitizer.sanitize_text(text, mask_account_ids=False)
        
        assert '123456789012' in result
    
    def test_empty_text(self):
        """Test empty text handling."""
        assert ResponseSanitizer.sanitize_text('') == ''
        assert ResponseSanitizer.sanitize_text(None) is None


class TestDictSanitization:
    """Test dictionary sanitization."""
    
    def test_sanitize_sensitive_fields(self):
        """Test sensitive field masking."""
        data = {
            'username': 'john',
            'password': 'secret123',  # nosec B105 - test value, not a credential  # pragma: allowlist secret
            'api_key': 'key123',  # pragma: allowlist secret
            'normal_field': 'value'
        }
        
        result = ResponseSanitizer.sanitize_dict(data)
        
        assert result['username'] == 'john'
        assert result['password'] == '[REDACTED]'
        assert result['api_key'] == '[REDACTED]'
        assert result['normal_field'] == 'value'
    
    def test_sanitize_nested_dict(self):
        """Test nested dictionary sanitization."""
        data = {
            'user': {
                'name': 'john',
                'secret': 'hidden'  # nosec B105 - test value, not a credential  # pragma: allowlist secret
            },
            'account_id': '123456789012'
        }
        
        result = ResponseSanitizer.sanitize_dict(data)
        
        assert result['user']['name'] == 'john'
        assert result['user']['secret'] == '[REDACTED]'
        assert '[ACCOUNT_ID]' in result['account_id']
    
    def test_sanitize_list_values(self):
        """Test list value sanitization."""
        data = {
            'accounts': ['123456789012', '987654321098'],
            'names': ['alice', 'bob']
        }
        
        result = ResponseSanitizer.sanitize_dict(data)
        
        assert '[ACCOUNT_ID]' in result['accounts'][0]
        assert '[ACCOUNT_ID]' in result['accounts'][1]
        assert result['names'] == ['alice', 'bob']
    
    def test_sanitize_mixed_types(self):
        """Test mixed type sanitization."""
        data = {
            'count': 42,
            'enabled': True,
            'account': '123456789012',
            'items': [
                {'id': 1, 'secret': 'hidden'},  # nosec B105 - test value, not a credential  # pragma: allowlist secret
                {'id': 2, 'value': 'visible'}
            ]
        }
        
        result = ResponseSanitizer.sanitize_dict(data)
        
        assert result['count'] == 42
        assert result['enabled'] is True
        assert '[ACCOUNT_ID]' in result['account']
        assert result['items'][0]['secret'] == '[REDACTED]'
        assert result['items'][1]['value'] == 'visible'


class TestErrorMessageSanitization:
    """Test error message sanitization."""
    
    def test_sanitize_error_with_account_id(self):
        """Test error message with account ID."""
        error = "Failed to access account 123456789012"
        
        result = ResponseSanitizer.sanitize_error_message(error)
        
        assert '123456789012' not in result
        assert '[ACCOUNT_ID]' in result
    
    def test_sanitize_error_with_stack_trace(self):
        """Test error message with stack trace."""
        error = """Traceback (most recent call last):
  File "/app/handler.py", line 42, in process
    raise Exception("Error occurred")
Exception: Error occurred"""
        
        result = ResponseSanitizer.sanitize_error_message(error)
        
        # Should extract just the error message
        assert 'Traceback' not in result
        assert 'Exception: Error occurred' in result
    
    def test_sanitize_error_with_internal_path(self):
        """Test error message with internal paths."""
        error = "Error in /var/task/src/handler.py at line 42"
        
        result = ResponseSanitizer.sanitize_error_message(error)
        
        assert '/var/task/src/handler.py' not in result
        assert '[internal_path]' in result
    
    def test_sanitize_error_with_ip_address(self):
        """Test error message with IP address."""
        error = "Connection failed to 192.168.1.100"
        
        result = ResponseSanitizer.sanitize_error_message(error)
        
        assert '192.168.1.100' not in result
        assert '[IP_ADDRESS]' in result


class TestLogMasking:
    """Test log message masking."""
    
    def test_mask_account_id_in_logs(self):
        """Test account ID masking in logs."""
        log = "Processing request for account 123456789012"
        
        result = ResponseSanitizer.mask_account_id_in_logs(log)
        
        assert '123456789012' not in result
        assert '[ACCOUNT_ID]' in result
    
    def test_mask_multiple_account_ids_in_logs(self):
        """Test multiple account IDs masked in logs."""
        log = "Comparing accounts 123456789012 and 987654321098"
        
        result = ResponseSanitizer.mask_account_id_in_logs(log)
        
        assert '123456789012' not in result
        assert '987654321098' not in result
        assert result.count('[ACCOUNT_ID]') == 2
