# SEO، نقشهٔ سایت پویا (Sitemap Index) و Robots.txt

این مستند نحوهٔ پیاده‌سازی، نگهداری و ثبت نقشهٔ سایت و تنظیمات سئو در فروشگاه **MiniKandoo** را توضیح می‌دهد.

## ۱. نشانی‌های عمومی

- **Sitemap Index اصلی**: `https://minikandoo.ir/sitemap.xml`
- **بخش‌های فرزند (Child Sitemaps)**:
  - `https://minikandoo.ir/sitemap-static.xml`
  - `https://minikandoo.ir/sitemap-categories.xml`
  - `https://minikandoo.ir/sitemap-products.xml`
- **Robots.txt**: `https://minikandoo.ir/robots.txt`

## ۲. معماری Sitemap Index و صفحه‌بندی

نقطهٔ پایانی `/sitemap.xml` یک سند استاندارد `<sitemapindex>` برمی‌گرداند و هر بخش را به مسیر اختصاصی `/sitemap-<section>.xml` ارجاع می‌دهد:

- `sitemap_index` در [`store/sitemaps.py`](../store/sitemaps.py): خروجی `django.contrib.sitemaps.views.index` را با دامنه و پروتکل کانونیکال `settings.SITE_URL` یکسان‌سازی می‌کند تا هدر `Host` یا `X-Forwarded-Proto` نتواند روی `<loc>` های ایندکس یا لینک‌های صفحه‌بندی اثر بگذارد.
- `sitemap_section` در [`store/sitemaps.py`](../store/sitemaps.py): نقطهٔ پایانی هر بخش (`sitemap-<section>.xml`) است و هدر `X-Robots-Tag: noindex, noodp, noarchive` را که viewهای پیش‌فرض `index` و `sitemap` Django از طریق دکوراتور `x_robots_tag` اضافه می‌کنند، از پاسخ‌های XML حذف می‌کند. این حذف فقط مخصوص sitemap است؛ هدرها و متاهای صفحات HTML (مانند `<meta name="robots" content="noindex,follow">` صفحات فیلترشده) دست‌نخورده می‌مانند و سایر رفتارها (صفحه‌بندی `?p=`، `Last-Modified`، `Http404` بخش نامعتبر) حفظ شده‌اند.
- `StorefrontSitemap`: کلاس پایه با `limit = 50000` (مطابق سقف پروتکل Sitemap: حداکثر ۵۰٬۰۰۰ URL و حداکثر ۵۰ مگابایت حجم غیرفشرده در هر فایل). در صورت عبور تعداد رکوردهای یک بخش از `limit`، صفحات بعدی به‌صورت خودکار با پارامتر `?p=2`, `?p=3`, ... در `<sitemapindex>` درج می‌شوند.
- `StaticSitemap`، `CategorySitemap` و `ProductSitemap`: هرکدام دامنه و پروتکل را منحصراً از `settings.SITE_URL` می‌خوانند.

## ۳. قوانین انتخاب URL و محاسبهٔ `lastmod`

### صفحات ثابت مشمول (`StaticSitemap`)
- صفحهٔ اصلی: `/` (`store:home`)
- کاتالوگ اصلی فروشگاه: `/store/` (`store:product_list`)
- فهرست دسته‌بندی‌ها: `/categories/` (`store:categories`)

برای صفحات ثابت `<lastmod>` مصنوعی تولید نمی‌شود.

### دسته‌بندی‌های مشمول (`CategorySitemap`) و `lastmod` مؤثر
- **صلاحیت نمایش**: فقط دسته‌بندی‌های فعال (`is_active=True`) که خودشان یا حداقل یکی از زیردسته‌های فعالشان (در هر عمقی) حداقل یک محصول زنده داشته باشند. دسته‌بندی‌های غیرفعال، خالی یا دارای محصولات صرفاً پیش‌نویس/آرشیوشده حذف می‌شوند.
- **دقت `lastmod`**: برای هر دستهٔ واجد شرایط، بیشینهٔ زمان‌های زیر محاسبه می‌شود:
  - `updated_at` خود دسته
  - `updated_at` و `archived_at` تمام محصولات آن دسته (شامل محصولاتی که اخیراً منتشر، لغو انتشار، غیرفعال یا آرشیو شده‌اند)
  - `lastmod` مؤثر زیردسته‌های فعال و `updated_at` زیردسته‌هایی که غیرفعال شده‌اند
- این محاسبه با ۲ کوئری ثابت (بدون N+1) انجام می‌شود.

### محصولات مشمول (`ProductSitemap`)
- دقیقاً محصولات بازگشتی از `Product.objects.live()` (`is_published=True`، `is_active=True` و `archived_at IS NULL`).
- مقدار `<lastmod>` برابر با `product.updated_at` است و اسلاگ‌های فارسی با `reverse()` به‌درستی کدگذاری می‌شوند.

### مسیرهای مستثناشده
مسیرهای خصوصی و عملیاتی در Sitemap قرار نمی‌گیرند و در `robots.txt` مسدود شده‌اند:
`/admin/`، `/accounts/`، `/cart/`، `/checkout/`، `/orders/`، `/payments/`، `/healthz/`، `/readyz/`.

فایل‌های `/static/`، `/media/`، محصولات، دسته‌بندی‌ها و `/search/` در `robots.txt` مسدود نیستند؛ `/search/` و صفحات فیلترشده با `<meta name="robots" content="noindex,follow">` مدیریت می‌شوند.

## ۴. رفتار `robots.txt`

View مربوط به `robots_txt` در [`store/views.py`](../store/views.py) با دکوراتور `@require_safe` پیاده‌سازی شده است:
- درخواست `GET` کد `200` و متن استاندارد `robots.txt` را با `Content-Type: text/plain; charset=utf-8` برمی‌گرداند.
- درخواست `HEAD` کد `200` و بدنهٔ خالی برمی‌گرداند.
- روش‌های غیرامن مانند `POST` با کد `405 Method Not Allowed` رد می‌شوند.

## ۵. تست و بررسی محلی

```bash
DATABASE_ENGINE=sqlite3 .venv/bin/python manage.py test store.test_seo --settings=config.settings.development -v 2
DATABASE_ENGINE=sqlite3 .venv/bin/python manage.py check --settings=config.settings.development
DATABASE_ENGINE=sqlite3 .venv/bin/python manage.py test --settings=config.settings.development
```

## ۶. ثبت دستی در Google Search Console و Bing Webmaster Tools

> **نکته**: انتشار موفق `/sitemap.xml` به معنای خزش یا ایندکس فوری صفحات نیست؛ ثبت دستی زیر برای معرفی Sitemap Index به موتورهای جستجو لازم است.

### Google Search Console
1. وارد [Google Search Console](https://search.google.com/search-console) شوید و Property مربوط به `https://minikandoo.ir` را انتخاب کنید.
2. از منوی سمت چپ وارد بخش **Sitemaps** شوید.
3. در بخش **Add a new sitemap** نشانی `https://minikandoo.ir/sitemap.xml` (یا `sitemap.xml`) را وارد کرده و **Submit** را بزنید.

### Bing Webmaster Tools
1. وارد [Bing Webmaster Tools](https://www.bing.com/webmasters) شوید و سایت `https://minikandoo.ir` را انتخاب کنید.
2. از بخش **Sitemaps** روی **Submit sitemap** کلیک کرده و `https://minikandoo.ir/sitemap.xml` را ثبت کنید.
