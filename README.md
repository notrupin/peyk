<p align="center">
  <img src="data/icons/scalable/actions/peyk-logo.svg" width="128" alt="لوگوی Peyk" />
</p>

<h1 align="center">Peyk</h1>

<p align="center">
  <strong>یک کلاینت غیررسمی برای پیام‌رسان شاد</strong>
</p>

<p align="center">
  نوشته‌شده با Python، GTK4 و Libadwaita — دوزبانه (فارسی/انگلیسی) با جهت‌دهی RTL/LTR
</p>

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


## فهرست مطالب

- [قابلیت‌ها](#قابلیتها)
- [تصاویر (Screenshots)](#تصاویر-screenshots)
- [پیش‌نیازها](#پیشنیازها)
- [نصب](#نصب)
- [اجرای مستقیم بدون بیلد](#اجرای-مستقیم-بدون-بیلد-بدون-meson--ninja)
- [ساخت و نصب با Meson](#ساخت-و-نصب-با-meson-برای-بیلد)
- [ساختار پروژه](#ساختار-پروژه)
- [مسیر ذخیرهٔ داده‌های محلی](#مسیر-ذخیره-دادههای-محلی)
- [اجرای تست‌ها](#اجرای-تستها)
- [پیام نویسنده](#پیام-نویسنده)
- [نکات حقوقی](#نکات-حقوقی)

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


## تصاویر (Screenshots)

<p align="center">
  <img src="screenshots/login.png" width="45%" alt="Login" />
  <img src="screenshots/chats.png" width="45%" alt="Chats" />
</p>
<p align="center">
  <img src="screenshots/timeline.png" width="60%" alt="Timeline" />
</p>

> این تصاویر به‌زودی اضافه می‌شوند. اسکرین‌شات‌های خود را در پوشه‌ٔ
> [`screenshots/`](screenshots/) قرار دهید و همین‌جا به آن‌ها ارجاع دهید.

## نصب

دو راه برای استفاده دارید: **اجرای مستقیم بدون بیلد** (برای کاربران عادی که نمی‌خواهند
Meson/Ninja نصب کنند) و **ساخت و نصب با Meson** (برای توسعه‌دهندگان یا کسانی که نصب سیستمی
با آیکون و فایل دسکتاپ می‌خواهند).

## پیش‌نیازها

وابستگی‌های زیر برای **هر دو** روش لازم است (پایتون **3.11+**، بسته‌های **GTK4** / **Libadwaita** /
**PyGObject**، **GStreamer** برای پخش و متادیتای رسانه، و کتابخانه‌های پایتونی `cryptography`،
`requests` و `websockets`). ابزارهای بیلد (`meson`/`ninja`) فقط برای روش دوم نیاز است.

**Ubuntu / Debian:**
```bash
sudo apt install -y \
  python3-gi python3-gi-cairo \
  python3-cryptography python3-requests python3-websockets \
  gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-gdkpixbuf-2.0 \
  gir1.2-gstreamer-1.0 gir1.2-gst-plugins-base-1.0 \
  gstreamer1.0-plugins-base gstreamer1.0-plugins-good
```

**Fedora:**
```bash
sudo dnf install -y \
  python3-gobject python3-cryptography python3-requests python3-websockets \
  gtk4 libadwaita gdk-pixbuf2 gstreamer1 gstreamer1-plugins-base gstreamer1-plugins-good
```

**Arch Linux:**
```bash
sudo pacman -S \
  python-gobject python-cryptography python-requests python-websockets \
  gtk4 libadwaita gdk-pixbuf2 gstreamer gst-plugins-base gst-plugins-good
```

*(اختیاری)* نصب `ffmpeg` به‌عنوان پشتیبان برای استخراج بهتر پیش‌نمایش و متادیتای رسانه.

## اجرای مستقیم بدون بیلد (بدون Meson / Ninja)

اگر فقط می‌خواهید برنامه را اجرا کنید و نمی‌خواهید **Meson** یا **Ninja** نصب کنید، کار ساده است:
بدون هیچ کامپایل و نصبی، برنامه را مستقیم از سورس اجرا می‌کنید.

**۱) وابستگی‌ها را طبق بالا نصب کنید** (بخش «پیش‌نیازها» — تنها بخش اجرایی کافی است، بدون ابزار بیلد).

**۲) سورس را بگیرید و اجرا کنید:**
```bash
git clone https://github.com/notrupin/Peyk.git
cd Peyk
python3 -m src
```

برای بررسی سریع بارگذاری ماژول‌های GTK:
```bash
python3 -m src --check-imports
```

> اگر کتابخانه‌های پایتونی را با `pip` نصب می‌کنید: `pip install cryptography requests websockets`
> (نصب `pygobject` از مخزن سیستمعامل معمولاً مطمئن‌تر است).

## ساخت و نصب با Meson (برای بیلد)

اگر نصب سیستمی می‌خواهید (دستور `peyk` در PATH به‌همراه فایل دسکتاپ، آیکون و سرویس D-Bus)،
با مسیر استاندارد Meson/Ninja — هم‌راستا با اپلیکیشن‌های GTK4/GNOME:

**۱) ابزارهای بیلد را هم نصب کنید** (در کنار پیش‌نیازهای بالا):

- **Ubuntu / Debian:** `meson ninja-build gettext pkg-config libglib2.0-dev-bin`
- **Fedora:** `meson ninja-build gettext pkgconf glib2-devel`
- **Arch Linux:** `meson ninja gettext pkgconf glib2`

**۲) پیکربندی، کامپایل و نصب:**
```bash
git clone https://github.com/notrupin/Peyk.git
cd Peyk
meson setup builddir
meson compile -C builddir
sudo meson install -C builddir
```

**۳) برنامه را اجرا کنید:**
```bash
peyk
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

## پیام نویسنده

سلام!

خب من این برنامه رو وایب کد کردم چون واقعا توی اون سایت و برنامه به درد نخور راحت نبودم، و خب با اینکه یه سری از قابلیت هارو نداره چون اشتراک antigravity ایم تموم شد ولی تا حد خوبی کار هامو انجام میده و خب منم دانش زیادی از برنامه نویسی ندارم چون هنوز در حال یادگیریم و خودم نمیتونم خیلی گسترشش بدم :(

و خب احتمال خیلی زیاد اینو دراپ میکنم چون بعد یک ساله دیگه احتمالا دیگه به دردم نخوره :)

اگه ایده ای دارید، بهم بگید و خب اگه میدونید که دارید چیکار میکنید، میتونید یا pr بزنید اگه فهمیدم که چی میگید یا حداقل ایجنت فهمید احتمالا قبول میکنم :]

## نکات حقوقی

- این پروژه تحت **مجوز GPL-3.0** منتشر می‌شود. متن کامل در فایل
  [LICENSE](/LICENSE) آمده است. ([متن انگلیسی رسمی](https://www.gnu.org/licenses/gpl-3.0.html))
- **کپی‌رایت:** © 2026 [notrupin](https://github.com/notrupin). این برنامه نرم‌افزار آزاد است؛
  می‌توانید آن را بازنشر و تغییر دهید، به شرط آنکه نسخهٔ تغییر‌یافته هم تحت همین مجوز
  GPL-3.0 منتشر شود (ذکر منبع و حفظ اجازه‌نامه).
- این پروژه یک کلاینت **غیررسمی و مستقل** است و هیچ ارتباطی با سرویس پیام‌رسانی مذکور یا سازنده آن ندارد.
- نام و لوگوی «Peyk» مستقل طراحی شده‌اند و از نشان‌های تجاری سرویس مقصد استفاده نمی‌کنند.
- استفاده از نام و نشانی سرویس مقصد در این مخزن صرفاً برای تشخیص قابلیت‌هم‌کنندگی (interoperability) است
  و تمامی این نشان‌های تجاری متعلق به دارندگان خودشان هستند.
- این نرم‌افزار برای استفاده شخصی طراحی شده و نگارنده هیچ‌گونه مسئولیتی در قبال نحوهٔ استفاده شما ندارد.
