# SEO، نقشهٔ سایت پویا (XML Sitemap) و Robots.txt

این مستند نحوهٔ پیاده‌سازی، نگهداری و ثبت نقشهٔ سایت و تنظیمات سئو در فروشگاه **MiniKandoo** را توضیح می‌دهد.

## ۱. نشانی‌های عمومی

- **Sitemap XML**: `https://minikandoo.ir/sitemap.xml`
- **Robots.txt**: `https://minikandoo.ir/robots.txt`

## ۲. نحوهٔ تولید پویا در Django

نقشهٔ سایت با استفاده از فریم‌ورک بومی `django.contrib.sitemaps` و بدون نیاز به فایل XML ایستا یا Job زمان‌بندی‌شده تولید می‌شود. هر درخواست به `/sitemap.xml` مستقیماً وضعیت فعلی دیتابیس را در قالب یک سند استاندارد `<urlset>` برمی‌گرداند.

کلاس‌های پیاده‌سازی‌شده در [`store/sitemaps.py`](../store/sitemaps.py):

- `StorefrontSitemap`: کلاس پایه که پروتکل و دامنه را منحصراً از `settings.SITE_URL` می‌خواند تا هدر `Host` درخواست نتواند دامنهٔ کانونیکال را تغییر دهد.
- `StaticSitemap`: صفحات عمومی ثابت فروشگاه.
- `CategorySitemap`: دسته‌بندی‌های واجد شرایط به همراه محاسبهٔ بهینهٔ `lastmod` مؤثر.
- `ProductSitemap`: محصولات زندهٔ فروشگاه.

## ۳. قوانین انتخاب و حذف URL ها

### صفحات ثابت مشمول (`StaticSitemap`)
- صفحهٔ اصلی: `/` (`store:home`)
- کاتالوگ اصلی فروشگاه: `/store/` (`store:product_list`)
- فهرست دسته‌بندی‌ها: `/categories/` (`store:categories`)

برای صفحات ثابت `<lastmod>` مصنوعی تولید نمی‌شود.

### دسته‌بندی‌های مشمول (`CategorySitemap`)
- فقط دسته‌بندی‌های فعال (`is_active=True`) که خودشان یا حداقل یکی از زیردسته‌های فعالشان (در هر عمقی) حداقل یک محصول زنده داشته باشند.
- دسته‌بندی‌های غیرفعال، خالی یا دارای محصولات صرفاً پیش‌نویس/آرشیوشده حذف می‌شوند.
- مقدار `<lastmod>` برابر با بیشینهٔ `updated_at` خود دسته و آخرین `updated_at` محصولات زندهٔ آن دسته و زیردسته‌های فعالش است.
- این محاسبه با ۲ کوئری تجمیعی ثابت (بدون N+1) انجام می‌شود.

### محصولات مشمول (`ProductSitemap`)
- دقیقاً محصولات بازگشتی از `Product.objects.live()` (`is_published=True`، `is_active=True` و `archived_at IS NULL`).
- محصولات منتشرنشده، غیرفعال یا آرشیوشده حذف می‌شوند.
- مقدار `<lastmod>` برابر با `product.updated_at` است.
- اسلاگ‌های فارسی از طریق `reverse()` و کدگذاری استاندارد UTF-8 پشتیبانی می‌شوند.

### مسیرهای مستثناشده
مسیرهای خصوصی، عملیاتی و غیراینکس‌پذیر در Sitemap قرار نمی‌گیرند و در `robots.txt` مسدود شده‌اند:
- `/admin/`
- `/accounts/`
- `/cart/`
- `/checkout/`
- `/orders/`
- `/payments/`
- `/healthz/` و `/readyz/`

فایل‌های `/static/`، رسانه‌های `/media/`، صفحات محصول، دسته‌بندی‌ها و `/search/` در `robots.txt` مسدود نیستند؛ صفحهٔ `/search/` و صفحات فیلترشده با تگ `<meta name="robots" content="noindex,follow">` مدیریت می‌شوند.

## ۴. بازتاب خودکار تغییرات و دامنهٔ کانونیکال (`SITE_URL`)

- هرگونه ایجاد، انتشار، لغو انتشار، آرشیو یا غیرفعال‌سازی محصول و دسته‌بندی بلافاصله در خروجی `/sitemap.xml` منعکس می‌شود.
- دامنه و پروتکل تمام لینک‌های Sitemap و تگ `<link rel="canonical">` از `settings.SITE_URL` گرفته می‌شود (در Production برابر `https://minikandoo.ir` و بدون استفاده از `api.minikandoo.ir` یا هدر `Host` ورودی).
- در صفحات فهرست، پارامترهای فیلتر و مرتب‌سازی از canonical حذف شده و `noindex,follow` اعمال می‌شود؛ صفحات صفحه‌بندی بدون فیلتر از صفحهٔ ۲ به بعد (`?page=2`, ...) canonical مجزا دارند.

## ۵. تست و بررسی محلی

اجرای تست‌های خودکار SEO با SQLite محلی:

```bash
DATABASE_ENGINE=sqlite3 .venv/bin/python manage.py test store.test_seo --settings=config.settings.development -v 2
```

بررسی دستی در سرور توسعه:

```bash
curl -i http://127.0.0.1:8000/robots.txt
curl -i http://127.0.0.1:8000/sitemap.xml
```

## ۶. ثبت دستی در Google Search Console و Bing Webmaster Tools

> **نکته مهم**: انتشار موفق `/sitemap.xml` به معنای خزش یا ایندکس فوری صفحات توسط موتورهای جستجو نیست؛ موتورهای جستجو پس از ثبت و بر اساس بودجهٔ خزش (Crawl Budget) و کیفیت صفحات اقدام به ایندکس می‌کنند.

### Google Search Console
1. وارد [Google Search Console](https://search.google.com/search-console) شوید و Property مربوط به `https://minikandoo.ir` را انتخاب کنید.
2. از منوی سمت چپ وارد بخش **Sitemaps** شوید.
3. در فیلد **Add a new sitemap** مقدار `sitemap.xml` (یا نشانی کامل `https://minikandoo.ir/sitemap.xml`) را وارد کرده و **Submit** را بزنید.
4. وضعیت را بررسی کنید تا به حالت `Success` درآید و تعداد URL های کشف‌شده نمایش داده شود.

### Bing Webmaster Tools
1. وارد [Bing Webmaster Tools](https://www.bing.com/webmasters) شوید و سایت `https://minikandoo.ir` را انتخاب کنید.
2. از منوی کناری وارد بخش **Sitemaps** شوید.
3. روی **Submit sitemap** کلیک کرده و نشانی `https://minikandoo.ir/sitemap.xml` را ثبت کنید.
