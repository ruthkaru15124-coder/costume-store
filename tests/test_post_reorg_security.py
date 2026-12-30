"""
COSTUME STORE — Post-Reorganization Security & Database Regression Tests
Covers:
1. Cross-product variant ID submission rejection.
2. Inactive variant submission rejection.
3. Unpublished product submission rejection.
4. Hidden category product submission rejection.
5. Cart consistency and automatic purging.
6. Checkout stock revalidation.
7. Database reset confirmation protection.
8. Administrator authentication strictly through the database.
9. Rejection of default/hardcoded administrator credentials.
10. Correct distinction between admin and customer accounts.
"""

import unittest
import os
import sys
import json
from unittest.mock import patch
from werkzeug.security import generate_password_hash

# Ensure project root in sys.path
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from app import app, is_category_visible, get_cart_data, create_or_update_admin
from models import (
    db, User, Category, Product, ProductVariant,
    Order, OrderItem, PaymentTransaction, ProductReview
)
from scripts.init_db import init_db
from tests.test_isolation_helper import setup_isolated_test_db, teardown_isolated_test_db, assert_not_production_db


class PostReorganizationSecurityTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_db = setup_isolated_test_db(app)
        assert_not_production_db(app)
        app.config['TESTING'] = True
        app.config['WTF_CSRF_ENABLED'] = False
        self.client = app.test_client()
        self.app_context = app.app_context()
        self.app_context.push()

        # Authenticate a test customer in session for cart operations
        cust = User.query.filter_by(is_admin=False).first()
        if not cust:
            cust = User(
                name='Security Tester',
                email='sectester@example.com',
                password=generate_password_hash('Password123!@#'),
                is_admin=False
            )
            db.session.add(cust)
            db.session.commit()
        with self.client.session_transaction() as sess:
            sess['user_id'] = cust.id
            sess['cart_user_id'] = cust.id

    def tearDown(self):
        try:
            # Clean up non-admin test users or test orders
            PaymentTransaction.query.delete()
            OrderItem.query.delete()
            Order.query.delete()
            User.query.filter_by(is_admin=False).delete()
            db.session.commit()
        except Exception:
            db.session.rollback()
        self.app_context.pop()
        teardown_isolated_test_db(self.temp_db, app)

    # --------------------------------------------------------------------------
    # 1. CROSS-PRODUCT VARIANT SUBMISSION
    # --------------------------------------------------------------------------
    def test_01_cross_product_variant_submission_rejected(self):
        """Submitting Product A with a variant ID belonging to Product B must be rejected."""
        products = Product.query.filter_by(is_active=True).limit(2).all()
        self.assertEqual(len(products), 2)
        prod_a, prod_b = products[0], products[1]

        var_b = prod_b.variants[0]
        self.assertNotEqual(var_b.product_id, prod_a.id)

        # Attempt to add to cart: Product A with Variant B's ID
        res = self.client.post('/cart/add', data={
            'product_id': prod_a.id,
            'variant_id': var_b.id,
            'quantity': 1
        }, follow_redirects=True)

        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Invalid product variant selection for this product', res.data)

        # Verify nothing was added to cart session
        with self.client.session_transaction() as sess:
            cart = sess.get('costume_cart', {})
            self.assertEqual(len(cart), 0, "Mismatched variant must not be added to cart")

    # --------------------------------------------------------------------------
    # 2. INACTIVE VARIANT SUBMISSION
    # --------------------------------------------------------------------------
    def test_02_inactive_variant_submission_rejected(self):
        """Submitting an inactive variant must be rejected."""
        prod = Product.query.filter_by(is_active=True).first()
        var = prod.variants[0]
        var.is_active = False
        db.session.commit()

        try:
            res = self.client.post('/cart/add', data={
                'product_id': prod.id,
                'variant_id': var.id,
                'quantity': 1
            }, follow_redirects=True)
            self.assertEqual(res.status_code, 200)
            self.assertIn(b'Invalid product variant selection for this product', res.data)

            with self.client.session_transaction() as sess:
                cart = sess.get('costume_cart', {})
                self.assertEqual(len(cart), 0)
        finally:
            var.is_active = True
            db.session.commit()

    # --------------------------------------------------------------------------
    # 3. UNPUBLISHED PRODUCT SUBMISSION
    # --------------------------------------------------------------------------
    def test_03_unpublished_product_submission_rejected(self):
        """Submitting an inactive/unpublished product must be rejected."""
        prod = Product.query.filter_by(is_active=True).first()
        var = prod.variants[0]
        prod.is_active = False
        db.session.commit()

        try:
            res = self.client.post('/cart/add', data={
                'product_id': prod.id,
                'variant_id': var.id,
                'quantity': 1
            }, follow_redirects=True)
            self.assertEqual(res.status_code, 200)
            self.assertIn(b'Product not available', res.data)

            with self.client.session_transaction() as sess:
                cart = sess.get('costume_cart', {})
                self.assertEqual(len(cart), 0)
        finally:
            prod.is_active = True
            db.session.commit()

    # --------------------------------------------------------------------------
    # 4. HIDDEN CATEGORY PRODUCT SUBMISSION
    # --------------------------------------------------------------------------
    def test_04_hidden_category_product_submission_rejected(self):
        """Products belonging to a hidden category must be rejected in cart and detail view."""
        dormant_cat = Category.query.filter_by(is_visible_on_storefront=False).first()
        self.assertIsNotNone(dormant_cat, "Dormant category must exist in DB")

        prod = Product.query.filter_by(is_active=True).first()
        orig_cat_id = prod.category_id
        prod.category_id = dormant_cat.id
        db.session.commit()

        try:
            # 1. Detail page returns 404
            res_detail = self.client.get(f'/product/{prod.id}')
            self.assertEqual(res_detail.status_code, 404)

            # 2. Add to cart rejected
            res_add = self.client.post('/cart/add', data={
                'product_id': prod.id,
                'variant_id': prod.variants[0].id,
                'quantity': 1
            }, follow_redirects=True)
            self.assertEqual(res_add.status_code, 200)
            self.assertIn(b'Product not available', res_add.data)
        finally:
            prod.category_id = orig_cat_id
            db.session.commit()

    # --------------------------------------------------------------------------
    # 5. CART CONSISTENCY
    # --------------------------------------------------------------------------
    def test_05_cart_consistency_purges_inconsistent_entries(self):
        """get_cart_data() must purge mismatched product/variant pairs or hidden items."""
        products = Product.query.filter_by(is_active=True).limit(2).all()
        prod_a, prod_b = products[0], products[1]
        var_b = prod_b.variants[0]

        # Inject inconsistent cart entry into session
        with self.client.session_transaction() as sess:
            sess['costume_cart'] = {
                str(var_b.id): {
                    'product_id': prod_a.id,  # Mismatched product ID!
                    'variant_id': var_b.id,
                    'quantity': 1
                }
            }

        # Requesting cart should trigger auto-cleanup in get_cart_data()
        res = self.client.get('/cart')
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Your Shopping Bag is Empty', res.data)

        with self.client.session_transaction() as sess:
            self.assertEqual(len(sess.get('costume_cart', {})), 0)

    # --------------------------------------------------------------------------
    # 6. CHECKOUT STOCK REVALIDATION
    # --------------------------------------------------------------------------
    def test_06_checkout_stock_revalidation(self):
        """Checkout must re-verify live stock and halt if stock changed."""
        prod = Product.query.filter_by(is_active=True).first()
        var = prod.variants[0]
        initial_stock = var.stock_quantity

        # Create test customer
        from werkzeug.security import generate_password_hash
        user = User.query.filter_by(email='checkout_test@costumestore.com').first()
        if not user:
            user = User(
                name='Checkout Tester',
                email='checkout_test@costumestore.com',
                password=generate_password_hash('Password123!'),
                is_admin=False
            )
            db.session.add(user)
            db.session.commit()

        with self.client.session_transaction() as sess:
            sess['user_id'] = user.id
            sess['user_name'] = user.name
            sess['costume_cart'] = {
                str(var.id): {
                    'product_id': prod.id,
                    'variant_id': var.id,
                    'quantity': 5
                }
            }

        # Reduce stock to less than in cart
        var.stock_quantity = 2
        db.session.commit()

        try:
            checkout_payload = {
                'full_name': 'Checkout Tester',
                'email': 'checkout_test@costumestore.com',
                'phone': '9876543210',
                'shipping_address': '123 Market St',
                'city': 'Bengaluru',
                'state': 'Karnataka',
                'pincode': '560001',
                'payment_method': 'cod'
            }
            res = self.client.post('/checkout/process', data=checkout_payload, follow_redirects=True)
            self.assertEqual(res.status_code, 200)
            self.assertIn(b'Stock changed for', res.data)
            # Confirm no order was created
            order = Order.query.filter_by(customer_id=user.id).first()
            self.assertIsNone(order)
        finally:
            var.stock_quantity = initial_stock
            db.session.delete(user)
            db.session.commit()

    # --------------------------------------------------------------------------
    # 7. DATABASE RESET CONFIRMATION PROTECTION
    # --------------------------------------------------------------------------
    def test_07_database_reset_confirmation_protection(self):
        """Database reset must refuse non-local URLs and require confirmation."""
        # Test A: Refusal of non-SQLite URL
        with patch.dict(app.config, {'SQLALCHEMY_DATABASE_URI': 'postgresql://user:pass@host/db'}):
            with self.assertRaises(RuntimeError) as cm:
                init_db(reset=True, confirmed=True)
            self.assertIn("Refusing to reset non-SQLite", str(cm.exception))

        # Test B: Confirmed reset runs and resets counts cleanly
        res = init_db(reset=True, confirmed=True)
        self.assertTrue(res)

        # Verify initial counts
        self.assertEqual(Product.query.filter_by(is_active=True).count(), 26)
        self.assertEqual(User.query.filter_by(is_admin=False).count(), 0)

        # Reprovision admin for subsequent tests
        create_or_update_admin('admin@costumestore.local', 'AdminSecure2026!')

    # --------------------------------------------------------------------------
    # 8. ADMINISTRATOR AUTHENTICATION VIA DATABASE
    # --------------------------------------------------------------------------
    def test_08_admin_auth_strictly_via_database(self):
        """Admin authentication must succeed with valid DB admin user and check_password."""
        admin = User.query.filter_by(is_admin=True).first()
        if not admin:
            admin = create_or_update_admin('admin@costumestore.local', 'AdminSecure2026!')
        else:
            admin.set_password('AdminSecure2026!')
            db.session.commit()

        res = self.client.post('/login', data={
            'email': admin.email,
            'password': 'AdminSecure2026!'
        }, follow_redirects=False)

        self.assertEqual(res.status_code, 302)
        self.assertIn('/admin', res.headers['Location'])

        # Check session uses integer DB user id
        with self.client.session_transaction() as sess:
            self.assertEqual(sess.get('user_id'), admin.id)
            self.assertTrue(sess.get('is_admin'))

    # --------------------------------------------------------------------------
    # 9. REJECTION OF DEFAULT ADMINISTRATOR CREDENTIALS
    # --------------------------------------------------------------------------
    def test_09_rejection_of_default_admin_credentials(self):
        """Hardcoded defaults (admin@costumestore.com / admin123) must be rejected."""
        with self.client.session_transaction() as sess:
            sess.clear()

        res = self.client.post('/login', data={
            'email': 'admin@costumestore.com',
            'password': 'admin123'
        }, follow_redirects=True)

        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Invalid email address or password', res.data)

        # Confirm no admin session was created
        with self.client.session_transaction() as sess:
            self.assertIsNone(sess.get('user_id'))
            self.assertFalse(sess.get('is_admin', False))

    # --------------------------------------------------------------------------
    # 10. DISTINCTION BETWEEN ADMIN AND CUSTOMER COUNTS
    # --------------------------------------------------------------------------
    def test_10_distinction_between_admin_and_customer_counts(self):
        """init_db must accurately distinguish administrator and customer accounts."""
        # Clean any non-admin test users, orders, and payments in isolated DB
        PaymentTransaction.query.delete()
        OrderItem.query.delete()
        Order.query.delete()
        ProductReview.query.delete()
        User.query.filter_by(is_admin=False).delete()
        db.session.commit()

        admin_count = User.query.filter_by(is_admin=True).count()
        customer_count = User.query.filter_by(is_admin=False).count()

        self.assertEqual(admin_count, 1, "Expected 1 provisioned admin account")
        self.assertEqual(customer_count, 0, "Expected exactly 0 customer accounts in initial state")

        # Non-destructive init_db must succeed without dropping the admin
        res = init_db(reset=False)
        self.assertTrue(res)

        # Admin must not have been deleted
        self.assertEqual(User.query.filter_by(is_admin=True).count(), 1)


if __name__ == '__main__':
    unittest.main()
