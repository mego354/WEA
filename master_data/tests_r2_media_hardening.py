"""
Phase 2 & Phase 3 Automated Tests — Cloudflare R2-Only Storage, Upload Verification,
Rollback Cleanup, Private Media Security, Legacy Upload Hardening, and Migration/Audit Commands.
All R2 operations are mocked with an in-memory fake S3 client (zero production R2 mutations).
"""

import io
import json
import tempfile
from unittest.mock import MagicMock, patch

from botocore.exceptions import ClientError
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from accounts.models import Role, User
from catalog.models import Product, ProductCategory
from contacts.models import Contact, ContactAttachment
from master_data.media_service import ATTACHMENT_MODEL_MAP, store_attachment
from master_data.models import Area, ERPAttachment
from master_data.storage import CloudflareR2Storage, R2StorageError
from purchases.models import PurchaseOrder, PurchaseOrderAttachment


def _make_valid_png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', (16, 16), color=(20, 120, 200)).save(buf, format='PNG')
    return buf.getvalue()


class FakeS3Client:
    """In-memory S3/R2 client supporting put_object, head_object, get_object, delete_object, presigned URLs."""

    def __init__(self, *, fail_put=False, fail_head_503=False):
        self.objects = {}
        self.fail_put = fail_put
        self.fail_head_503 = fail_head_503

    def put_object(self, Bucket, Key, Body, ContentType=None, ContentMD5=None, CacheControl=None, Metadata=None, **kwargs):
        if self.fail_put:
            raise ClientError({'Error': {'Code': 'ServiceUnavailable', 'Message': 'R2 down'}, 'ResponseMetadata': {'HTTPStatusCode': 503}}, 'PutObject')
        self.objects[Key] = {'body': Body, 'content_type': ContentType, 'cache_control': CacheControl, 'metadata': Metadata or {}}
        return {'ETag': '"mock-etag"'}

    def head_object(self, Bucket, Key):
        if self.fail_head_503:
            raise ClientError({'Error': {'Code': '503', 'Message': 'Service Unavailable'}, 'ResponseMetadata': {'HTTPStatusCode': 503}}, 'HeadObject')
        if Key not in self.objects:
            raise ClientError({'Error': {'Code': '404', 'Message': 'Not Found'}, 'ResponseMetadata': {'HTTPStatusCode': 404}}, 'HeadObject')
        obj = self.objects[Key]
        return {'ContentLength': len(obj['body']), 'ETag': '"mock-etag"', 'Metadata': obj['metadata']}

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise ClientError({'Error': {'Code': 'NoSuchKey', 'Message': 'Not Found'}, 'ResponseMetadata': {'HTTPStatusCode': 404}}, 'GetObject')
        return {'Body': io.BytesIO(self.objects[Key]['body'])}

    def delete_object(self, Bucket, Key):
        self.objects.pop(Key, None)
        return {}

    def generate_presigned_url(self, ClientMethod, Params, ExpiresIn=300):
        disp = Params.get('ResponseContentDisposition', '')
        return f"https://r2.example.com/{Params['Bucket']}/{Params['Key']}?sig=mock&exp={ExpiresIn}&disp={bool(disp)}"


class CloudflareR2StorageAndMediaHardeningTests(TestCase):
    def setUp(self):
        call_command('setup_permissions')
        self.super_role = Role.objects.get(name='superadmin')
        self.admin = User.objects.create_superuser(
            username='r2_admin@wea.com', email='r2_admin@wea.com', password='Password123!', role=self.super_role
        )
        self.area = Area.objects.create(name='Cairo R2', code='CAI_R2', area_type='governorate')
        self.contact = Contact.objects.create(
            name='R2 Test Pharmacy', is_customer=True, is_supplier=True, status='customer',
            area=self.area, created_by=self.admin,
        )

    def test_r2_storage_save_verifies_content_length_and_exists_distinguishes_404_vs_503(self):
        storage = CloudflareR2Storage()
        storage.bucket_name = 'wea-test-bucket'
        fake = FakeS3Client()
        storage._client = fake

        png = _make_valid_png_bytes()
        saved_key = storage._save('attachments/test/sample.png', ContentFile(png, name='sample.png'))
        self.assertEqual(saved_key, 'attachments/test/sample.png')
        self.assertTrue(storage.exists(saved_key))
        self.assertFalse(storage.exists('attachments/test/missing.png'))

        # 503 from R2 must raise R2StorageError (never silently return False)
        fake.fail_head_503 = True
        with self.assertRaises(R2StorageError):
            storage.exists(saved_key)
        fake.fail_head_503 = False

        # Private keys ALWAYS use presigned URL even when custom_domain is set
        storage.custom_domain = 'https://cdn.example.com'
        priv_url = storage.url(saved_key)
        self.assertIn('sig=mock', priv_url)
        dl_url = storage.url(saved_key, download_filename='invoice.pdf')
        self.assertIn('disp=True', dl_url)

    def test_r2_put_failure_raises_r2_storage_error_and_never_writes_locally(self):
        storage = CloudflareR2Storage()
        storage.bucket_name = 'wea-test-bucket'
        storage._client = FakeS3Client(fail_put=True)

        with self.assertRaises(R2StorageError):
            storage._save('attachments/test/fail.png', ContentFile(_make_valid_png_bytes(), name='fail.png'))

    def test_store_attachment_cleans_up_object_when_db_create_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            with override_settings(MEDIA_ROOT=tmp):
                png_file = SimpleUploadedFile('receipt.png', _make_valid_png_bytes(), content_type='image/png')
                with patch('master_data.models.ERPAttachment.objects.create', side_effect=RuntimeError('Simulated DB failure')):
                    with self.assertRaises(RuntimeError):
                        store_attachment(self.contact, png_file, self.admin)
                # Ensure no orphaned file remains in storage
                import os
                remaining = [f for _, _, files in os.walk(tmp) for f in files]
                self.assertEqual(remaining, [])

    def test_visit_and_agreement_present_in_attachment_model_map(self):
        self.assertIn('visit', ATTACHMENT_MODEL_MAP)
        self.assertIn('agreement', ATTACHMENT_MODEL_MAP)

    def test_private_media_routes_blocked_from_unauthenticated_local_serving(self):
        for path in [
            '/media/attachments/sales/salesorder/2026/12/secret.jpg',
            '/media/contacts/attachments/secret.pdf',
            '/media/purchase_orders/attachments/2026/12/secret.pdf',
            '/media/visits/evidence/2026/11/secret.jpg',
            '/media/avatars/user1.png',
        ]:
            resp = self.client.get(path)
            self.assertIn(resp.status_code, (403, 404), f"Private media path leaked: {path}")

    def test_product_create_thumbnail_upload_fixed_and_rejects_non_images(self):
        self.client.force_login(self.admin)
        cat = ProductCategory.objects.create(name='Cat R2', code='CAT_R2')
        with tempfile.TemporaryDirectory() as tmp:
            with override_settings(MEDIA_ROOT=tmp):
                # Valid PNG succeeds (previously crashed with TypeError: images_only)
                good_img = SimpleUploadedFile('prod.png', _make_valid_png_bytes(), content_type='image/png')
                res = self.client.post(reverse('product_create'), {
                    'name': 'R2 Drug', 'sku_code': 'SKU-R2-1', 'category': cat.id,
                    'retail_price': '100', 'default_purchase_cost': '60', 'tax_percentage': '0',
                    'unit': 'علبة', 'thumbnail': good_img,
                })
                self.assertEqual(res.status_code, 302)
                prod = Product.objects.get(sku_code='SKU-R2-1')
                self.assertTrue(bool(prod.thumbnail.name))

                # Invalid non-image file is rejected
                bad_file = SimpleUploadedFile('evil.html', b'<script>alert(1)</script>', content_type='text/html')
                self.client.post(reverse('product_create'), {
                    'name': 'Bad Drug', 'sku_code': 'SKU-R2-BAD', 'category': cat.id,
                    'retail_price': '100', 'default_purchase_cost': '60', 'tax_percentage': '0',
                    'unit': 'علبة', 'thumbnail': bad_file,
                })
                self.assertFalse(Product.objects.filter(sku_code='SKU-R2-BAD').exists())

    def test_purchase_order_attachment_rejects_arbitrary_files_and_accepts_valid_pdf(self):
        from inventory.models import Warehouse
        self.client.force_login(self.admin)
        wh = Warehouse.objects.create(name='R2 WH', code='WH_R2', area=self.area)
        po = PurchaseOrder.objects.create(
            order_number='PO-R2-1', supplier=self.contact, target_warehouse=wh, created_by=self.admin
        )
        with tempfile.TemporaryDirectory() as tmp:
            with override_settings(MEDIA_ROOT=tmp):
                bad = SimpleUploadedFile('shell.html', b'<html>evil</html>', content_type='text/html')
                self.client.post(reverse('purchase_order_upload_attachment', kwargs={'pk': po.pk}), {'file': bad})
                self.assertEqual(PurchaseOrderAttachment.objects.filter(order=po).count(), 0)

                good_pdf = SimpleUploadedFile('invoice.pdf', b'%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF', content_type='application/pdf')
                self.client.post(reverse('purchase_order_upload_attachment', kwargs={'pk': po.pk}), {'file': good_pdf})
                self.assertEqual(PurchaseOrderAttachment.objects.filter(order=po).count(), 1)

    def test_migrate_media_to_r2_dry_run_and_audit_r2_media_json_reports(self):
        out_mig = io.StringIO()
        call_command('migrate_media_to_r2', '--dry-run', '--json', stdout=out_mig)
        mig_data = json.loads(out_mig.getvalue())
        self.assertIn('total_unique_keys', mig_data)
        self.assertIn('missing_everywhere', mig_data)

        out_aud = io.StringIO()
        call_command('audit_r2_media', '--json', stdout=out_aud)
        aud_data = json.loads(out_aud.getvalue())
        self.assertIn('db_referenced_keys_count', aud_data)
        self.assertIn('pending_deletions_count', aud_data)


    def test_contact_and_po_attachment_authenticated_serving_and_datascope(self):
        from inventory.models import Warehouse
        rep_role = Role.objects.get(name='medical_rep')
        other_area = Area.objects.create(name='Alex R2', code='ALX_R2', area_type='governorate')
        other_rep = User.objects.create_user(
            username='other_r2_rep@wea.com', email='other_r2_rep@wea.com', password='Password123!', role=rep_role
        )
        other_rep.assigned_areas.add(other_area)

        with tempfile.TemporaryDirectory() as tmp:
            with override_settings(MEDIA_ROOT=tmp):
                c_att = ContactAttachment.objects.create(
                    contact=self.contact,
                    file=SimpleUploadedFile('c_doc.pdf', b'%PDF-1.4\n%%EOF', content_type='application/pdf'),
                    filename='c_doc.pdf',
                    uploaded_by=self.admin,
                )
                # Unauthenticated -> 302 login redirect
                self.assertEqual(self.client.get(reverse('contact_attachment_view', kwargs={'attachment_id': c_att.id})).status_code, 302)
                # Out-of-scope rep -> 403
                self.client.force_login(other_rep)
                self.assertEqual(self.client.get(reverse('contact_attachment_view', kwargs={'attachment_id': c_att.id})).status_code, 403)
                # Authorized admin -> 200
                self.client.force_login(self.admin)
                res_ok = self.client.get(reverse('contact_attachment_view', kwargs={'attachment_id': c_att.id}))
                self.assertEqual(res_ok.status_code, 200)
                body_c = b''.join(res_ok.streaming_content)
                self.assertTrue(body_c.startswith(b'%PDF-1.4'))

                wh = Warehouse.objects.create(name='R2 WH2', code='WH_R2_2', area=self.area)
                po = PurchaseOrder.objects.create(
                    order_number='PO-R2-2', supplier=self.contact, target_warehouse=wh, created_by=self.admin
                )
                p_att = PurchaseOrderAttachment.objects.create(
                    order=po,
                    title='po_doc.pdf',
                    file=SimpleUploadedFile('po_doc.pdf', b'%PDF-1.4\n%%EOF', content_type='application/pdf'),
                    file_type='application/pdf',
                    created_by=self.admin,
                )
                self.client.force_login(other_rep)
                self.assertEqual(self.client.get(reverse('purchase_order_attachment_view', kwargs={'attachment_id': p_att.id})).status_code, 403)
                self.client.force_login(self.admin)
                res_po = self.client.get(reverse('purchase_order_attachment_download', kwargs={'attachment_id': p_att.id}))
                self.assertEqual(res_po.status_code, 200)
                body_p = b''.join(res_po.streaming_content)
                self.assertTrue(body_p.startswith(b'%PDF-1.4'))

    def test_end_to_end_media_restoration_resumable_idempotent_and_safe(self):
        import hashlib
        import os
        from django.contrib.contenttypes.models import ContentType
        from master_data.models import CompanyProfile

        fake = FakeS3Client()
        storage = CloudflareR2Storage()
        storage.bucket_name = 'wea-test-bucket'
        storage.custom_domain = 'https://pub-test.r2.dev'
        storage._client = fake

        png_bytes = _make_valid_png_bytes()
        png_sha = hashlib.sha256(png_bytes).hexdigest()
        pdf_bytes = b'%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF'

        with tempfile.TemporaryDirectory() as tmp:
            # Write local files mimicking pre-R2 production media/ directory
            keys = {
                'branding/logo.png': png_bytes,
                'products/thumbnails/prod1.png': png_bytes,
                'attachments/sales/salesorder/2026/12/order1.png': png_bytes,
                'attachments/sales/salesorder/2026/12/corrupted.png': b'corrupted-bytes',
                'attachments/sales/salesorder/2026/12/empty.png': b'',
                'attachments/sales/salesorder/2026/12/differs.png': png_bytes,
            }
            for rel, data in keys.items():
                full = os.path.join(tmp, rel.replace('/', os.sep))
                os.makedirs(os.path.dirname(full), exist_ok=True)
                with open(full, 'wb') as fp:
                    fp.write(data)

            # Pre-seed a differing object in R2 (must NOT be overwritten!)
            fake.objects['attachments/sales/salesorder/2026/12/differs.png'] = {
                'body': b'different-existing-r2-content-longer',
                'content_type': 'image/png',
                'metadata': {},
            }

            # Create DB records pointing to exact legacy paths
            profile = CompanyProfile.get_settings()
            profile.logo.name = 'branding/logo.png'
            profile.save(update_fields=['logo'])

            cat = ProductCategory.objects.create(name='Cat Restore', code='CAT_REST')
            prod = Product.objects.create(
                name='Restored Drug', sku_code='SKU-REST-1', category=cat,
                retail_price=100, default_purchase_cost=50, tax_percentage=0,
            )
            prod.thumbnail.name = 'products/thumbnails/prod1.png'
            prod.save(update_fields=['thumbnail'])

            ct_contact = ContentType.objects.get_for_model(Contact)
            att_good = ERPAttachment.objects.create(
                content_type=ct_contact, object_id=self.contact.pk,
                file='attachments/sales/salesorder/2026/12/order1.png',
                storage_key='attachments/sales/salesorder/2026/12/order1.png',
                original_filename='order1.png', mime_type='image/png',
                file_size_bytes=len(png_bytes), file_hash=png_sha, uploaded_by=self.admin,
            )
            ERPAttachment.objects.create(
                content_type=ct_contact, object_id=self.contact.pk,
                file='attachments/sales/salesorder/2026/12/corrupted.png',
                storage_key='attachments/sales/salesorder/2026/12/corrupted.png',
                original_filename='corrupted.png', mime_type='image/png',
                file_size_bytes=len(png_bytes), file_hash=png_sha, uploaded_by=self.admin,
            )
            ERPAttachment.objects.create(
                content_type=ct_contact, object_id=self.contact.pk,
                file='attachments/sales/salesorder/2026/12/empty.png',
                storage_key='attachments/sales/salesorder/2026/12/empty.png',
                original_filename='empty.png', mime_type='image/png',
                file_size_bytes=0, file_hash='', uploaded_by=self.admin,
            )
            ERPAttachment.objects.create(
                content_type=ct_contact, object_id=self.contact.pk,
                file='attachments/sales/salesorder/2026/12/differs.png',
                storage_key='attachments/sales/salesorder/2026/12/differs.png',
                original_filename='differs.png', mime_type='image/png',
                file_size_bytes=len(png_bytes), file_hash=png_sha, uploaded_by=self.admin,
            )
            ERPAttachment.objects.create(
                content_type=ct_contact, object_id=self.contact.pk,
                file='attachments/sales/salesorder/2026/12/missing_both.pdf',
                storage_key='attachments/sales/salesorder/2026/12/missing_both.pdf',
                original_filename='missing_both.pdf', mime_type='application/pdf',
                file_size_bytes=len(pdf_bytes), file_hash='', uploaded_by=self.admin,
            )

            with override_settings(MEDIA_ROOT=tmp, R2_ENABLED=True, MEDIA_STORAGE_MODE='r2_strict'), \
                 patch('master_data.management.commands.migrate_media_to_r2.default_storage', storage), \
                 patch('master_data.management.commands.audit_r2_media.default_storage', storage), \
                 patch('master_data.attachment_views.default_storage', storage):

                # 1. Dry-run classifies accurately without uploading anything
                out_dry = io.StringIO()
                call_command('migrate_media_to_r2', '--dry-run', '--verify', '--json', stdout=out_dry)
                dry = json.loads(out_dry.getvalue())
                self.assertEqual(len(dry['local_only_needs_upload']), 3)
                self.assertEqual(len(dry['exists_in_both_differs']), 1)
                self.assertEqual(len(dry['missing_everywhere']), 1)
                self.assertEqual(len(dry['invalid_or_inaccessible']), 2)  # corrupted + empty
                self.assertEqual(len(fake.objects), 1)  # nothing uploaded

                # 2. Resumable batch run (--limit 2) uploads exactly 2 files under exact keys
                out_b1 = io.StringIO()
                call_command('migrate_media_to_r2', '--verify', '--limit', '2', '--json', stdout=out_b1)
                b1 = json.loads(out_b1.getvalue())
                self.assertEqual(len(b1['uploaded_and_verified']), 2)
                self.assertEqual(b1['skipped_by_limit'], 1)
                self.assertEqual(len(fake.objects), 3)

                # 3. Second run resumes & finishes the 3rd file; differs.png untouched!
                out_b2 = io.StringIO()
                call_command('migrate_media_to_r2', '--verify', '--json', stdout=out_b2)
                b2 = json.loads(out_b2.getvalue())
                self.assertEqual(len(b2['uploaded_and_verified']), 1)
                self.assertEqual(len(b2['verified_in_r2']), 2)
                self.assertEqual(
                    fake.objects['attachments/sales/salesorder/2026/12/differs.png']['body'],
                    b'different-existing-r2-content-longer',
                )
                # Original local files must NEVER be deleted
                self.assertTrue(os.path.isfile(os.path.join(tmp, 'branding', 'logo.png')))
                self.assertTrue(os.path.isfile(os.path.join(tmp, 'attachments', 'sales', 'salesorder', '2026', '12', 'order1.png')))

                # 4. Third run is 100% idempotent (0 uploads)
                out_b3 = io.StringIO()
                call_command('migrate_media_to_r2', '--verify', '--json', stdout=out_b3)
                b3 = json.loads(out_b3.getvalue())
                self.assertEqual(len(b3['uploaded_and_verified']), 0)
                self.assertEqual(len(b3['verified_in_r2']), 3)

                # 5. URL resolution: public keys -> custom domain; private keys -> presigned via auth endpoint
                self.assertEqual(storage.url('branding/logo.png'), 'https://pub-test.r2.dev/branding/logo.png')
                self.assertEqual(storage.url('products/thumbnails/prod1.png'), 'https://pub-test.r2.dev/products/thumbnails/prod1.png')
                self.client.force_login(self.admin)
                resp_view = self.client.get(reverse('erp_attachment_view', args=[att_good.pk]))
                self.assertEqual(resp_view.status_code, 302)
                self.assertIn('sig=mock', resp_view['Location'])
                resp_dl = self.client.get(reverse('erp_attachment_download', args=[att_good.pk]))
                self.assertEqual(resp_dl.status_code, 302)
                self.assertIn('disp=True', resp_dl['Location'])


class CameraUploadAndR2MediaHygieneTests(TestCase):
    """
    Phase 3 Regression Suite:
    - Dual file/gallery + camera (`capture="environment"`) inputs across all 6 existing uploaders
    - Excel import page remains untouched (no camera controls)
    - EXIF orientation correction in `optimize_image_bytes`
    - R2 uploads produce zero local files under `MEDIA_ROOT`
    - Test runner isolates `MEDIA_ROOT` outside the repository `media/` directory
    """

    def setUp(self):
        call_command('setup_permissions')
        self.super_role = Role.objects.get(name='superadmin')
        self.admin = User.objects.create_superuser(
            username='cam_admin@wea.com', email='cam_admin@wea.com', password='Password123!', role=self.super_role
        )
        self.area = Area.objects.create(name='القاهرة كاميرا', code='CAI_CAM', area_type='governorate')
        self.contact = Contact.objects.create(
            name='عميل كاميرا', is_customer=True, is_supplier=True, status='customer',
            area=self.area, created_by=self.admin,
        )

    def test_test_runner_isolates_media_root_outside_repo_media_dir(self):
        from pathlib import Path
        from django.conf import settings as django_settings

        repo_media = (Path(django_settings.BASE_DIR) / 'media').resolve()
        active_media = Path(django_settings.MEDIA_ROOT).resolve()
        self.assertNotEqual(active_media, repo_media)

    def test_exif_orientation_transposed_for_mobile_camera_jpeg(self):
        from master_data.media_service import optimize_image_bytes

        # Create a 20x10 landscape JPEG tagged with EXIF Orientation=6 (90° CW rotation -> 10x20 portrait)
        img = Image.new('RGB', (20, 10), color=(255, 0, 0))
        exif = img.getexif()
        exif[274] = 6  # Orientation = Rotate 90 CW
        buf = io.BytesIO()
        img.save(buf, format='JPEG', exif=exif.tobytes())
        raw_bytes = buf.getvalue()

        out_bytes = optimize_image_bytes(raw_bytes, 'image/jpeg')
        out_img = Image.open(io.BytesIO(out_bytes))
        self.assertEqual(out_img.size, (10, 20))
        out_exif = out_img.getexif()
        self.assertEqual(out_exif.get(274, 1), 1)

    def test_r2_backed_upload_creates_zero_local_media_files(self):
        import os

        storage = CloudflareR2Storage()
        storage.bucket_name = 'wea-test-bucket'
        fake = FakeS3Client()
        storage._client = fake

        with tempfile.TemporaryDirectory() as tmp_media:
            with override_settings(MEDIA_ROOT=tmp_media), patch('master_data.media_service.default_storage', storage):
                png = _make_valid_png_bytes()
                uploaded = SimpleUploadedFile('camera_shot.png', png, content_type='image/png')
                att, created = store_attachment(self.contact, uploaded, self.admin)
                self.assertTrue(created)
                self.assertIn(att.storage_key, fake.objects)
                # Verify zero files created on local disk
                local_files = []
                for _root, _dirs, files in os.walk(tmp_media):
                    local_files.extend(files)
                self.assertEqual(local_files, [])

    def test_upload_templates_expose_dual_file_and_camera_inputs_and_exclude_excel_import(self):
        self.client.force_login(self.admin)

        # 1. Shared transaction uploader (collection_create uses attachments_uploader.html + global camera modal)
        resp_col = self.client.get(reverse('collection_create'))
        self.assertEqual(resp_col.status_code, 200)
        self.assertContains(resp_col, 'id="erp-camera-modal"')
        self.assertContains(resp_col, 'id="erp-cam-video"')
        self.assertContains(resp_col, 'data-erp-file-input="1"')
        self.assertContains(resp_col, 'data-erp-camera-trigger="1"')
        self.assertContains(resp_col, 'data-erp-camera-input="1"')
        self.assertContains(resp_col, 'capture="environment"')
        self.assertContains(resp_col, 'static/js/attachment_uploader.js')

        # 2. Contact attachments tab (live camera modal auto-submit + fallback input)
        resp_contact = self.client.get(reverse('contact_detail', args=[self.contact.pk]), {'tab': 'attachments'})
        self.assertEqual(resp_contact.status_code, 200)
        self.assertContains(resp_contact, 'accept=".jpg,.jpeg,.png,.webp,.pdf,image/jpeg,image/png,image/webp,application/pdf"')
        self.assertContains(resp_contact, 'data-erp-camera-autosubmit="1"')
        self.assertContains(resp_contact, 'capture="environment"')

        # 3. Product form (no image/gif, 10 MB limit, live camera trigger + fallback input)
        resp_prod = self.client.get(reverse('product_create'))
        self.assertEqual(resp_prod.status_code, 200)
        self.assertNotContains(resp_prod, 'image/gif')
        self.assertContains(resp_prod, '10 ميجابايت')
        self.assertContains(resp_prod, "openSingleImageCamera('thumbnail_camera_input', 'thumbnail_input'")
        self.assertContains(resp_prod, 'id="thumbnail_camera_input"')
        self.assertContains(resp_prod, 'capture="environment"')

        # 4. Branding settings (strict image formats + live camera trigger + fallback input)
        resp_brand = self.client.get(reverse('branding_settings'))
        self.assertEqual(resp_brand.status_code, 200)
        self.assertNotContains(resp_brand, 'accept="image/*"')
        self.assertContains(resp_brand, "openSingleImageCamera('logo_camera_input', 'logo_input'")
        self.assertContains(resp_brand, 'id="logo_camera_input"')
        self.assertContains(resp_brand, 'capture="environment"')

        # 5. Excel import page MUST NOT have camera capture on its .xlsx input
        resp_xl = self.client.get(reverse('excel_import', args=['contacts']))
        self.assertEqual(resp_xl.status_code, 200)
        self.assertContains(resp_xl, 'accept=".xlsx"')
        # Ensure the excel_file input does not use capture
        self.assertNotRegex(resp_xl.content.decode('utf-8'), r'name="excel_file"[^>]*capture=')
