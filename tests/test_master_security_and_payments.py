import os
import sys
import unittest
import json
import hmac
import hashlib
from unittest.mock import patch, MagicMock
from sqlalchemy import desc

# Add project root to sys.path
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

os.environ['FLASK_ENV'] = 'testing'
os.environ['FLASK_SECRET_KEY'] = 'test-ephemeral-secret-key-32-chars-master-suite!'
os.environ['RAZORPAY_KEY_ID'] = 'rzp_test_mockKeyId12345'
os.environ['RAZORPAY_KEY_SECRET'] = 'mockKeySecretSecret67890'
os.environ['RAZORPAY_WEBHOOK_SECRET'] = 'mockWebhookSecret112233'

from app import app
from models import (
    db, Category, Product, ProductVariant, User,
    Order, OrderItem, PaymentTransaction, Coupon, StoreSetting
)
from scripts.init_db import init_db, validate_database_target_for_reset
from werkzeug.security import generate_password_hash
from tests.test_isolation_helper import setup_isolated_test_db, teardown_isolated_test_db, assert_not_production_db


class MasterSecurityAndPaymentsTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_db = setup_isolated_test_db(app)
        assert_not_production_db(app)
        app.config['TESTING'] = True
        app.config['WTF_CSRF_ENABLED'] = False
        app.config['RAZORPAY_KEY_ID'] = 'rzp_test_mockKeyId12345'
        app.config['RAZORPAY_KEY_SECRET'] = 'mockKeySecretSecret67890'
        app.config['RAZORPAY_WEBHOOK_SECRET'] = 'mockWebhookSecret112233'

        with app.app_context():
            # Ensure an admin account exists for admin workflow tests
            admin = User.query.filter_by(is_admin=True).first()
            if not admin:
                admin = User(
                    email='test_admin@costumestore.test',
                    name='Master Admin',
                    is_admin=True
                )
                admin.set_password('AdminMasterSecret2026!')
                db.session.add(admin)
                db.session.commit()

    @classmethod
    def tearDownClass(cls):
        teardown_isolated_test_db(cls.temp_db, app)

    def setUp(self):
        assert_not_production_db(app)
        self.client = app.test_client()
        self.app_context = app.app_context()
        self.app_context.push()

        # Ensure a test customer is authenticated for shopping & checkout operations
        cust = User.query.filter_by(is_admin=False).first()
        if not cust:
            cust = User(
                name='Shopper Customer',
                email='shopper@costumestore.test',
                password=generate_password_hash('ShopperPass123!@#'),
                is_admin=False
            )
            db.session.add(cust)
            db.session.commit()
        with self.client.session_transaction() as sess:
            sess['user_id'] = cust.id
            sess['user_name'] = cust.name
            sess['cart_user_id'] = cust.id

    def tearDown(self):
        self.app_context.pop()

    # ==========================================================================
    # 1. SECURITY TESTS: PASSWORD HASHING
    # ==========================================================================
    def test_01_correct_hashed_password_accepted(self):
        """User.check_password accepts correct password with Werkzeug hash."""
        user = User(email='security1@costumestore.test', name='Security One', is_admin=False)
        user.set_password('CorrectSecret123!')
        db.session.add(user)
        db.session.commit()

        self.assertTrue(user.check_password('CorrectSecret123!'))

    def test_02_incorrect_password_rejected(self):
        """User.check_password rejects incorrect password."""
        user = User.query.filter_by(email='security1@costumestore.test').first()
        self.assertFalse(user.check_password('WrongSecretPassword!'))
        self.assertFalse(user.check_password(''))

    def test_03_plaintext_password_rejected(self):
        """User.check_password strictly rejects stored plaintext passwords."""
        user = User(email='plaintext@costumestore.test', name='Plain User', is_admin=False)
        user.password = 'InsecurePlaintextPassword123'
        db.session.add(user)
        db.session.commit()

        # Must return False, even when matching plaintext is supplied
        self.assertFalse(user.check_password('InsecurePlaintextPassword123'))

    def test_04_malformed_password_hash_rejected_safely(self):
        """User.check_password handles corrupted/malformed hashes safely without crashing."""
        user = User(email='malformed@costumestore.test', name='Malformed Hash User', is_admin=False)
        user.password = 'scrypt:32768:8:1$corrupted_hash_data$xyz'
        db.session.add(user)
        db.session.commit()

        self.assertFalse(user.check_password('AnyPassword123'))

    # ==========================================================================
    # 2. SECURITY TESTS: FLASK SECRET KEY
    # ==========================================================================
    def test_05_missing_flask_secret_fails_safely(self):
        """Configuration must reject missing FLASK_SECRET_KEY in development/production."""
        from config import get_config
        with patch.dict(os.environ, {'FLASK_ENV': 'development', 'FLASK_SECRET_KEY': ''}):
            with self.assertRaises(RuntimeError) as ctx:
                get_config()
            self.assertIn('FLASK_SECRET_KEY environment variable is required', str(ctx.exception))

    def test_06_no_predictable_secret_fallback(self):
        """Configuration must reject predictable default fallback secret keys."""
        from config import get_config
        predictable_keys = [
            'dev-costume-store-secret-key-change-in-prod',
            'dev-costume-store-local-secret-key-32-chars-minimum',
            'admin123',
            'short'
        ]
        for key in predictable_keys:
            with patch.dict(os.environ, {'FLASK_ENV': 'development', 'FLASK_SECRET_KEY': key}):
                with self.assertRaises(RuntimeError) as ctx:
                    get_config()
                self.assertIn('insecure, predictable, or shorter than 32 characters', str(ctx.exception))

    # ==========================================================================
    # 3. SECURITY TESTS: DATABASE RESET PATH CONTAINMENT
    # ==========================================================================
    def test_07_database_reset_valid_path_inside_project(self):
        """Target database genuinely inside the project is accepted."""
        inside_uri = "sqlite:///instance/costume_store.db"
        resolved = validate_database_target_for_reset(inside_uri, BASE_DIR)
        self.assertTrue(resolved.startswith(os.path.realpath(BASE_DIR)))
        self.assertTrue(os.path.normpath(resolved).endswith(os.path.normpath("instance/costume_store.db")))

    def test_08_outside_project_path_rejected(self):
        """Database paths outside project directory must be refused."""
        outside_uris = [
            "sqlite:///C:/Windows/System32/evil.db",
            "sqlite:///D:/OtherProject/outside.db",
            "sqlite:///../outside_file.db"
        ]
        for uri in outside_uris:
            with self.assertRaises(RuntimeError) as ctx:
                validate_database_target_for_reset(uri, BASE_DIR)
            self.assertIn("[SECURITY REFUSAL]", str(ctx.exception))

    def test_09_prefix_sibling_path_rejected(self):
        """Sibling directory named with project prefix (e.g. Costume-sales-fake) must be rejected."""
        sibling_uri = f"sqlite:///{BASE_DIR}-sibling/fake.db"
        with self.assertRaises(RuntimeError) as ctx:
            validate_database_target_for_reset(sibling_uri, BASE_DIR)
        self.assertIn("[SECURITY REFUSAL]", str(ctx.exception))

    def test_10_remote_database_url_rejected(self):
        """Non-local or remote database URLs must be rejected for reset."""
        remote_uris = [
            "postgresql://user:pass@render.com/costumedb",
            "mysql://root:pass@localhost/db",
            "http://example.com/db.sqlite"
        ]
        for uri in remote_uris:
            with self.assertRaises(RuntimeError) as ctx:
                validate_database_target_for_reset(uri, BASE_DIR)
            self.assertIn("non-SQLite or remote", str(ctx.exception))

    def test_11_non_sqlite_database_url_rejected(self):
        """In-memory or invalid sqlite URLs must be rejected for reset."""
        with self.assertRaises(RuntimeError):
            validate_database_target_for_reset("sqlite:///:memory:", BASE_DIR)

    # ==========================================================================
    # 4. RAZORPAY TESTS
    # ==========================================================================
    @patch('app._create_razorpay_order')
    def test_12_razorpay_order_creation_and_amount_paise(self, mock_create):
        """Server creates Razorpay order with correctly converted amount in paise."""
        mock_create.return_value = {
            'id': 'order_test_mock_123',
            'amount': 249900,
            'currency': 'INR'
        }

        prod = Product.query.filter_by(is_active=True).first()
        var = prod.variants[0]

        # Add to cart
        self.client.post('/cart/add', data={
            'product_id': prod.id,
            'variant_id': var.id,
            'quantity': 1
        })

        # Process checkout with Razorpay
        res = self.client.post('/checkout/process', data={
            'full_name': 'Test Shopper',
            'email': 'shopper@test.local',
            'phone': '9876543210',
            'shipping_address': '123 Heritage Lane',
            'city': 'Bengaluru',
            'state': 'Karnataka',
            'pincode': '560001',
            'payment_method': 'razorpay'
        })

        self.assertEqual(res.status_code, 200)
        self.assertIn(b'order_test_mock_123', res.data)
        self.assertIn(b'rzp_test_mockKeyId12345', res.data)
        # Verify Key Secret is NEVER in rendered response
        self.assertNotIn(b'mockKeySecretSecret67890', res.data)

        # Verify PaymentTransaction record
        txn = PaymentTransaction.query.filter_by(gateway_order_id='order_test_mock_123').first()
        self.assertIsNotNone(txn)
        self.assertEqual(txn.status, 'created')
        self.assertEqual(txn.amount_paise, int(round(var.effective_price * 100)))

    def test_13_missing_razorpay_credentials(self):
        """Fails gracefully if Razorpay keys are not configured."""
        with patch('app._razorpay_credentials', return_value=('', '')):
            prod = Product.query.filter_by(is_active=True).first()
            var = prod.variants[0]
            self.client.post('/cart/add', data={
                'product_id': prod.id,
                'variant_id': var.id,
                'quantity': 1
            })

            res = self.client.post('/checkout/process', data={
                'full_name': 'Test Shopper',
                'email': 'shopper@test.local',
                'phone': '9876543210',
                'shipping_address': '123 Heritage Lane',
                'city': 'Bengaluru',
                'state': 'Karnataka',
                'pincode': '560001',
                'payment_method': 'razorpay'
            }, follow_redirects=True)

            self.assertEqual(res.status_code, 200)
            self.assertIn(b'Razorpay keys are not configured', res.data)

    def test_14_invalid_signature_rejected(self):
        """verify_payment rejects invalid signature."""
        prod = Product.query.filter_by(is_active=True).first()
        var = prod.variants[0]
        order_intent = {
            'order_number': 'CST-TEST-001',
            'customer_id': None,
            'full_name': 'Test Shopper',
            'email': 'shopper@test.local',
            'phone': '9876543210',
            'shipping_address': '123 Heritage Lane',
            'city': 'Bengaluru',
            'state': 'Karnataka',
            'pincode': '560001',
            'subtotal': var.effective_price,
            'discount_amount': 0.0,
            'coupon_code': None,
            'delivery_fee': 0.0,
            'total_amount': var.effective_price,
            'snapshot': [{
                'product_id': prod.id,
                'variant_id': var.id,
                'product_name': prod.name,
                'size': var.size,
                'colour': var.colour,
                'unit_price': var.effective_price,
                'quantity': 1,
                'line_total': var.effective_price,
                'image_url': prod.primary_image
            }]
        }

        txn = PaymentTransaction(
            gateway_order_id='order_inv_sig_test',
            customer_id=0,
            amount_paise=int(round(var.effective_price * 100)),
            cart_json=json.dumps(order_intent),
            status='created'
        )
        db.session.add(txn)
        db.session.commit()

        res = self.client.post('/payment/verify', data={
            'razorpay_order_id': 'order_inv_sig_test',
            'razorpay_payment_id': 'pay_test_123',
            'razorpay_signature': 'invalid_forged_signature_hex'
        })

        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Payment signature verification failed', res.data)

        # Check transaction marked as verification_failed
        db.session.refresh(txn)
        self.assertEqual(txn.status, 'verification_failed')

    def test_15_valid_signature_fulfills_order_and_deducts_stock_once(self):
        """verify_payment with valid HMAC signature creates Order and deducts stock exactly once."""
        prod = Product.query.filter_by(is_active=True).first()
        var = prod.variants[0]
        init_stock = var.stock_quantity

        order_intent = {
            'order_number': 'CST-TEST-VALID-01',
            'customer_id': None,
            'full_name': 'Valid Shopper',
            'email': 'valid@test.local',
            'phone': '9876543210',
            'shipping_address': '45 MG Road',
            'city': 'Bengaluru',
            'state': 'Karnataka',
            'pincode': '560001',
            'subtotal': var.effective_price,
            'discount_amount': 0.0,
            'coupon_code': None,
            'delivery_fee': 0.0,
            'total_amount': var.effective_price,
            'snapshot': [{
                'product_id': prod.id,
                'variant_id': var.id,
                'product_name': prod.name,
                'size': var.size,
                'colour': var.colour,
                'unit_price': var.effective_price,
                'quantity': 1,
                'line_total': var.effective_price,
                'image_url': prod.primary_image
            }]
        }

        gateway_order_id = 'order_valid_sig_101'
        payment_id = 'pay_valid_202'
        key_secret = app.config['RAZORPAY_KEY_SECRET']
        valid_signature = hmac.new(
            key_secret.encode('utf-8'),
            f'{gateway_order_id}|{payment_id}'.encode('utf-8'),
            hashlib.sha256
        ).hexdigest()

        txn = PaymentTransaction(
            gateway_order_id=gateway_order_id,
            customer_id=0,
            amount_paise=int(round(var.effective_price * 100)),
            cart_json=json.dumps(order_intent),
            status='created'
        )
        db.session.add(txn)
        db.session.commit()

        # 1. First verification attempt
        res = self.client.post('/payment/verify', data={
            'razorpay_order_id': gateway_order_id,
            'razorpay_payment_id': payment_id,
            'razorpay_signature': valid_signature
        })

        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Payment verified successfully', res.data)

        db.session.refresh(txn)
        self.assertEqual(txn.status, 'paid')
        self.assertIsNotNone(txn.order_id)

        db.session.refresh(var)
        self.assertEqual(var.stock_quantity, init_stock - 1)

        # 2. Duplicate verification callback (Idempotency test)
        res_dup = self.client.post('/payment/verify', data={
            'razorpay_order_id': gateway_order_id,
            'razorpay_payment_id': payment_id,
            'razorpay_signature': valid_signature
        })
        self.assertEqual(res_dup.status_code, 200)
        self.assertIn(b'already been verified and confirmed', res_dup.data)

        # Inventory must NOT be deducted a second time
        db.session.refresh(var)
        self.assertEqual(var.stock_quantity, init_stock - 1)

        # Order count must remain exactly 1
        orders = Order.query.filter_by(order_number='CST-TEST-VALID-01').all()
        self.assertEqual(len(orders), 1)

    def test_16_cancelled_checkout_landing(self):
        """payment_cancel endpoint returns friendly notice and retains bag."""
        res = self.client.get('/payment/cancel')
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Payment was cancelled', res.data)

    # ==========================================================================
    # 5. RAZORPAY WEBHOOK TESTS
    # ==========================================================================
    def test_17_webhook_signature_verification(self):
        """Webhook verifies HMAC-SHA256 signature using RAZORPAY_WEBHOOK_SECRET."""
        prod = Product.query.filter_by(is_active=True).first()
        var = prod.variants[0]
        gateway_order_id = 'order_webhook_sig_test'

        order_intent = {
            'order_number': 'CST-TEST-WH-01',
            'customer_id': None,
            'full_name': 'Webhook Shopper',
            'email': 'wh@test.local',
            'phone': '9876543210',
            'shipping_address': '45 MG Road',
            'city': 'Bengaluru',
            'state': 'Karnataka',
            'pincode': '560001',
            'subtotal': var.effective_price,
            'discount_amount': 0.0,
            'coupon_code': None,
            'delivery_fee': 0.0,
            'total_amount': var.effective_price,
            'snapshot': [{
                'product_id': prod.id,
                'variant_id': var.id,
                'product_name': prod.name,
                'size': var.size,
                'colour': var.colour,
                'unit_price': var.effective_price,
                'quantity': 1,
                'line_total': var.effective_price,
                'image_url': prod.primary_image
            }]
        }

        txn = PaymentTransaction(
            gateway_order_id=gateway_order_id,
            customer_id=0,
            amount_paise=int(round(var.effective_price * 100)),
            cart_json=json.dumps(order_intent),
            status='created'
        )
        db.session.add(txn)
        db.session.commit()

        webhook_body = json.dumps({
            'event': 'payment.captured',
            'payload': {
                'payment': {
                    'entity': {
                        'id': 'pay_wh_captured_999',
                        'order_id': gateway_order_id,
                        'amount': txn.amount_paise
                    }
                }
            }
        }).encode('utf-8')

        # 1. Invalid signature
        res_bad = self.client.post(
            '/webhook/razorpay',
            data=webhook_body,
            headers={'X-Razorpay-Signature': 'tampered_signature_hex'}
        )
        self.assertEqual(res_bad.status_code, 400)
        self.assertIn(b'Invalid webhook signature', res_bad.data)

        # 2. Valid signature using RAZORPAY_WEBHOOK_SECRET
        wh_secret = app.config['RAZORPAY_WEBHOOK_SECRET']
        valid_wh_sig = hmac.new(wh_secret.encode('utf-8'), webhook_body, hashlib.sha256).hexdigest()

        res_ok = self.client.post(
            '/webhook/razorpay',
            data=webhook_body,
            headers={'X-Razorpay-Signature': valid_wh_sig}
        )
        self.assertEqual(res_ok.status_code, 200)
        res_json = json.loads(res_ok.data.decode('utf-8'))
        self.assertEqual(res_json.get('status'), 'success')

        # Order must be created and txn marked paid
        db.session.refresh(txn)
        self.assertEqual(txn.status, 'paid')
        self.assertIsNotNone(txn.order_id)

    def test_18_webhook_does_not_downgrade_paid_order_on_failed_event(self):
        """Late payment.failed webhook event must NEVER downgrade an already paid order."""
        txn = PaymentTransaction.query.filter_by(status='paid').first()
        self.assertIsNotNone(txn, "Precondition: A paid transaction exists")
        orig_order_id = txn.order_id

        wh_fail_body = json.dumps({
            'event': 'payment.failed',
            'payload': {
                'payment': {
                    'entity': {
                        'id': 'pay_late_failure_001',
                        'order_id': txn.gateway_order_id
                    }
                }
            }
        }).encode('utf-8')

        wh_secret = app.config['RAZORPAY_WEBHOOK_SECRET']
        valid_wh_sig = hmac.new(wh_secret.encode('utf-8'), wh_fail_body, hashlib.sha256).hexdigest()

        res = self.client.post(
            '/webhook/razorpay',
            data=wh_fail_body,
            headers={'X-Razorpay-Signature': valid_wh_sig}
        )
        self.assertEqual(res.status_code, 200)
        res_json = json.loads(res.data.decode('utf-8'))
        self.assertEqual(res_json.get('status'), 'ignored')
        self.assertEqual(res_json.get('reason'), 'Transaction is already confirmed and paid.')

        db.session.refresh(txn)
        self.assertEqual(txn.status, 'paid')
        self.assertEqual(txn.order_id, orig_order_id)

    # ==========================================================================
    # 6. CASH ON DELIVERY (COD) TESTS
    # ==========================================================================
    def test_19_cod_order_creation_and_pending_status(self):
        """COD order creates order with payment_status 'pending' and deducts stock."""
        prod = Product.query.filter_by(is_active=True).first()
        var = prod.variants[0]
        stock_before = var.stock_quantity

        self.client.post('/cart/add', data={
            'product_id': prod.id,
            'variant_id': var.id,
            'quantity': 1
        })

        res = self.client.post('/checkout/process', data={
            'full_name': 'COD Shopper',
            'email': 'cod@test.local',
            'phone': '9876543210',
            'shipping_address': '77 Silk Street',
            'city': 'Bengaluru',
            'state': 'Karnataka',
            'pincode': '560001',
            'payment_method': 'cod'
        })

        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Cash on Delivery', res.data)

        # Check Order in DB
        order = Order.query.filter_by(email='cod@test.local').order_by(desc(Order.id)).first()
        self.assertIsNotNone(order)
        self.assertEqual(order.payment_method, 'cod')
        self.assertEqual(order.payment_status, 'pending')
        self.assertEqual(order.order_status, 'Confirmed')

        # Stock deducted
        db.session.refresh(var)
        self.assertEqual(var.stock_quantity, stock_before - 1)

    def test_20_authorized_admin_marks_cod_collected(self):
        """Authorized admin can mark COD order as collected."""
        admin = User.query.filter_by(is_admin=True).first()
        order = Order.query.filter_by(payment_method='cod', payment_status='pending').first()
        self.assertIsNotNone(order)

        with self.client.session_transaction() as sess:
            sess['user_id'] = admin.id
            sess['is_admin'] = True

        res = self.client.post(f'/admin/orders/{order.id}/mark-cod-collected', follow_redirects=True)
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'marked as Collected', res.data)

        db.session.refresh(order)
        self.assertEqual(order.payment_status, 'collected')

    def test_21_unauthorized_payment_update_rejected(self):
        """Admin cannot manually mark an online Razorpay order as paid without gateway verification."""
        admin = User.query.filter_by(is_admin=True).first()
        # Create unverified online order
        order = Order(
            order_number='CST-ONLINE-UNVERIFIED',
            customer_id=None,
            full_name='Unverified Customer',
            email='unver@test.local',
            phone='9876543210',
            shipping_address='88 Street',
            city='Bengaluru',
            state='Karnataka',
            pincode='560001',
            subtotal=1000.0,
            total_amount=1000.0,
            payment_method='razorpay',
            payment_status='pending',
            order_status='Pending'
        )
        db.session.add(order)
        db.session.commit()

        with self.client.session_transaction() as sess:
            sess['user_id'] = admin.id
            sess['is_admin'] = True

        res = self.client.post(f'/admin/orders/{order.id}/update-status', data={
            'order_status': 'Processing',
            'payment_status': 'paid'  # Attempting to manually mark online payment as paid
        }, follow_redirects=True)

        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Online Razorpay payments cannot be manually marked as Paid', res.data)

        # Payment status must remain pending
        db.session.refresh(order)
        self.assertEqual(order.payment_status, 'pending')

    # ==========================================================================
    # 7. REGRESSION TESTS
    # ==========================================================================
    def test_22_catalogue_exactly_26_products_preserved(self):
        """Approved 26-product catalogue remains preserved."""
        count = Product.query.filter_by(is_active=True).count()
        self.assertEqual(count, 26)

    def test_23_four_storefront_categories_visible(self):
        """Four primary categories remain visible on the customer storefront."""
        visible_cats = Category.query.filter_by(
            parent_id=None,
            is_active=True,
            is_visible_on_storefront=True
        ).all()
        cat_names = [c.name for c in visible_cats]
        self.assertEqual(len(visible_cats), 4)
        for expected in ["Women's Collection", "Men's Collection", "Kids' Collection", 'Festival & Dance']:
            self.assertIn(expected, cat_names)

    def test_24_admin_payments_dashboard_accessible(self):
        """Admin can access /admin/payments to review transactions."""
        admin = User.query.filter_by(is_admin=True).first()
        with self.client.session_transaction() as sess:
            sess['user_id'] = admin.id
            sess['is_admin'] = True

        res = self.client.get('/admin/payments')
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Gateway Payment Transactions', res.data)


if __name__ == '__main__':
    unittest.main()
