"""نقشهٔ سایت پویا (Dynamic XML Sitemap) برای صفحات عمومی فروشگاه."""

from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit

from django.conf import settings
from django.contrib.sitemaps import Sitemap
from django.contrib.sitemaps import views as sitemap_views
from django.core.exceptions import ImproperlyConfigured
from django.db.models import Count, Max, Q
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


def _canonicalize_origin(url: str, scheme: str, netloc: str) -> str:
    """جایگزینی scheme و netloc یک URL با دامنهٔ کانونیکال فروشگاه."""
    parts = urlsplit(url)
    return urlunsplit((scheme, netloc, parts.path, parts.query, parts.fragment))


def _drop_x_robots_tag(response):
    """حذف هدر `X-Robots-Tag` از پاسخ‌های XML نقشهٔ سایت.

    viewهای `django.contrib.sitemaps.views.index` و `django.contrib.sitemaps.views.sitemap`
    با دکوراتور `x_robots_tag` هدر `X-Robots-Tag: noindex, noodp, noarchive` را اضافه
    می‌کنند. این هدر فقط برای پاسخ‌های sitemap حذف می‌شود؛ رفتار هدرهای صفحات HTML
    دست‌نخورده می‌ماند. پاسخ دریافتی بدون هیچ تغییر دیگری (وضعیت، `Last-Modified`،
    `Content-Type` و بدنهٔ XML) بازمی‌گردد.
    """
    response.headers.pop("X-Robots-Tag", None)
    return response


def sitemap_index(
    request,
    sitemaps,
    template_name="sitemap_index.xml",
    content_type="application/xml",
    sitemap_url_name="sitemap-section",
):
    """نقطهٔ پایانی Sitemap Index با تضمین دامنهٔ کانونیکال `settings.SITE_URL` و بدون هدر `X-Robots-Tag`."""
    response = sitemap_views.index(
        request,
        sitemaps=sitemaps,
        template_name=template_name,
        content_type=content_type,
        sitemap_url_name=sitemap_url_name,
    )
    scheme, netloc = get_storefront_origin()
    if response.context_data and "sitemaps" in response.context_data:
        for item in response.context_data["sitemaps"]:
            item.location = _canonicalize_origin(item.location, scheme, netloc)
    return _drop_x_robots_tag(response)


def sitemap_section(
    request,
    section,
    sitemaps,
    template_name="sitemap.xml",
    content_type="application/xml",
):
    """نقطهٔ پایانی هر بخش نقشهٔ سایت (`sitemap-<section>.xml`) بدون هدر `X-Robots-Tag`.

    تمام رفتار view پیش‌فرض Django (صفحه‌بندی با `?p=`، `Http404` برای بخش یا صفحهٔ
    نامعتبر، هدر `Last-Modified`) حفظ می‌شود؛ فقط هدر `X-Robots-Tag` حذف می‌گردد.
    """
    response = sitemap_views.sitemap(
        request,
        sitemaps=sitemaps,
        section=section,
        template_name=template_name,
        content_type=content_type,
    )
    return _drop_x_robots_tag(response)


class StorefrontSitemap(Sitemap):
    """پایهٔ Sitemap که دامنه و پروتکل را منحصراً از `settings.SITE_URL` می‌گیرد."""

    limit = 50000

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

    برای جلوگیری از N+1 کوئری و حفظ دقت `lastmod`:
      ۱. تمام دسته‌ها (فعال و غیرفعال) در یک کوئری خوانده می‌شوند.
      ۲. تعداد محصولات زنده و بیشینهٔ `updated_at` / `archived_at` تمام محصولات
         به تفکیک `category_id` در یک کوئری تجمیعی (`GROUP BY`) محاسبه می‌شود.
      ۳. صلاحیت نمایش (فقط زیردسته‌های فعال با محصول زنده) و `lastmod` مؤثر
         (شامل تغییر وضعیت یا آرشیو محصولات و غیرفعال‌شدن زیردسته‌ها) در حافظه
         محاسبه می‌شود.
    """

    def items(self):
        all_categories = list(
            Category.objects.only(
                "id",
                "parent_id",
                "slug",
                "is_active",
                "updated_at",
                "sort_order",
                "name",
            ).order_by("sort_order", "name", "id")
        )
        if not all_categories:
            return []

        product_stats = {
            row["category_id"]: row
            for row in Product.objects.values("category_id").annotate(
                live_count=Count(
                    "id",
                    filter=Q(
                        is_published=True,
                        is_active=True,
                        archived_at__isnull=True,
                    ),
                ),
                latest_product_updated=Max("updated_at"),
                latest_archived_at=Max("archived_at"),
            )
        }

        children_map: dict[int | None, list[Category]] = {}
        for cat in all_categories:
            children_map.setdefault(cat.parent_id, []).append(cat)

        # (has_live, effective_lastmod) برای هر دسته با حافظه‌سازی و محافظت در برابر حلقه
        memo: dict[int, tuple[bool, object]] = {}

        def evaluate(category: Category, visiting: set[int]) -> tuple[bool, object]:
            if category.id in memo:
                return memo[category.id]
            if category.id in visiting:
                return False, category.updated_at

            if not category.is_active:
                result = (False, category.updated_at)
                memo[category.id] = result
                return result

            visiting.add(category.id)
            stats = product_stats.get(category.id)
            has_live = bool(stats and stats["live_count"] > 0)
            latest = category.updated_at

            if stats:
                for ts in (stats["latest_product_updated"], stats["latest_archived_at"]):
                    if ts and (latest is None or ts > latest):
                        latest = ts

            for child in children_map.get(category.id, ()):
                if not child.is_active:
                    # غیرفعال‌شدن زیردسته محتوای صفحهٔ والد را تغییر می‌دهد.
                    if child.updated_at and (latest is None or child.updated_at > latest):
                        latest = child.updated_at
                    continue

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
        for cat in all_categories:
            if not cat.is_active:
                continue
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
        return (
            Product.objects.live()
            .only("id", "slug", "updated_at")
            .order_by("-updated_at", "id")
        )

    def location(self, obj: Product) -> str:
        return reverse("store:product_detail", kwargs={"slug": obj.slug})

    def lastmod(self, obj: Product):
        return obj.updated_at


sitemaps = {
    "static": StaticSitemap,
    "categories": CategorySitemap,
    "products": ProductSitemap,
}
