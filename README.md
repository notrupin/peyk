# Peyk — کلاینت غیررسمی پیام‌رسان شاد (GTK4 + Libadwaita)

**پیک (Peyk) یک کلاینت دسکتاپ غیررسمی برای پیام‌رسان شاد ([my.shad.ir](https://my.shad.ir)) است** که
با **Python**، **GTK4** و **Libadwaita** نوشته شده. این برنامه هویت بصری و نام کاملاً مستقل خود را دارد و
در رابط کاربری آن از نام و لوگوی رسمی شاد استفاده نمی‌شود.

> **سلب مسئولیت (Disclaimer):**
> این پروژه **یک کلاینت غیررسمی و کاملاً مستقل** است و هیچ‌گونه وابستگی، تأیید یا ارتباط رسمی با سرویس
> پیام‌رسانی مذکور یا سازندهٔ آن ندارد. این پروژه با نام و لوگوی مستقل «Peyk» منتشر می‌شود و از نام،
> لوگو یا نشان‌های تجاری سرویس مذکور در برند و رابط کاربری خود استفاده نمی‌کند.
> همهٔ نام‌ها، لوگوها و برندهایی که در مستندات این مخزن برای توضیح قابلیت‌هم‌کنندگی ذکر شده‌اند، متعلق به
> دارندگان خود هستند و تنها برای تشخیص سرویس مقصد به کار رفته‌اند.
> اطلاعات نشست (`session.json`)، تنظیمات، پیش‌نویس‌ها و کش فایل‌ها فقط به‌صورت محلی روی دستگاه شما ذخیره
> می‌شوند. استفاده از این نرم‌افزار با مسئولیت خودتان است.

## قابلیت‌ها

- تمرکز صرف روی **بخش پیام‌رسان** (بدون بخش‌های اضافی وب‌سایت)
- ورود با **شماره موبایل + کد یک‌بارمصرف (OTP)** و پشتیبانی از **گذرواژه تأیید دومرحله‌ای**
- پیاده‌سازی کامل پروتکل رمزنگاری و امضای نسخهٔ ۶ (`AES-256-CBC`، تبدیل `auth`، تولید کلید `RSA-1024`،
  رمزگشایی `RSA-OAEP` و امضای `RSA-SHA256`)
- ارتباط آنی از طریق **WebSocket** (`handShake` + پینگ **۲۵ ثانیه‌ای**)، همگام‌سازی خودکار، اتصال مجدد و
  جابه‌جایی خودکار سرورها و دیتاسنترها (`getDCs` Auto-failover) هنگام بروز خطا
- رابط کاربری بومی **GTK4 + Adwaita** دوزبانه (**فارسی / انگلیسی**) با جهت‌دهی **RTL/LTR**، تقویم
  **شمسی / میلادی** و تم **سیستم / روشن / تاریک**
- مدیریت گفتگوها: پوشه‌های گفتگو، فیلتر گفتگوها (همه / خوانده‌نشده / شخصی / گروه / کانال)، بایگانی
  گفتگوها، سنجاق و بی‌صدا کردن گفتگو، جستجوی محلی و سراسری و دیالوگ مخاطبین
- امکانات کامل پیام‌ها: پاسخ (Reply)، بازارسال (Forward)، ویرایش، حذف، سنجاق پیام (Pin/Unpin)، انتخاب
  دسته‌جمعی پیام‌ها، جستجوی درون گفتگو، واکنش‌ها (Reactions)، ارسال بی‌صدا (`is_mute`)، پیش‌نویس‌های
  ماندگار برای هر گفتگو (`drafts.json`)، قالب‌بندی Markdown و لینک/منشن‌های قابل کلیک
- کارت‌های غنی پیام: نظرسنجی (عادی و آزمون + فهرست رأی‌دهندگان)، موقعیت مکانی، کارت مخاطب، کارت پخش
  زنده و دکمه‌های شیشه‌ای ربات
- **استیکر و گیف**: پنجره استیکرها و گیف‌های ذخیره‌شده (`Trending` و `My Stickers`) همراه با کش و نمایش
  تصویر استیکرها در گفتگوها و ذخیره گیف‌ها
- **ارسال و پخش چندرسانه‌ای**: ارسال فایل با پنجره انتخاب، کشیدن‌ورهاکردن (Drag & Drop) و چسباندن تصویر
  از کلیپ‌بورد (Paste)، استخراج خودکار متادیتا و تصویر بندانگشتی، نوار پخش صوتی ماندگار برای پیام‌های
  صوتی و موسیقی، پخش‌کننده داخلی گیف/ویدیو و لایت‌باکس تصاویر
- **مدیریت حساب و پروفایل**: مشاهده و ویرایش اطلاعات حساب، حریم خصوصی، نشست‌های فعال و لیست مسدودها؛
  پروفایل کاربر/گروه/کانال و رسانه‌های مشترک؛ اعلان‌های دسکتاپ بومی (`Gio.Notification`)

## پیش‌نیازها

این برنامه به پایتون **3.11+**، **Meson / Ninja**، بسته‌های **GTK4** / **Libadwaita** / **PyGObject**،
**GStreamer** (برای پخش داخلی صدا/ویدیو و استخراج متادیتای رسانه) و کتابخانه‌های پایتونی `cryptography`،
`requests` و `websockets` نیاز دارد. نصب `ffmpeg` نیز به‌صورت اختیاری به‌عنوان پشتیبان برای استخراج
پیش‌نمایش و متادیتا پشتیبانی می‌شود:

**Ubuntu / Debian:**
```bash
sudo apt update
sudo apt install -y \
  meson ninja-build gettext pkg-config libglib2.0-dev-bin \
  python3-gi python3-gi-cairo \
  python3-cryptography python3-requests python3-websockets \
  gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-gdkpixbuf-2.0 \
  gir1.2-gstreamer-1.0 gir1.2-gst-plugins-base-1.0 \
  gstreamer1.0-plugins-base gstreamer1.0-plugins-good \
  ffmpeg
```

**Fedora:**
```bash
sudo dnf install -y \
  meson ninja-build gettext pkgconf glib2-devel \
  python3-gobject python3-cryptography python3-requests python3-websockets \
  gtk4 libadwaita gdk-pixbuf2 gstreamer1 gstreamer1-plugins-base gstreamer1-plugins-good
```
*(و در صورت تمایل `ffmpeg` را نیز نصب کنید.)*

**Arch Linux:**
```bash
sudo pacman -S \
  meson ninja gettext pkgconf glib2 \
  python-gobject python-cryptography python-requests python-websockets \
  gtk4 libadwaita gdk-pixbuf2 gstreamer gst-plugins-base gst-plugins-good
```
*(و در صورت تمایل `ffmpeg` را نیز نصب کنید.)*

## نصب و اجرا (Meson)

ساخت و نصب با **Meson** و **Ninja** (هم‌راستا با ساختار استاندارد اپلیکیشن‌های GTK4/GNOME):

```bash
meson setup builddir
meson compile -C builddir
sudo meson install -C builddir
```

سپس برنامه را اجرا کنید:

```bash
peyk
```

یا برای اجرای مستقیم از ریشهٔ مخزن بدون نصب:

```bash
python3 -m src
```

برای بررسی سریع بارگذاری ماژول‌های GTK و برنامه:

```bash
python3 -m src --check-imports
```

### حذف برنامه (Uninstall)

در صورتی که پوشهٔ `builddir` هنوز موجود است:

```bash
sudo ninja -C builddir uninstall
```

*(اختیاری)* برای به‌روزرسانی کش منوی دسکتاپ/آیکون‌ها و پاک کردن داده‌های محلی کاربر:

```bash
sudo update-desktop-database /usr/local/share/applications
sudo gtk4-update-icon-cache -f /usr/local/share/icons/hicolor
rm -rf ~/.config/peyk ~/.cache/peyk
```

## ساختار پروژه

- `meson.build`: فایل اصلی بیلد **Meson** و تعریف زیرپوشه‌ها
- `src/`: کد منبع برنامه شامل کلاینت HTTP/آپلود/دانلود (`client.py`)، رمزنگاری v6 (`crypto.py`)، کلاینت
  WebSocket (`socket_client.py`)، ذخیره‌سازی و کش (`storage.py`)، بارگذاری منابع GResource
  (`resources.py`)، تحلیل متادیتای رسانه (`media_meta.py`)، قالب‌بندی متن (`formatting.py`)، مدل‌ها
  (`models.py`)، تاریخ شمسی (`jalali.py`)، اعلان‌ها (`notifications.py`)، بومی‌سازی (`i18n.py`)، نقطه
  ورود (`app.py`) و قالب اجرایی (`peyk.in`)
- `src/ui/`: کامپوننت‌های ماژولار GTK4 + Libadwaita شامل `main_window.py`، `login_view.py`،
  `chat_sync.py`، `chat_timeline.py`، `composer_media.py`، `message_row.py`، `message_actions.py`،
  `chat_row.py`، `media_viewer.py`، `feature_dialogs.py`، `poll_dialogs.py`، `profile_dialog.py`،
  `chat_profile_dialog.py` و `helpers.py`
- `data/`: فایل‌های `applications/io.github.notrupin.Peyk.desktop.in`،
  `metainfo/io.github.notrupin.Peyk.metainfo.xml.in`،
  `dbus-1/services/io.github.notrupin.Peyk.service.in`، استایل `gtk/style.css`، منابع
  `peyk.gresource.xml` و آیکون‌های `icons/scalable/`
- `po/`: پیکربندی و فایل‌های ترجمهٔ `gettext` (`LINGUAS`، `POTFILES`، `fa.po`) برای متادیتای دسکتاپ
  و AppStream
- `tests/`: مجموعه تست‌های واحد و رابط کاربری (`pytest`) شامل `test_client.py`، `test_crypto.py`،
  `test_i18n.py`، `test_jalali.py`، `test_notifications.py`، `test_packaging.py` و `test_ui.py`
- `agents.md`: راهنمای توسعه برای عامل‌های هوش مصنوعی و توسعه‌دهندگان

## مسیر ذخیرهٔ داده‌های محلی

- پیکربندی و نشست (`~/.config/peyk/` یا `$XDG_CONFIG_HOME/peyk`):
  - `session.json` (با سطح دسترسی `0600`)
  - `settings.json`
  - `drafts.json`
- کش فایل‌ها و اعلان‌ها (`~/.cache/peyk/` یا `$XDG_CACHE_HOME/peyk`):
  - `files/` (کش فایل‌ها و آواتارها با مدیریت LRU و سقف پیش‌فرض **۲۵۰ مگابایت**)
  - `notif-icons/` (آواتارهای ذخیره‌شده برای اعلان‌های دسکتاپ)

## اجرای تست‌ها

```bash
meson test -C builddir
# یا اجرای مستقیم pytest:
pytest
```

برای اجرای تست‌های کامل رابط کاربری در محیط بدون نمایشگر (Headless) با استفاده از **GTK Broadway**:

```bash
gtk4-broadwayd :5 &
GDK_BACKEND=broadway BROADWAY_DISPLAY=:5 G_ENABLE_DIAGNOSTIC=1 pytest
```

## مجوز و نکات حقوقی

- این پروژه یک کلاینت **غیررسمی و مستقل** است و هیچ ارتباطی با سرویس پیام‌رسانی مذکور یا سازنده آن ندارد.
- نام و لوگوی «Peyk» مستقل طراحی شده‌اند و از نشان‌های تجاری سرویس مقصد استفاده نمی‌کنند.
- استفاده از نام و نشانی سرویس مقصد در این مخزن صرفاً برای تشخیص قابلیت‌هم‌کنندگی (interoperability) است
  و تمامی این نشان‌های تجاری متعلق به دارندگان خودشان هستند.
- این نرم‌افزار برای استفاده شخصی طراحی شده و نگارنده هیچ‌گونه مسئولیتی در قبال نحوهٔ استفاده شما ندارد.
