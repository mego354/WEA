"""
Server-side Module Entitlement Middleware (`P1-02`, Choke Point 1).

Blocks HTTP access to disabled commercial modules — even for `is_superuser` —
returning HTTP 404 (JSON for API/AJAX requests, standard 404 for browser pages).
"""

from django.http import Http404, JsonResponse

from master_data.module_registry import is_module_enabled, resolve_module_for_path


class ModuleEntitlementMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        mod = resolve_module_for_path(request.path_info)
        if mod and not is_module_enabled(mod, request=request):
            is_api = (
                request.headers.get('x-requested-with') == 'XMLHttpRequest'
                or request.path_info.startswith('/api/')
                or '/api/' in request.path_info
                or 'application/json' in request.headers.get('accept', '').lower()
            )
            if is_api:
                return JsonResponse(
                    {
                        'error': 'ModuleDisabled',
                        'module': mod,
                        'detail': 'هذه الوحدة غير مفعلة في باقة النظام الحالية.',
                    },
                    status=404,
                )
            raise Http404("هذه الوحدة غير مفعلة في باقة النظام الحالية.")

        return self.get_response(request)
