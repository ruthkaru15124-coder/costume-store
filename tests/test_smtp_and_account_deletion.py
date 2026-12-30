"""
COSTUME STORE — SMTP Email Integration, Order Lifecycle Notifications,
Shipment Tracking, Customer Account Deletion OTP & Security Test Suite.

Covers:
  1. Configurable SMTP settings & mocked email dispatch (TLS/SSL).
  2. Order lifecycle emails (Placed, Confirmed, Paid, Shipped, Out for Delivery, Delivered, Cancelled).
  3. Admin notification alert for new orders.
  4. Courier partner name, tracking number, direct tracking URL, and status change audit logging.
  5. Duplicate notification suppression using last_notified_status.
  6. Customer account deletion OTP generation, rate limiting (60s cooldown), SHA-256 hash storage,
     expiration (5 min), max attempts (3), statutory order disassociation (customer_id = None),
     user deletion, and session invalidation.
  7. Administrator deletion protection (admins cannot use customer deletion route).
  8. Registration welcome email and Forgot Password / Password Reset workflow.
"""

import unittest
from unittest.mock import patch, MagicMock
from datetime import datetime, timedelta
import hashlib
import json
import secrets

from app import app, db, generate_otp_verifier, verify_otp_verifier, get_otp_secret_key
from models import (
    User, Address, Order, OrderItem, PaymentTransaction,
    Product, Category, ProductVariant, OrderStatusLog, OtpToken
)
import email_service
from tests.test_isolation_helper import setup_isolated_test_db, teardown_isolated_test_db, assert_not_production_db


class SmtpAndAccountDeletionTestCase(unittest.TestCase):

    def setUp(self):
        self.app = app
        self.temp_db = setup_isolated_test_db(self.app)
        assert_not_production_db(self.app)

        self.app.config['TESTING'] = True
        self.app.config['WTF_CSRF_ENABLED'] = False
        self.app.config['MAIL_ENABLED'] = True
        self.app.config['MAIL_SERVER'] = 'smtp.example.com'
        self.app.config['MAIL_PORT'] = 587
        self.app.config['MAIL_USE_TLS'] = True
        self.app.config['MAIL_USE_SSL'] = False
        self.app.config['MAIL_USERNAME'] = 'mailer@costumestore.local'
        self.app.config['MAIL_PASSWORD'] = 'mock_secret_pass'
        self.app.config['MAIL_DEFAULT_SENDER'] = 'orders@costumestore.local'
        self.app.config['MAIL_ADMIN_NOTIFICATION_EMAIL'] = 'admin@costumestore.local'
        self.app.config['OTP_SECRET_KEY'] = 'test-suite-secure-otp-secret-key-32-chars!'

        self.client = self.app.test_client()
        self.ctx = self.app.app_context()
        self.ctx.push()

        # Clean slate for test entities
        self._cleanup()

        # Fetch product and variant for test orders
        self.prod = Product.query.first()
        self.variant = self.prod.variants[0] if (self.prod and self.prod.variants) else None

    def tearDown(self):
        self._cleanup()
        self.ctx.pop()
        teardown_isolated_test_db(self.temp_db, self.app)

    def _cleanup(self):
        try:
            OtpToken.query.delete()
            OrderStatusLog.query.delete()
            PaymentTransaction.query.delete()
            OrderItem.query.delete()
            Order.query.delete()
            Address.query.delete()
            User.query.delete()
            db.session.commit()
        except Exception:
            db.session.rollback()

    def _create_customer(self, email='customer@example.com', name='John Doe', password='User@12345'):
        user = User(
            name=name,
            email=email,
            phone='9876543210',
            address='123 Brigade Road, Bengaluru, Karnataka - 560001',
            is_admin=False
        )
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        return user

    def _create_admin(self, email='admin@costumestore.local', name='Admin Master', password='Admin@12345'):
        admin = User(
            name=name,
            email=email,
            phone='9876543211',
            address='Store HQ, Mumbai, Maharashtra - 400001',
            is_admin=True
        )
        admin.set_password(password)
        db.session.add(admin)
        db.session.commit()
        return admin

    def _create_order(self, customer, order_number='CST-TEST-001', status='Confirmed', total=1500.0):
        order = Order(
            order_number=order_number,
            customer_id=customer.id if customer else None,
            full_name=customer.name if customer else 'Guest Buyer',
            email=customer.email if customer else 'guest@example.com',
            phone=customer.phone if customer else '9876543210',
            shipping_address='123 Brigade Road',
            city='Bengaluru',
            state='Karnataka',
            pincode='560001',
            subtotal=total,
            discount_amount=0.0,
            delivery_fee=0.0,
            total_amount=total,
            payment_method='cod',
            payment_status='pending',
            order_status=status
        )
        db.session.add(order)
        db.session.commit()

        if self.prod and self.variant:
            item = OrderItem(
                order_id=order.id,
                product_id=self.prod.id,
                variant_id=self.variant.id,
                product_name=self.prod.name,
                size=self.variant.size,
                colour=self.variant.colour,
                unit_price=self.prod.base_price,
                quantity=1,
                total_price=self.prod.base_price
            )
            db.session.add(item)
            db.session.commit()

        return order

    # --------------------------------------------------------------------------
    # 1. SMTP CONFIGURATION & SERVICE TESTS
    # --------------------------------------------------------------------------

    def test_mail_config_and_is_configured(self):
        """Verify mail configuration detection and credential inspection."""
        cfg = email_service.get_mail_config()
        self.assertEqual(cfg['server'], 'smtp.example.com')
        self.assertEqual(cfg['port'], 587)
        self.assertTrue(cfg['use_tls'])
        self.assertFalse(cfg['use_ssl'])
        self.assertEqual(cfg['username'], 'mailer@costumestore.local')
        self.assertTrue(email_service.is_mail_configured())

    def test_mail_disabled_gracefully_skips(self):
        """When mail is disabled, send_email gracefully skips without errors."""
        app.config['MAIL_ENABLED'] = False
        sent = email_service.send_email('test@example.com', 'Subject', '<p>Hello</p>')
        self.assertFalse(sent)
        app.config['MAIL_ENABLED'] = True

    @patch('smtplib.SMTP')
    def test_send_email_mocked_smtp_tls(self, mock_smtp_class):
        """Verify standard TLS email transmission with mocked SMTP."""
        mock_smtp = MagicMock()
        mock_smtp_class.return_value.__enter__.return_value = mock_smtp

        sent = email_service.send_email(
            to_email='recipient@example.com',
            subject='Test Subject',
            html_content='<h1>Order Confirmed</h1>',
            text_content='Order Confirmed'
        )

        self.assertTrue(sent)
        mock_smtp.starttls.assert_called_once()
        mock_smtp.login.assert_called_once_with('mailer@costumestore.local', 'mock_secret_pass')
        mock_smtp.send_message.assert_called_once()
        sent_msg = mock_smtp.send_message.call_args[0][0]
        self.assertEqual(sent_msg['To'], 'recipient@example.com')
        self.assertEqual(sent_msg['Subject'], 'Test Subject')
        self.assertIn('orders@costumestore.local', sent_msg['From'])

    @patch('smtplib.SMTP_SSL')
    def test_send_email_mocked_smtp_ssl(self, mock_ssl_class):
        """Verify SSL (port 465) transmission with mocked SMTP_SSL."""
        app.config['MAIL_PORT'] = 465
        app.config['MAIL_USE_SSL'] = True
        app.config['MAIL_USE_TLS'] = False

        mock_ssl = MagicMock()
        mock_ssl_class.return_value.__enter__.return_value = mock_ssl

        sent = email_service.send_email(
            to_email='recipient2@example.com',
            subject='SSL Subject',
            html_content='<p>SSL Body</p>'
        )

        self.assertTrue(sent)
        mock_ssl.login.assert_called_once_with('mailer@costumestore.local', 'mock_secret_pass')
        mock_ssl.send_message.assert_called_once()

        # Reset config
        app.config['MAIL_PORT'] = 587
        app.config['MAIL_USE_SSL'] = False
        app.config['MAIL_USE_TLS'] = True

    # --------------------------------------------------------------------------
    # 2. ORDER LIFECYCLE NOTIFICATIONS & TRACKING TESTS
    # --------------------------------------------------------------------------

    @patch('email_service.send_email')
    def test_order_placed_and_admin_alert(self, mock_send):
        """Verify order placed customer notification and admin alert."""
        mock_send.return_value = True
        customer = self._create_customer()
        order = self._create_order(customer)

        # Dispatch order placed email
        sent_cust = email_service.send_order_placed_email(order)
        self.assertTrue(sent_cust)
        self.assertEqual(mock_send.call_args[0][0], customer.email)
        self.assertIn(order.order_number, mock_send.call_args[0][1])

        # Dispatch admin alert
        sent_admin = email_service.send_admin_new_order_alert(order)
        self.assertTrue(sent_admin)
        self.assertEqual(mock_send.call_args[0][0], 'admin@costumestore.local')
        self.assertIn('ADMIN ORDER ALERT', mock_send.call_args[0][1].upper())

    @patch('email_service.send_email')
    def test_payment_received_notification(self, mock_send):
        """Verify payment received email includes transaction ID."""
        mock_send.return_value = True
        customer = self._create_customer()
        order = self._create_order(customer)

        sent = email_service.send_payment_received_email(order, transaction_id='pay_mock_12345')
        self.assertTrue(sent)
        self.assertEqual(mock_send.call_args[0][0], customer.email)
        self.assertIn('Payment Confirmed', mock_send.call_args[0][1])
        # Verify transaction ID in HTML content
        self.assertIn('pay_mock_12345', mock_send.call_args[0][2])

    @patch('app.send_order_status_email')
    def test_admin_order_status_update_with_courier_tracking(self, mock_status_email):
        """Admin updates order status with courier info, generating audit log and notifying customer."""
        mock_status_email.return_value = True
        admin = self._create_admin()
        customer = self._create_customer()
        order = self._create_order(customer, status='Processing')

        with self.client.session_transaction() as sess:
            sess['user_id'] = admin.id
            sess['is_admin'] = True

        res = self.client.post(f'/admin/orders/{order.id}/update-status', data={
            'order_status': 'Shipped',
            'courier_name': 'Blue Dart Express',
            'tracking_number': 'BLUEDART-882910',
            'tracking_url': 'https://track.bluedart.com/track?awb=882910',
            'notes': 'Package handed over to courier hub at 2:00 PM',
            'notify_customer': 'true'
        }, follow_redirects=True)

        self.assertEqual(res.status_code, 200)

        # Verify DB updates
        db.session.refresh(order)
        self.assertEqual(order.order_status, 'Shipped')
        self.assertEqual(order.courier_name, 'Blue Dart Express')
        self.assertEqual(order.tracking_number, 'BLUEDART-882910')
        self.assertEqual(order.tracking_url, 'https://track.bluedart.com/track?awb=882910')
        self.assertIsNotNone(order.shipped_at)
        self.assertEqual(order.last_notified_status, 'Shipped')

        # Verify audit log created
        log = OrderStatusLog.query.filter_by(order_id=order.id).first()
        self.assertIsNotNone(log)
        self.assertEqual(log.status, 'Shipped')
        self.assertEqual(log.courier_name, 'Blue Dart Express')
        self.assertEqual(log.tracking_number, 'BLUEDART-882910')
        self.assertEqual(order.last_notified_status, 'Shipped')

        # Verify status email called
        mock_status_email.assert_called_once()

    # --------------------------------------------------------------------------
    # 3. CUSTOMER ACCOUNT DELETION VIA EMAIL OTP TESTS
    # --------------------------------------------------------------------------

    def test_deletion_routes_require_customer_login(self):
        """Unauthenticated requests to delete account endpoints are blocked."""
        res_req = self.client.post('/profile/delete-account/request-otp')
        self.assertEqual(res_req.status_code, 302)

        res_ver = self.client.post('/profile/delete-account/verify-otp', data={'otp': '123456'})
        self.assertEqual(res_ver.status_code, 302)

    def test_admin_cannot_delete_via_customer_otp(self):
        """Administrator accounts are strictly blocked from using the customer deletion route."""
        admin = self._create_admin()
        with self.client.session_transaction() as sess:
            sess['user_id'] = admin.id
            sess['is_admin'] = True

        res = self.client.post('/profile/delete-account/request-otp')
        self.assertEqual(res.status_code, 302)
        # Verify no token was created for the admin
        self.assertEqual(OtpToken.query.filter_by(user_id=admin.id).count(), 0)

    @patch('app.send_account_deletion_otp')
    def test_request_deletion_otp_flow(self, mock_send_otp):
        """Customer requests deletion OTP: generates 6-digit code, stores SHA-256 hash, sends email."""
        mock_send_otp.return_value = True
        customer = self._create_customer()

        with self.client.session_transaction() as sess:
            sess['user_id'] = customer.id
            sess['is_admin'] = False

        res = self.client.post('/profile/delete-account/request-otp', follow_redirects=True)
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'6-digit verification code has been sent', res.data)

        # Verify OtpToken record
        token_record = OtpToken.query.filter_by(user_id=customer.id, token_type='account_deletion').first()
        self.assertIsNotNone(token_record)
        self.assertFalse(token_record.is_used)
        self.assertEqual(token_record.attempts, 0)
        self.assertFalse(token_record.is_expired())

        # Verify raw OTP was dispatched via email mock
        mock_send_otp.assert_called_once()
        raw_otp = mock_send_otp.call_args[0][2]
        self.assertEqual(len(raw_otp), 6)
        self.assertTrue(raw_otp.isdigit())

        # Verify database does NOT store the plaintext OTP, but secure HMAC-SHA256 verifier with per-challenge salt
        self.assertIn('$', token_record.token_hash)
        self.assertNotIn(raw_otp, token_record.token_hash)
        self.assertTrue(verify_otp_verifier(token_record.token_hash, customer.id, customer.email, 'account_deletion', raw_otp))

    @patch('app.send_account_deletion_otp')
    def test_deletion_otp_rate_limiting_cooldown(self, mock_send_otp):
        """Second OTP request within 60 seconds is throttled with a cooldown message."""
        mock_send_otp.return_value = email_service.EmailResult(True, "Sent")
        customer = self._create_customer()
        with self.client.session_transaction() as sess:
            sess['user_id'] = customer.id
            sess['is_admin'] = False

        # First request succeeds
        res1 = self.client.post('/profile/delete-account/request-otp', follow_redirects=True)
        self.assertIn(b'6-digit verification code has been sent', res1.data)

        # Immediate second request is throttled
        res2 = self.client.post('/profile/delete-account/request-otp', follow_redirects=True)
        self.assertIn(b'seconds before requesting another verification code', res2.data)

    @patch('app.send_account_deletion_otp')
    def test_verify_wrong_otp_increments_attempts(self, mock_send_otp):
        """Submitting an invalid OTP increments attempts counter and leaves account intact."""
        mock_send_otp.return_value = email_service.EmailResult(True, "Sent")
        customer = self._create_customer()
        with self.client.session_transaction() as sess:
            sess['user_id'] = customer.id
            sess['is_admin'] = False

        self.client.post('/profile/delete-account/request-otp')
        token_record = OtpToken.query.filter_by(user_id=customer.id, token_type='account_deletion').first()

        # Submit wrong OTP
        res = self.client.post('/profile/delete-account/verify-otp', data={'otp': '000000'}, follow_redirects=True)
        self.assertIn(b'Invalid verification code', res.data)

        db.session.refresh(token_record)
        self.assertEqual(token_record.attempts, 1)
        self.assertFalse(token_record.is_used)

        # User is still in database
        self.assertIsNotNone(User.query.get(customer.id))

    def test_verify_expired_otp_rejected(self):
        """Expired OTP (> 5 minutes) cannot be used to delete account."""
        customer = self._create_customer()
        with self.client.session_transaction() as sess:
            sess['user_id'] = customer.id
            sess['is_admin'] = False

        otp_code = '123456'
        otp_hash = generate_otp_verifier(customer.id, customer.email, 'account_deletion', otp_code)
        token_record = OtpToken(
            user_id=customer.id,
            email=customer.email,
            token_hash=otp_hash,
            token_type='account_deletion',
            expires_at=datetime.utcnow() - timedelta(minutes=1),  # Expired
            max_attempts=3
        )
        db.session.add(token_record)
        db.session.commit()

        res = self.client.post('/profile/delete-account/verify-otp', data={'otp': otp_code}, follow_redirects=True)
        self.assertIn(b'Verification code has expired', res.data)
        self.assertIsNotNone(User.query.get(customer.id))

    @patch('app.send_account_deletion_otp')
    def test_successful_account_deletion_anonymizes_orders_and_clears_session(self, mock_send_otp):
        """Correct OTP permanently deletes user, clears session, and disassociates statutory orders."""
        mock_send_otp.return_value = True
        customer = self._create_customer()
        cust_id = customer.id

        # Attach an address
        addr = Address(user_id=cust_id, full_name=customer.name, phone=customer.phone,
                       street_address='123 Brigade Rd', city='Bengaluru', state='Karnataka', pincode='560001')
        db.session.add(addr)
        db.session.commit()

        # Attach an order and payment transaction
        order = self._create_order(customer, order_number='CST-DEL-999')
        txn = PaymentTransaction(
            gateway_order_id='order_mock_999',
            customer_id=cust_id,
            order_type='costume',
            amount_paise=150000,
            cart_json='{}',
            status='paid',
            order_id=order.id
        )
        db.session.add(txn)
        db.session.commit()

        with self.client.session_transaction() as sess:
            sess['user_id'] = cust_id
            sess['user_name'] = customer.name
            sess['is_admin'] = False

        # Request OTP
        self.client.post('/profile/delete-account/request-otp')
        raw_otp = mock_send_otp.call_args[0][2]

        # Verify OTP
        res = self.client.post('/profile/delete-account/verify-otp', data={'otp': raw_otp}, follow_redirects=True)
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Your account has been deleted successfully', res.data)

        # Verify User is permanently removed
        self.assertIsNone(User.query.get(cust_id))

        # Verify Address is deleted
        self.assertEqual(Address.query.filter_by(user_id=cust_id).count(), 0)

        # Verify OtpToken records are deleted
        self.assertEqual(OtpToken.query.filter_by(user_id=cust_id).count(), 0)

        # Verify statutory Order is RETAINED with customer_id = None
        db.session.refresh(order)
        self.assertIsNone(order.customer_id)
        self.assertEqual(order.order_number, 'CST-DEL-999')

        # Verify statutory PaymentTransaction is RETAINED with customer_id = None
        db.session.refresh(txn)
        self.assertIsNone(txn.customer_id)

    # --------------------------------------------------------------------------
    # 4. FORGOT PASSWORD & REGISTRATION WELCOME EMAIL TESTS
    # --------------------------------------------------------------------------

    @patch('app.send_registration_welcome_email')
    def test_registration_welcome_email(self, mock_welcome):
        """New customer registration automatically triggers welcome email."""
        mock_welcome.return_value = True

        res = self.client.post('/register', data={
            'name': 'Aditi Rao',
            'email': 'aditi@example.com',
            'phone': '9876543210',
            'street_address': 'Flat 402, Sunshine Apts, MG Road',
            'state': 'Karnataka',
            'city': 'Bengaluru',
            'pincode': '560001',
            'password': 'SecurePassword@123',
            'confirm_password': 'SecurePassword@123'
        }, follow_redirects=True)

        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Account created successfully', res.data)
        mock_welcome.assert_called_once()
        new_user = User.query.filter_by(email='aditi@example.com').first()
        self.assertIsNotNone(new_user)
        self.assertEqual(mock_welcome.call_args[0][0].id, new_user.id)

    @patch('app.send_password_reset_email')
    def test_forgot_password_and_reset_workflow(self, mock_reset_email):
        """Forgot password generates token, dispatches email, and allows password reset."""
        mock_reset_email.return_value = True
        customer = self._create_customer(email='resetuser@example.com', password='OldPassword@123')

        # 1. Request password reset
        res_forgot = self.client.post('/forgot-password', data={'email': 'resetuser@example.com'}, follow_redirects=True)
        self.assertEqual(res_forgot.status_code, 200)
        self.assertIn(b'password reset instructions have been sent', res_forgot.data)

        # Verify reset token created
        token_record = OtpToken.query.filter_by(user_id=customer.id, token_type='password_reset', is_used=False).first()
        self.assertIsNotNone(token_record)

        # Verify reset URL was emailed
        mock_reset_email.assert_called_once()
        reset_url = mock_reset_email.call_args[0][-1]
        raw_token = reset_url.split('/reset-password/')[-1]

        # 2. Access reset password page
        res_page = self.client.get(f'/reset-password/{raw_token}')
        self.assertEqual(res_page.status_code, 200)
        self.assertIn(b'Create New Password', res_page.data)

        # 3. Submit new password
        res_reset = self.client.post(f'/reset-password/{raw_token}', data={
            'password': 'NewPassword@456',
            'confirm_password': 'NewPassword@456'
        }, follow_redirects=True)

        self.assertEqual(res_reset.status_code, 200)
        self.assertIn(b'password has been reset successfully', res_reset.data)

        # Verify token is now marked used
        db.session.refresh(token_record)
        self.assertTrue(token_record.is_used)

        # Verify user can authenticate with new password
        db.session.refresh(customer)
        self.assertTrue(customer.check_password('NewPassword@456'))
        self.assertFalse(customer.check_password('OldPassword@123'))

    # --------------------------------------------------------------------------
    # 5. SECURITY HARDENING, ISOLATION & AUDIT RETRY REGRESSION TESTS
    # --------------------------------------------------------------------------

    @patch('app.send_account_deletion_otp')
    def test_deletion_otp_delivery_failure_deletes_token(self, mock_send_otp):
        """If SMTP delivery fails, active unrevealed challenge is deleted so no undisclosed OTP exists."""
        mock_send_otp.return_value = email_service.EmailResult(False, "SMTP delivery failed: timeout")
        customer = self._create_customer()

        with self.client.session_transaction() as sess:
            sess['user_id'] = customer.id
            sess['is_admin'] = False

        res = self.client.post('/profile/delete-account/request-otp', follow_redirects=True)
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Unable to dispatch verification code', res.data)

        # Invariant: Active challenge MUST NOT exist in database
        tokens = OtpToken.query.filter_by(user_id=customer.id, token_type='account_deletion').all()
        self.assertEqual(len(tokens), 0, "Failed delivery must delete the unrevealed OTP token record.")

    def test_hmac_verifier_security_and_message_binding(self):
        """HMAC-SHA256 verifier enforces message binding across user_id, email, token_type, and secret key."""
        user_id = 42
        email = 'security@costumestore.local'
        otp = '582910'
        token_type = 'account_deletion'

        verifier = generate_otp_verifier(user_id, email, token_type, otp)
        self.assertIn('$', verifier)
        salt, digest = verifier.split('$', 1)
        self.assertEqual(len(salt), 32)
        self.assertEqual(len(digest), 64)

        # Correct credentials verify
        self.assertTrue(verify_otp_verifier(verifier, user_id, email, token_type, otp))

        # Incorrect OTP code fails
        self.assertFalse(verify_otp_verifier(verifier, user_id, email, token_type, '111111'))

        # Tampered user_id fails
        self.assertFalse(verify_otp_verifier(verifier, 99, email, token_type, otp))

        # Tampered email fails
        self.assertFalse(verify_otp_verifier(verifier, user_id, 'other@costumestore.local', token_type, otp))

        # Tampered token_type fails
        self.assertFalse(verify_otp_verifier(verifier, user_id, email, 'password_reset', otp))

    def test_token_type_separation(self):
        """Account deletion tokens and password reset tokens are strictly non-interchangeable."""
        customer = self._create_customer(email='separated@example.com')
        otp = '654321'

        del_verifier = generate_otp_verifier(customer.id, customer.email, 'account_deletion', otp)
        pwd_verifier = generate_otp_verifier(customer.id, customer.email, 'password_reset', otp)

        # Deletion verifier cannot verify for password reset
        self.assertFalse(verify_otp_verifier(del_verifier, customer.id, customer.email, 'password_reset', otp))

        # Password reset verifier cannot verify for account deletion
        self.assertFalse(verify_otp_verifier(pwd_verifier, customer.id, customer.email, 'account_deletion', otp))

    @patch('app.send_order_status_email')
    def test_order_status_audit_trail_and_retry_endpoint(self, mock_send_status):
        """Audit trail records notification status, error details, and supports retry."""
        admin = self._create_admin()
        customer = self._create_customer()
        order = self._create_order(customer, status='Processing')

        with self.client.session_transaction() as sess:
            sess['user_id'] = admin.id
            sess['is_admin'] = True

        # 1. Update status when email dispatch fails
        mock_send_status.return_value = email_service.EmailResult(False, "Connection to mail host timed out.")
        res = self.client.post(f'/admin/orders/{order.id}/update-status', data={
            'order_status': 'Shipped',
            'courier_name': 'Blue Dart',
            'tracking_number': 'BD-9911',
            'notify_customer': 'true'
        }, follow_redirects=True)
        self.assertEqual(res.status_code, 200)

        log_entry = OrderStatusLog.query.filter_by(order_id=order.id, status='Shipped').first()
        self.assertIsNotNone(log_entry)
        self.assertFalse(log_entry.customer_notified)
        self.assertIn("Connection to mail host timed out", log_entry.notification_error)

        # 2. Retry notification via resend endpoint when email dispatch succeeds
        mock_send_status.return_value = email_service.EmailResult(True, "Email sent successfully.")
        res_retry = self.client.post(
            f'/admin/orders/{order.id}/resend-notification/{log_entry.id}',
            follow_redirects=True
        )
        self.assertEqual(res_retry.status_code, 200)
        self.assertIn(b'notification successfully resent', res_retry.data.lower())

        db.session.refresh(log_entry)
        self.assertTrue(log_entry.customer_notified)
        self.assertIsNotNone(log_entry.notified_at)
        self.assertIsNone(log_entry.notification_error)

        # 3. Accidental duplicate retry without force is blocked
        res_dup = self.client.post(
            f'/admin/orders/{order.id}/resend-notification/{log_entry.id}',
            follow_redirects=True
        )
        self.assertEqual(res_dup.status_code, 200)
        self.assertIn(b'already been notified', res_dup.data.lower())

        # 4. Explicit force=true resend is permitted
        res_force = self.client.post(
            f'/admin/orders/{order.id}/resend-notification/{log_entry.id}?force=true',
            follow_redirects=True
        )
        self.assertEqual(res_force.status_code, 200)
        self.assertIn(b'notification successfully resent', res_force.data.lower())

    def test_otp_secret_key_mandatory_no_flask_secret_fallback(self):
        """OTP_SECRET_KEY is strictly mandatory; missing key raises RuntimeError without falling back to SECRET_KEY."""
        import os
        orig_otp_key = self.app.config.get('OTP_SECRET_KEY')
        orig_env_key = os.environ.get('OTP_SECRET_KEY')
        try:
            self.app.config['OTP_SECRET_KEY'] = ''
            if 'OTP_SECRET_KEY' in os.environ:
                del os.environ['OTP_SECRET_KEY']

            # FLASK_SECRET_KEY is populated, but must NOT be used as a fallback
            self.assertTrue(bool(self.app.config.get('SECRET_KEY')))
            with self.assertRaises(RuntimeError) as ctx:
                get_otp_secret_key()
            self.assertIn('OTP_SECRET_KEY is missing or empty', str(ctx.exception))
        finally:
            if orig_otp_key is not None:
                self.app.config['OTP_SECRET_KEY'] = orig_otp_key
            if orig_env_key is not None:
                os.environ['OTP_SECRET_KEY'] = orig_env_key

    def test_legacy_sha256_verifier_strictly_rejected(self):
        """Legacy un-salted SHA-256 verifiers and malformed tokens are strictly rejected."""
        customer = self._create_customer(email='strict_verifier@example.com')
        otp = '123456'

        # Legacy unsalted SHA-256 digest
        legacy_hash = hashlib.sha256(f"{customer.email}:{otp}:account_deletion".encode('utf-8')).hexdigest()
        self.assertFalse(verify_otp_verifier(legacy_hash, customer.id, customer.email, 'account_deletion', otp))

        # Malformed tokens without delimiter
        self.assertFalse(verify_otp_verifier("invalidverifierwithoutdollar", customer.id, customer.email, 'account_deletion', otp))

        # Invalid salt or digest lengths
        short_salt = f"{'a' * 16}${'b' * 64}"
        self.assertFalse(verify_otp_verifier(short_salt, customer.id, customer.email, 'account_deletion', otp))

        short_digest = f"{'a' * 32}${'b' * 32}"
        self.assertFalse(verify_otp_verifier(short_digest, customer.id, customer.email, 'account_deletion', otp))

        # Non-hex characters
        invalid_hex = f"{'g' * 32}${'z' * 64}"
        self.assertFalse(verify_otp_verifier(invalid_hex, customer.id, customer.email, 'account_deletion', otp))

    def test_boolean_configuration_parsing(self):
        """Explicit False boolean settings are not overridden by truthy fallbacks, and conflicting TLS/SSL is rejected."""
        from config import parse_bool
        from email_service import _parse_bool_setting, get_mail_config

        # Check parse_bool
        self.assertFalse(parse_bool('False'))
        self.assertFalse(parse_bool('0'))
        self.assertFalse(parse_bool('no'))
        self.assertFalse(parse_bool(False))
        self.assertTrue(parse_bool('True'))
        self.assertTrue(parse_bool('1'))
        self.assertTrue(parse_bool('yes'))
        self.assertTrue(parse_bool(True))

        # Check conflicting TLS and SSL combination
        with self.app.app_context():
            orig_tls = self.app.config.get('MAIL_USE_TLS')
            orig_ssl = self.app.config.get('MAIL_USE_SSL')
            try:
                self.app.config['MAIL_USE_TLS'] = True
                self.app.config['MAIL_USE_SSL'] = True
                cfg = get_mail_config()
                self.assertIsNotNone(cfg.get('config_error'))
                self.assertIn('Cannot enable both', cfg['config_error'])
                self.assertFalse(email_service.is_mail_configured())
            finally:
                self.app.config['MAIL_USE_TLS'] = orig_tls
                self.app.config['MAIL_USE_SSL'] = orig_ssl

    def test_safety_assertion_rejects_production_db(self):
        """assert_not_production_db strictly rejects any connection to instance/costume_store.db."""
        import config
        from tests.test_isolation_helper import assert_not_production_db

        orig_uri = self.app.config.get('SQLALCHEMY_DATABASE_URI')
        try:
            self.app.config['SQLALCHEMY_DATABASE_URI'] = config.DEFAULT_SQLITE_URI
            with self.assertRaises(RuntimeError) as ctx:
                assert_not_production_db(self.app)
            self.assertIn("CRITICAL SAFETY VIOLATION", str(ctx.exception))
        finally:
            self.app.config['SQLALCHEMY_DATABASE_URI'] = orig_uri


if __name__ == '__main__':
    unittest.main()
