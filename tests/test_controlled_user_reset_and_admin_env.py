"""
Comprehensive Test Suite for Controlled User Reset and Environment-Based Admin Provisioning
Tests all 15 scenarios specified in Section 6 using an isolated ephemeral database.
"""
import unittest
import os
import sys
import sqlite3
from werkzeug.security import check_password_hash

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from app import app, sync_admin_from_env
from models import (
    db, User, Address, ProductReview, Wishlist, OtpToken,
    Order, OrderItem, PaymentTransaction, Product, ProductVariant,
    ProductImage, Category
)
from tests.test_isolation_helper import setup_isolated_test_db, teardown_isolated_test_db, assert_not_production_db


class ControlledUserResetAndAdminEnvTestCase(unittest.TestCase):
    """
    Test suite validating controlled user database reset, dependent data purging,
    order/transaction preservation, admin provisioning exclusively from .env,
    login redirection, and customer registration.
    """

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
        teardown_isolated_test_db(self.temp_db)

    def _perform_controlled_reset(self):
        """
        Executes controlled account reset within an isolated database transaction:
        - Sets orders.customer_id = NULL
        - Sets payment_transaction.customer_id = NULL
        - Deletes Address, ProductReview, Wishlist, OtpToken
        - Deletes all User records
        """
        # Disassociate orders and payments
        Order.query.update({Order.customer_id: None}, synchronize_session='fetch')
        PaymentTransaction.query.update({PaymentTransaction.customer_id: None}, synchronize_session='fetch')

        # Purge user-owned personal data
        Address.query.delete()
        ProductReview.query.delete()
        Wishlist.query.delete()
        OtpToken.query.delete()

        # Delete all users (admin and customers)
        User.query.delete()

        db.session.commit()

    def test_01_all_previous_users_removed_after_reset(self):
        """1. All previous users are removed after the authorized reset."""
        self._perform_controlled_reset()
        self.assertEqual(User.query.count(), 0)
        self.assertEqual(Address.query.count(), 0)
        self.assertEqual(ProductReview.query.count(), 0)
        self.assertEqual(Wishlist.query.count(), 0)
        self.assertEqual(OtpToken.query.count(), 0)

    def test_02_to_06_admin_provisioned_from_env(self):
        """
        2. Exactly one administrator is provisioned from .env.
        3. Administrator email equals admin@localhost.
        4. Administrator name equals Admin1.
        5. Administrator password verifies against Admin@123.
        6. The stored password is hashed, not plaintext.
        """
        self._perform_controlled_reset()

        # Configure environment variables
        os.environ['FLASK_ENV'] = 'development'
        os.environ['ADMIN_EMAIL'] = 'admin@localhost'
        os.environ['ADMIN_NAME'] = 'Admin1'
        os.environ['ADMIN_PASSWORD'] = 'Admin@123'

        admin = sync_admin_from_env(app)
        self.assertIsNotNone(admin)

        # 2. Exactly one admin exists
        self.assertEqual(User.query.count(), 1)
        self.assertEqual(User.query.filter_by(is_admin=True).count(), 1)
        self.assertEqual(User.query.filter_by(is_admin=False).count(), 0)

        # 3. Email equals admin@localhost
        self.assertEqual(admin.email, 'admin@localhost')

        # 4. Name equals Admin1
        self.assertEqual(admin.name, 'Admin1')

        # 5. Password verifies against Admin@123
        self.assertTrue(admin.check_password('Admin@123'))
        self.assertFalse(admin.check_password('WrongPassword!1'))

        # 6. Stored password is hashed, not plaintext
        self.assertNotEqual(admin.password, 'Admin@123')
        self.assertTrue(admin.password.startswith(('pbkdf2:sha256:', 'scrypt:')))
        self.assertTrue(check_password_hash(admin.password, 'Admin@123'))
        self.assertTrue(admin.is_admin)
        self.assertTrue(admin.is_verified)

    def test_07_repeated_startup_does_not_create_duplicate_admins(self):
        """7. Repeated startup does not create duplicate admins."""
        self._perform_controlled_reset()
        os.environ['FLASK_ENV'] = 'development'
        os.environ['ADMIN_EMAIL'] = 'admin@localhost'
        os.environ['ADMIN_NAME'] = 'Admin1'
        os.environ['ADMIN_PASSWORD'] = 'Admin@123'

        sync_admin_from_env(app)
        sync_admin_from_env(app)
        sync_admin_from_env(app)

        self.assertEqual(User.query.count(), 1)
        self.assertEqual(User.query.filter_by(is_admin=True).count(), 1)

    def test_08_administrator_login_redirects_to_admin_dashboard(self):
        """8. Administrator login redirects to /admin/dashboard."""
        self._perform_controlled_reset()
        os.environ['FLASK_ENV'] = 'development'
        os.environ['ADMIN_EMAIL'] = 'admin@localhost'
        os.environ['ADMIN_NAME'] = 'Admin1'
        os.environ['ADMIN_PASSWORD'] = 'Admin@123'

        admin = sync_admin_from_env(app)

        # Submit login form
        res = self.client.post('/login', data={
            'email': 'admin@localhost',
            'password': 'Admin@123'
        }, follow_redirects=False)

        # Must redirect to admin_dashboard (/admin/dashboard)
        self.assertEqual(res.status_code, 302)
        self.assertIn('/admin/dashboard', res.headers.get('Location', ''))

        # Verify session state
        with self.client.session_transaction() as sess:
            self.assertEqual(sess.get('user_id'), admin.id)
            self.assertEqual(sess.get('user_name'), 'Admin1')
            self.assertTrue(sess.get('is_admin'))

        # Access admin dashboard with authenticated session
        dash_res = self.client.get('/admin/dashboard')
        self.assertEqual(dash_res.status_code, 200)

    def test_09_and_10_customer_registration_and_access_control(self):
        """
        9. New customer registration works.
        10. New customers cannot access administrator pages.
        """
        self._perform_controlled_reset()
        os.environ['FLASK_ENV'] = 'development'
        os.environ['ADMIN_EMAIL'] = 'admin@localhost'
        os.environ['ADMIN_NAME'] = 'Admin1'
        os.environ['ADMIN_PASSWORD'] = 'Admin@123'
        sync_admin_from_env(app)

        # Register new customer
        reg_data = {
            'name': 'Rahul Sharma',
            'email': 'rahul.sharma@example.com',
            'phone': '9876543210',
            'street_address': 'Flat 402, Lotus Residency, MG Road',
            'state': 'Karnataka',
            'city': 'Bengaluru Urban',
            'pincode': '560001',
            'password': 'CustomerPass123!@#',
            'confirm_password': 'CustomerPass123!@#'
        }
        reg_res = self.client.post('/register', data=reg_data, follow_redirects=False)
        self.assertEqual(reg_res.status_code, 302)

        # Customer account created
        cust = User.query.filter_by(email='rahul.sharma@example.com').first()
        self.assertIsNotNone(cust)
        self.assertEqual(cust.name, 'Rahul Sharma')
        self.assertFalse(cust.is_admin, "New customer account MUST have is_admin=False")
        self.assertTrue(cust.check_password('CustomerPass123!@#'))

        # Total users should now be 2 (1 admin, 1 customer)
        self.assertEqual(User.query.count(), 2)

        # Log in as customer
        login_res = self.client.post('/login', data={
            'email': 'rahul.sharma@example.com',
            'password': 'CustomerPass123!@#'
        }, follow_redirects=False)
        self.assertEqual(login_res.status_code, 302)
        # Customer should NOT redirect to admin dashboard
        self.assertNotIn('/admin/dashboard', login_res.headers.get('Location', ''))

        # Attempt to access admin dashboard as customer
        dash_res = self.client.get('/admin/dashboard', follow_redirects=False)
        # Must be redirected away from admin dashboard
        self.assertEqual(dash_res.status_code, 302)
        self.assertIn('/login', dash_res.headers.get('Location', ''))

    def test_11_to_14_preservation_of_business_data_and_catalogue(self):
        """
        11. Existing orders remain intact.
        12. Existing order items remain intact.
        13. Existing payment transactions remain intact.
        14. Products, variants, categories and images remain intact.
        """
        # Record initial baseline counts in the isolated DB before reset
        initial_orders = Order.query.count()
        initial_order_items = OrderItem.query.count()
        initial_payments = PaymentTransaction.query.count()
        initial_products = Product.query.count()
        initial_variants = ProductVariant.query.count()
        initial_images = ProductImage.query.count()
        initial_categories = Category.query.count()

        # Execute controlled reset
        self._perform_controlled_reset()

        # 11. Orders intact
        self.assertEqual(Order.query.count(), initial_orders)
        if initial_orders > 0:
            for o in Order.query.all():
                self.assertIsNone(o.customer_id, "Order customer_id should be disassociated (NULL)")

        # 12. Order items intact
        self.assertEqual(OrderItem.query.count(), initial_order_items)

        # 13. Payment transactions intact
        self.assertEqual(PaymentTransaction.query.count(), initial_payments)
        if initial_payments > 0:
            for pt in PaymentTransaction.query.all():
                self.assertIsNone(pt.customer_id, "PaymentTransaction customer_id should be disassociated (NULL)")

        # 14. Products, variants, categories and images intact
        self.assertEqual(Product.query.count(), initial_products)
        self.assertEqual(Product.query.filter_by(is_active=True).count(), 26)
        self.assertEqual(ProductVariant.query.count(), initial_variants)
        self.assertEqual(ProductImage.query.count(), initial_images)
        self.assertEqual(Category.query.count(), initial_categories)

    def test_15_foreign_key_and_sqlite_integrity_pass(self):
        """15. Foreign-key integrity passes."""
        self._perform_controlled_reset()
        os.environ['FLASK_ENV'] = 'development'
        os.environ['ADMIN_EMAIL'] = 'admin@localhost'
        os.environ['ADMIN_NAME'] = 'Admin1'
        os.environ['ADMIN_PASSWORD'] = 'Admin@123'
        sync_admin_from_env(app)

        # Check via direct SQLite connection
        conn = sqlite3.connect(self.temp_db)
        cur = conn.cursor()

        cur.execute("PRAGMA foreign_keys = ON;")
        fk_violations = cur.execute("PRAGMA foreign_key_check;").fetchall()
        self.assertEqual(len(fk_violations), 0, f"Foreign key check found violations: {fk_violations}")

        integrity = cur.execute("PRAGMA integrity_check;").fetchall()
        self.assertEqual(integrity, [('ok',)], f"Integrity check failed: {integrity}")
        conn.close()


if __name__ == '__main__':
    unittest.main()
