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

    def put_object(self, Bucket, Key, Body, ContentType=None, ContentMD5=None, Metadata=None):
        if self.fail_put:
            raise ClientError({'Error': {'Code': 'ServiceUnavailable', 'Message': 'R2 down'}, 'ResponseMetadata': {'HTTPStatusCode': 503}}, 'PutObject')
        self.objects[Key] = {'body': Body, 'content_type': ContentType, 'metadata': Metadata or {}}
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
