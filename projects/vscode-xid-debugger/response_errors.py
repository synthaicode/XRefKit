"""Classify Responses failures without treating HTTP failure as proof of non-submission."""
from datetime import timezone
from email.utils import parsedate_to_datetime
import math
import random
import re
import time


_QUOTA_CODES = {
    'billing_hard_limit_reached', 'credit_balance_exhausted', 'insufficient_quota',
    'organization_spend_limit_exceeded', 'organization_usage_limit_exceeded',
    'project_spend_limit_exceeded', 'project_usage_limit_exceeded',
}
_RATE_CODES = {'rate_limit_exceeded', 'rate_limit_error', 'requests', 'tokens'}
_RETRYABLE_SERVER_HTTP = {500, 502, 503, 504}


class ResponseError(ValueError):
    """User-facing code plus bounded, explicitly selected provider fields."""

    def __init__(self, code, details=None):
        super().__init__(code)
        self.details = details or {}


def error_token(value):
    if isinstance(value, str) and re.fullmatch(r'[a-z0-9_]{1,100}', value):
        return value
    return None


def correlation_id(value):
    if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,200}', value):
        return value
    return None


def retry_after_seconds(value, now=None):
    if not isinstance(value, str) or len(value) > 96:
        return None
    value = value.strip()
    if value.isascii() and value.isdecimal():
        return float(value)
    try:
        parsed = parsedate_to_datetime(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return max(0., parsed.timestamp() - (time.time() if now is None else now))
    except (TypeError, ValueError, OverflowError):
        return None


class HTTPResponseError(OSError):
    def __init__(self, status, payload, retry_after, correlation):
        provider = payload.get('error') if isinstance(payload, dict) else None
        provider = provider if isinstance(provider, dict) else {}
        error_code = error_token(provider.get('code'))
        error_type = error_token(provider.get('type'))
        self.retry_after = retry_after_seconds(retry_after)
        self.retryable = False
        if status == 429:
            if {error_code, error_type} & _QUOTA_CODES:
                suffix = 'quota'
            elif error_code == 'slow_down':
                suffix, self.retryable = 'slow_down', True
            elif {error_code, error_type} & _RATE_CODES:
                suffix, self.retryable = 'rate_limited', True
            else:
                suffix = 'rate_limit_unknown'
        elif status == 503 and error_code == 'server_is_overloaded':
            suffix, self.retryable = 'overloaded', True
        elif 500 <= status <= 599:
            suffix, self.retryable = 'server_error', status in _RETRYABLE_SERVER_HTTP
        else:
            suffix = {400: 'invalid_request', 401: 'authentication', 403: 'permission',
                      404: 'response_unavailable', 422: 'invalid_request'}.get(status, 'http_error')
        super().__init__('runtime_provider_' + suffix)
        self.details = {**correlation, 'httpStatus': status}
        if error_code:
            self.details['providerCode'] = error_code
        if error_type:
            self.details['providerType'] = error_type


def bounded_retry(operation, *, allowed, deadline, clock=time.monotonic, sleep=time.sleep, jitter=random.uniform):
    """Run an idempotent lookup/stop request; send admission never uses this helper."""
    for attempt in range(3):
        if not allowed() or clock() >= deadline:
            raise OSError('provider operation interrupted')
        try:
            return operation()
        except HTTPResponseError as error:
            if not error.retryable or attempt == 2:
                raise
            fall_back = jitter(0.25, min(4., 0.5 * 2 ** attempt))
            wait = error.retry_after if error.retry_after is not None else fall_back
            if str(error) == 'runtime_provider_slow_down':
                wait = max(wait, 0.5 * 2 ** attempt)
            until = clock() + wait
            if not math.isfinite(wait) or until >= deadline:
                raise
            while clock() < until:
                if not allowed():
                    raise
                sleep(min(.1, max(0., until - clock())))


def refusal_text(value):
    if not isinstance(value, str):
        return ''
    return ''.join(ch for ch in value if ch.isprintable() or ch in '\n\t')[:1200]
