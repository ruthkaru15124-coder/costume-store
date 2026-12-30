import unittest
import os
import sys
import json
import re

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from app import app, valid_password, create_or_update_admin
from models import (
    db, User, Address, Category, Product, ProductVariant,
    ContactMessage, InventoryRestockLog, ProductReview
)
from india_locations import (
    validate_full_name, validate_street_address,
    is_valid_state, is_valid_district, is_valid_pincode
)
from tests.test_isolation_helper import setup_isolated_test_db, teardown_isolated_test_db, assert_not_production_db


class AuthenticationAndValidationTestCase(unittest.TestCase):
    """
    Comprehensive test suite verifying all 30+ validation scenarios required by
    COSTUME STORE Master Specification:
    - Personal Information Validation (Name & Email)
    - Meaningful Indian Street Address & Postal PIN Code Validation
    - Live Password Strength & Confirmation Matching
    - Shopping Cart Authentication Requirement & Logout Clearance
    - Customer Directory Admin Exemption
    - Contact Inquiries Persistence & Restock Auditing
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

    # =========================================================================
    # 1. FULL NAME VALIDATION SCENARIOS
    # =========================================================================

    def test_name_valid_english_alphabet(self):
        valid, msg = validate_full_name("Priyadharshini Raman")
        self.assertTrue(valid)

    def test_name_valid_with_hyphen_and_apostrophe(self):
        valid, msg = validate_full_name("Mary-Jane O'Connor")
        self.assertTrue(valid)

    def test_name_too_short_single_char(self):
        valid, msg = validate_full_name("A")
        self.assertFalse(valid)
        self.assertIn("at least 2 characters", msg)

    def test_name_containing_numbers_rejected(self):
        valid, msg = validate_full_name("Rahul123")
        self.assertFalse(valid)
        self.assertIn("English letters only", msg)

    def test_name_containing_special_symbols_rejected(self):
        valid, msg = validate_full_name("Rahul@Kumar!")
        self.assertFalse(valid)
        self.assertIn("English letters only", msg)

    def test_name_containing_emojis_or_non_latin_rejected(self):
        valid, msg = validate_full_name("Rahul Kumar 😀")
        self.assertFalse(valid)

    # =========================================================================
    # 2. MEANINGFUL INDIAN STREET ADDRESS VALIDATION SCENARIOS
    # =========================================================================

    def test_street_address_valid_meaningful_format(self):
        valid, msg = validate_street_address("Flat 402, Royal Palms, 5th Main Road, Indiranagar")
        self.assertTrue(valid)

    def test_street_address_rejects_keyboard_mash_asdf(self):
        valid, msg = validate_street_address("asdfghjklqwerty")
        self.assertFalse(valid)
        self.assertIn("random keystrokes", msg.lower())

    def test_street_address_rejects_repetitive_characters(self):
        valid, msg = validate_street_address("aaaaaaa bbbbbbb ccccccc")
        self.assertFalse(valid)
        self.assertIn("repetitive", msg.lower())

    def test_street_address_rejects_too_short(self):
        valid, msg = validate_street_address("Shop 1")
        self.assertFalse(valid)
        self.assertIn("too short", msg.lower())

    def test_street_address_rejects_single_word(self):
        valid, msg = validate_street_address("BengaluruCityHub")
        self.assertFalse(valid)
        self.assertIn("complete street", msg.lower())

    # =========================================================================
    # 3. INDIAN STATE, DISTRICT & POSTAL PIN CODE VALIDATION SCENARIOS
    # =========================================================================

    def test_state_valid_karnataka(self):
        self.assertTrue(is_valid_state("Karnataka"))

    def test_state_invalid_rejected(self):
        self.assertFalse(is_valid_state("Atlantis"))

    def test_district_valid_for_state(self):
        self.assertTrue(is_valid_district("Karnataka", "Bengaluru Urban"))

    def test_district_mismatched_state_rejected(self):
        self.assertFalse(is_valid_district("Tamil Nadu", "Bengaluru Urban"))

    def test_pincode_valid_for_district(self):
        self.assertTrue(is_valid_pincode("560001", "Karnataka", "Bengaluru Urban"))

    def test_pincode_invalid_length_rejected(self):
        self.assertFalse(is_valid_pincode("56000", "Karnataka", "Bengaluru Urban"))
        self.assertFalse(is_valid_pincode("5600001", "Karnataka", "Bengaluru Urban"))

    def test_pincode_non_numeric_rejected(self):
        self.assertFalse(is_valid_pincode("5600AB", "Karnataka", "Bengaluru Urban"))

    # =========================================================================
    # 4. PASSWORD STRENGTH VALIDATION SCENARIOS (5 CRITERIA)
    # =========================================================================

    def test_password_valid_all_five_criteria(self):
        self.assertTrue(valid_password("StrongPass123!"))

    def test_password_too_short_rejected(self):
        self.assertFalse(valid_password("Sh1!aA"))

    def test_password_missing_uppercase_rejected(self):
        self.assertFalse(valid_password("strongpass123!"))

    def test_password_missing_lowercase_rejected(self):
        self.assertFalse(valid_password("STRONGPASS123!"))

    def test_password_missing_number_rejected(self):
        self.assertFalse(valid_password("StrongPassword!"))

    def test_password_missing_special_character_rejected(self):
        self.assertFalse(valid_password("StrongPassword123"))

    # =========================================================================
    # 5. REGISTRATION ROUTE INTEGRATION SCENARIOS
    # =========================================================================

    def test_registration_success_with_valid_details(self):
        res = self.client.post('/register', data={
            'name': 'Lakshmi Narayanan',
            'email': 'lakshmi.test@example.com',
            'phone': '9876543210',
            'street_address': 'Flat 101, Shanthi Niketan Apartments, 4th Cross Road',
            'state': 'Tamil Nadu',
            'city': 'Chennai',
            'pincode': '600001',
            'password': 'SecurePassword2026!',
            'confirm_password': 'SecurePassword2026!'
        }, follow_redirects=True)
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Account created successfully', res.data)

        # Confirm user was created in DB
        user = User.query.filter_by(email='lakshmi.test@example.com').first()
        self.assertIsNotNone(user)
        self.assertFalse(user.is_admin)

    def test_registration_rejects_mismatched_confirm_password(self):
        res = self.client.post('/register', data={
            'name': 'Lakshmi Narayanan',
            'email': 'mismatch@example.com',
            'phone': '9876543210',
            'street_address': 'Flat 101, Shanthi Niketan Apartments, 4th Cross Road',
            'state': 'Tamil Nadu',
            'city': 'Chennai',
            'pincode': '600001',
            'password': 'SecurePassword2026!',
            'confirm_password': 'DifferentPassword2026!'
        }, follow_redirects=True)
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Passwords do not match', res.data)

    def test_registration_rejects_duplicate_email(self):
        # Register once
        self.client.post('/register', data={
            'name': 'User One',
            'email': 'duplicate@example.com',
            'phone': '9876543210',
            'street_address': 'Flat 101, Shanthi Niketan Apartments, 4th Cross Road',
            'state': 'Tamil Nadu',
            'city': 'Chennai',
            'pincode': '600001',
            'password': 'SecurePassword2026!',
            'confirm_password': 'SecurePassword2026!'
        })
        # Register second time
        res = self.client.post('/register', data={
            'name': 'User Two',
            'email': 'duplicate@example.com',
            'phone': '9876543211',
            'street_address': 'Flat 202, Shanthi Niketan Apartments, 4th Cross Road',
            'state': 'Tamil Nadu',
            'city': 'Chennai',
            'pincode': '600001',
            'password': 'SecurePassword2026!',
            'confirm_password': 'SecurePassword2026!'
        }, follow_redirects=True)
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'already registered', res.data)

    def test_registration_rejects_invalid_phone_prefix(self):
        res = self.client.post('/register', data={
            'name': 'Invalid Phone User',
            'email': 'phone@example.com',
            'phone': '1234567890',  # Invalid prefix (must start with 6-9)
            'street_address': 'Flat 101, Shanthi Niketan Apartments, 4th Cross Road',
            'state': 'Tamil Nadu',
            'city': 'Chennai',
            'pincode': '600001',
            'password': 'SecurePassword2026!',
            'confirm_password': 'SecurePassword2026!'
        }, follow_redirects=True)
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'valid 10-digit Indian mobile number', res.data)

    # =========================================================================
    # 6. SHOPPING CART ACCESS RESTRICTION & POST-LOGOUT CLEARANCE
    # =========================================================================

    def test_guest_cannot_add_to_cart_redirected_to_login(self):
        """Unauthenticated guests must be prompted to log in before adding items to bag."""
        variant = ProductVariant.query.filter(ProductVariant.stock_quantity > 0, ProductVariant.is_active == True).first()
        self.assertIsNotNone(variant)

        res = self.client.post('/cart/add', data={
            'product_id': variant.product_id,
            'variant_id': variant.id,
            'quantity': 1
        }, follow_redirects=False)

        # Must redirect to login page
        self.assertEqual(res.status_code, 302)
        self.assertIn('/login', res.headers.get('Location', ''))

    def test_authenticated_customer_can_add_to_cart(self):
        """Authenticated customer successfully adds item to shopping bag."""
        # Create and log in customer
        user = User(
            name='Cart Tester',
            email='carttester@example.com',
            password='hashed_dummy_pw',
            is_admin=False
        )
        db.session.add(user)
        db.session.commit()

        with self.client.session_transaction() as sess:
            sess['user_id'] = user.id
            sess['user_name'] = user.name
            sess['is_admin'] = False

        variant = ProductVariant.query.filter(ProductVariant.stock_quantity > 0, ProductVariant.is_active == True).first()
        res = self.client.post('/cart/add', data={
            'product_id': variant.product_id,
            'variant_id': variant.id,
            'quantity': 1
        }, follow_redirects=True)

        self.assertEqual(res.status_code, 200)

        # Inspect session cart
        with self.client.session_transaction() as sess:
            self.assertIn('costume_cart', sess)
            self.assertEqual(sess.get('cart_user_id'), user.id)

    def test_logout_completely_clears_shopping_cart(self):
        """When a customer logs out, their shopping cart is completely cleared from session."""
        user = User(
            name='Logout Tester',
            email='logouttester@example.com',
            password='hashed_dummy_pw',
            is_admin=False
        )
        db.session.add(user)
        db.session.commit()

        with self.client.session_transaction() as sess:
            sess['user_id'] = user.id
            sess['user_name'] = user.name
            sess['is_admin'] = False
            sess['cart_user_id'] = user.id
            sess['costume_cart'] = {'1_1': {'variant_id': 1, 'quantity': 2}}

        # Log out
        res = self.client.get('/logout', follow_redirects=True)
        self.assertEqual(res.status_code, 200)

        with self.client.session_transaction() as sess:
            self.assertNotIn('costume_cart', sess)
            self.assertNotIn('user_id', sess)
            self.assertNotIn('cart_user_id', sess)

    # =========================================================================
    # 7. ADMIN EXEMPTION IN CUSTOMER DIRECTORY
    # =========================================================================

    def test_admin_is_excluded_from_customer_directory(self):
        """Verify administrator accounts are excluded from the customer accounts list."""
        admin = create_or_update_admin('admin@costumestore.local', 'AdminSecure2026!')

        # Create customer
        customer = User(
            name='Genuine Customer',
            email='genuine.customer@example.com',
            password='hashed_pw',
            is_admin=False
        )
        db.session.add(customer)
        db.session.commit()

        with self.client.session_transaction() as sess:
            sess['user_id'] = admin.id
            sess['is_admin'] = True

        res = self.client.get('/admin/customers')
        self.assertEqual(res.status_code, 200)

        # Customer is present
        self.assertIn(b'genuine.customer@example.com', res.data)
        # Admin is NOT listed
        self.assertNotIn(b'admin@costumestore.local', res.data)

    def test_admin_customer_detail_blocks_viewing_admin(self):
        """Accessing admin_customer_detail with an admin user ID redirects away."""
        admin = create_or_update_admin('admin@costumestore.local', 'AdminSecure2026!')

        with self.client.session_transaction() as sess:
            sess['user_id'] = admin.id
            sess['is_admin'] = True

        res = self.client.get(f'/admin/customers/{admin.id}', follow_redirects=False)
        self.assertEqual(res.status_code, 302)
        self.assertIn('/admin/customers', res.headers.get('Location', ''))

    # =========================================================================
    # 8. CONTACT FORM INQUIRIES & REVIEWS MODERATION
    # =========================================================================

    def test_contact_form_saves_message_to_database(self):
        """Submitting storefront contact form stores ContactMessage in DB."""
        res = self.client.post('/contact', data={
            'name': 'Theatre Director Mohan',
            'email': 'mohan.theatre@example.com',
            'subject': 'Bulk Order for Sanskrit Drama Costumes',
            'message': 'We require 15 historical royal costumes for an upcoming college stage performance.'
        }, follow_redirects=True)
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Thank you', res.data)

        # Check DB
        msg = ContactMessage.query.filter_by(email='mohan.theatre@example.com').first()
        self.assertIsNotNone(msg)
        self.assertEqual(msg.subject, 'Bulk Order for Sanskrit Drama Costumes')
        self.assertFalse(msg.is_read)

    def test_admin_restock_variant_updates_stock_and_creates_log(self):
        """Admin restock variant increases stock count and records InventoryRestockLog audit."""
        admin = create_or_update_admin('admin@costumestore.local', 'AdminSecure2026!')
        variant = ProductVariant.query.first()
        self.assertIsNotNone(variant)

        initial_stock = variant.stock_quantity

        with self.client.session_transaction() as sess:
            sess['user_id'] = admin.id
            sess['is_admin'] = True

        res = self.client.post(
            f'/admin/products/{variant.product_id}/variants/{variant.id}/restock',
            data={'quantity_added': 15, 'notes': 'Fresh shipment received from weavers'},
            follow_redirects=True
        )
        self.assertEqual(res.status_code, 200)

        # Verify stock updated
        db.session.refresh(variant)
        self.assertEqual(variant.stock_quantity, initial_stock + 15)

        # Verify restock log record
        log = InventoryRestockLog.query.filter_by(variant_id=variant.id).order_by(InventoryRestockLog.id.desc()).first()
        self.assertIsNotNone(log)
        self.assertEqual(log.previous_stock, initial_stock)
        self.assertEqual(log.quantity_added, 15)
        self.assertEqual(log.new_stock, initial_stock + 15)
        self.assertIn('Fresh shipment', log.notes)


if __name__ == '__main__':
    unittest.main()
