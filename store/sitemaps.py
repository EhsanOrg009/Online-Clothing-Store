"""نقشهٔ سایت پویا (Dynamic XML Sitemap) برای صفحات عمومی فروشگاه."""

from __future__ import annotations

from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.sitemaps import Sitemap
from django.core.exceptions import ImproperlyConfigured
from django.db.models import Count, Max
from django.urls import reverse

from products.models import Category, Product


def get_storefront_origin() -> tuple[str, str]:
    """استخراج (scheme, netloc) از `settings.SITE_URL` بدون اعتماد به Host هدر."""
    parsed = urlsplit(settings.SITE_URL)
    if not parsed.scheme or not parsed.netloc:
        raise ImproperlyConfigured(
            "SITE_URL must be configured with a valid scheme and host."
        )
    return parsed.scheme, parsed.netloc


class StorefrontSitemap(Sitemap):
    """پایهٔ Sitemap که دامنه و پروتکل را منحصراً از `settings.SITE_URL` می‌گیرد."""

    def get_protocol(self, protocol=None) -> str:
        scheme, _ = get_storefront_origin()
        return scheme

    def get_domain(self, site=None) -> str:
        _, netloc = get_storefront_origin()
        return netloc


class StaticSitemap(StorefrontSitemap):
    """صفحات عمومی ثابت فروشگاه (خانه، فروشگاه، فهرست دسته‌بندی‌ها)."""

    def items(self):
        return ["store:home", "store:product_list", "store:categories"]

    def location(self, item: str) -> str:
        return reverse(item)


class CategorySitemap(StorefrontSitemap):
    """دسته‌بندی‌های فعال که در خود یا زیردسته‌های فعالشان محصول زنده دارند.

    برای جلوگیری از N+1 کوئری:
      ۱. تمام دسته‌های فعال در یک کوئری خوانده می‌شوند.
      ۲. تعداد و آخرین `updated_at` محصولات زنده به تفکیک `category_id` در یک
         کوئری تجمیعی (`GROUP BY`) محاسبه می‌شود.
      ۳. درخت سلسله‌مراتب دسته‌های فعال و زمان مؤثر بروزرسانی در حافظه محاسبه
         می‌شود.
    """

    def items(self):
        active_categories = list(
            Category.objects.filter(is_active=True)
            .only("id", "parent_id", "slug", "updated_at", "sort_order", "name")
            .order_by("sort_order", "name", "id")
        )
        if not active_categories:
            return []

        active_ids = [cat.id for cat in active_categories]
        product_stats = {
            row["category_id"]: row
            for row in Product.objects.live()
            .filter(category_id__in=active_ids)
            .values("category_id")
            .annotate(
                live_count=Count("id"),
                latest_product_updated=Max("updated_at"),
            )
        }

        children_map: dict[int | None, list[Category]] = {}
        for cat in active_categories:
            children_map.setdefault(cat.parent_id, []).append(cat)

        # (has_live, effective_lastmod) برای هر دسته با حافظه‌سازی و محافظت در برابر حلقه
        memo: dict[int, tuple[bool, object]] = {}

        def evaluate(category: Category, visiting: set[int]) -> tuple[bool, object]:
            if category.id in memo:
                return memo[category.id]
            if category.id in visiting:
                return False, category.updated_at

            visiting.add(category.id)
            stats = product_stats.get(category.id)
            has_live = bool(stats and stats["live_count"] > 0)
            latest = category.updated_at
            if stats and stats["latest_product_updated"] and stats["latest_product_updated"] > latest:
                latest = stats["latest_product_updated"]

            for child in children_map.get(category.id, ()):
                child_has_live, child_latest = evaluate(child, visiting)
                if child_has_live:
                    has_live = True
                    if child_latest and (latest is None or child_latest > latest):
                        latest = child_latest

            visiting.remove(category.id)
            result = (has_live, latest)
            memo[category.id] = result
            return result

        eligible: list[Category] = []
        for cat in active_categories:
            has_live, effective_lastmod = evaluate(cat, set())
            if has_live:
                cat._effective_lastmod = effective_lastmod
                eligible.append(cat)
        return eligible

    def location(self, obj: Category) -> str:
        return reverse("store:category", kwargs={"category_slug": obj.slug})

    def lastmod(self, obj: Category):
        return getattr(obj, "_effective_lastmod", obj.updated_at)


class ProductSitemap(StorefrontSitemap):
    """محصولات زندهٔ فروشگاه (منتشرشده، فعال، غیرآرشیوشده)."""

    def items(self):
        return Product.objects.live().only("id", "slug", "updated_at").order_by("-updated_at", "id")

    def location(self, obj: Product) -> str:
        return reverse("store:product_detail", kwargs={"slug": obj.slug})

    def lastmod(self, obj: Product):
        return obj.updated_at


sitemaps = {
    "static": StaticSitemap,
    "categories": CategorySitemap,
    "products": ProductSitemap,
}
