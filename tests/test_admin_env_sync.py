import unittest
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from app import app, sync_admin_from_env, create_or_update_admin, valid_password
from models import db, User
from tests.test_isolation_helper import setup_isolated_test_db, teardown_isolated_test_db, assert_not_production_db


class AdminEnvSyncTestCase(unittest.TestCase):
    """
    Validates automatic administrator configuration from .env environment variables.
    Verifies that scripts/create_admin.py is completely retired and not needed.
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

    def test_sync_admin_provisions_when_no_admin_exists(self):
        """When no admin exists, sync_admin_from_env provisions the single administrator."""
        # Ensure no admin exists initially
        User.query.filter_by(is_admin=True).delete()
        db.session.commit()

        os.environ['ADMIN_EMAIL'] = 'env_admin@costumestore.com'
        os.environ['ADMIN_NAME'] = 'Env Administrator'
        os.environ['ADMIN_PASSWORD'] = 'SuperSecretEnvAdmin2026!'

        admin = sync_admin_from_env(app)
        self.assertIsNotNone(admin)
        self.assertEqual(admin.email, 'env_admin@costumestore.com')
        self.assertEqual(admin.name, 'Env Administrator')
        self.assertTrue(admin.is_admin)
        self.assertTrue(admin.check_password('SuperSecretEnvAdmin2026!'))

    def test_sync_admin_supports_password_spelling_alias(self):
        """Verify ADMIN_PASSWROD alias is properly recognized when ADMIN_PASSWORD is not set."""
        User.query.filter_by(is_admin=True).delete()
        db.session.commit()

        os.environ.pop('ADMIN_PASSWORD', None)
        os.environ['ADMIN_PASSWROD'] = 'AliasPassword2026!#'
        os.environ['ADMIN_EMAIL'] = 'alias_admin@costumestore.com'

        admin = sync_admin_from_env(app)
        self.assertIsNotNone(admin)
        self.assertTrue(admin.check_password('AliasPassword2026!#'))

    def test_sync_admin_updates_existing_admin_without_duplication(self):
        """When admin exists, sync_admin_from_env updates credentials in-place without duplicating accounts."""
        admin = User.query.filter_by(is_admin=True).first()
        if not admin:
            admin = create_or_update_admin('admin@costumestore.com', 'AdminPass123!#', 'Store Admin')

        original_id = admin.id

        os.environ['ADMIN_EMAIL'] = 'updated_admin@costumestore.com'
        os.environ['ADMIN_NAME'] = 'Updated Admin Name'
        os.environ['ADMIN_PASSWORD'] = 'NewAdminSecret2026!$'

        synced = sync_admin_from_env(app)
        self.assertEqual(synced.id, original_id)
        self.assertEqual(synced.email, 'updated_admin@costumestore.com')
        self.assertEqual(synced.name, 'Updated Admin Name')
        self.assertTrue(synced.check_password('NewAdminSecret2026!$'))

        # Ensure still only 1 admin account exists
        admin_count = User.query.filter_by(is_admin=True).count()
        self.assertEqual(admin_count, 1)

    def test_sync_admin_preserves_customer_accounts(self):
        """Verify syncing administrator credentials never affects or touches customer accounts."""
        customer = User(
            name='Test Customer',
            email='customer@example.com',
            password='hashed_password_placeholder',
            is_admin=False
        )
        db.session.add(customer)
        db.session.commit()
        cust_id = customer.id

        os.environ['ADMIN_EMAIL'] = 'admin_safe@costumestore.com'
        os.environ['ADMIN_PASSWORD'] = 'SafeAdminPassword2026!#'
        sync_admin_from_env(app)

        # Customer must still exist unmodified
        cust = db.session.get(User, cust_id)
        self.assertIsNotNone(cust)
        self.assertEqual(cust.email, 'customer@example.com')
        self.assertFalse(cust.is_admin)

    def test_create_admin_script_retired(self):
        """Verify scripts/create_admin.py is retired and not present in operational scripts directory."""
        create_admin_script = os.path.join(os.path.dirname(__file__), '..', 'scripts', 'create_admin.py')
        self.assertFalse(
            os.path.exists(create_admin_script),
            "scripts/create_admin.py should be retired and removed from active scripts directory."
        )

    def test_sync_admin_missing_credentials_never_uses_hardcoded_defaults(self):
        """When no admin exists and env credentials are missing, sync_admin_from_env never creates admin with hardcoded default."""
        User.query.filter_by(is_admin=True).delete()
        db.session.commit()

        os.environ.pop('ADMIN_EMAIL', None)
        os.environ.pop('ADMIN_NAME', None)
        os.environ.pop('ADMIN_PASSWORD', None)
        os.environ.pop('ADMIN_PASSWROD', None)

        result = sync_admin_from_env(app)
        self.assertIsNone(result)
        # Ensure no admin was created with hardcoded default credentials
        admin_count = User.query.filter_by(is_admin=True).count()
        self.assertEqual(admin_count, 0)

    def test_sync_admin_missing_credentials_preserves_existing_admin(self):
        """When an admin exists and env credentials are empty, existing admin is safely preserved without modification."""
        admin = User.query.filter_by(is_admin=True).first()
        if not admin:
            admin = create_or_update_admin('existing_admin@costumestore.com', 'AdminPass123!#', 'Existing Admin')

        orig_id = admin.id
        orig_email = admin.email

        os.environ['ADMIN_EMAIL'] = ''
        os.environ['ADMIN_PASSWORD'] = ''

        result = sync_admin_from_env(app)
        self.assertIsNotNone(result)
        self.assertEqual(result.id, orig_id)
        self.assertEqual(result.email, orig_email)

    def test_sync_admin_invalid_password_complexity_rejected(self):
        """Passwords that fail complexity requirements are rejected without altering admin."""
        admin = User.query.filter_by(is_admin=True).first()
        if not admin:
            admin = create_or_update_admin('admin@costumestore.com', 'AdminPass123!#', 'Store Admin')

        orig_pw_hash = admin.password

        os.environ['ADMIN_EMAIL'] = admin.email
        os.environ['ADMIN_NAME'] = 'Store Admin'
        os.environ['ADMIN_PASSWORD'] = 'simplepassword'  # Missing uppercase, digit, special char

        sync_admin_from_env(app)
        db.session.refresh(admin)
        self.assertEqual(admin.password, orig_pw_hash)

    def test_sync_admin_customer_email_conflict_refuses_promotion(self):
        """Configuring ADMIN_EMAIL matching an existing customer strictly refuses to elevate customer to admin."""
        customer = User(
            name='Loyal Customer',
            email='shopper_vip@example.com',
            password='hashed_customer_pw_123',
            is_admin=False
        )
        db.session.add(customer)
        db.session.commit()

        os.environ['ADMIN_EMAIL'] = 'shopper_vip@example.com'
        os.environ['ADMIN_NAME'] = 'Illegitimate Admin'
        os.environ['ADMIN_PASSWORD'] = 'SecretAdminPassword2026!#'

        sync_admin_from_env(app)
        db.session.refresh(customer)
        self.assertFalse(customer.is_admin)
        self.assertEqual(customer.name, 'Loyal Customer')

    def test_sync_admin_prevents_duplicate_admin_creation(self):
        """Multiple sync invocations maintain strictly 1 administrator without duplicating records."""
        os.environ['ADMIN_EMAIL'] = 'single_admin@costumestore.com'
        os.environ['ADMIN_NAME'] = 'Single Administrator'
        os.environ['ADMIN_PASSWORD'] = 'SingleAdminPassword2026!#'

        sync_admin_from_env(app)
        sync_admin_from_env(app)
        sync_admin_from_env(app)

        admin_count = User.query.filter_by(is_admin=True).count()
        self.assertEqual(admin_count, 1)


if __name__ == '__main__':
    unittest.main()
