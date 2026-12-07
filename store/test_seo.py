"""تست‌های جامع SEO: Sitemap Index، نقشهٔ سایت پویا، robots.txt و canonical."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import quote, urlsplit

from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from products.models import Category, Product
from store.sitemaps import CategorySitemap, ProductSitemap

SITEMAP_NS = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}


def _parse_sitemap_index(xml_bytes: bytes) -> tuple[ET.Element, list[str]]:
    root = ET.fromstring(xml_bytes)
    locs = [el.text for el in root.findall("sm:sitemap/sm:loc", SITEMAP_NS) if el.text]
    return root, locs


def _parse_sitemap_urls(xml_bytes: bytes) -> tuple[ET.Element, dict[str, str | None]]:
    root = ET.fromstring(xml_bytes)
    entries: dict[str, str | None] = {}
    for url_el in root.findall("sm:url", SITEMAP_NS):
        loc = url_el.findtext("sm:loc", default="", namespaces=SITEMAP_NS)
        lastmod = url_el.findtext("sm:lastmod", default=None, namespaces=SITEMAP_NS)
        entries[loc] = lastmod
    return root, entries


def _fetch_all_sitemap_entries(client, **extra) -> tuple[list[str], dict[str, str | None]]:
    index_res = client.get("/sitemap.xml", **extra)
    assert index_res.status_code == 200
    _, child_locs = _parse_sitemap_index(index_res.content)
    all_entries: dict[str, str | None] = {}
    for loc in child_locs:
        parsed = urlsplit(loc)
        path_with_query = parsed.path + (f"?{parsed.query}" if parsed.query else "")
        child_res = client.get(path_with_query, **extra)
        assert child_res.status_code == 200
        _, child_entries = _parse_sitemap_urls(child_res.content)
        all_entries.update(child_entries)
    return child_locs, all_entries


@override_settings(
    SITE_URL="https://minikandoo.ir",
    ALLOWED_HOSTS=[
        "testserver",
        "localhost",
        "evil.example",
        "evil.example.com",
        "api.minikandoo.ir",
        "minikandoo.ir",
    ],
)
class SitemapTests(TestCase):
    def setUp(self):
        self.active_cat = Category.objects.create(
            name="پیراهن مردانه",
            slug="mens-shirts",
            is_active=True,
        )
        self.parent_cat = Category.objects.create(
            name="پوشاک زنانه",
            slug="womens-wear",
            is_active=True,
        )
        self.child_cat = Category.objects.create(
            name="شومیز",
            slug="blouses",
            parent=self.parent_cat,
            is_active=True,
        )
        self.grandchild_cat = Category.objects.create(
            name="شومیز حریر",
            slug="شومیز-حریر",
            parent=self.child_cat,
            is_active=True,
        )
        self.empty_cat = Category.objects.create(
            name="دسته خالی",
            slug="empty-cat",
            is_active=True,
        )
        self.inactive_cat = Category.objects.create(
            name="دسته غیرفعال",
            slug="inactive-cat",
            is_active=False,
        )
        self.unpublished_only_cat = Category.objects.create(
            name="فقط پیش‌نویس",
            slug="draft-only-cat",
            is_active=True,
        )
        self.archived_only_cat = Category.objects.create(
            name="فقط آرشیو",
            slug="archived-only-cat",
            is_active=True,
        )

        self.live_product = Product.objects.create(
            name="پیراهن کتان",
            slug="linen-shirt",
            category=self.active_cat,
            base_price=550000,
            is_published=True,
            is_active=True,
        )
        self.persian_product = Product.objects.create(
            name="شومیز مجلسی",
            slug="شومیز-مجلسی",
            category=self.grandchild_cat,
            base_price=750000,
            is_published=True,
            is_active=True,
        )
        self.unpublished_product = Product.objects.create(
            name="محصول پیش‌نویس",
            slug="draft-product",
            category=self.unpublished_only_cat,
            base_price=300000,
            is_published=False,
            is_active=True,
        )
        self.inactive_product = Product.objects.create(
            name="محصول غیرفعال",
            slug="inactive-product",
            category=self.active_cat,
            base_price=300000,
            is_published=True,
            is_active=False,
        )
        self.archived_product = Product.objects.create(
            name="محصول آرشیوشده",
            slug="archived-product",
            category=self.archived_only_cat,
            base_price=300000,
            is_published=True,
            is_active=True,
            archived_at=timezone.now(),
        )
        self.inactive_cat_product = Product.objects.create(
            name="محصول دسته غیرفعال",
            slug="inactive-cat-product",
            category=self.inactive_cat,
            base_price=400000,
            is_published=True,
            is_active=True,
        )

    def test_sitemap_index_structure_and_child_sections(self):
        response = self.client.get("/sitemap.xml")
        self.assertEqual(response.status_code, 200)
        self.assertIn("xml", response["Content-Type"])

        root, child_locs = _parse_sitemap_index(response.content)
        self.assertEqual(root.tag, "{http://www.sitemaps.org/schemas/sitemap/0.9}sitemapindex")
        self.assertEqual(
            child_locs,
            [
                "https://minikandoo.ir/sitemap-static.xml",
                "https://minikandoo.ir/sitemap-categories.xml",
                "https://minikandoo.ir/sitemap-products.xml",
            ],
        )

        # Every child sitemap is accessible and has a urlset root
        all_locs: list[str] = []
        for loc in child_locs:
            child_res = self.client.get(urlsplit(loc).path)
            self.assertEqual(child_res.status_code, 200)
            self.assertIn("xml", child_res["Content-Type"])
            child_root, _ = _parse_sitemap_urls(child_res.content)
            self.assertEqual(
                child_root.tag, "{http://www.sitemaps.org/schemas/sitemap/0.9}urlset"
            )
            all_locs.extend(
                el.text for el in child_root.findall("sm:url/sm:loc", SITEMAP_NS) if el.text
            )

        # Unknown section returns 404
        self.assertEqual(self.client.get("/sitemap-unknown.xml").status_code, 404)

        # No duplicates and no query strings
        self.assertEqual(len(all_locs), len(set(all_locs)))
        for loc in all_locs:
            self.assertNotIn("?", loc)
            self.assertTrue(loc.startswith("https://minikandoo.ir/"))

        # Static pages included without fake lastmod
        _, entries = _fetch_all_sitemap_entries(self.client)
        self.assertIn("https://minikandoo.ir/", entries)
        self.assertIn("https://minikandoo.ir/store/", entries)
        self.assertIn("https://minikandoo.ir/categories/", entries)
        self.assertIsNone(entries["https://minikandoo.ir/"])
        self.assertIsNone(entries["https://minikandoo.ir/store/"])
        self.assertIsNone(entries["https://minikandoo.ir/categories/"])

        # Private/operational routes excluded
        for excluded in (
            "/admin/",
            "/accounts/",
            "/cart/",
            "/checkout/",
            "/orders/",
            "/payments/",
            "/healthz/",
            "/readyz/",
            "/search/",
        ):
            self.assertFalse(
                any(excluded in loc for loc in all_locs),
                f"Excluded path {excluded} leaked into sitemap",
            )

    def test_category_hierarchy_and_eligibility(self):
        _, entries = _fetch_all_sitemap_entries(self.client)

        # Eligible: direct live product + nested active descendants (2+ levels)
        self.assertIn("https://minikandoo.ir/store/category/mens-shirts/", entries)
        self.assertIn("https://minikandoo.ir/store/category/womens-wear/", entries)
        self.assertIn("https://minikandoo.ir/store/category/blouses/", entries)
        persian_cat_loc = f"https://minikandoo.ir/store/category/{quote('شومیز-حریر')}/"
        self.assertIn(persian_cat_loc, entries)

        # Excluded: empty, inactive, unpublished-only, archived-only
        self.assertNotIn("https://minikandoo.ir/store/category/empty-cat/", entries)
        self.assertNotIn("https://minikandoo.ir/store/category/inactive-cat/", entries)
        self.assertNotIn("https://minikandoo.ir/store/category/draft-only-cat/", entries)
        self.assertNotIn("https://minikandoo.ir/store/category/archived-only-cat/", entries)

        # Inactive child with live product does NOT make an otherwise empty parent eligible
        parent_with_inactive_child = Category.objects.create(
            name="والد با فرزند غیرفعال",
            slug="parent-inactive-child",
            is_active=True,
        )
        inactive_child = Category.objects.create(
            name="فرزند غیرفعال",
            slug="inactive-child-with-prod",
            parent=parent_with_inactive_child,
            is_active=False,
        )
        Product.objects.create(
            name="محصول فرزند غیرفعال",
            slug="prod-in-inactive-child",
            category=inactive_child,
            base_price=150000,
            is_published=True,
            is_active=True,
        )
        _, entries = _fetch_all_sitemap_entries(self.client)
        self.assertNotIn(
            "https://minikandoo.ir/store/category/parent-inactive-child/", entries
        )

    def test_category_effective_lastmod_reflects_descendant_and_state_changes(self):
        # 1. Deep descendant live product update
        future_1 = timezone.now() + timedelta(days=2)
        Product.objects.filter(pk=self.persian_product.pk).update(updated_at=future_1)
        _, entries = _fetch_all_sitemap_entries(self.client)
        self.assertEqual(
            entries["https://minikandoo.ir/store/category/womens-wear/"],
            future_1.date().isoformat(),
        )

        # 2. Add a second live product under parent, then archive it -> parent lastmod updates
        sibling = Product.objects.create(
            name="تاپ زنانه",
            slug="womens-top",
            category=self.parent_cat,
            base_price=220000,
            is_published=True,
            is_active=True,
        )
        future_2 = timezone.now() + timedelta(days=4)
        Product.objects.filter(pk=sibling.pk).update(
            archived_at=future_2,
            is_published=False,
            is_active=False,
            updated_at=future_2,
        )
        _, entries = _fetch_all_sitemap_entries(self.client)
        self.assertEqual(
            entries["https://minikandoo.ir/store/category/womens-wear/"],
            future_2.date().isoformat(),
        )

        # 3. Unpublish/deactivate a product in descendant -> parent lastmod updates
        future_3 = timezone.now() + timedelta(days=6)
        extra_child_prod = Product.objects.create(
            name="شومیز نخی",
            slug="cotton-blouse",
            category=self.child_cat,
            base_price=320000,
            is_published=True,
            is_active=True,
        )
        Product.objects.filter(pk=extra_child_prod.pk).update(
            is_published=False,
            updated_at=future_3,
        )
        _, entries = _fetch_all_sitemap_entries(self.client)
        self.assertEqual(
            entries["https://minikandoo.ir/store/category/womens-wear/"],
            future_3.date().isoformat(),
        )

        # 4. Deactivate a child category while parent still has another live product -> parent lastmod updates
        extra_child = Category.objects.create(
            name="تونیک",
            slug="tunics",
            parent=self.parent_cat,
            is_active=True,
        )
        future_4 = timezone.now() + timedelta(days=8)
        Category.objects.filter(pk=extra_child.pk).update(
            is_active=False,
            updated_at=future_4,
        )
        _, entries = _fetch_all_sitemap_entries(self.client)
        self.assertEqual(
            entries["https://minikandoo.ir/store/category/womens-wear/"],
            future_4.date().isoformat(),
        )

    def test_product_inclusion_exclusion_and_lastmod(self):
        _, entries = _fetch_all_sitemap_entries(self.client)

        self.assertIn("https://minikandoo.ir/product/linen-shirt/", entries)
        self.assertEqual(
            entries["https://minikandoo.ir/product/linen-shirt/"],
            self.live_product.updated_at.date().isoformat(),
        )
        persian_prod_loc = f"https://minikandoo.ir/product/{quote('شومیز-مجلسی')}/"
        self.assertIn(persian_prod_loc, entries)

        self.assertNotIn("https://minikandoo.ir/product/draft-product/", entries)
        self.assertNotIn("https://minikandoo.ir/product/inactive-product/", entries)
        self.assertNotIn("https://minikandoo.ir/product/archived-product/", entries)

    def test_host_and_forwarded_proto_cannot_spoof_index_or_child_sitemaps(self):
        for host in ("evil.example", "localhost:8000", "api.minikandoo.ir"):
            index_res = self.client.get(
                "/sitemap.xml?utm=1",
                HTTP_HOST=host,
                HTTP_X_FORWARDED_PROTO="http",
            )
            self.assertEqual(index_res.status_code, 200)
            _, child_locs = _parse_sitemap_index(index_res.content)
            for child_loc in child_locs:
                self.assertTrue(child_loc.startswith("https://minikandoo.ir/"))
                self.assertNotIn("evil.example", child_loc)
                self.assertNotIn("api.minikandoo.ir", child_loc)
                self.assertNotIn("localhost", child_loc)

            child_locs, entries = _fetch_all_sitemap_entries(
                self.client,
                HTTP_HOST=host,
                HTTP_X_FORWARDED_PROTO="http",
            )
            self.assertEqual(len(child_locs), 3)
            for loc in entries:
                self.assertTrue(loc.startswith("https://minikandoo.ir/"))
                self.assertNotIn("evil.example", loc)
                self.assertNotIn("api.minikandoo.ir", loc)
                self.assertNotIn("localhost", loc)

    def test_sitemap_pagination_and_limit(self):
        # Create 3 more live products -> 5 total live products
        for i in range(3):
            Product.objects.create(
                name=f"شلوار {i}",
                slug=f"pants-{i}",
                category=self.active_cat,
                base_price=400000 + i * 10000,
                is_published=True,
                is_active=True,
            )

        with patch.object(ProductSitemap, "limit", 2):
            index_res = self.client.get(
                "/sitemap.xml",
                HTTP_HOST="evil.example",
                HTTP_X_FORWARDED_PROTO="http",
            )
            self.assertEqual(index_res.status_code, 200)
            _, child_locs = _parse_sitemap_index(index_res.content)

            product_pages = [loc for loc in child_locs if "/sitemap-products.xml" in loc]
            self.assertEqual(
                product_pages,
                [
                    "https://minikandoo.ir/sitemap-products.xml",
                    "https://minikandoo.ir/sitemap-products.xml?p=2",
                    "https://minikandoo.ir/sitemap-products.xml?p=3",
                ],
            )

            collected_product_locs: list[str] = []
            for page_loc in product_pages:
                parsed = urlsplit(page_loc)
                page_res = self.client.get(
                    parsed.path + (f"?{parsed.query}" if parsed.query else ""),
                    HTTP_HOST="evil.example",
                    HTTP_X_FORWARDED_PROTO="http",
                )
                self.assertEqual(page_res.status_code, 200)
                _, entries = _parse_sitemap_urls(page_res.content)
                for loc in entries:
                    self.assertTrue(loc.startswith("https://minikandoo.ir/product/"))
                    collected_product_locs.append(loc)

        # No item omitted and no item duplicated across pages
        self.assertEqual(len(collected_product_locs), Product.objects.live().count())
        self.assertEqual(len(collected_product_locs), len(set(collected_product_locs)))

    def test_sitemap_responses_omit_x_robots_tag_header(self):
        """هدر `X-Robots-Tag` نباید روی هیچ پاسخ XML نقشهٔ سایت برگردد."""
        index_res = self.client.get("/sitemap.xml")
        self.assertEqual(index_res.status_code, 200)
        self.assertNotIn("X-Robots-Tag", index_res.headers)
        self.assertFalse(index_res.has_header("X-Robots-Tag"))

        _, child_locs = _parse_sitemap_index(index_res.content)
        self.assertEqual(len(child_locs), 3)
        for loc in child_locs:
            parsed = urlsplit(loc)
            path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
            child_res = self.client.get(path)
            self.assertEqual(child_res.status_code, 200)
            self.assertNotIn(
                "X-Robots-Tag",
                child_res.headers,
                f"{path} must not send an X-Robots-Tag header",
            )

        # رفتار قبلی حفظ شده: `Last-Modified` همچنان روی بخش‌های دارای `lastmod` هست.
        products_res = self.client.get("/sitemap-products.xml")
        self.assertIn("Last-Modified", products_res.headers)

        # بخش نامعتبر همچنان 404 می‌دهد (بدون هدر sitemap).
        unknown_res = self.client.get("/sitemap-unknown.xml")
        self.assertEqual(unknown_res.status_code, 404)
        self.assertNotIn("X-Robots-Tag", unknown_res.headers)

        # صفحات HTML دست‌نخورده‌اند (این هدر اصلاً به آن‌ها اضافه نمی‌شد).
        home_res = self.client.get("/")
        self.assertEqual(home_res.status_code, 200)
        self.assertNotIn("X-Robots-Tag", home_res.headers)

    def test_paginated_sitemap_responses_omit_x_robots_tag_header(self):
        """پاسخ‌های صفحه‌بندی‌شده (`?p=2`، `?p=3`) نیز نباید این هدر را داشته باشند."""
        for i in range(3):
            Product.objects.create(
                name=f"کفش {i}",
                slug=f"shoes-{i}",
                category=self.active_cat,
                base_price=300000 + i * 10000,
                is_published=True,
                is_active=True,
            )

        with patch.object(ProductSitemap, "limit", 2):
            index_res = self.client.get("/sitemap.xml")
            self.assertEqual(index_res.status_code, 200)
            self.assertNotIn("X-Robots-Tag", index_res.headers)

            _, child_locs = _parse_sitemap_index(index_res.content)
            product_pages = [loc for loc in child_locs if "/sitemap-products.xml" in loc]
            self.assertEqual(len(product_pages), 3)

            for page_loc in product_pages:
                parsed = urlsplit(page_loc)
                page_path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
                page_res = self.client.get(page_path)
                self.assertEqual(page_res.status_code, 200)
                self.assertNotIn(
                    "X-Robots-Tag",
                    page_res.headers,
                    f"{page_path} must not send an X-Robots-Tag header",
                )
                # صفحه‌بندی و `Last-Modified` قبلی حفظ شده‌اند.
                self.assertIn("Last-Modified", page_res.headers)
                self.assertIn("xml", page_res["Content-Type"])
                _parse_sitemap_urls(page_res.content)

    def test_dynamic_updates_reflected_immediately(self):
        new_cat = Category.objects.create(name="کلاه", slug="hats", is_active=True)
        new_prod = Product.objects.create(
            name="کلاه تابستانی",
            slug="summer-hat",
            category=new_cat,
            base_price=200000,
            is_published=False,
            is_active=True,
        )

        # Unpublished: neither product nor empty category in sitemap
        _, entries = _fetch_all_sitemap_entries(self.client)
        self.assertNotIn("https://minikandoo.ir/product/summer-hat/", entries)
        self.assertNotIn("https://minikandoo.ir/store/category/hats/", entries)

        # Publish: both appear
        new_prod.is_published = True
        new_prod.save(update_fields=["is_published", "updated_at"])
        _, entries = _fetch_all_sitemap_entries(self.client)
        self.assertIn("https://minikandoo.ir/product/summer-hat/", entries)
        self.assertIn("https://minikandoo.ir/store/category/hats/", entries)

        # Archive product: both disappear
        new_prod.archive()
        _, entries = _fetch_all_sitemap_entries(self.client)
        self.assertNotIn("https://minikandoo.ir/product/summer-hat/", entries)
        self.assertNotIn("https://minikandoo.ir/store/category/hats/", entries)

        # Restore product, then deactivate category: category disappears
        new_prod.archived_at = None
        new_prod.is_active = True
        new_prod.is_published = True
        new_prod.save(update_fields=["archived_at", "is_active", "is_published", "updated_at"])
        new_cat.is_active = False
        new_cat.save(update_fields=["is_active", "updated_at"])
        _, entries = _fetch_all_sitemap_entries(self.client)
        self.assertNotIn("https://minikandoo.ir/store/category/hats/", entries)

    def test_category_sitemap_avoids_n_plus_one_queries(self):
        for i in range(15):
            cat = Category.objects.create(
                name=f"دسته تست {i}",
                slug=f"perf-cat-{i}",
                parent=self.parent_cat if i % 2 == 0 else None,
                is_active=True,
            )
            Product.objects.create(
                name=f"محصول تست {i}",
                slug=f"perf-prod-{i}",
                category=cat,
                base_price=100000,
                is_published=True,
                is_active=True,
            )

        with CaptureQueriesContext(connection) as ctx:
            items = CategorySitemap().items()
            for item in items:
                CategorySitemap().lastmod(item)

        self.assertLessEqual(len(ctx), 2)


@override_settings(
    SITE_URL="https://minikandoo.ir",
    ALLOWED_HOSTS=["testserver", "localhost", "evil.example.com", "minikandoo.ir"],
)
class RobotsAndCanonicalTests(TestCase):
    def setUp(self):
        self.category = Category.objects.create(
            name="تی‌شرت",
            slug="t-shirts",
            is_active=True,
        )
        self.products = [
            Product.objects.create(
                name=f"تی‌شرت {i}",
                slug=f"tshirt-{i}",
                category=self.category,
                base_price=250000 + i * 10000,
                is_published=True,
                is_active=True,
            )
            for i in range(15)
        ]

    def test_robots_txt_get_head_and_disallowed_methods(self):
        response = self.client.get("/robots.txt")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Type"].startswith("text/plain"))
        body = response.content.decode("utf-8")

        self.assertIn("User-agent: *", body)
        self.assertIn("Sitemap: https://minikandoo.ir/sitemap.xml", body)
        for path in ("/admin/", "/accounts/", "/cart/", "/checkout/", "/orders/", "/payments/"):
            self.assertIn(f"Disallow: {path}", body)
        for allowed in ("/static/", "/media/", "/product/", "/store/", "/categories/", "/search/"):
            self.assertNotIn(f"Disallow: {allowed}", body)

        head_res = self.client.head("/robots.txt")
        self.assertEqual(head_res.status_code, 200)
        self.assertTrue(head_res["Content-Type"].startswith("text/plain"))
        self.assertEqual(head_res.content, b"")

        post_res = self.client.post("/robots.txt")
        self.assertEqual(post_res.status_code, 405)

    def test_canonical_urls_ignore_host_and_query_params(self):
        checks = [
            (reverse("store:home") + "?utm_source=ig", "https://minikandoo.ir/"),
            (reverse("store:product_list") + "?utm_medium=cpc", "https://minikandoo.ir/store/"),
            (reverse("store:categories") + "?ref=nav", "https://minikandoo.ir/categories/"),
            (
                reverse("store:category", kwargs={"category_slug": "t-shirts"}) + "?fbclid=123",
                "https://minikandoo.ir/store/category/t-shirts/",
            ),
            (
                reverse("store:product_detail", kwargs={"slug": "tshirt-0"}) + "?utm_campaign=x",
                "https://minikandoo.ir/product/tshirt-0/",
            ),
        ]
        for url, expected_canonical in checks:
            response = self.client.get(url, HTTP_HOST="evil.example.com")
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, f'<link rel="canonical" href="{expected_canonical}">')
            self.assertNotContains(response, "evil.example.com")

    def test_search_and_filtered_pages_noindex_and_clean_canonical(self):
        search_res = self.client.get(reverse("store:search") + "?q=تیشرت")
        self.assertEqual(search_res.status_code, 200)
        self.assertContains(search_res, '<meta name="robots" content="noindex,follow">')
        self.assertContains(search_res, '<link rel="canonical" href="https://minikandoo.ir/search/">')

        filtered_store = self.client.get(reverse("store:product_list") + "?min_price=100000&sort=price_asc")
        self.assertEqual(filtered_store.status_code, 200)
        self.assertContains(filtered_store, '<meta name="robots" content="noindex,follow">')
        self.assertContains(filtered_store, '<link rel="canonical" href="https://minikandoo.ir/store/">')

        filtered_cat = self.client.get(
            reverse("store:category", kwargs={"category_slug": "t-shirts"}) + "?discount_only=on"
        )
        self.assertEqual(filtered_cat.status_code, 200)
        self.assertContains(filtered_cat, '<meta name="robots" content="noindex,follow">')
        self.assertContains(
            filtered_cat,
            '<link rel="canonical" href="https://minikandoo.ir/store/category/t-shirts/">',
        )

    def test_pagination_canonical_policy(self):
        page1 = self.client.get(reverse("store:product_list") + "?page=1")
        self.assertContains(page1, '<link rel="canonical" href="https://minikandoo.ir/store/">')
        self.assertNotContains(page1, "noindex")

        page2 = self.client.get(reverse("store:product_list") + "?page=2")
        self.assertContains(page2, '<link rel="canonical" href="https://minikandoo.ir/store/?page=2">')
        self.assertNotContains(page2, "noindex")
