import io
from unittest.mock import PropertyMock, patch

from PIL import Image as PILImage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from accounts.models import Role, User
from master_data.models import CompanyProfile
from master_data.pdf_core import _LOGO_BYTES_CACHE, _load_logo_flowable
from master_data.services import SettingsService
from master_data.storage import R2StorageError


def _make_logo_upload(name="company_logo.png", fmt="PNG", mode="RGBA", size=(120, 60)):
    buf = io.BytesIO()
    color = (39, 190, 190, 180) if mode == "RGBA" else (39, 190, 190)
    img = PILImage.new(mode, size, color=color)
    img.save(buf, format=fmt)
    content_type = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}[fmt]
    return SimpleUploadedFile(name, buf.getvalue(), content_type=content_type)


class NavbarAndLoginCompanyBrandingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("setup_permissions", no_audit=True, stdout=io.StringIO())
        super_role = Role.objects.get(name=Role.ROLE_SUPERADMIN)
        cls.admin = User.objects.create_superuser(
            username="brand_admin",
            email="brand_admin@example.com",
            password="Password123!",
            name="مدير الهوية",
            role=super_role,
        )

    def test_navbar_mobile_login_and_favicon_render_uploaded_logo(self):
        self.client.force_login(self.admin)
        logo_file = _make_logo_upload("wea_brand.png", fmt="PNG", mode="RGBA")
        res = self.client.post(
            reverse("branding_settings"),
            {
                "company_name": "شركة ويا للأدوية",
                "email": "info@wea-test.com",
                "logo": logo_file,
            },
        )
        self.assertEqual(res.status_code, 302)

        profile = SettingsService.get_company_profile(force_refresh=True)
        self.assertTrue(bool(profile.logo and profile.logo.name))
        expected_url = profile.logo.url

        # Authenticated home page (sidebar, mobile topbar, favicon, dynamic company name)
        home_res = self.client.get(reverse("home"))
        self.assertEqual(home_res.status_code, 200)
        html = home_res.content.decode("utf-8")
        self.assertIn(f'<link rel="icon" href="{expected_url}">', html)
        self.assertGreaterEqual(html.count(f'src="{expected_url}"'), 2)  # sidebar + mobile topbar
        self.assertIn("object-contain", html)
        self.assertIn("شركة ويا للأدوية", html)

        # Unauthenticated login page also renders logo, favicon, and dynamic name
        self.client.logout()
        login_res = self.client.get(reverse("login"))
        self.assertEqual(login_res.status_code, 200)
        login_html = login_res.content.decode("utf-8")
        self.assertIn(f'src="{expected_url}"', login_html)
        self.assertIn(f'<link rel="icon" href="{expected_url}">', login_html)
        self.assertIn("شركة ويا للأدوية", login_html)

    def test_missing_logo_renders_clean_monogram_fallback(self):
        profile = CompanyProfile.get_settings()
        profile.company_name = "WEA Pharma"
        profile.logo = None
        profile.save()

        self.client.force_login(self.admin)
        home_res = self.client.get(reverse("home"))
        self.assertEqual(home_res.status_code, 200)
        html = home_res.content.decode("utf-8")
        self.assertNotIn('<link rel="icon"', html)
        self.assertIn("WEA Pharma", html)

        self.client.logout()
        login_res = self.client.get(reverse("login"))
        self.assertEqual(login_res.status_code, 200)
        self.assertIn("W", login_res.content.decode("utf-8"))

    def test_storage_error_on_logo_url_never_crashes_global_pages(self):
        self.client.force_login(self.admin)
        logo_file = _make_logo_upload("err_logo.png")
        self.client.post(
            reverse("branding_settings"),
            {"company_name": "WEA Safe Test", "email": "safe@wea.com", "logo": logo_file},
        )
        with patch("django.db.models.fields.files.FieldFile.url", new_callable=PropertyMock) as mock_url:
            mock_url.side_effect = R2StorageError("Simulated R2 outage")
            home_res = self.client.get(reverse("home"))
            self.assertEqual(home_res.status_code, 200)
            self.assertEqual(home_res.context["company_logo_url"], "")

            self.client.logout()
            login_res = self.client.get(reverse("login"))
            self.assertEqual(login_res.status_code, 200)
            self.assertEqual(login_res.context["company_logo_url"], "")

    def test_logo_update_and_clear_invalidate_settings_and_pdf_cache(self):
        self.client.force_login(self.admin)
        self.client.post(
            reverse("branding_settings"),
            {"company_name": "WEA Cache Test", "email": "c@wea.com", "logo": _make_logo_upload("c1.png")},
        )
        profile = SettingsService.get_company_profile(force_refresh=True)
        flow = _load_logo_flowable(profile)
        self.assertIsNotNone(flow)
        self.assertGreater(len(_LOGO_BYTES_CACHE), 0)

        # Clear logo via branding settings -> clears PDF logo cache automatically
        res = self.client.post(
            reverse("branding_settings"),
            {"company_name": "WEA Cache Test", "email": "c@wea.com", "clear_logo": "1"},
        )
        self.assertEqual(res.status_code, 302)
        self.assertEqual(len(_LOGO_BYTES_CACHE), 0)
        refreshed = SettingsService.get_company_profile(force_refresh=True)
        self.assertFalse(bool(refreshed.logo))

    def test_django_admin_company_profile_renders_logo_preview_safely(self):
        self.client.force_login(self.admin)
        self.client.post(
            reverse("branding_settings"),
            {"company_name": "WEA Admin Logo", "email": "a@wea.com", "logo": _make_logo_upload("adm.png")},
        )
        changelist = self.client.get(reverse("admin:master_data_companyprofile_changelist"))
        self.assertEqual(changelist.status_code, 200)
        self.assertIn("<img ", changelist.content.decode("utf-8"))
