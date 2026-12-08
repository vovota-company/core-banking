import logging

from rest_framework import status
from rest_framework.exceptions import APIException
from rest_framework.views import exception_handler

logger = logging.getLogger(__name__)


class BankingError(APIException):
    status_code = status.HTTP_400_BAD_REQUEST
    default_detail = "The banking operation could not be completed."
    default_code = "banking_error"


class InsufficientFunds(BankingError):
    default_detail = "Insufficient funds."
    default_code = "insufficient_funds"


class AccountNotActive(BankingError):
    default_detail = "Account is not active."
    default_code = "account_not_active"


class LimitExceeded(BankingError):
    default_detail = "Limit exceeded."
    default_code = "limit_exceeded"


def api_exception_handler(exc, context):
    """Default DRF handling, plus logging of unexpected server errors."""
    response = exception_handler(exc, context)
    if response is None:
        logger.exception("Unhandled exception in API view", exc_info=exc)
    return response
