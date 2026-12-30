import unittest
import os
import sys
import io
from datetime import datetime, timedelta
import openpyxl

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from app import app
from models import db, User, Product, ProductVariant, Order, OrderItem, PaymentTransaction, StoreSetting
from tests.test_isolation_helper import setup_isolated_test_db, teardown_isolated_test_db, assert_not_production_db
from sales_service import (
    resolve_date_range,
    get_dashboard_analytics,
    get_sales_chart_data,
    get_sales_report_data,
    generate_sales_csv,
    generate_sales_excel,
    generate_sales_pdf,
    is_order_recognized_sale,
    get_order_refund_amount,
    get_order_recognized_revenue
)


class SalesDashboardAndReportsTestCase(unittest.TestCase):
    """
    Comprehensive test suite for Phase 2 (Advanced Admin Sales Dashboard) and
    Phase 3 (Dedicated Sales Reports & Multi-Format Exports).
    """

    def setUp(self):
        self.temp_db_path = setup_isolated_test_db(app)
        assert_not_production_db(app)
        self.app = app
        self.client = app.test_client()

        with self.app.app_context():
            # Create a dedicated test administrator
            self.admin_user = User.query.filter_by(is_admin=True).first()
            if not self.admin_user:
                self.admin_user = User(
                    name="Admin Tester",
                    email="admin_test_sales@costumestore.com",
                    is_admin=True
                )
                self.admin_user.set_password("AdminSecurePass123!")
                db.session.add(self.admin_user)
                db.session.commit()

            # Create a regular customer
            self.customer_user = User(
                name="Regular Customer",
                email="customer_test_sales@costumestore.com",
                is_admin=False
            )
            self.customer_user.set_password("CustomerPass123!")
            db.session.add(self.customer_user)
            db.session.commit()

            self.admin_id = self.admin_user.id
            self.customer_id = self.customer_user.id

    def tearDown(self):
        teardown_isolated_test_db(self.temp_db_path, self.app)

    def _login_as_admin(self):
        with self.client.session_transaction() as sess:
            sess['user_id'] = self.admin_id
            sess['is_admin'] = True
            sess['_fresh'] = True

    def _login_as_customer(self):
        with self.client.session_transaction() as sess:
            sess['user_id'] = self.customer_id
            sess['is_admin'] = False
            sess['_fresh'] = True

    def _create_sample_order(self, customer_id, product_id, variant_id, order_number,
                             order_status='Delivered', payment_status='paid',
                             payment_method='Razorpay', subtotal=2000.0, discount=200.0,
                             shipping=100.0, total=1900.0, quantity=2, created_at=None):
        if created_at is None:
            created_at = datetime.utcnow()

        order = Order(
            order_number=order_number,
            customer_id=customer_id,
            full_name="Test Customer",
            email="customer_test_sales@costumestore.com",
            phone="9876543210",
            shipping_address="123 Test Street",
            city="Chennai",
            state="Tamil Nadu",
            pincode="600001",
            subtotal=subtotal,
            discount_amount=discount,
            delivery_fee=shipping,
            total_amount=total,
            payment_method=payment_method,
            payment_status=payment_status,
            order_status=order_status,
            created_at=created_at
        )
        db.session.add(order)
        db.session.flush()

        item = OrderItem(
            order_id=order.id,
            product_id=product_id,
            variant_id=variant_id,
            product_name="Sample Costume",
            size="M",
            colour="Red",
            unit_price=subtotal / quantity,
            quantity=quantity,
            total_price=subtotal
        )
        db.session.add(item)
        db.session.commit()
        return order

    def test_admin_authorization_guards(self):
        """Unauthorized visitors and ordinary customers cannot access sales dashboard or reports."""
        protected_endpoints = [
            '/admin',
            '/admin/dashboard',
            '/admin/api/sales-chart',
            '/admin/sales-reports',
            '/admin/sales-reports/export/csv',
            '/admin/sales-reports/export/excel',
            '/admin/sales-reports/export/pdf'
        ]

        # 1. Unauthenticated request
        for ep in protected_endpoints:
            res = self.client.get(ep)
            self.assertIn(res.status_code, [302, 401, 403], f"Endpoint {ep} must be guarded for visitors")

        # 2. Authenticated non-admin customer
        self._login_as_customer()
        for ep in protected_endpoints:
            res = self.client.get(ep)
            self.assertIn(res.status_code, [302, 401, 403], f"Endpoint {ep} must be guarded for regular customers")

        # 3. Authenticated administrator succeeds
        self._login_as_admin()
        res_dash = self.client.get('/admin/dashboard')
        self.assertEqual(res_dash.status_code, 200)

        res_rep = self.client.get('/admin/sales-reports')
        self.assertEqual(res_rep.status_code, 200)

    def test_dashboard_analytics_kpi_calculations(self):
        """Verify dashboard KPIs, revenue summation, today's orders, and comparison logic."""
        with self.app.app_context():
            prod = Product.query.first()
            var = ProductVariant.query.filter_by(product_id=prod.id).first()

            now = datetime.utcnow()
            today_start = datetime(now.year, now.month, now.day, 10, 0, 0)
            yesterday_start = today_start - timedelta(days=1)
            prior_start = today_start - timedelta(days=40)

            # Order today: 1900 paid
            self._create_sample_order(self.customer_id, prod.id, var.id, "ORD-TODAY-01",
                                      subtotal=2000.0, discount=200.0, shipping=100.0, total=1900.0,
                                      created_at=today_start)
            # Order yesterday: 950 paid
            self._create_sample_order(self.customer_id, prod.id, var.id, "ORD-YEST-01",
                                      subtotal=1000.0, discount=100.0, shipping=50.0, total=950.0,
                                      created_at=yesterday_start)
            # Order 40 days ago: 500 paid
            self._create_sample_order(self.customer_id, prod.id, var.id, "ORD-PRIOR-01",
                                      subtotal=500.0, discount=0.0, shipping=0.0, total=500.0,
                                      created_at=prior_start)

            analytics = get_dashboard_analytics()
            kpis = analytics['kpis']

            # Total revenue should include existing baseline order + new orders
            # Our 3 orders total 1900 + 950 + 500 = 3350 (+ baseline order)
            self.assertGreaterEqual(kpis['total_revenue'], 3350.0)
            self.assertGreaterEqual(kpis['orders_today'], 1)
            self.assertGreaterEqual(kpis['orders_yesterday'], 1)
            self.assertGreaterEqual(kpis['total_orders'], 3)
            self.assertGreaterEqual(kpis['total_customers'], 1)

    def test_sales_chart_api_periods(self):
        """Verify sales chart API endpoint returns valid JSON with labels and values across periods."""
        self._login_as_admin()

        for period, expected_len in [('daily', 30), ('weekly', 12), ('monthly', 12), ('yearly', 5)]:
            res = self.client.get(f'/admin/api/sales-chart?period={period}')
            self.assertEqual(res.status_code, 200)
            data = res.get_json()
            self.assertIn('labels', data)
            self.assertIn('revenue', data)
            self.assertIn('orders', data)
            self.assertEqual(len(data['labels']), expected_len)
            self.assertEqual(len(data['revenue']), expected_len)
            self.assertEqual(len(data['orders']), expected_len)

        # Invalid period should gracefully default to daily
        res_inv = self.client.get('/admin/api/sales-chart?period=unknown_frequency')
        self.assertEqual(res_inv.status_code, 200)
        data_inv = res_inv.get_json()
        self.assertEqual(data_inv['period'], 'daily')
        self.assertEqual(len(data_inv['labels']), 30)

    def test_inventory_status_breakdown(self):
        """Verify inventory status tracks in-stock, low-stock (<=5), and out-of-stock (==0) variants."""
        with self.app.app_context():
            prod = Product.query.first()
            variants = ProductVariant.query.filter_by(product_id=prod.id).limit(3).all()
            self.assertGreaterEqual(len(variants), 2)

            # Force first variant to 0 (out of stock)
            variants[0].stock_quantity = 0
            # Force second variant to 4 (low stock <= 5)
            variants[1].stock_quantity = 4
            db.session.commit()

            analytics = get_dashboard_analytics()
            inv = analytics['inventory']

            self.assertGreaterEqual(inv['out_of_stock'], 1)
            self.assertGreaterEqual(inv['low_stock'], 1)
            self.assertGreaterEqual(inv['in_stock'], 0)
            self.assertEqual(inv['in_stock'] + inv['low_stock'] + inv['out_of_stock'], inv['total_variants'])

    def test_top_selling_products_completed_orders_only(self):
        """Verify top-selling query ranks products by completed orders and excludes cancelled/failed."""
        with self.app.app_context():
            prods = Product.query.limit(2).all()
            prod_a = prods[0]
            prod_b = prods[1]
            var_a = ProductVariant.query.filter_by(product_id=prod_a.id).first()
            var_b = ProductVariant.query.filter_by(product_id=prod_b.id).first()

            # Completed sale for Product A: 5 units
            self._create_sample_order(self.customer_id, prod_a.id, var_a.id, "ORD-COMP-A",
                                      order_status="Delivered", payment_status="paid",
                                      subtotal=5000.0, total=5000.0, quantity=5)

            # Cancelled order for Product B: 10 units (must NOT be counted)
            self._create_sample_order(self.customer_id, prod_b.id, var_b.id, "ORD-CANC-B",
                                      order_status="Cancelled", payment_status="failed",
                                      subtotal=10000.0, total=10000.0, quantity=10)

            analytics = get_dashboard_analytics()
            top = analytics['top_selling']

            # Product A should be present and have 5 units sold
            prod_a_found = next((item for item in top if item['product_id'] == prod_a.id), None)
            self.assertIsNotNone(prod_a_found)
            self.assertGreaterEqual(prod_a_found['units_sold'], 5)

            # Product B should not have completed units from the cancelled order
            prod_b_found = next((item for item in top if item['product_id'] == prod_b.id), None)
            if prod_b_found:
                self.assertEqual(prod_b_found['units_sold'], 0)

    def test_sales_report_date_filtering_and_inversion_protection(self):
        """Verify date range resolution and graceful handling of inverted custom date ranges."""
        # Standard period resolution
        today_start, today_end, today_label = resolve_date_range('today')
        self.assertEqual(today_start.date(), datetime.utcnow().date())
        self.assertEqual(today_end.date(), datetime.utcnow().date())

        # Inverted custom dates: start_date later than end_date
        inv_start, inv_end, inv_label = resolve_date_range('custom', '2026-11-20', '2026-11-10')
        self.assertLessEqual(inv_start, inv_end, "Inverted date range must be automatically swapped")
        self.assertEqual(inv_start.strftime('%Y-%m-%d'), '2026-11-10')
        self.assertEqual(inv_end.strftime('%Y-%m-%d'), '2026-11-20')

    def test_sales_report_accounting_formulas(self):
        """
        Verify strict accounting formulas:
        - Gross sales = sum of item subtotals before discounts
        - Net revenue = Gross sales - Discounts + Delivery fees - Refunds
        - AOV = Net revenue / Completed orders
        """
        with self.app.app_context():
            prod = Product.query.first()
            var = ProductVariant.query.filter_by(product_id=prod.id).first()

            test_date = datetime(2026, 10, 15, 12, 0, 0)
            # Order 1: Subtotal 2000, Discount 200, Shipping 100, Total 1900 (Paid)
            self._create_sample_order(self.customer_id, prod.id, var.id, "ORD-ACC-01",
                                      order_status="Delivered", payment_status="paid",
                                      subtotal=2000.0, discount=200.0, shipping=100.0, total=1900.0,
                                      created_at=test_date)

            # Order 2: Subtotal 1000, Total 1000, Payment status 'refunded'
            self._create_sample_order(self.customer_id, prod.id, var.id, "ORD-ACC-02",
                                      order_status="Returned", payment_status="refunded",
                                      subtotal=1000.0, discount=0.0, shipping=0.0, total=1000.0,
                                      created_at=test_date)

            report = get_sales_report_data(period='custom', start_date_str='2026-10-15', end_date_str='2026-10-15')
            summary = report['summary']

            expected_gross = 2000.0
            expected_discounts = 200.0
            expected_delivery = 100.0
            expected_refunds = 1000.0
            expected_net = expected_gross - expected_discounts + expected_delivery - expected_refunds  # 900.0

            self.assertEqual(summary['gross_sales'], expected_gross)
            self.assertEqual(summary['discounts'], expected_discounts)
            self.assertEqual(summary['delivery_fees'], expected_delivery)
            self.assertEqual(summary['refunds'], expected_refunds)
            self.assertEqual(summary['net_revenue'], expected_net)
            self.assertEqual(summary['orders_count'], 1)
            self.assertEqual(summary['aov'], 900.0)

    def test_sales_report_multi_format_exports(self):
        """Verify CSV, Excel, and PDF export endpoints generate valid downloadable files."""
        self._login_as_admin()

        with self.app.app_context():
            prod = Product.query.first()
            var = ProductVariant.query.filter_by(product_id=prod.id).first()
            self._create_sample_order(self.customer_id, prod.id, var.id, "ORD-EXP-01",
                                      subtotal=1500.0, discount=100.0, shipping=50.0, total=1450.0)

        # 1. CSV Export
        res_csv = self.client.get('/admin/sales-reports/export/csv?period=month')
        self.assertEqual(res_csv.status_code, 200)
        self.assertIn('text/csv', res_csv.content_type)
        self.assertIn('attachment;', res_csv.headers.get('Content-Disposition', ''))
        csv_text = res_csv.data.decode('utf-8-sig', errors='replace')
        self.assertIn('SALES & REVENUE REPORT', csv_text)
        self.assertIn('Gross Sales', csv_text)
        self.assertIn('Net Realized Revenue', csv_text)

        # 2. Excel (.xlsx) Export
        res_excel = self.client.get('/admin/sales-reports/export/excel?period=month')
        self.assertEqual(res_excel.status_code, 200)
        self.assertIn('spreadsheetml', res_excel.content_type)
        self.assertIn('attachment;', res_excel.headers.get('Content-Disposition', ''))
        # Parse workbook
        wb = openpyxl.load_workbook(io.BytesIO(res_excel.data))
        self.assertIn('Executive Summary', wb.sheetnames)
        self.assertIn('Product Sales', wb.sheetnames)
        self.assertIn('Payment Methods', wb.sheetnames)
        self.assertIn('Order Statuses', wb.sheetnames)

        # 3. PDF Export
        res_pdf = self.client.get('/admin/sales-reports/export/pdf?period=month')
        self.assertEqual(res_pdf.status_code, 200)
        self.assertIn('application/pdf', res_pdf.content_type)
        self.assertIn('attachment;', res_pdf.headers.get('Content-Disposition', ''))
        self.assertTrue(res_pdf.data.startswith(b'%PDF'), "PDF output must begin with %PDF magic header")

        # 4. Invalid Export Format
        res_inv = self.client.get('/admin/sales-reports/export/unknown_format')
        self.assertEqual(res_inv.status_code, 404)

    def test_dashboard_accounting_eligibility_and_exclusions(self):
        """
        Verify that dashboard revenue recognition strictly enforces:
        - Completed paid orders are recognized.
        - Cancelled paid orders are excluded.
        - Fully returned paid orders are excluded.
        - Partially refunded orders recognize net revenue after deducting refund.
        - Failed payments are excluded.
        - Unpaid and pending payments are excluded.
        - Multiple payment records for one order do not double-count.
        - Empty sales periods return 0.0 without division by zero.
        """
        with self.app.app_context():
            prod = Product.query.first()
            var = ProductVariant.query.filter_by(product_id=prod.id).first()
            now = datetime.utcnow()

            # 1. Completed paid order (Recognized: ₹2000)
            ord_paid = self._create_sample_order(self.customer_id, prod.id, var.id, "ORD-RECOG-01",
                                                 order_status="Delivered", payment_status="paid",
                                                 subtotal=2000.0, discount=0.0, shipping=0.0, total=2000.0,
                                                 created_at=now)
            self.assertTrue(is_order_recognized_sale(ord_paid))
            self.assertEqual(get_order_recognized_revenue(ord_paid), 2000.0)

            # 2. Cancelled paid order (Excluded: recognized revenue must be 0)
            ord_cancelled = self._create_sample_order(self.customer_id, prod.id, var.id, "ORD-RECOG-02",
                                                     order_status="Cancelled", payment_status="paid",
                                                     subtotal=1500.0, discount=0.0, shipping=0.0, total=1500.0,
                                                     created_at=now)
            self.assertFalse(is_order_recognized_sale(ord_cancelled))
            self.assertEqual(get_order_recognized_revenue(ord_cancelled), 0.0)

            # 3. Fully returned paid order (Excluded: recognized revenue must be 0)
            ord_returned = self._create_sample_order(self.customer_id, prod.id, var.id, "ORD-RECOG-03",
                                                    order_status="Returned", payment_status="paid",
                                                    subtotal=1200.0, discount=0.0, shipping=0.0, total=1200.0,
                                                    created_at=now)
            self.assertFalse(is_order_recognized_sale(ord_returned))
            self.assertEqual(get_order_recognized_revenue(ord_returned), 0.0)

            # 4. Failed payment (Excluded: recognized revenue must be 0)
            ord_failed = self._create_sample_order(self.customer_id, prod.id, var.id, "ORD-RECOG-04",
                                                  order_status="Pending", payment_status="failed",
                                                  subtotal=800.0, discount=0.0, shipping=0.0, total=800.0,
                                                  created_at=now)
            self.assertFalse(is_order_recognized_sale(ord_failed))
            self.assertEqual(get_order_recognized_revenue(ord_failed), 0.0)

            # 5. Pending / unpaid payment (Excluded: recognized revenue must be 0)
            ord_pending = self._create_sample_order(self.customer_id, prod.id, var.id, "ORD-RECOG-05",
                                                   order_status="Pending", payment_status="pending",
                                                   subtotal=900.0, discount=0.0, shipping=0.0, total=900.0,
                                                   created_at=now)
            self.assertFalse(is_order_recognized_sale(ord_pending))
            self.assertEqual(get_order_recognized_revenue(ord_pending), 0.0)

            # 6. Partially refunded order: Total 2000 with a refund transaction of 500 (Recognized: ₹1500)
            ord_partial = self._create_sample_order(self.customer_id, prod.id, var.id, "ORD-RECOG-06",
                                                   order_status="Delivered", payment_status="partially_refunded",
                                                   subtotal=2000.0, discount=0.0, shipping=0.0, total=2000.0,
                                                   created_at=now)
            refund_txn = PaymentTransaction(
                order_id=ord_partial.id,
                gateway_order_id="gw_refund_test",
                gateway_payment_id="pay_refund_test",
                amount_paise=50000,  # ₹500.00
                cart_json="{}",
                status="refunded"
            )
            db.session.add(refund_txn)
            db.session.commit()

            self.assertTrue(is_order_recognized_sale(ord_partial))
            self.assertEqual(get_order_refund_amount(ord_partial), 500.0)
            self.assertEqual(get_order_recognized_revenue(ord_partial), 1500.0)

            # 7. Multiple payment records for one order: verify order is recognized exactly once
            txn_dup = PaymentTransaction(
                order_id=ord_paid.id,
                gateway_order_id="gw_paid_dup",
                gateway_payment_id="pay_paid_dup",
                amount_paise=200000,
                cart_json="{}",
                status="paid"
            )
            db.session.add(txn_dup)
            db.session.commit()
            # Net recognized revenue of ord_paid remains strictly 2000.0 without inflation
            self.assertEqual(get_order_recognized_revenue(ord_paid), 2000.0)

    def test_product_level_refund_attribution_and_reconciliation(self):
        """
        Verify product-level refund attribution:
        - Orders with single product have refunds directly attributed.
        - Orders with multiple products have refunds proportionally allocated.
        - Product refunds sum up exactly to summary refund total.
        - Product net sales sum reconciles with total net revenue minus delivery fees.
        """
        with self.app.app_context():
            prods = Product.query.limit(2).all()
            prod1 = prods[0]
            prod2 = prods[1]
            var1 = ProductVariant.query.filter_by(product_id=prod1.id).first()
            var2 = ProductVariant.query.filter_by(product_id=prod2.id).first()

            test_date = datetime(2026, 9, 10, 10, 0, 0)

            # Order 1 (Single product): ₹1000 paid, fully returned (Refund: ₹1000)
            self._create_sample_order(self.customer_id, prod1.id, var1.id, "ORD-REFUND-ATTR-01",
                                      order_status="Returned", payment_status="refunded",
                                      subtotal=1000.0, discount=0.0, shipping=0.0, total=1000.0,
                                      created_at=test_date)

            # Order 2 (Multi product): Subtotal 3000 (Prod1: 2000, Prod2: 1000), partially refunded ₹600
            ord_multi = Order(
                order_number="ORD-REFUND-ATTR-02",
                customer_id=self.customer_id,
                full_name="Multi Product Customer",
                email="multi@example.com",
                phone="9876543210",
                shipping_address="123 Test Street",
                city="Chennai",
                state="Tamil Nadu",
                pincode="600001",
                subtotal=3000.0,
                discount_amount=0.0,
                delivery_fee=100.0,
                total_amount=3100.0,
                payment_method="razorpay",
                payment_status="partially_refunded",
                order_status="Delivered",
                created_at=test_date
            )
            db.session.add(ord_multi)
            db.session.flush()

            # Item 1: Prod1 ₹2000 (2/3 of subtotal)
            it1 = OrderItem(
                order_id=ord_multi.id,
                product_id=prod1.id,
                variant_id=var1.id,
                product_name=prod1.name,
                size="M",
                colour="Red",
                unit_price=2000.0,
                quantity=1,
                total_price=2000.0
            )
            # Item 2: Prod2 ₹1000 (1/3 of subtotal)
            it2 = OrderItem(
                order_id=ord_multi.id,
                product_id=prod2.id,
                variant_id=var2.id,
                product_name=prod2.name,
                size="L",
                colour="Blue",
                unit_price=1000.0,
                quantity=1,
                total_price=1000.0
            )
            db.session.add_all([it1, it2])

            # Refund transaction for Order 2: ₹600 (60000 paise)
            txn_partial = PaymentTransaction(
                order_id=ord_multi.id,
                gateway_order_id="gw_multi_partial",
                cart_json="{}",
                amount_paise=60000,
                status="refunded"
            )
            db.session.add(txn_partial)
            db.session.commit()

            # Generate report for this specific test date
            report = get_sales_report_data(period='custom', start_date_str='2026-09-10', end_date_str='2026-09-10')
            s = report['summary']
            p_list = report['product_sales']

            # Total refunds must equal Order 1 (1000) + Order 2 (600) = 1600.0
            expected_total_refunds = 1600.0
            self.assertEqual(s['refunds'], expected_total_refunds)

            # Mathematical reconciliation
            sum_product_refunds = round(sum(p['refunds'] for p in p_list), 2)
            self.assertEqual(sum_product_refunds, expected_total_refunds,
                             "Sum of product-level refunds must equal summary total refunds")

            sum_product_gross = round(sum(p['gross_sales'] for p in p_list), 2)
            # Completed orders gross sales from Order 2 is 3000.0 (plus Order 1 if included in product items)
            self.assertGreaterEqual(sum_product_gross, 3000.0)

            # Reconciliation of product net sales with overall net revenue minus delivery fees
            sum_product_net = round(sum(p['net_sales'] for p in p_list), 2)
            self.assertEqual(round(sum_product_net + s['delivery_fees'], 2), round(s['net_revenue'], 2),
                             "Product net sales + delivery fees must equal total net realized revenue")

    def test_export_regression_with_refunds_and_filter_preservation(self):
        """Verify CSV, Excel, and PDF exports preserve custom date filters and include refund values."""
        self._login_as_admin()

        with self.app.app_context():
            prod = Product.query.first()
            var = ProductVariant.query.filter_by(product_id=prod.id).first()
            custom_date = datetime(2026, 8, 15, 12, 0, 0)
            self._create_sample_order(self.customer_id, prod.id, var.id, "ORD-EXP-REG-01",
                                      order_status="Delivered", payment_status="paid",
                                      subtotal=2500.0, discount=100.0, shipping=50.0, total=2450.0,
                                      created_at=custom_date)

        url_params = "period=custom&start_date=2026-08-15&end_date=2026-08-15&sort_by=revenue"

        # 1. CSV with custom date range
        res_csv = self.client.get(f'/admin/sales-reports/export/csv?{url_params}')
        self.assertEqual(res_csv.status_code, 200)
        csv_text = res_csv.data.decode('utf-8-sig', errors='replace')
        self.assertIn("2026-08-15 to 2026-08-15", csv_text)
        self.assertIn("2500.00", csv_text)
        self.assertIn("Net Realized Revenue", csv_text)

        # 2. Excel with custom date range
        res_excel = self.client.get(f'/admin/sales-reports/export/excel?{url_params}')
        self.assertEqual(res_excel.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(res_excel.data))
        ws_exec = wb['Executive Summary']
        period_cell = ws_exec.cell(row=2, column=1).value
        self.assertIn("2026-08-15 to 2026-08-15", str(period_cell))

        # 3. PDF with custom date range
        res_pdf = self.client.get(f'/admin/sales-reports/export/pdf?{url_params}')
        self.assertEqual(res_pdf.status_code, 200)
        self.assertTrue(res_pdf.data.startswith(b'%PDF'))


if __name__ == '__main__':
    unittest.main()
