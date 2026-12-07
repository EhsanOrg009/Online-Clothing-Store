"""تست‌های جامع SEO: نقشهٔ سایت پویا (XML Sitemap)، robots.txt و canonical."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import timedelta
from urllib.parse import quote

from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from products.models import Category, Product

SITEMAP_NS = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}


def _parse_sitemap_urls(xml_bytes: bytes) -> tuple[ET.Element, dict[str, str | None]]:
    root = ET.fromstring(xml_bytes)
    entries: dict[str, str | None] = {}
    for url_el in root.findall("sm:url", SITEMAP_NS):
        loc = url_el.findtext("sm:loc", default="", namespaces=SITEMAP_NS)
        lastmod = url_el.findtext("sm:lastmod", default=None, namespaces=SITEMAP_NS)
        entries[loc] = lastmod
    return root, entries


@override_settings(
    SITE_URL="https://minikandoo.ir",
    ALLOWED_HOSTS=["testserver", "localhost", "evil.example.com", "api.minikandoo.ir", "minikandoo.ir"],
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

    def test_sitemap_endpoint_structure_and_exclusions(self):
        response = self.client.get("/sitemap.xml")
        self.assertEqual(response.status_code, 200)
        self.assertIn("xml", response["Content-Type"])

        root, entries = _parse_sitemap_urls(response.content)
        self.assertEqual(root.tag, "{http://www.sitemaps.org/schemas/sitemap/0.9}urlset")

        # No duplicates and no query strings
        all_locs = [
            el.text for el in root.findall("sm:url/sm:loc", SITEMAP_NS)
        ]
        self.assertEqual(len(all_locs), len(set(all_locs)))
        for loc in all_locs:
            self.assertNotIn("?", loc)
            self.assertTrue(loc.startswith("https://minikandoo.ir/"))

        # Static pages included without fake lastmod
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
        response = self.client.get("/sitemap.xml")
        _, entries = _parse_sitemap_urls(response.content)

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

    def test_category_effective_lastmod_reflects_descendant_product(self):
        newer = timezone.now() + timedelta(days=2)
        Product.objects.filter(pk=self.persian_product.pk).update(updated_at=newer)

        response = self.client.get("/sitemap.xml")
        _, entries = _parse_sitemap_urls(response.content)
        expected_date = newer.date().isoformat()
        self.assertEqual(
            entries["https://minikandoo.ir/store/category/womens-wear/"],
            expected_date,
        )

    def test_product_inclusion_exclusion_and_lastmod(self):
        response = self.client.get("/sitemap.xml")
        _, entries = _parse_sitemap_urls(response.content)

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

    def test_host_header_cannot_spoof_sitemap_domain(self):
        for host in ("evil.example.com", "api.minikandoo.ir", "localhost:8000"):
            response = self.client.get("/sitemap.xml?utm=1", HTTP_HOST=host)
            self.assertEqual(response.status_code, 200)
            _, entries = _parse_sitemap_urls(response.content)
            for loc in entries:
                self.assertTrue(loc.startswith("https://minikandoo.ir/"))
                self.assertNotIn("evil.example.com", loc)
                self.assertNotIn("api.minikandoo.ir", loc)
                self.assertNotIn("localhost", loc)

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
        _, entries = _parse_sitemap_urls(self.client.get("/sitemap.xml").content)
        self.assertNotIn("https://minikandoo.ir/product/summer-hat/", entries)
        self.assertNotIn("https://minikandoo.ir/store/category/hats/", entries)

        # Publish: both appear
        new_prod.is_published = True
        new_prod.save(update_fields=["is_published"])
        _, entries = _parse_sitemap_urls(self.client.get("/sitemap.xml").content)
        self.assertIn("https://minikandoo.ir/product/summer-hat/", entries)
        self.assertIn("https://minikandoo.ir/store/category/hats/", entries)

        # Archive product: both disappear
        new_prod.archived_at = timezone.now()
        new_prod.save(update_fields=["archived_at"])
        _, entries = _parse_sitemap_urls(self.client.get("/sitemap.xml").content)
        self.assertNotIn("https://minikandoo.ir/product/summer-hat/", entries)
        self.assertNotIn("https://minikandoo.ir/store/category/hats/", entries)

        # Restore product, then deactivate category: category disappears
        new_prod.archived_at = None
        new_prod.save(update_fields=["archived_at"])
        new_cat.is_active = False
        new_cat.save(update_fields=["is_active"])
        _, entries = _parse_sitemap_urls(self.client.get("/sitemap.xml").content)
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

        from store.sitemaps import CategorySitemap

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

    def test_robots_txt(self):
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
