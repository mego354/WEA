from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme


def safe_redirect_url(request, candidate, fallback='home', fallback_kwargs=None, fragment=None):
    """
    Validates a dynamic redirect target (`next`, `next_url`, `HTTP_REFERER`, etc.)
    against the current request's host and scheme.

    Rejects:
    - External hosts (e.g. `https://evil.com`)
    - Protocol-relative URLs (e.g. `//evil.com`)
    - Backslash bypasses (`\\evil.com`, `/\\evil.com`)
    - Unsafe schemes (`javascript:`, `data:`, etc.)
    - Control characters (`\\r`, `\\n`)

    Returns the validated URL (optionally with `#fragment`), or the resolved
    safe `fallback` URL when `candidate` is blank or unsafe.
    """
    raw = (candidate or '').strip()
    is_safe = False
    if raw and not any(ch in raw for ch in ('\r', '\n', '\\')):
        if not raw.startswith('//'):
            allowed_hosts = {request.get_host()} if request is not None else set()
            require_https = request.is_secure() if request is not None else False
            if url_has_allowed_host_and_scheme(
                url=raw,
                allowed_hosts=allowed_hosts,
                require_https=require_https,
            ):
                is_safe = True

    if is_safe:
        target = raw
    elif isinstance(fallback, str) and fallback.startswith('/') and not fallback.startswith('//'):
        target = fallback
    else:
        target = reverse(fallback, kwargs=fallback_kwargs or None)

    if fragment:
        base = target.split('#', 1)[0]
        clean_frag = str(fragment).lstrip('#').strip()
        if clean_frag:
            return f"{base}#{clean_frag}"
    return target
