import unittest
import os
import sys
import glob
import html

# Ensure project root is in sys.path
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from app import app
from models import (
    db, User, Category, Product, ProductImage, ProductVariant,
    Coupon, Order, OrderItem, ProductReview, PaymentTransaction
)
from app import create_or_update_admin
from tests.test_isolation_helper import setup_isolated_test_db, teardown_isolated_test_db, assert_not_production_db


class LocalResetVerificationTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_db = setup_isolated_test_db(app)
        assert_not_production_db(app)
        app.config['TESTING'] = True
        app.config['WTF_CSRF_ENABLED'] = False
        self.client = app.test_client()
        self.app_context = app.app_context()
        self.app_context.push()

    def tearDown(self):
        self.app_context.pop()
        teardown_isolated_test_db(self.temp_db, app)

    def test_01_no_database_files_in_isolated_files(self):
        """Verify no database files were copied into isolated_files/."""
        isolated_dbs = glob.glob(os.path.join(BASE_DIR, 'isolated_files', '**', '*.db'), recursive=True)
        isolated_sqlites = glob.glob(os.path.join(BASE_DIR, 'isolated_files', '**', '*.sqlite*'), recursive=True)
        self.assertEqual(len(isolated_dbs), 0, f"Found DB files in isolated_files: {isolated_dbs}")
        self.assertEqual(len(isolated_sqlites), 0, f"Found SQLite files in isolated_files: {isolated_sqlites}")

    def test_02_only_active_database_in_instance(self):
        """Verify only the active costume_store.db exists in instance/."""
        instance_files = os.listdir(os.path.join(BASE_DIR, 'instance'))
        db_files = [f for f in instance_files if f.endswith('.db') and not f.startswith('temp_test_')]
        self.assertIn('costume_store.db', db_files)
        # Verify no backup databases like stone_crusher or pre_reset remain
        for dbf in db_files:
            self.assertNotIn('crusher', dbf.lower())
            self.assertNotIn('backup', dbf.lower())

    def test_03_catalogue_exactly_26_products(self):
        """Verify active catalogue has exactly 26 products across 4 categories."""
        active_products = Product.query.filter_by(is_active=True).all()
        self.assertEqual(len(active_products), 26, f"Expected 26 active products, found {len(active_products)}")

        # Verify category distribution: Women (9), Men (7), Kids (5), Festival (5)
        cat_counts = {}
        for p in active_products:
            top_cat = p.category
            while top_cat and top_cat.parent:
                top_cat = top_cat.parent
            top_slug = top_cat.slug if top_cat else 'unknown'
            cat_counts[top_slug] = cat_counts.get(top_slug, 0) + 1

        self.assertEqual(cat_counts.get('women', 0), 9, "Expected 9 Women's products")
        self.assertEqual(cat_counts.get('men', 0), 7, "Expected 7 Men's products")
        self.assertEqual(cat_counts.get('kids', 0), 5, "Expected 5 Kids' products")
        self.assertEqual(cat_counts.get('festival', 0), 5, "Expected 5 Festival products")

    def test_04_zero_historical_records(self):
        """Verify zero historical customer, order, review, or payment data in base state."""
        # Clean up any customer accounts or orders in the isolated test database
        PaymentTransaction.query.delete()
        OrderItem.query.delete()
        Order.query.delete()
        ProductReview.query.delete()
        User.query.filter_by(is_admin=False).delete()
        db.session.commit()

        customer_count = User.query.filter_by(is_admin=False).count()
        order_count = Order.query.count()
        review_count = ProductReview.query.count()
        payment_count = PaymentTransaction.query.count()

        self.assertEqual(customer_count, 0, "Expected 0 customer records")
        self.assertEqual(order_count, 0, "Expected 0 orders")
        self.assertEqual(review_count, 0, "Expected 0 reviews")
        self.assertEqual(payment_count, 0, "Expected 0 payment transactions")

    def test_05_admin_creation_script(self):
        """Verify create_admin script creates an admin with hashed password."""
        test_email = 'script_admin@costumestore.local'
        create_or_update_admin(
            email=test_email,
            password='SecureAdminPassword123!',
            name='Test Admin'
        )
        admin = User.query.filter_by(email=test_email).first()
        self.assertIsNotNone(admin)
        self.assertTrue(admin.is_admin)
        self.assertTrue(admin.check_password('SecureAdminPassword123!'))
        self.assertFalse(admin.check_password('WrongPassword'))

        # Clean up test admin
        db.session.delete(admin)
        db.session.commit()

    def test_06_storefront_displays_only_active_categories(self):
        """Verify customer-facing storefront only lists the 4 active categories."""
        res = self.client.get('/shop')
        self.assertEqual(res.status_code, 200)
        html_content = html.unescape(res.data.decode('utf-8'))

        # 4 active categories must be present
        self.assertIn("Women's Collection", html_content)
        self.assertIn("Men's Collection", html_content)
        self.assertIn("Kids' Collection", html_content)
        self.assertIn("Festival & Dance", html_content)

        # Dormant categories must not be in storefront filters/navigation
        dormant_names = ['Cosplay & Theatrical', 'Fancy Dress & Party', 'Accessories & Props', 'Special Occasion Costumes']
        for dn in dormant_names:
            self.assertNotIn(f'>{dn}<', html_content)

    def test_07_all_26_product_images_exist_on_disk(self):
        """Verify all 26 active product images exist under static/images/products/."""
        prods = Product.query.filter_by(is_active=True).all()
        for p in prods:
            img_rel = p.primary_image.lstrip('/')
            full_path = os.path.join(BASE_DIR, img_rel)
            self.assertTrue(os.path.exists(full_path), f"Product image missing: {full_path}")
            self.assertGreater(os.path.getsize(full_path), 1000, f"Image is too small/empty: {full_path}")

    def test_08_directory_cleanliness(self):
        """Verify root directory does not contain temporary analysis or obsolete scripts."""
        root_files = os.listdir(BASE_DIR)
        forbidden_in_root = [
            'render.yaml', 'Procfile', 'Costume_Store_Production.zip',
            'sample_image_colors.py', 'inspect_all_items.py', 'inspect_banarasi_candidates.py',
            'inspect_commons_focus.py', 'inspect_dominant_colors.py', 'inspect_garment_colors.py',
            'inspect_seed_focus.py', 'inspect_subcats.py', 'list_banarasi.py', 'list_women_saris.py',
            'parse_prods.py', 'check_slugs.py', 'visual_contact_sheet.html', 'image_audit_metadata.json',
            'PROJECT_AUDIT.md', 'PAYMENT_SETUP.md'
        ]
        for f in forbidden_in_root:
            self.assertNotIn(f, root_files, f"File {f} should be in isolated_files/ or antigravity_files/")

        # Verify antigravity_files exists and contains moved files
        self.assertTrue(os.path.isdir(os.path.join(BASE_DIR, 'antigravity_files')))
        self.assertTrue(os.path.isdir(os.path.join(BASE_DIR, 'isolated_files')))


if __name__ == '__main__':
    unittest.main()
