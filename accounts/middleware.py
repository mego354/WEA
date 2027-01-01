"""
Async- and thread-safe current-request context middleware for centralized
AuditLogService IP / User-Agent enrichment (`SYS-19`).

Always resets the ContextVar token in `finally` to prevent any leakage across
consecutive HTTP requests, concurrent async tasks, or background/CLI jobs.
"""

from contextvars import ContextVar

from asgiref.sync import iscoroutinefunction
from django.utils.decorators import sync_and_async_middleware

_current_request_var: ContextVar = ContextVar('erp_current_http_request', default=None)


def get_current_request():
    """Return the active HttpRequest for the current execution context, or None."""
    return _current_request_var.get()


def set_current_request(request):
    """Bind `request` to the current execution context and return a reset token."""
    return _current_request_var.set(request)


def reset_current_request(token) -> None:
    """Restore the previous request context using the token returned by `set_current_request`."""
    _current_request_var.reset(token)


@sync_and_async_middleware
def CurrentRequestMiddleware(get_response):
    if iscoroutinefunction(get_response):
        async def async_middleware(request):
            token = set_current_request(request)
            try:
                return await get_response(request)
            finally:
                reset_current_request(token)
        return async_middleware

    def sync_middleware(request):
        token = set_current_request(request)
        try:
            return get_response(request)
        finally:
            reset_current_request(token)
    return sync_middleware
