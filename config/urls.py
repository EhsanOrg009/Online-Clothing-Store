"""Root URL Configuration پروژه."""

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.sitemaps import views as sitemap_views
from django.urls import include, path

from common.views import healthz, readyz
from store.sitemaps import sitemap_index, sitemaps
from store.views import robots_txt

# ظاهر و عنوان‌های پنل مدیریت (فارسی و RTL)
admin.site.site_header = "پنل مدیریت فروشگاه پوشاک"
admin.site.site_title = "مدیریت فروشگاه"
admin.site.index_title = "داشبورد مدیریت"

urlpatterns = [
    # Healthcheck: برای Docker HEALTHCHECK و Load Balancer/مانیتورینگ.
    # روی HTTP هم پاسخ می‌دهد (از SECURE_SSL_REDIRECT مستثناست) و
    # nginx فقط از شبکه‌ی داخلی به آن دسترسی می‌دهد.
    path("healthz/", healthz, name="healthz"),
    path("readyz/", readyz, name="readyz"),
    path("robots.txt", robots_txt, name="robots_txt"),
    path(
        "sitemap.xml",
        sitemap_index,
        {"sitemaps": sitemaps, "sitemap_url_name": "sitemap-section"},
        name="sitemap-index",
    ),
    path(
        "sitemap-<section>.xml",
        sitemap_views.sitemap,
        {"sitemaps": sitemaps},
        name="sitemap-section",
    ),
    path("admin/", admin.site.urls),
    path("", include("store.urls")),
    path("accounts/", include("accounts.urls")),
    path("cart/", include("cart.urls")),
    path("", include("orders.urls")),
    path("payments/", include("payments.urls")),
]

handler400 = "common.views.bad_request"
handler403 = "common.views.permission_denied"
handler404 = "common.views.page_not_found"
handler500 = "common.views.server_error"

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
