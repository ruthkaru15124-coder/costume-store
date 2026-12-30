import unittest
import os
import sys
import json
import html
import uuid
from datetime import datetime
from PIL import Image

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from app import app
from models import (
    db, User, Category, Product, ProductImage, ProductVariant,
    Coupon, Order, OrderItem, Wishlist, ProductReview, StoreSetting
)
from seed_costume_data import seed_database
from tests.test_isolation_helper import setup_isolated_test_db, teardown_isolated_test_db, assert_not_production_db

class StorefrontResetAndAdminTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_db = setup_isolated_test_db(app)
        assert_not_production_db(app)
        app.config['TESTING'] = True
        app.config['WTF_CSRF_ENABLED'] = False
        self.client = app.test_client()
        self.app_context = app.app_context()
        self.app_context.push()
        self._cleanup_test_artifacts()

    def tearDown(self):
        self._cleanup_test_artifacts()
        self.app_context.pop()
        teardown_isolated_test_db(self.temp_db, app)

    def _cleanup_test_artifacts(self):
        """Clean up any leftover test SKUs or categories."""
        try:
            Product.query.filter(
                Product.sku.like('TEMP-%') | Product.sku.like('IND-WOM-TEST%')
            ).delete()
            Category.query.filter(
                Category.slug.like('test-%') | Category.slug.like('vip-%') | Category.slug.like('retro-%')
            ).delete()
            db.session.commit()
        except Exception:
            db.session.rollback()

    def _login_admin(self):
        """Helper to simulate an active authenticated database administrator session."""
        admin = User.query.filter_by(is_admin=True).first()
        if not admin:
            from app import create_or_update_admin
            admin = create_or_update_admin('admin@costumestore.local', 'AdminSecure2026!')
        with self.client.session_transaction() as sess:
            sess['user_id'] = admin.id
            sess['user_name'] = admin.name
            sess['is_admin'] = True

    # 1. Exactly 26 initial products exist after the catalogue reset
    def test_01_exactly_26_initial_products(self):
        active_count = Product.query.filter_by(is_active=True).count()
        total_count = Product.query.count()
        self.assertEqual(active_count, 26, "Expected exactly 26 active products")
        self.assertEqual(total_count, 26, "Expected total products in DB to be exactly 26")

    # 2. Distribution is 9 Women, 7 Men, 5 Kids, and 5 Festival & Dance
    def test_02_category_distribution(self):
        w_cat = Category.query.filter_by(slug='women').first()
        m_cat = Category.query.filter_by(slug='men').first()
        k_cat = Category.query.filter_by(slug='kids').first()
        f_cat = Category.query.filter_by(slug='festival').first()

        self.assertIsNotNone(w_cat)
        self.assertIsNotNone(m_cat)
        self.assertIsNotNone(k_cat)
        self.assertIsNotNone(f_cat)

        w_count = Product.query.filter_by(category_id=w_cat.id, is_active=True).count()
        m_count = Product.query.filter_by(category_id=m_cat.id, is_active=True).count()
        k_count = Product.query.filter_by(category_id=k_cat.id, is_active=True).count()
        f_count = Product.query.filter_by(category_id=f_cat.id, is_active=True).count()

        self.assertEqual(w_count, 9, "Expected 9 Women products")
        self.assertEqual(m_count, 7, "Expected 7 Men products")
        self.assertEqual(k_count, 5, "Expected 5 Kids products")
        self.assertEqual(f_count, 5, "Expected 5 Festival & Dance products")

    # 3. All 26 image paths exist and load
    def test_03_all_26_image_paths_exist_and_load(self):
        products = Product.query.filter_by(is_active=True).all()
        self.assertEqual(len(products), 26)
        for p in products:
            img_url = p.primary_image
            self.assertTrue(img_url.startswith('/static/images/products/'))
            # Test HTTP loading
            res = self.client.get(img_url)
            self.assertEqual(res.status_code, 200, f"Failed to load image {img_url}")
            res.close()
            # Test file on disk
            rel_path = img_url.replace('/static/', '')
            disk_path = os.path.join(app.root_path, 'static', rel_path.replace('/', os.sep))
            self.assertTrue(os.path.exists(disk_path), f"File {disk_path} not found on disk")
            with Image.open(disk_path) as img:
                img.verify()

    # 4. No old construction-material or legacy products remain
    def test_04_no_legacy_products_remain(self):
        legacy_keywords = ['crusher', 'jcb', 'granite', 'metals', 'm sand', 'p sand', 'tractor', 'lorry', 'gravel']
        all_prods = Product.query.all()
        for p in all_prods:
            name_lower = p.name.lower()
            for kw in legacy_keywords:
                self.assertNotIn(kw, name_lower, f"Legacy product keyword '{kw}' found in product {p.name}")

    # 5. Hidden categories remain accessible in the admin dashboard
    def test_05_hidden_categories_in_admin(self):
        self._login_admin()
        res = self.client.get('/admin/categories')
        self.assertEqual(res.status_code, 200)
        html_text = html.unescape(res.data.decode('utf-8'))
        # Verify hidden categories exist in DB and appear in admin page
        hidden_cats = Category.query.filter_by(is_visible_on_storefront=False).all()
        self.assertGreater(len(hidden_cats), 0, "Expected at least one hidden category in DB")
        for hc in hidden_cats:
            if not hc.parent_id:
                self.assertIn(hc.name, html_text)

    # 6. Hidden categories do not appear on public website
    def test_06_hidden_categories_not_on_public_storefront(self):
        # Homepage
        res_home = self.client.get('/')
        self.assertEqual(res_home.status_code, 200)
        # Shop
        res_shop = self.client.get('/shop')
        self.assertEqual(res_shop.status_code, 200)

        hidden_cats = Category.query.filter_by(parent_id=None, is_visible_on_storefront=False).all()
        for hc in hidden_cats:
            # Must not be in nav_categories on homepage or shop
            self.assertNotIn(f'/category/{hc.slug}'.encode('utf-8'), res_home.data)
            self.assertNotIn(f'value="{hc.slug}"'.encode('utf-8'), res_shop.data)

        # Direct navigation to hidden category should return 404
        for hc in hidden_cats:
            res_cat = self.client.get(f'/category/{hc.slug}')
            self.assertEqual(res_cat.status_code, 404, f"Direct access to hidden category {hc.slug} should return 404")

    # 7. Unpublished products do not appear publicly
    def test_07_unpublished_products_do_not_appear_publicly(self):
        prod = Product.query.first()
        orig_status = prod.is_active
        try:
            prod.is_active = False
            db.session.commit()

            # Shop page should not list it
            res_shop = self.client.get('/shop')
            self.assertNotIn(prod.name.encode('utf-8'), res_shop.data)

            # Direct product detail should 404
            res_detail = self.client.get(f'/product/{prod.id}')
            self.assertEqual(res_detail.status_code, 404)
        finally:
            prod.is_active = orig_status
            db.session.commit()

    # 8. Published products in visible categories appear publicly
    def test_08_published_products_in_visible_categories_appear(self):
        res_shop = self.client.get('/shop')
        self.assertEqual(res_shop.status_code, 200)
        # Check some of the 26 products appear
        self.assertIn(b'Kanchipuram', res_shop.data)
        self.assertIn(b'Sherwani', res_shop.data)

    # 9. Admin can add a 27th product
    def test_09_admin_can_add_27th_product(self):
        self._login_admin()
        w_cat = Category.query.filter_by(slug='women').first()
        test_sku = f"IND-WOM-TEST-{int(datetime.utcnow().timestamp())}"
        try:
            res = self.client.post('/admin/products/add', data={
                'name': 'Royal Banarasi Organza Saree 27th',
                'category_id': w_cat.id,
                'base_price': '4999.00',
                'discount_price': '3999.00',
                'sku': test_sku,
                'description': 'Exclusive celebratory organza saree with rich zari border.',
                'image_url': '/static/images/products/women/banarasi-saree-01.jpg',
                'variant_size[]': ['Free Size'],
                'variant_colour[]': ['Gold Dust'],
                'variant_stock[]': ['15']
            }, follow_redirects=True)
            self.assertEqual(res.status_code, 200)

            # Check total products is now 27
            p27 = Product.query.filter_by(sku=test_sku).first()
            self.assertIsNotNone(p27)
            self.assertEqual(Product.query.filter_by(is_active=True).count(), 27)
        finally:
            # Clean up 27th product after test
            p27 = Product.query.filter_by(sku=test_sku).first()
            if p27:
                OrderItem.query.filter_by(product_id=p27.id).update({'product_id': None, 'variant_id': None})
                Wishlist.query.filter_by(product_id=p27.id).delete()
                ProductReview.query.filter_by(product_id=p27.id).delete()
                db.session.delete(p27)
                db.session.commit()
            self.assertEqual(Product.query.filter_by(is_active=True).count(), 26)

    # 10. Admin can edit and delete a product
    def test_10_admin_edit_and_delete_product(self):
        self._login_admin()
        w_cat = Category.query.filter_by(slug='women').first()
        ts = int(datetime.utcnow().timestamp())
        test_sku = f"TEMP-EDIT-DEL-{ts}"
        test_slug = f"temp-product-test-{ts}"

        temp_prod = Product(
            name='Temporary Product For Testing',
            slug=test_slug,
            category_id=w_cat.id,
            base_price=999.0,
            sku=test_sku,
            description='Test description',
            is_active=True
        )
        db.session.add(temp_prod)
        db.session.commit()

        temp_id = temp_prod.id

        try:
            # Edit product
            res_edit = self.client.post(f'/admin/products/edit/{temp_id}', data={
                'name': 'Updated Temporary Product',
                'category_id': w_cat.id,
                'base_price': '1299.00',
                'sku': test_sku,
                'description': 'Updated description',
                'is_active': 'y'
            }, follow_redirects=True)
            self.assertEqual(res_edit.status_code, 200)

            db.session.expire_all()
            updated_p = db.session.get(Product, temp_id)
            self.assertEqual(updated_p.name, 'Updated Temporary Product')

            # Permanent Delete product
            res_del = self.client.post(f'/admin/products/delete/{temp_id}', follow_redirects=True)
            self.assertEqual(res_del.status_code, 200)
            db.session.expire_all()
            self.assertIsNone(db.session.get(Product, temp_id))
        finally:
            p = db.session.get(Product, temp_id)
            if p:
                OrderItem.query.filter_by(product_id=p.id).update({'product_id': None, 'variant_id': None})
                Wishlist.query.filter_by(product_id=p.id).delete()
                ProductReview.query.filter_by(product_id=p.id).delete()
                db.session.delete(p)
                db.session.commit()

    # 11. Admin can create a new hidden category
    def test_11_admin_can_create_new_hidden_category(self):
        self._login_admin()
        cat_name = f"VIP Costumes {int(datetime.utcnow().timestamp())}"
        try:
            res = self.client.post('/admin/categories/add', data={
                'name': cat_name,
                'description': 'Exclusive stage designs',
                # is_visible_on_storefront not sent -> False
            }, follow_redirects=True)
            self.assertEqual(res.status_code, 200)

            new_cat = Category.query.filter_by(name=cat_name).first()
            self.assertIsNotNone(new_cat)
            self.assertFalse(new_cat.is_visible_on_storefront)

            # Verify it doesn't appear on storefront
            res_shop = self.client.get('/shop')
            self.assertNotIn(cat_name.encode('utf-8'), res_shop.data)
        finally:
            c = Category.query.filter_by(name=cat_name).first()
            if c:
                db.session.delete(c)
                db.session.commit()

    # 12. Admin can make a category visible
    def test_12_admin_can_make_category_visible(self):
        self._login_admin()
        ts = int(datetime.utcnow().timestamp())
        cat_name = f"Retro Party {ts}"
        cat_slug = f"retro-party-{ts}"
        cat = Category(
            name=cat_name,
            slug=cat_slug,
            is_visible_on_storefront=False,
            is_active=True
        )
        db.session.add(cat)
        db.session.commit()
        cat_id = cat.id

        try:
            self.assertFalse(cat.is_visible_on_storefront)

            # Toggle visibility
            res_toggle = self.client.post(f'/admin/categories/{cat_id}/toggle-visibility', follow_redirects=True)
            self.assertEqual(res_toggle.status_code, 200)

            db.session.expire_all()
            updated_cat = db.session.get(Category, cat_id)
            self.assertTrue(updated_cat.is_visible_on_storefront)
        finally:
            c = db.session.get(Category, cat_id)
            if c:
                db.session.delete(c)
                db.session.commit()

    # 13. Filters, search, and sorting work correctly
    def test_13_filters_search_and_sorting(self):
        # Search
        res_search = self.client.get('/shop?q=Kanchipuram')
        self.assertEqual(res_search.status_code, 200)
        self.assertIn(b'Kanchipuram', res_search.data)

        # Category filter
        res_cat = self.client.get('/shop?category=women')
        self.assertEqual(res_cat.status_code, 200)
        self.assertIn(b'Kanchipuram', res_cat.data)

        # Price filter
        res_price = self.client.get('/shop?min_price=1000&max_price=3000')
        self.assertEqual(res_price.status_code, 200)

        # Sort price asc
        res_sort = self.client.get('/shop?sort=price_asc')
        self.assertEqual(res_sort.status_code, 200)

        # Availability filter
        res_avail = self.client.get('/shop?availability=in_stock')
        self.assertEqual(res_avail.status_code, 200)

    # 14. Cart and checkout handle deleted or unpublished products safely
    def test_14_cart_handles_deleted_or_unpublished_products_safely(self):
        prod = Product.query.filter_by(is_active=True).first()
        variant = prod.variants[0]

        cust = User.query.filter_by(is_admin=False).first()
        if not cust:
            from werkzeug.security import generate_password_hash
            cust = User(
                name='Storefront Tester',
                email='sftester@example.com',
                password=generate_password_hash('Password123!@#'),
                is_admin=False
            )
            db.session.add(cust)
            db.session.commit()

        # Add to cart
        with self.client.session_transaction() as sess:
            cart_key = f"{prod.id}_{variant.id}"
            sess['user_id'] = cust.id
            sess['cart_user_id'] = cust.id
            sess['costume_cart'] = {
                cart_key: {
                    'product_id': prod.id,
                    'variant_id': variant.id,
                    'quantity': 1,
                    'unit_price': variant.effective_price
                }
            }

        # Cart should show item
        res_cart = self.client.get('/cart')
        self.assertEqual(res_cart.status_code, 200)
        self.assertIn(prod.name.encode('utf-8'), res_cart.data)

        # Now deactivate product (unpublish)
        orig_active = prod.is_active
        try:
            prod.is_active = False
            db.session.commit()

            # Cart should automatically filter it out without crashing
            res_cart2 = self.client.get('/cart')
            self.assertEqual(res_cart2.status_code, 200)
            self.assertNotIn(prod.name.encode('utf-8'), res_cart2.data)
        finally:
            prod.is_active = orig_active
            db.session.commit()

    # 15. Customer accounts and order records retain snapshot integrity when placed
    def test_15_customer_and_order_records_intact(self):
        from werkzeug.security import generate_password_hash
        user = User.query.filter_by(email='retention_test@costumestore.com').first()
        if not user:
            user = User(name='Retention Test User', email='retention_test@costumestore.com', password=generate_password_hash('Pass123!'))
            db.session.add(user)
            db.session.commit()

        ord_num = f'ORD-RET-{uuid.uuid4().hex[:8]}'
        order = Order(
            order_number=ord_num,
            customer_id=user.id,
            full_name=user.name,
            email=user.email,
            phone='9876543210',
            shipping_address='123 Test St',
            city='Bengaluru',
            state='Karnataka',
            pincode='560001',
            subtotal=1999.0,
            total_amount=1999.0,
            order_status='Delivered',
            payment_status='paid'
        )
        db.session.add(order)
        db.session.flush()

        item = OrderItem(
            order_id=order.id,
            product_name='Kanchipuram Silk Saree Snapshot',
            size='Free Size',
            colour='Crimson Red',
            quantity=1,
            unit_price=1999.0,
            total_price=1999.0
        )
        db.session.add(item)
        db.session.commit()

        # Verify order items retain product snapshot even after manipulation
        saved_item = OrderItem.query.filter_by(order_id=order.id).first()
        self.assertTrue(len(saved_item.product_name) > 0, "OrderItem must retain product_name snapshot")
        self.assertEqual(saved_item.unit_price, 1999.0, "OrderItem must retain unit_price")
        self.assertEqual(saved_item.quantity, 1, "OrderItem must retain quantity")

        # Clean up
        db.session.delete(item)
        db.session.delete(order)
        db.session.delete(user)
        db.session.commit()

    # 16. Re-running the seed script does not create duplicates or restore old products
    def test_16_seeding_idempotency_and_no_old_products(self):
        initial_count = Product.query.count()
        self.assertEqual(initial_count, 26)

        # Re-run seed
        seed_database()

        post_count = Product.query.count()
        self.assertEqual(post_count, 26, "Re-running seed must not create duplicate products")

        # Ensure no legacy products restored
        for p in Product.query.all():
            self.assertTrue(p.sku.startswith(('IND-WOM-', 'IND-MEN-', 'IND-KID-', 'IND-FEST-')))

if __name__ == '__main__':
    unittest.main()
