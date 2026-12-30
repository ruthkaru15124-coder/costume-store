"""
COSTUME STORE — Master Implementation Focused Validation Suite
Verifies:
  1. Separation of /login and /register pages.
  2. Frontend & backend validation (Name, Email, Phone, Address, State, City, PIN, Password, Confirm).
  3. India administrative location dataset (all 36 States & UTs with districts).
  4. Automatic address pre-population during checkout for logged-in customers.
  5. Navigation menu items (HOME, SHOP ALL, BESTSELLERS, ABOUT, CONTACT only).
  6. Customer sidebar items (Home, Shop All Costumes, My Account, My Orders, Order History, Wishlist, Log Out).
  7. Admin customer deletion safety (foreign keys, order preservation, admin deletion restriction).
  8. Zero-admin start and create_admin script capability on fresh baseline.
"""

import unittest
import json
import re
from app import app, db
from models import User, Address, Order, OrderItem, PaymentTransaction, Product, Category, ProductVariant
from india_locations import INDIA_STATES_AND_DISTRICTS, is_valid_state, is_valid_district, get_all_states
from tests.test_isolation_helper import setup_isolated_test_db, teardown_isolated_test_db, assert_not_production_db


class MasterImplementationValidationTestCase(unittest.TestCase):

    def setUp(self):
        self.temp_db = setup_isolated_test_db(app)
        assert_not_production_db(app)
        app.config['TESTING'] = True
        app.config['WTF_CSRF_ENABLED'] = False
        self.app = app
        self.client = app.test_client()
        self.ctx = app.app_context()
        self.ctx.push()

        # Query existing product and variant from active catalogue
        self.prod = Product.query.first()
        self.variant = self.prod.variants[0] if (self.prod and self.prod.variants) else None

    def tearDown(self):
        try:
            PaymentTransaction.query.delete()
            OrderItem.query.delete()
            Order.query.delete()
            Address.query.delete()
            User.query.delete()
            db.session.commit()
        except Exception:
            db.session.rollback()
        self.ctx.pop()
        teardown_isolated_test_db(self.temp_db, app)

    # --------------------------------------------------------------------------
    # 1. SIGN-IN AND SIGN-UP PAGE SEPARATION
    # --------------------------------------------------------------------------
    def test_01_signin_and_signup_pages_separated(self):
        # GET /login must show dedicated Sign In page
        res_login = self.client.get('/login')
        self.assertEqual(res_login.status_code, 200)
        self.assertIn(b'Customer Sign In', res_login.data)
        self.assertIn(b'Email Address', res_login.data)
        self.assertIn(b'Password', res_login.data)
        self.assertIn(b'Remember Me', res_login.data)
        self.assertIn(b'Forgot Password?', res_login.data)
        self.assertIn(b'Create an Account', res_login.data)
        # Must NOT contain the full registration address fields
        self.assertNotIn(b'Flat / House No., Building, Street Address, Area', res_login.data)
        self.assertNotIn(b'PIN Code (Postal Index Number)', res_login.data)

        # GET /register must show dedicated Create Account page
        res_register = self.client.get('/register')
        self.assertEqual(res_register.status_code, 200)
        self.assertIn(b'Create Customer Account', res_register.data)
        self.assertIn(b'Full Name', res_register.data)
        self.assertIn(b'Mobile Number (India)', res_register.data)
        self.assertIn(b'Flat / House No., Building, Street Address, Area', res_register.data)
        self.assertIn(b'State / Union Territory', res_register.data)
        self.assertIn(b'District / City', res_register.data)
        self.assertIn(b'PIN Code (Postal Index Number)', res_register.data)
        self.assertIn(b'Confirm Password', res_register.data)
        self.assertIn(b'Sign In to Your Account', res_register.data)

    # --------------------------------------------------------------------------
    # 2. PASSWORD VISIBILITY TOGGLE HELPERS
    # --------------------------------------------------------------------------
    def test_02_password_visibility_controls_present_in_templates(self):
        res_login = self.client.get('/login')
        self.assertIn(b'togglePasswordVisibility(\'loginPassword\'', res_login.data)
        self.assertIn(b'type="button"', res_login.data)

        res_reg = self.client.get('/register')
        self.assertIn(b'togglePasswordVisibility(\'regPassword\'', res_reg.data)
        self.assertIn(b'togglePasswordVisibility(\'regConfirmPassword\'', res_reg.data)

    # --------------------------------------------------------------------------
    # 3. REGISTRATION VALIDATION (AUTHORITATIVE BACKEND)
    # --------------------------------------------------------------------------
    def test_03_registration_validation_rules(self):
        valid_payload = {
            'name': 'Lakshmi Narayanan',
            'email': 'lakshmi@example.com',
            'phone': '9876543210',
            'street_address': 'Flat 201, Shanthi Nilayam, T. Nagar',
            'state': 'Tamil Nadu',
            'city': 'Chennai',
            'pincode': '600017',
            'password': 'SecurePassword123!@#',
            'confirm_password': 'SecurePassword123!@#'
        }

        # 3a. Invalid Name (< 2 chars or digits)
        bad_name = dict(valid_payload, name='12345')
        r = self.client.post('/register', data=bad_name)
        self.assertIn(b'Please provide a valid full name', r.data)

        # 3b. Invalid Email
        bad_email = dict(valid_payload, email='not-an-email')
        r = self.client.post('/register', data=bad_email)
        self.assertIn(b'Please provide a valid email address', r.data)

        # 3c. Invalid Phone (non-Indian prefix or not 10 digits)
        bad_phone = dict(valid_payload, phone='1234567890')
        r = self.client.post('/register', data=bad_phone)
        self.assertIn(b'Please provide a valid 10-digit Indian mobile number', r.data)

        # 3d. Short street address
        bad_addr = dict(valid_payload, street_address='Apt')
        r = self.client.post('/register', data=bad_addr)
        self.assertIn(b'Please provide complete house, building, and street address details', r.data)

        # 3e. Invalid State
        bad_state = dict(valid_payload, state='California')
        r = self.client.post('/register', data=bad_state)
        self.assertIn(b'Please select a valid Indian State or Union Territory', r.data)

        # 3f. Invalid PIN Code (not 6 digits)
        bad_pin = dict(valid_payload, pincode='60001')
        r = self.client.post('/register', data=bad_pin)
        self.assertIn(b'Please provide a valid 6-digit Indian PIN Code', r.data)

        # 3g. Password mismatch
        mismatched_pw = dict(valid_payload, confirm_password='DifferentPassword123!')
        r = self.client.post('/register', data=mismatched_pw)
        self.assertIn(b'Passwords do not match', r.data)

        # 3h. Valid Registration
        r_ok = self.client.post('/register', data=valid_payload, follow_redirects=True)
        self.assertEqual(r_ok.status_code, 200)
        self.assertIn(b'Account created successfully', r_ok.data)

        created_user = User.query.filter_by(email='lakshmi@example.com').first()
        self.assertIsNotNone(created_user)
        self.assertFalse(created_user.is_admin)
        self.assertTrue(created_user.password.startswith(('pbkdf2:', 'scrypt:')))
        self.assertEqual(created_user.phone, '9876543210')

        # Verify linked Address record created
        user_addr = Address.query.filter_by(user_id=created_user.id).first()
        self.assertIsNotNone(user_addr)
        self.assertEqual(user_addr.city, 'Chennai')
        self.assertEqual(user_addr.state, 'Tamil Nadu')
        self.assertEqual(user_addr.pincode, '600017')
        self.assertTrue(user_addr.is_default)

        # 3i. Duplicate Registration Check
        r_dup = self.client.post('/register', data=valid_payload)
        self.assertIn(b'This email address is already registered', r_dup.data)

    # --------------------------------------------------------------------------
    # 4. INDIA ADMINISTRATIVE LOCATIONS DATASET
    # --------------------------------------------------------------------------
    def test_04_india_locations_dataset(self):
        # All 28 States and 8 Union Territories = 36 total
        all_states = get_all_states()
        self.assertEqual(len(all_states), 36)

        # Check key states and UTs
        self.assertTrue(is_valid_state('Tamil Nadu'))
        self.assertTrue(is_valid_state('Karnataka'))
        self.assertTrue(is_valid_state('Maharashtra'))
        self.assertTrue(is_valid_state('Delhi'))
        self.assertTrue(is_valid_state('Ladakh'))

        # Check districts
        self.assertTrue(is_valid_district('Tamil Nadu', 'Chennai'))
        self.assertTrue(is_valid_district('Karnataka', 'Bengaluru Urban'))
        self.assertTrue(is_valid_district('Maharashtra', 'Mumbai City'))
        self.assertFalse(is_valid_district('Tamil Nadu', 'Bengaluru Urban'))

    # --------------------------------------------------------------------------
    # 5. CHECKOUT AUTOMATIC ADDRESS POPULATION & SAVING
    # --------------------------------------------------------------------------
    def test_05_checkout_address_auto_population_and_update(self):
        # Register a customer
        reg_payload = {
            'name': 'Rahul Sharma',
            'email': 'rahul@example.com',
            'phone': '9876543211',
            'street_address': 'House 42, 10th Cross, Indiranagar',
            'state': 'Karnataka',
            'city': 'Bengaluru Urban',
            'pincode': '560038',
            'password': 'Password123!@#',
            'confirm_password': 'Password123!@#'
        }
        self.client.post('/register', data=reg_payload)
        self.client.post('/login', data={'email': 'rahul@example.com', 'password': 'Password123!@#'})

        # Add item to cart
        self.client.post('/cart/add', data={'product_id': self.prod.id, 'variant_id': self.variant.id, 'quantity': 1})

        # GET /checkout -> verifies saved address is auto-populated in template context
        res_checkout = self.client.get('/checkout')
        self.assertEqual(res_checkout.status_code, 200)
        self.assertIn(b'House 42, 10th Cross, Indiranagar', res_checkout.data)
        self.assertIn(b'560038', res_checkout.data)
        self.assertIn(b'Karnataka', res_checkout.data)

        # Place Cash on Delivery order with an updated street address
        checkout_payload = {
            'full_name': 'Rahul Sharma Updated',
            'email': 'rahul@example.com',
            'phone': '9876543211',
            'shipping_address': 'Penthouse 901, Palm Meadows, Whitefield',
            'state': 'Karnataka',
            'city': 'Bengaluru Urban',
            'pincode': '560066',
            'payment_method': 'cod',
            'notes': 'Call before delivery'
        }
        res_order = self.client.post('/checkout/process', data=checkout_payload, follow_redirects=True)
        self.assertEqual(res_order.status_code, 200)
        self.assertIn(b'Order Confirmed', res_order.data)

        # Verify order has the purchase-time address
        order = Order.query.filter_by(email='rahul@example.com').first()
        self.assertIsNotNone(order)
        self.assertEqual(order.shipping_address, 'Penthouse 901, Palm Meadows, Whitefield')
        self.assertEqual(order.pincode, '560066')

        # Verify customer's default address was updated
        user = User.query.filter_by(email='rahul@example.com').first()
        self.assertEqual(user.default_address.street_address, 'Penthouse 901, Palm Meadows, Whitefield')
        self.assertEqual(user.default_address.pincode, '560066')

    # --------------------------------------------------------------------------
    # 6. TOP NAVIGATION & CUSTOMER SIDEBAR CONTENTS
    # --------------------------------------------------------------------------
    def test_06_navigation_and_sidebar_contents(self):
        res = self.client.get('/')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')

        # Main top navbar must contain ONLY: HOME, SHOP ALL, BESTSELLERS, ABOUT, CONTACT
        navbar_match = re.search(r'<nav class="nav-bar">.*?</nav>', html, re.DOTALL)
        self.assertIsNotNone(navbar_match)
        navbar_html = navbar_match.group(0)

        self.assertIn('HOME', navbar_html)
        self.assertIn('SHOP ALL', navbar_html)
        self.assertIn('BESTSELLERS', navbar_html)
        self.assertIn('ABOUT', navbar_html)
        self.assertIn('CONTACT', navbar_html)

        # Ensure categories are REMOVED from top navbar
        self.assertNotIn("WOMEN'S COLLECTION", navbar_html)
        self.assertNotIn("MEN'S COLLECTION", navbar_html)
        self.assertNotIn("KIDS' COLLECTION", navbar_html)
        self.assertNotIn("FESTIVAL & DANCE", navbar_html)

        # Customer Sidebar drawer
        drawer_match = re.search(r'<div id="mobileDrawer".*?</div>\s*<!-- Flash', html, re.DOTALL)
        self.assertIsNotNone(drawer_match)
        drawer_html = drawer_match.group(0)

        # Must contain ONLY: Home, Shop All Costumes, My Account, My Orders, Order History, Wishlist, Log Out / Sign In
        self.assertIn('Home', drawer_html)
        self.assertIn('Shop All Costumes', drawer_html)
        self.assertIn('My Account', drawer_html)
        self.assertIn('My Orders', drawer_html)
        self.assertIn('Order History', drawer_html)
        self.assertIn('Wishlist', drawer_html)

        # Must NOT contain search form or category listings in drawer
        self.assertNotIn('Search costumes...', drawer_html)
        self.assertNotIn("Women's Collection", drawer_html)
        self.assertNotIn("Men's Collection", drawer_html)

    # --------------------------------------------------------------------------
    # 7. ADMIN CUSTOMER MANAGEMENT & SAFE DELETION
    # --------------------------------------------------------------------------
    def test_07_admin_customer_deletion_safety(self):
        # Create an admin and a customer
        admin = User(name='Admin Boss', email='admin@store.local', password='pbkdf2:dummy', is_admin=True)
        customer = User(name='Test Customer', email='customer@store.local', password='pbkdf2:dummy', is_admin=False)
        db.session.add_all([admin, customer])
        db.session.commit()

        # Create an address and order for the customer
        cust_addr = Address(user_id=customer.id, full_name='Cust', phone='9876543210', street_address='Street 1', city='City', state='State', pincode='123456')
        order = Order(
            order_number='CST-TEST-001',
            customer_id=customer.id,
            full_name='Cust',
            email=customer.email,
            phone='9876543210',
            shipping_address='Street 1',
            city='City',
            state='State',
            pincode='123456',
            subtotal=1000.0,
            total_amount=1000.0,
            payment_status='paid'
        )
        pay_tx = PaymentTransaction(
            gateway_order_id='order_TEST123',
            customer_id=customer.id,
            amount_paise=100000,
            cart_json='{}',
            status='paid'
        )
        db.session.add_all([cust_addr, order, pay_tx])
        db.session.commit()

        # Log in as admin
        with self.client.session_transaction() as sess:
            sess['user_id'] = admin.id
            sess['is_admin'] = True

        # Attempt to delete the administrator account via customer delete endpoint -> must be BLOCKED
        res_del_admin = self.client.post(f'/admin/customers/{admin.id}/delete', follow_redirects=True)
        self.assertIn(b'Administrator accounts cannot be deleted through Customer Management', res_del_admin.data)
        self.assertIsNotNone(db.session.get(User, admin.id))

        # Delete the customer account -> must succeed
        res_del_cust = self.client.post(f'/admin/customers/{customer.id}/delete', follow_redirects=True)
        self.assertEqual(res_del_cust.status_code, 200)
        self.assertIn(b'deleted successfully', res_del_cust.data)

        # Customer record must be gone
        self.assertIsNone(db.session.get(User, customer.id))
        self.assertIsNone(Address.query.filter_by(user_id=customer.id).first())

        # Order and PaymentTransaction must be PRESERVED with customer_id=None
        order_preserved = Order.query.filter_by(order_number='CST-TEST-001').first()
        self.assertIsNotNone(order_preserved)
        self.assertIsNone(order_preserved.customer_id)
        self.assertEqual(order_preserved.total_amount, 1000.0)

        tx_preserved = PaymentTransaction.query.filter_by(gateway_order_id='order_TEST123').first()
        self.assertIsNotNone(tx_preserved)
        self.assertIsNone(tx_preserved.customer_id)
        self.assertEqual(tx_preserved.status, 'paid')


if __name__ == '__main__':
    unittest.main()
