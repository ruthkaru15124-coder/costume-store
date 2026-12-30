import unittest
import os
import sys
import json
import hmac
import hashlib
import uuid
import urllib.parse

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from app import app
from models import (
    db, User, Category, Product, ProductImage, ProductVariant,
    Coupon, Order, OrderItem, Wishlist, StoreSetting, PaymentTransaction
)
from tests.test_isolation_helper import setup_isolated_test_db, teardown_isolated_test_db, assert_not_production_db
from werkzeug.security import generate_password_hash

class CostumeStoreTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_db = setup_isolated_test_db(app)
        assert_not_production_db(app)
        app.config['TESTING'] = True
        app.config['WTF_CSRF_ENABLED'] = False
        app.config['RAZORPAY_KEY_ID'] = 'rzp_test_sampleKey123'
        app.config['RAZORPAY_KEY_SECRET'] = 'sampleSecretKey456'
        self.client = app.test_client()
        self.app_context = app.app_context()
        self.app_context.push()

    def tearDown(self):
        try:
            PaymentTransaction.query.delete()
            OrderItem.query.delete()
            Order.query.delete()
            User.query.filter_by(is_admin=False).delete()
            db.session.commit()
        except Exception:
            db.session.rollback()
        self.app_context.pop()
        teardown_isolated_test_db(self.temp_db, app)

    # ---------------------------------------------------------
    # 1. GENERAL HEALTH & PUBLIC PAGES
    # ---------------------------------------------------------
    def test_01_health_and_home(self):
        res = self.client.get('/health')
        self.assertEqual(res.status_code, 200)
        data = json.loads(res.data)
        self.assertEqual(data['status'], 'healthy')

        home_res = self.client.get('/')
        self.assertEqual(home_res.status_code, 200)
        self.assertIn(b'COSTUME STORE', home_res.data)
        self.assertIn(b'Indian Traditional Attire', home_res.data)

    # ---------------------------------------------------------
    # 2. PRODUCT BROWSING, SEARCH, FILTERS & DETAILS
    # ---------------------------------------------------------
    def test_02_catalog_and_filters(self):
        # Catalog shop page
        res = self.client.get('/shop')
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Sort by:', res.data)
        self.assertIn(b'Costumes', res.data)

        # Search
        res_search = self.client.get('/shop?q=Sherwani')
        self.assertEqual(res_search.status_code, 200)
        self.assertIn(b'Sherwani', res_search.data)

        # Category filter
        res_cat = self.client.get('/shop?category=men')
        self.assertEqual(res_cat.status_code, 200)

        # Product detail page
        prod = Product.query.filter_by(is_active=True).first()
        self.assertIsNotNone(prod)
        res_detail = self.client.get(f'/product/{prod.id}')
        self.assertEqual(res_detail.status_code, 200)
        self.assertIn(prod.name.encode(), res_detail.data)

        # API variant stock check
        var = prod.variants[0] if prod.variants else None
        if var:
            res_api = self.client.get(f'/api/variant-stock?product_id={prod.id}&size={urllib.parse.quote(var.size)}&colour={urllib.parse.quote(var.colour)}')
            self.assertEqual(res_api.status_code, 200)
            api_data = json.loads(res_api.data)
            self.assertTrue(api_data['in_stock'])
            self.assertEqual(api_data['variant_id'], var.id)

    # ---------------------------------------------------------
    # 3. CUSTOMER REGISTRATION, LOGIN & PROFILE
    # ---------------------------------------------------------
    def test_03_customer_registration_and_auth(self):
        email = f'tester_{uuid.uuid4().hex[:8]}@costumestore.com'
        reg_data = {
            'name': 'Priya Test Sharma',
            'email': email,
            'phone': '9876543210',
            'address': 'Flat 402, Lotus Towers, Bengaluru',
            'password': 'StrongPass123!@#'
        }
        res_reg = self.client.post('/register', data=reg_data, follow_redirects=True)
        self.assertEqual(res_reg.status_code, 200)
        self.assertIn(b'Account created successfully', res_reg.data)

        # Login
        res_login = self.client.post('/login', data={'email': email, 'password': 'StrongPass123!@#'}, follow_redirects=True)
        self.assertEqual(res_login.status_code, 200)
        self.assertIn(b'Priya', res_login.data)

        # Access Profile
        res_profile = self.client.get('/profile')
        self.assertEqual(res_profile.status_code, 200)
        self.assertIn(b'Priya Test Sharma', res_profile.data)

        # Logout
        res_logout = self.client.get('/logout', follow_redirects=True)
        self.assertEqual(res_logout.status_code, 200)

    # ---------------------------------------------------------
    # 4. CART OPERATIONS, STOCK LIMITS & COUPONS
    # ---------------------------------------------------------
    def test_04_cart_and_coupon_operations(self):
        prod = Product.query.filter_by(is_active=True).first()
        self.assertIsNotNone(prod)
        var = prod.variants[0]

        cust = User.query.filter_by(is_admin=False).first()
        if not cust:
            cust = User(
                name='Cart Tester',
                email='carttest@costumestore.local',
                password=generate_password_hash('Password123!@#'),
                is_admin=False
            )
            db.session.add(cust)
            db.session.commit()
        with self.client.session_transaction() as sess:
            sess.clear()
            sess['user_id'] = cust.id
            sess['cart_user_id'] = cust.id

        # Add to cart
        add_data = {
            'product_id': prod.id,
            'size': var.size,
            'colour': var.colour,
            'quantity': 2
        }
        res_add = self.client.post('/cart/add', data=add_data, follow_redirects=True)
        self.assertEqual(res_add.status_code, 200)

        # Check cart page
        res_cart = self.client.get('/cart')
        self.assertEqual(res_cart.status_code, 200)
        self.assertIn(prod.name.encode(), res_cart.data)

        # Apply valid coupon
        res_cp = self.client.post('/cart/apply-coupon', data={'coupon_code': 'WELCOME10'}, follow_redirects=True)
        self.assertEqual(res_cp.status_code, 200)
        self.assertIn(b'applied successfully', res_cp.data)

        # Overselling prevention test: cannot set quantity higher than available stock
        res_update = self.client.post('/cart/update', data={
            'cart_key': str(var.id),
            'action': 'set',
            'quantity': 99999
        }, follow_redirects=True)
        self.assertEqual(res_update.status_code, 200)
        with self.client.session_transaction() as sess:
            qty_in_cart = sess['costume_cart'][str(var.id)]['quantity']
            self.assertLessEqual(qty_in_cart, var.stock_quantity)

        # Remove from cart
        res_rm = self.client.post(f'/cart/remove/{var.id}', follow_redirects=True)
        self.assertEqual(res_rm.status_code, 200)
        self.assertIn(b'Your Shopping Bag is Empty' or b'removed from cart', res_rm.data)

    # ---------------------------------------------------------
    # 5. CHECKOUT & CASH ON DELIVERY (COD) WORKFLOW
    # ---------------------------------------------------------
    def test_05_checkout_cod_workflow(self):
        # Sign in customer (must be a regular customer, not admin)
        user = User.query.filter_by(is_admin=False).first()
        if not user:
            from werkzeug.security import generate_password_hash
            user = User(
                name='Test Buyer Customer',
                email='buyer_test@costumestore.com',
                phone='9876543210',
                address='404 Theatrical Lane, Bengaluru',
                password=generate_password_hash('StrongPass123!@#'),
                is_admin=False
            )
            db.session.add(user)
            db.session.commit()
        self.assertIsNotNone(user)
        prod = Product.query.filter_by(is_active=True).first()
        var = prod.variants[0]
        initial_stock = var.stock_quantity

        with self.client.session_transaction() as sess:
            sess['user_id'] = user.id
            sess['user_name'] = user.name
            sess['cart_user_id'] = user.id
            sess['costume_cart'] = {
                str(var.id): {
                    'product_id': prod.id,
                    'variant_id': var.id,
                    'quantity': 1
                }
            }

        # Submit COD checkout
        checkout_payload = {
            'full_name': 'Test Buyer',
            'email': 'buyer@costumestore.com',
            'phone': '9876543210',
            'shipping_address': '404 Theatrical Lane',
            'city': 'Bengaluru',
            'state': 'Karnataka',
            'pincode': '560001',
            'payment_method': 'cod',
            'notes': 'Please deliver before weekend'
        }
        res_proc = self.client.post('/checkout/process', data=checkout_payload, follow_redirects=True)
        self.assertEqual(res_proc.status_code, 200)
        self.assertIn(b'Your order has been placed successfully', res_proc.data)

        # Verify inventory was decremented by 1
        db.session.refresh(var)
        self.assertEqual(var.stock_quantity, initial_stock - 1)

        # Restore stock for further tests
        var.stock_quantity = initial_stock
        # Clean up temporary test order & customer
        if user and user.email == 'buyer_test@costumestore.com':
            Order.query.filter_by(customer_id=user.id).delete()
            db.session.delete(user)
        db.session.commit()

    # ---------------------------------------------------------
    # 6. RAZORPAY BACKEND SIGNATURE VERIFICATION
    # ---------------------------------------------------------
    def test_06_razorpay_signature_verification(self):
        user = User.query.filter_by(is_admin=False).first()
        if not user:
            from werkzeug.security import generate_password_hash
            user = User(
                name='Test Razorpay User',
                email='razorpay_test@costumestore.com',
                phone='9876543210',
                password=generate_password_hash('Password123!'),
                is_admin=False
            )
            db.session.add(user)
            db.session.commit()
        prod = Product.query.filter_by(is_active=True).first()
        var = prod.variants[0]

        uid = uuid.uuid4().hex[:8]
        gateway_order_id = f'order_test_{uid}'
        payment_id = f'pay_test_{uid}'

        # Compute valid HMAC-SHA256 signature
        key_secret = app.config['RAZORPAY_KEY_SECRET']
        expected_sig = hmac.new(
            key_secret.encode('utf-8'),
            f'{gateway_order_id}|{payment_id}'.encode('utf-8'),
            hashlib.sha256
        ).hexdigest()

        # Seed pending PaymentTransaction
        order_intent = {
            'order_number': f'CST-TEST-RZP-{uid}',
            'customer_id': user.id,
            'full_name': user.name,
            'email': user.email,
            'phone': '9876543210',
            'shipping_address': '123 Test Street',
            'city': 'Bengaluru',
            'state': 'Karnataka',
            'pincode': '560001',
            'subtotal': 1500.0,
            'discount_amount': 0.0,
            'coupon_code': None,
            'delivery_fee': 0.0,
            'total_amount': 1500.0,
            'snapshot': [
                {
                    'product_id': prod.id,
                    'variant_id': var.id,
                    'product_name': prod.name,
                    'size': var.size,
                    'colour': var.colour,
                    'unit_price': 1500.0,
                    'quantity': 1,
                    'line_total': 1500.0,
                    'image_url': prod.primary_image
                }
            ]
        }
        txn = PaymentTransaction(
            gateway_order_id=gateway_order_id,
            customer_id=user.id,
            order_type='costume',
            amount_paise=150000,
            cart_json=json.dumps(order_intent),
            status='created'
        )
        db.session.add(txn)
        db.session.commit()

        # Test A: Invalid Signature -> MUST FAIL
        bad_res = self.client.post('/payment/verify', data={
            'razorpay_order_id': gateway_order_id,
            'razorpay_payment_id': payment_id,
            'razorpay_signature': 'tampered_invalid_signature_hex'
        })
        self.assertEqual(bad_res.status_code, 200)
        self.assertIn(b'verification failed', bad_res.data)

        # Test B: Legitimate Signature -> MUST CONFIRM ORDER
        good_res = self.client.post('/payment/verify', data={
            'razorpay_order_id': gateway_order_id,
            'razorpay_payment_id': payment_id,
            'razorpay_signature': expected_sig
        })
        self.assertEqual(good_res.status_code, 200)
        self.assertIn(b'confirmed', good_res.data.lower())

        # Verify transaction status in DB is now 'paid'
        db.session.refresh(txn)
        self.assertEqual(txn.status, 'paid')
        self.assertIsNotNone(txn.order_id)

    # ---------------------------------------------------------
    # 7. SECURITY & ACCESS CONTROL TESTING
    # ---------------------------------------------------------
    def test_07_security_access_control(self):
        # Unauthorized access to /admin must redirect to login
        with self.client.session_transaction() as sess:
            sess.clear()

        res_unauth = self.client.get('/admin', follow_redirects=False)
        self.assertEqual(res_unauth.status_code, 302)
        self.assertIn('/login', res_unauth.headers['Location'])

        # Unauthorized access to /orders must redirect to login
        res_orders_unauth = self.client.get('/orders', follow_redirects=False)
        self.assertEqual(res_orders_unauth.status_code, 302)
        self.assertIn('/login', res_orders_unauth.headers['Location'])

    # ---------------------------------------------------------
    # 8. ADMIN DASHBOARD & PRODUCT CRUD
    # ---------------------------------------------------------
    def test_08_admin_workflows(self):
        admin = User.query.filter_by(is_admin=True).first()
        if not admin:
            from app import create_or_update_admin
            admin = create_or_update_admin('admin@costumestore.local', 'AdminSecure2026!')
        with self.client.session_transaction() as sess:
            sess['user_id'] = admin.id
            sess['user_name'] = admin.name
            sess['is_admin'] = True

        # Access Dashboard
        dash_res = self.client.get('/admin/dashboard')
        self.assertEqual(dash_res.status_code, 200)
        self.assertIn(b'Analytics', dash_res.data or b'Dashboard')

        # Add New Product as Admin
        cat = Category.query.first()
        uid = uuid.uuid4().hex[:6]
        sku = f'CST-STM-TST-{uid}'
        new_prod_payload = {
            'name': f'Test Steampunk Victorian Airship Pilot {uid}',
            'brand': 'Steampunk Atelier',
            'category_id': cat.id,
            'base_price': '2999.00',
            'discount_price': '2499.00',
            'sku': sku,
            'description': 'Unique steampunk coat with brass gears and leather harness.',
            'variant_size[]': ['M', 'L'],
            'variant_colour[]': ['Copper Brown', 'Copper Brown'],
            'variant_stock[]': ['12', '18']
        }
        add_res = self.client.post('/admin/products/add', data=new_prod_payload, follow_redirects=True)
        self.assertEqual(add_res.status_code, 200)

        # Verify product created
        created_prod = Product.query.filter_by(sku=sku).first()
        self.assertIsNotNone(created_prod)
        self.assertEqual(len(created_prod.variants), 2)

        # Edit Product
        edit_payload = {
            'name': f'Test Steampunk Pilot Modified {uid}',
            'category_id': cat.id,
            'base_price': '3199.00',
            'discount_price': '2699.00',
            'sku': sku,
            'description': 'Updated description',
            'is_active': '1'
        }
        edit_res = self.client.post(f'/admin/products/edit/{created_prod.id}', data=edit_payload, follow_redirects=True)
        self.assertEqual(edit_res.status_code, 200)
        db.session.refresh(created_prod)
        self.assertEqual(created_prod.name, f'Test Steampunk Pilot Modified {uid}')

        # Clean up test created product
        ProductVariant.query.filter_by(product_id=created_prod.id).delete()
        ProductImage.query.filter_by(product_id=created_prod.id).delete()
        db.session.delete(created_prod)
        db.session.commit()

        # Update Order Status
        ord = Order.query.first()
        if ord:
            status_res = self.client.post(f'/admin/orders/{ord.id}/update-status', data={
                'order_status': 'Shipped',
                'tracking_number': 'BLUEDART-TEST-12345'
            }, follow_redirects=True)
            self.assertEqual(status_res.status_code, 200)
            db.session.refresh(ord)
            self.assertEqual(ord.order_status, 'Shipped')
            self.assertEqual(ord.tracking_number, 'BLUEDART-TEST-12345')

    # ---------------------------------------------------------
    # 9. LOCAL IMAGE ASSETS & FALLBACK VERIFICATION
    # ---------------------------------------------------------
    def test_09_image_assets_and_fallbacks(self):
        # Verify fallback placeholder exists and is accessible
        res_ph = self.client.get('/static/images/placeholder-costume.jpg')
        self.assertEqual(res_ph.status_code, 200)
        res_ph.close()

        # Verify approved category image exists and is accessible
        res_cat = self.client.get('/static/images/categories/women-ethnic.jpg')
        self.assertEqual(res_cat.status_code, 200)
        res_cat.close()

        # Verify all active products have valid local images
        products = Product.query.filter_by(is_active=True).all()
        self.assertGreaterEqual(len(products), 8)
        for p in products:
            self.assertTrue(len(p.images) >= 1)
            primary_url = p.primary_image
            self.assertTrue(primary_url.startswith('/static/images/'))
            res_img = self.client.get(primary_url)
            self.assertEqual(res_img.status_code, 200)
            res_img.close()

if __name__ == '__main__':
    unittest.main()
