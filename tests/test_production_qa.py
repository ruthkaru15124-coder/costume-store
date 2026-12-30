import unittest
import os
import sys
import json
from PIL import Image

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from config import ProductionConfig, DevelopmentConfig
from app import app, init_application_database
from models import db, Product, Category, ProductVariant, ProductImage
from seed_costume_data import seed_database
from tests.test_isolation_helper import setup_isolated_test_db, teardown_isolated_test_db, assert_not_production_db

class ProductionQATestCase(unittest.TestCase):
    def setUp(self):
        self.app = app
        self.temp_db = setup_isolated_test_db(self.app)
        assert_not_production_db(self.app)
        self.app_context = self.app.app_context()
        self.app_context.push()

    def tearDown(self):
        self.app_context.pop()
        teardown_isolated_test_db(self.temp_db, self.app)

    # ---------------------------------------------------------
    # 1. DATABASE URL SCHEME REJECTION & ENFORCEMENT
    # ---------------------------------------------------------
    def test_database_url_validation_unsupported_schemes(self):
        """Verify ProductionConfig.validate() strictly rejects non-PostgreSQL URLs."""
        valid_secret = "a" * 32 + "Z1!xyz9876543210_Entropy"

        # SQLite should be strictly rejected in production
        with self.assertRaises(RuntimeError) as ctx:
            ProductionConfig.validate(
                database_url="sqlite:///instance/costume_store.db",
                secret_key=valid_secret
            )
        self.assertIn("DATABASE_URL points to SQLite", str(ctx.exception))

        # MySQL should be rejected
        with self.assertRaises(RuntimeError) as ctx:
            ProductionConfig.validate(
                database_url="mysql://user:pass@localhost/costumedb",
                secret_key=valid_secret
            )
        self.assertIn("DATABASE_URL uses unsupported database scheme 'mysql'", str(ctx.exception))

        # Oracle/MSSQL/etc. should be rejected
        with self.assertRaises(RuntimeError) as ctx:
            ProductionConfig.validate(
                database_url="oracle://user:pass@localhost/costumedb",
                secret_key=valid_secret
            )
        self.assertIn("DATABASE_URL uses unsupported database scheme 'oracle'", str(ctx.exception))

        # Valid PostgreSQL URLs should pass validation
        ProductionConfig.validate(
            database_url="postgresql://usr:secret_pass123@ep-cool-db.us-east-2.aws.neon.tech/costumes_prod?sslmode=require",
            secret_key=valid_secret
        )
        ProductionConfig.validate(
            database_url="postgres://user:pass@postgres.render.com/costumestore",
            secret_key=valid_secret
        )
        ProductionConfig.validate(
            database_url="postgresql+psycopg2://user:pass@10.0.0.1:5432/costumestore",
            secret_key=valid_secret
        )

    # ---------------------------------------------------------
    # 2. CRYPTOGRAPHIC SECRET KEY STRENGTH VALIDATION
    # ---------------------------------------------------------
    def test_secret_key_validation(self):
        """Verify ProductionConfig.validate() enforces minimum length, entropy, and rejects placeholders."""
        valid_db = "postgresql://usr:pass@localhost/db"

        # Missing or empty
        with self.assertRaises(RuntimeError):
            ProductionConfig.validate(database_url=valid_db, secret_key="")

        # Too short (< 32 chars)
        with self.assertRaises(RuntimeError) as ctx:
            ProductionConfig.validate(database_url=valid_db, secret_key="short_key_12345")
        self.assertIn("at least 32 characters", str(ctx.exception))

        # Placeholder keyword rejected
        with self.assertRaises(RuntimeError) as ctx:
            ProductionConfig.validate(
                database_url=valid_db,
                secret_key="REPLACE_WITH_CRYPTOGRAPHICALLY_SECURE_RANDOM_KEY_MIN_32_CHARS"
            )
        self.assertIn("insecure default/placeholder words", str(ctx.exception))

        # Low entropy (e.g. repeated character)
        with self.assertRaises(RuntimeError) as ctx:
            ProductionConfig.validate(database_url=valid_db, secret_key="a" * 40)
        self.assertIn("insufficient character variety", str(ctx.exception))

    # ---------------------------------------------------------
    # 3. ADMIN PASSWORD DECOUPLING FROM PRODUCTION CONFIG
    # ---------------------------------------------------------
    def test_admin_password_validation(self):
        """Verify ProductionConfig does not require ADMIN_PASSWORD environment variable or admin_pass arg."""
        from app import validate_password_strength
        valid_db = "postgresql://usr:pass@localhost/db"
        valid_secret = "a" * 32 + "Z1!xyz9876543210_Entropy"

        # Ensure os.environ has NO ADMIN_PASSWORD
        old_val = os.environ.pop("ADMIN_PASSWORD", None)
        try:
            # ProductionConfig.validate must succeed without ADMIN_PASSWORD
            ProductionConfig.validate(database_url=valid_db, secret_key=valid_secret)

            # Legitimate password strength validation for user-entered passwords is preserved via script
            with self.assertRaises(ValueError):
                validate_password_strength("short")
            with self.assertRaises(ValueError):
                validate_password_strength("onlyletters")
            with self.assertRaises(ValueError):
                validate_password_strength("123456789")
            self.assertTrue(validate_password_strength("ValidPass123!"))
        finally:
            if old_val is not None:
                os.environ["ADMIN_PASSWORD"] = old_val

    # ---------------------------------------------------------
    # 4. DATABASE INITIALIZATION & FAST-FAIL IN PRODUCTION
    # ---------------------------------------------------------
    def test_database_initialization_fast_fail(self):
        """Verify production initialization raises when database or seeding fails."""
        # Create dummy app simulating production with broken DB URL
        from flask import Flask
        dummy_app = Flask("test_fail")
        dummy_app.config['ENV'] = 'production'
        dummy_app.config['SQLALCHEMY_DATABASE_URI'] = 'postgresql://invalid_user:invalid_pass@127.0.0.1:59999/nonexistent'
        dummy_app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

        # Should fail fast and raise in production instead of silently swallowing error
        with self.assertRaises(Exception):
            init_application_database(dummy_app)

    # ---------------------------------------------------------
    # 5. CATALOGUE SEEDING COMPLETENESS & IDEMPOTENCY
    # ---------------------------------------------------------
    def test_catalogue_seeding_completeness_and_idempotency(self):
        """Verify seeding completes with 26 active products and runs idempotently without duplicates."""
        initial_active_count = Product.query.filter_by(is_active=True).count()
        self.assertEqual(initial_active_count, 26, "Expected exactly 26 active traditional products")

        # Re-run seed_database to verify idempotency
        seed_database()

        post_active_count = Product.query.filter_by(is_active=True).count()
        self.assertEqual(post_active_count, 26, "Seeding must not duplicate active products")

        # Verify all 26 active products have variants and primary images
        active_products = Product.query.filter_by(is_active=True).all()
        for p in active_products:
            self.assertTrue(p.images, f"Product {p.sku} missing image relationships")
            self.assertTrue(p.primary_image, f"Product {p.sku} missing primary image")
            self.assertGreater(len(p.variants), 0, f"Product {p.sku} has no variants")

    # ---------------------------------------------------------
    # 6. PRODUCT IMAGE VISUAL ACCURACY & METADATA AUDIT
    # ---------------------------------------------------------
    def test_product_image_visual_accuracy_audit(self):
        """Programmatically audit all 26 active product images on disk and compare with metadata."""
        metadata_path = os.path.join(self.app.root_path, 'antigravity_files', 'reports', 'image_audit_metadata.json')
        if not os.path.exists(metadata_path):
            metadata_path = os.path.join(self.app.root_path, 'image_audit_metadata.json')
        self.assertTrue(os.path.exists(metadata_path), "image_audit_metadata.json must exist")

        with open(metadata_path, 'r', encoding='utf-8') as f:
            metadata = json.load(f)

        self.assertEqual(len(metadata), 26, "image_audit_metadata.json must have 26 verified entries")

        active_products = Product.query.filter_by(is_active=True).all()
        meta_by_filename = {item['filename']: item for item in metadata}

        for prod in active_products:
            filename = prod.primary_image.split('/')[-1]
            self.assertIn(filename, meta_by_filename, f"Product image {filename} missing from audit metadata")
            audit_item = meta_by_filename[filename]

            # Verify image file exists on disk
            rel_path = prod.primary_image.replace('/static/', '').replace('static/', '')
            disk_path = os.path.join(self.app.root_path, 'static', rel_path)
            self.assertTrue(os.path.isfile(disk_path), f"File {disk_path} does not exist on disk")

            # Check file size (> 10KB to ensure high quality)
            file_size = os.path.getsize(disk_path)
            self.assertGreater(file_size, 10000, f"Image {disk_path} appears corrupted or too small ({file_size} bytes)")

            # Check image integrity with PIL
            with Image.open(disk_path) as img:
                img.verify()
                self.assertIn(img.format.upper(), ['JPEG', 'PNG', 'WEBP'])

            # Verify garment attributes alignment
            self.assertEqual(prod.name, audit_item['name'])
            self.assertEqual(audit_item['status'], 'VERIFIED_ACCURATE')
            self.assertTrue(len(audit_item['visual_match']) > 20)
            self.assertTrue(len(audit_item['source_url']) > 5)

if __name__ == '__main__':
    unittest.main()
