"""
Live Demo Showcase Views (demo/pythonanywhere-live-demo branch).

Provides:
- `demo_landing_view`: Serves the commercial Arabic RTL landing page at `/`
  with live asset URLs under `/static/landing/` and instant 1-click Demo Role Launchers.
- `demo_quick_login_view`: CSRF-protected POST 1-click login & role switcher for the
  6 synthetic `@demo.local` personas (active strictly when `settings.DEMO_MODE` is True).
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, login
from django.http import Http404, HttpResponse
from django.middleware.csrf import get_token
from django.shortcuts import redirect
from django.utils.html import escape
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_POST

from accounts.services import AuditLogService

User = get_user_model()

DEMO_ROLE_PROFILES: List[Dict[str, str]] = [
    {
        'key': 'superadmin',
        'username': 'admin@demo.local',
        'title': 'المدير العام',
        'short_title': 'المدير العام',
        'badge': 'SuperAdmin • ALL',
        'scope_desc': 'جميع الوحدات الـ 12 والمحافظات و 279 صلاحية',
        'landing_url': '/home/',
        'icon': 'shield_person',
        'color': '#0d9488',
    },
    {
        'key': 'manager',
        'username': 'manager@demo.local',
        'title': 'مدير مبيعات منطقة',
        'short_title': 'مدير منطقة',
        'badge': 'Manager • AREA',
        'scope_desc': 'نطاق محافظة القاهرة (DataScope) واعتماد الخطط والطلبات',
        'landing_url': '/home/',
        'icon': 'supervisor_account',
        'color': '#0284c7',
    },
    {
        'key': 'accountant',
        'username': 'accountant@demo.local',
        'title': 'رئيس الحسابات',
        'short_title': 'رئيس الحسابات',
        'badge': 'Accountant • GL',
        'scope_desc': 'القوائم المالية الـ 6 والأستاذ العام والخزائن والمديونيات',
        'landing_url': '/finance/statements/',
        'icon': 'account_balance',
        'color': '#7c3aed',
    },
    {
        'key': 'rep',
        'username': 'rep1@demo.local',
        'title': 'مندوب مبيعات ميداني',
        'short_title': 'مندوب GPS',
        'badge': 'Field Rep • BRICK',
        'scope_desc': 'أجندة الزيارات بالـ GPS وعهدة ومخزن المندوب',
        'landing_url': '/agenda/',
        'icon': 'location_on',
        'color': '#059669',
    },
    {
        'key': 'warehouse',
        'username': 'warehouse@demo.local',
        'title': 'أمين المخزن الرئيسي',
        'short_title': 'أمين المخزن',
        'badge': 'Inventory • FEFO',
        'scope_desc': 'المخازن المتعددة والتشغيلات وتواريخ الصلاحية والتحويلات',
        'landing_url': '/inventory/?tab=lots',
        'icon': 'inventory_2',
        'color': '#d97706',
    },
    {
        'key': 'hr',
        'username': 'hr@demo.local',
        'title': 'أخصائي الموارد البشرية',
        'short_title': 'الموارد البشرية',
        'badge': 'HR • GPS & Payroll',
        'scope_desc': 'ملفات الموظفين والحضور بالـ GPS والإجازات والرواتب وإعدادات الموارد البشرية',
        'landing_url': '/hr/attendance/',
        'icon': 'badge',
        'color': '#db2777',
    },
]

DEMO_ROLES_BY_KEY = {item['key']: item for item in DEMO_ROLE_PROFILES}
DEMO_ROLES_BY_USERNAME = {item['username']: item for item in DEMO_ROLE_PROFILES}


def _build_landing_demo_bar_html(csrf_token: str, current_user) -> str:
    """Build a minimal, quiet 1-line light role launcher bar for the live demo landing page."""
    buttons_html = []
    for role in DEMO_ROLE_PROFILES:
        buttons_html.append(
            f'<form method="post" action="/demo/quick-login/{escape(role["key"])}/" style="margin:0;display:inline-flex;flex-shrink:0;">'
            f'<input type="hidden" name="csrfmiddlewaretoken" value="{escape(csrf_token)}" />'
            f'<button type="submit" class="demo-role-chip" title="{escape(role["scope_desc"])}">'
            f'{escape(role["short_title"])}'
            f'</button></form>'
        )

    auth_btn = (
        '<a href="/home/" class="demo-bar-home-link">لوحة النظام ←</a>'
        if getattr(current_user, 'is_authenticated', False)
        else '<a href="/login/" class="demo-bar-home-link">تسجيل الدخول ←</a>'
    )

    return f"""
<style>
  .live-demo-launcher {{
    background: #f8fafc;
    border-bottom: 1px solid #e2e8f0;
    color: #334155;
    padding: 7px 0;
    font-family: 'Cairo', 'Segoe UI', Tahoma, sans-serif;
    position: relative;
    z-index: 90;
  }}
  .live-demo-launcher__inner {{
    max-width: 1260px;
    margin-inline: auto;
    padding-inline: clamp(14px, 3vw, 32px);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
  }}
  .live-demo-launcher__scroll-wrap {{
    position: relative;
    flex: 1 1 auto;
    min-width: 0;
  }}
  .live-demo-launcher__scroll-wrap::after {{
    content: "";
    position: absolute;
    top: 0;
    bottom: 0;
    left: 0;
    width: 24px;
    pointer-events: none;
    background: linear-gradient(to right, #f8fafc 20%, rgba(248, 250, 252, 0));
  }}
  .live-demo-launcher__scroll {{
    display: flex;
    align-items: center;
    gap: 8px;
    overflow-x: auto;
    scroll-snap-type: x proximity;
    padding-inline-end: 20px;
    -webkit-overflow-scrolling: touch;
    scrollbar-width: none;
    min-width: 0;
  }}
  .live-demo-launcher__scroll::-webkit-scrollbar {{
    display: none;
  }}
  .live-demo-launcher__badge {{
    display: inline-flex;
    align-items: center;
    gap: 4px;
    padding: 2px 8px;
    border-radius: 9999px;
    background: #fef3c7;
    border: 1px solid #fcd34d;
    color: #92400e;
    font-size: 0.72rem;
    font-weight: 800;
    white-space: nowrap;
    flex-shrink: 0;
  }}
  .live-demo-launcher__label {{
    font-size: 0.78rem;
    font-weight: 700;
    color: #64748b;
    white-space: nowrap;
    flex-shrink: 0;
  }}
  .demo-role-chip {{
    display: inline-flex;
    align-items: center;
    scroll-snap-align: start;
    padding: 4px 10px;
    border-radius: 7px;
    border: 1px solid #cbd5e1;
    background: #ffffff;
    color: #1e293b;
    font-family: inherit;
    font-size: 0.77rem;
    font-weight: 700;
    cursor: pointer;
    white-space: nowrap;
    transition: border-color 0.15s ease, color 0.15s ease, background-color 0.15s ease;
  }}
  .demo-role-chip:hover {{
    border-color: #0d9488;
    color: #0f766e;
    background: #f0fdfa;
  }}
  .demo-bar-home-link {{
    font-size: 0.78rem;
    font-weight: 700;
    color: #0f766e;
    white-space: nowrap;
    flex-shrink: 0;
    padding: 4px 6px;
  }}
  .demo-bar-home-link:hover {{
    text-decoration: underline;
  }}
</style>
<div class="live-demo-launcher" role="region" aria-label="دخول تجريبي سريع للأدوار">
  <div class="live-demo-launcher__inner">
    <div class="live-demo-launcher__scroll-wrap">
      <div class="live-demo-launcher__scroll">
        <span class="live-demo-launcher__badge">نسخة تجريبية</span>
        <span class="live-demo-launcher__label">معاينة حية:</span>
        {''.join(buttons_html)}
      </div>
    </div>
    {auth_btn}
  </div>
</div>
"""


@never_cache
@ensure_csrf_cookie
def demo_landing_view(request):
    """Serve the commercial Arabic RTL landing page as `/` on the live demo branch."""
    if not getattr(settings, 'DEMO_MODE', False):
        return redirect('home')

    landing_file = Path(settings.BASE_DIR) / 'marketing' / 'landing-page' / 'index.html'
    if not landing_file.is_file():
        return redirect('login_root_alias')

    static_prefix = f"{settings.STATIC_URL.rstrip('/')}/landing/"
    html = landing_file.read_text(encoding='utf-8')

    # Rewrite relative static assets cleanly to `/static/landing/...` (keeps all `#hash` anchors on `/`)
    html = html.replace('href="styles.css"', f'href="{static_prefix}styles.css"')
    html = html.replace('href="assets/', f'href="{static_prefix}assets/')
    html = html.replace('src="app.js"', f'src="{static_prefix}app.js"')
    html = html.replace('src="assets/', f'src="{static_prefix}assets/')
    html = html.replace('data-lightbox-src="assets/', f'data-lightbox-src="{static_prefix}assets/')

    # Inject global asset prefix for app.js dynamic screenshots & MP4 videos
    prefix_script = f'<script>window.DEMO_ASSET_PREFIX = "{static_prefix}";</script>\n</head>'
    html = html.replace('</head>', prefix_script, 1)

    # Inject quiet 1-line Demo Role Launcher strip right at the top of <body>
    csrf_token = get_token(request)
    demo_bar = _build_landing_demo_bar_html(csrf_token, request.user)
    html = html.replace('<body>', f'<body>\n{demo_bar}', 1)

    # Keep Hero CTAs to 2 crisp buttons: Live Demo Try + Build Package
    html = html.replace(
        '<a href="#selector" class="btn btn--primary">صمّم باقتك واحسب السعر</a>\n            <a href="#live-tour" class="btn btn--secondary">شاهد جولة النظام</a>',
        '<a href="/login/" class="btn btn--primary">جرّب النظام حياً الآن</a>\n            <a href="#selector" class="btn btn--secondary">صمّم باقتك واحسب السعر</a>',
        1,
    )

    resp = HttpResponse(html, content_type='text/html; charset=utf-8')
    resp['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    return resp


@require_POST
@never_cache
def demo_quick_login_view(request, role_key: str):
    """1-Click CSRF-protected login & role switcher for synthetic `@demo.local` accounts."""
    if not getattr(settings, 'DEMO_MODE', False):
        raise Http404("Demo quick-login is disabled outside DEMO_MODE.")

    role_cfg = DEMO_ROLES_BY_KEY.get((role_key or '').strip().lower())
    if not role_cfg:
        raise Http404("Unknown demo role.")

    user = User.objects.filter(
        username=role_cfg['username'],
        is_active=True,
    ).select_related('role').first()

    if not user or not (user.email or '').lower().endswith('@demo.local'):
        messages.error(
            request,
            "حسابات العرض التجريبي غير مهيأة بعد. يرجى تشغيل أمر إعادة ضبط الديمو: python manage.py reset_live_demo",
        )
        return redirect('login_root_alias')

    # Force Django's ModelBackend cleanly for synthetic @demo.local login
    login(request, user, backend='django.contrib.auth.backends.ModelBackend')
    request.session['demo_role_key'] = role_cfg['key']

    AuditLogService.log(
        action_type='LOGIN',
        module='auth',
        actor=user,
        target_user=user,
        description=f"دخول تجريبي سريع بدور ({role_cfg['title']}): {user.username}",
        status='SUCCESS',
        request=request,
    )
    messages.success(
        request,
        f"تم الدخول للنسخة التجريبية بدور «{role_cfg['title']}» ({role_cfg['badge']}). يمكنك التبديل بين الأدوار في أي لحظة من الشريط العلوي.",
    )

    raw_next = (request.POST.get('next') or '').strip()
    if raw_next and url_has_allowed_host_and_scheme(
        raw_next,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return redirect(raw_next)

    return redirect(role_cfg['landing_url'])
