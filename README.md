<div dir="rtl">

# 🎬 Telegram Video Compressor

ربات تلگرامی فشرده‌ساز ویدیو: کاربر یک ویدیو می‌فرستد (هر حجمی، تا حدود **۲ گیگابایت**)، ربات با حفظ کیفیت آن را کوچک‌تر می‌کند، وضعیت پردازش را به‌صورت زنده نشان می‌دهد و فایل خروجی را برمی‌گرداند.

[![CI](https://github.com/AmirGFno/telegram-video-compressor/actions/workflows/ci.yml/badge.svg)](https://github.com/AmirGFno/telegram-video-compressor/actions/workflows/ci.yml)

---

## ویژگی‌ها

- **دریافت و ارسال ویدیوهای بزرگ تا ۲ گیگابایت** از طریق Local Bot API Server (دور زدن محدودیت ۲۰/۵۰ مگابایتی Bot API رسمی)
- **انتخاب کیفیت و رزولوشن قبل از شروع**: ربات می‌پرسد «بدون افت کیفیت» می‌خواهی یا «با تغییر کیفیت»، بعد منوی رزولوشن‌های **کوچکتر یا مساوی خود ویدیو** را نشان می‌دهد
- **تشخیص خودکار سخت‌افزار**: NVENC (اینویدیا) ← VAAPI (AMD/اینتل) ← QSV (اینتل) ← x264 (پردازشگر)؛ اگر GPU داشته باشید سرعت پردازش چند برابر می‌شود
- **پیشرفت زنده** در چت: درصد، سرعت پردازش (fps)، سرعت دانلود، زمان باقی‌مانده و حجم خروجی در حال رشد
- **صف پردازش** با قابلیت لغو (`/cancel`) و جلوگیری از پردازش همزمان چند ویدیو از یک کاربر
- **هوشمند در مصرف منابع**: اگر ویدیو از قبل بهینه باشد، بدون بازکدگذاری فقط بازکدگذاری (remux) می‌شود — در کمتر از یک ثانیه
- **متن‌های فارسی** برای همه تعامل‌ها با کاربر
- کد تمیز، تست‌شده (۸۶ تست) و بدون TODO/placeholder

---

## چگونه کار می‌کند

```mermaid
flowchart LR
    A["کاربر 📹"] -->|ویدیو تا ۲GB| B["بات (aiogram)"]
    B --> C{"BOT_API_MODE"}
    C -->|official| D["api.telegram.org<br/>سقف ۲۰MB"]
    C -->|local| E["Local Bot API Server<br/>تا ۲GB"]
    D --> F["دانلود + ffprobe"]
    E --> F
    F --> G{"برنامه پردازش"}
    G -->|"از قبل بهینه"| H["Remux (کپی جریان)<br/>⚡ خیلی سریع"]
    G -->|"نیاز به بازکدگذاری"| I["FFmpeg<br/>GPU یا CPU"]
    H --> J["ارسال نتیجه + آمار"]
    I --> J
    J --> A
```

**مراحل پردازش هر ویدیو:**

1. **انتخاب (منوی اینلاین)** — ربات قبل از شروع می‌پرسد: کیفیت «بدون افت» یا «با تغییر»؟ بعد منوی رزولوشن‌های ≤ رزولوشن اصلی را نشان می‌دهد (برای فایل‌های بدون اطلاعات رزولوشن در تلگرام، اول دانلود و بررسی می‌شود)
2. **دریافت** — پیام تلگرام (با `file_id`) گرفته می‌شود؛ دانلود به‌صورت استریم و با نمایش پیشرفت (در حالت منو، فایلِ از قبل دانلود‌شده دوباره دریافت نمی‌شود)
3. **تحلیل (ffprobe)** — کدک، رزولوشن، نرخ فریم، بیت‌ریت و مدت مشخص می‌شود
4. **برنامه‌ریزی** — تصمیم: «کپی جریان» یا «بازکدگذاری» با کیفیت و رزولوشن انتخابی کاربر
5. **اجرا (FFmpeg)** — با خروجی `-progress` و به‌روزرسانی پیام وضعیت با انسداد (throttle)
6. **ارسال** — فایل خروجی به‌همراه آمار (حجم قبل/بعد، درصد کاهش، روش، زمان)

---

## تصمیم‌های فنی و دلایل آن‌ها

### ۱. فریم‌ورک: aiogram 3

- کاملاً asynchronous (asyncio) — مناسب مدل «صف + چند worker» بدون مسدود کردن event loop
- پشتیبانی رسمی از **Local Bot API** از طریق `TelegramAPIServer.from_base(...)`
- آپلود فایل‌های بزرگ به‌صورت **استریم از دیسک** (هرگز کل فایل در RAM بارگذاری نمی‌شود؛ حتی ۲ گیگابایتی)
- نکته نسخه: `aiogram` بین `3.30` تا `3.32` پین شده، چون نسخه ۳.۳۳+ روی Python 3.11 هنگام import کرش می‌کند (باگ سازگاری pydantic/typing).

### ۲. دور زدن محدودیت حجم: Local Bot API Server

| | Bot API رسمی | Local Bot API (`--local`) |
|---|---|---|
| دانلود (`getFile`) | ۲۰ مگابایت | **بدون محدودیت** |
| آپلود (`sendDocument`) | ۵۰ مگابایت | **تا ۲۰۰۰ مگابایت** |
| نیاز به سرور اضافه | ❌ | ✅ یک سرویس (Docker یا باینری) |

**نکته معماری مهم:** سرور Local Bot API فقط endpoint سراسری `/bot<token>/<method>` را سرو می‌کند و مسیر HTTP برای دانلود فایل ندارد. در حالت `--local`، متد `getFile` یک **مسیر مطلق روی دیسک خود سرور** برمی‌گرداند. بنابراین:

- ربات و سرور Local باید **سیستم‌فایل مشترک** داشته باشند (یک هاست، یا یک Docker volume مشترک — در `docker-compose.yml` از قبل تنظیم شده)
- دانلود در حالت local = کپی مستقیم از دیسک (`is_local=True` در aiogram) که هم سریع‌تر است و هم پیشرفت دارد
- در حالت official، دانلود یک استریم HTTP است

این معماری در `compressor/downloader.py` پیاده شده و هر دو مسیر با پیشرفت و قابلیت لغو کار می‌کنند.

### ۳. استراتژی فشرده‌سازی (تعادل سرعت/کیفیت/حجم)

1. **کپی جریان (Remux)** — اگر ویدیو **از قبل H.264 باشد**، ارتفاعش زیر حد مجاز (`MAX_HEIGHT`) باشد، نرخ فریمش استاندارد باشد و بیت‌ریتش کمتر از `COPY_BELOW_BITRATE_KBPS` باشد، FFmpeg فقط جریان‌ها را بدون بازکدگذاری در MP4 می‌ریزد: **چند ثانیه‌ای، بدون حتی یک بیت افت کیفیت**. بیشتر ویدیوهایی که «از قبل کم حجم‌اند» از همین مسیر عبور می‌کنند.
2. **بازکدگذاری با CRF (یک‌مرحله‌ای)** — برای بقیه ویدیوها `libx264` با `CRF 23` و `preset veryfast`:
   - حالت **one-pass CRF** انتخاب شد نه دو-پاس (two-pass): اولویت با سرعت است؛ CRF خودش اندازه خروجی را هوشمند نگه می‌دارد
   - `veryfast` تعادل خوبی بین سرعت و کیفیت است (`ultrafast` برای سرورهای خیلی ضعیف قابل انتخاب است)
3. **کاهش رزولوشن** — ویدیوهای بالاتر از `MAX_HEIGHT` (پیش‌فرض ۷۲۰p) با `scale=-2:720` کوچک می‌شوند (نسبت تصویر حفظ و ابعاد زوج تضمین می‌شود). بزرگ‌ترین صرفه‌جویی حجم معمولاً همین‌جاست.
4. **سقف نرخ فریم** — بالاتر از `MAX_FPS` (پیش‌فرض ۶۰) با فیلتر `fps=60` محدود می‌شود (مثلاً ضبط‌های صفحه ۱۲۰fps).
5. **صوت** — اگر AAC ≤۱۹۲k باشد `copy` (بدون افت)، در غیر این صورت بازکدگذاری به `AUDIO_BITRATE` (پیش‌فرض 128k).
6. **خروجی همیشه MP4/H.264/AAC با `+faststart`** — سازگارترین فرمت برای تلگرام و پخش آنلاین.

### ۴. تشخیص خودکار سخت‌افزار

- `ffmpeg -encoders` فقط نشان می‌دهد انکودر **در باینری وجود دارد**؛ برای اینکه مطمئن شویم روی این سرور **کار می‌کند**، برای هر گزینه یک تست واقعی ۱-فریمی زده می‌شود (NVENC بدون GPU، VAAPI بدون `/dev/dri` و... همگی در همین مرحله رد می‌شوند).
- ترتیب `auto`: `h264_nvenc` ← `h264_vaapi` (با اولین render node) ← `h264_qsv` ← `libx264`.
- با `HARDWARE_ENCODER` می‌توان دستی اجبار کرد (یا `cpu` برای دور زدن مشکلات درایور).
- تنظیمات کیفیت هر انکودر جداگانه است چون مفهوم «کیفیت» در هر کدام فرق دارد: CRF (x264)، `-cq` (NVENC)، `global_quality` (QSV)، `-qp` (VAAPI) — همگی با حالت VBR-کیفیت تا خروجی کم‌حجم و باکیفیت بگیرند.

### ۵. صف پردازش و تجربه کاربری

- یک `asyncio.Queue` با `MAX_CONCURRENT_JOBS` worker (پیش‌فرض ۱ — برای VPS های کوچک مناسب است؛ با GPU می‌توان ۲-۳ کرد).
- **هر چت فقط یک ویدیو در صف/پردازش** دارد؛ ویدیوی دوم پیام «صبر کن» می‌گیرد (ساده‌تر و قابل‌پیش‌بینی از صف‌بندی پیچیده per-user).
- پیام وضعیت حداکثر هر `STATUS_EDIT_INTERVAL` ثانیه (پیش‌فرض ۲ ثانیه) به‌روز می‌شود — هم تجربه خوب، هم ریسک فلود-لیمیت تلگرام تقریباً صفر.
- **لغو با `/cancel`** در هر مرحله: وسط دانلود (چک بین چانک‌ها)، وسط FFmpeg (کشتن پروسه)، وسط آپلود (لغو تسک).
- اگر خروجی CRF بزرگ‌تر از ورودی دربیاید، **خودِ فایل اصلی** ارسال می‌شود (بدون خراب‌کردن تجربه کاربر).

### ۶. چرا `sendDocument` و نه `sendVideo`

تلگرام روی `sendVideo` ممکن است پردازش مجدد سمت خودش انجام دهد؛ `sendDocument` فایل را **دقیقاً همان‌طور که هست** تحویل می‌دهد و نام فایل هم حفظ می‌شود.

### ۷. GitHub Actions

یک workflow ساده (ریت + فرمت‌چک ruff و pytest) روی push/PR به `main` — دلیل: مطمئن شویم کد همیشه قابل اجرا می‌ماند؛ چون تست‌ها به ffmpeg واقعی هم دست می‌زنند، CI روی runner های ubuntu که ffmpeg دارند معنادار است.

### ۸. انتخاب کیفیت و رزولوشن توسط کاربر

قبل از شروع پردازش، ربات با دو منوی اینلاین می‌پرسد:

- **کیفیت**:
  - 📉 **بدون افت کیفیت** → `CRF_LOSSLESS` (پیش‌فرض ۱۸): بازکدگذاریِ بصری‌بی‌عیب؛ حتی صوتِ با بیت‌ریت بالا هم کپی می‌شود. اگر ویدیو از قبل h264/AAC و کم‌بیت‌ریت باشد که همان remux بدون بازکدگذاری انجام می‌شود (بی‌عیب‌ترین و سریع‌ترین حالت). دلیل انتخاب CRF به‌جای «بدون بازکدگذاریِ مطلق»: remux روی ویدیوی پرحجم تقریباً چیزی کم نمی‌کند؛ CRF پایین حجم را واقعاً کم می‌کند بدون تفاوت محسوس.
  - 🎚 **با تغییر کیفیت** → `CRF` معمولی (۲۳) یا انکودر سخت‌افزاری: حجم بهینه‌تر به‌قیمت تفاوت جزئیِ قابل‌قبول.
  - در حالت بدون افت، **همیشه x264** استفاده می‌شود (حتی اگر GPU موجود باشد) چون وعدهٔ کیفیت مهم‌تر از سرعت است؛ انکودرهای سخت‌افزاری برای این سطح از کیفیت تنظیم نشده‌اند.
- **رزولوشن**: فقط گزینه‌های **کوچکتر یا مساوی رزولوشن خود ویدیو** (مثلاً ویدیوی ۱۰۸۰p → ۱۰۸۰p (خود ویدیو)، ۷۲۰p، ۴۸۰p، ۳۶۰p، ۲۴۰p). دلیل: بزرگ‌تر کردن رزولوشن فقط حجم و زمان پردازش را زیاد می‌کند بدون اضافه‌کردن جزئیات واقعی؛ پس منو هرگز upscale پیشنهاد نمی‌دهد و خودِ پردازش هم هیچ‌وقت upscale نمی‌کند.
- **اطلاعات رزولوشن**: پیام‌های ویدیویی تلگرام عرض/ارتفاع دارند (منو آنی نمایش داده می‌شود)؛ فایل‌های ارسال‌شده به‌صورت «سند» فاقد اطلاعات‌اند، پس ربات اول فایل را دریافت و با ffprobe بررسی می‌کند و **همان فایل را برای پردازش نگه می‌دارد** تا دوباره دانلود نشود.
- منطقِ «کپی جریان» (remux) هم به رزولوشن انتخابی گره خورده: ویدیوی فشردهٔ ۱۰۸۰p وقتی کاربر ۱۰۸۰p را انتخاب کرده remux می‌شود، نه اینکه به‌خاطر سقف پیش‌فرض ۷۲۰p مجبور به بازکدگذاری شود.

---

## پیش‌نیازها

- **Python 3.11+** (در روش Docker لازم نیست نصب کنید)
- **FFmpeg** همراه `ffprobe` — `sudo apt install ffmpeg` (باید `libx264` داشته باشد؛ بسته استاندارد دبیان/اوبونتو دارد)
- یک **توکن ربات** از [@BotFather](https://t.me/BotFather)
- برای ویدیوهای بزرگ (اختیاری ولی توصیه‌شده): `TELEGRAM_API_ID` و `TELEGRAM_API_HASH` از [my.telegram.org](https://my.telegram.org/apps)
- Docker + Docker Compose v2 (در روش Docker)

---

## راه‌اندازی

### روش ۱) Docker — حالت ساده (official، تا ۲۰MB)

```bash
git clone https://github.com/AmirGFno/telegram-video-compressor.git
cd telegram-video-compressor
cp .env.example .env
# فقط BOT_TOKEN را ویرایش کنید
docker compose up -d --build
docker compose logs -f bot
```

### روش ۲) Docker — حالت Local (تا ۲ گیگابایت) ⭐

در فایل `.env`:

```ini
BOT_TOKEN=123456789:AA...
BOT_API_MODE=local
BOT_API_BASE=http://local-bot-api:8081
TELEGRAM_API_ID=123456        # از my.telegram.org
TELEGRAM_API_HASH=012345...   # از my.telegram.org
```

سپس:

```bash
docker compose --profile local up -d --build
docker compose logs -f
```

> ⚠️ **نکته انتقال:** اگر همین ربات قبلاً روی `api.telegram.org` اجرا شده، قبل از کوچ به سرور Local یک‌بار `logOut` بزنید تا آپدیت‌ها گم نشود:
> ```bash
> python -c "import asyncio; from aiogram import Bot; asyncio.run(Bot('YOUR_TOKEN').log_out())"
> ```
> ربات‌های تازه (که هرگز polling نکرده‌اند) به این مرحله نیاز ندارند.

### روش ۳) اجرا بدون Docker (روی VPS)

```bash
git clone https://github.com/AmirGFno/telegram-video-compressor.git
cd telegram-video-compressor
sudo apt install ffmpeg python3-venv        # پیش‌نیازها
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env                        # ویرایش BOT_TOKEN
python -m compressor
```

برای اجرای دائمی با systemd:

```ini
# /etc/systemd/system/video-compressor.service
[Unit]
Description=Telegram Video Compressor Bot
After=network.target

[Service]
WorkingDirectory=/opt/telegram-video-compressor
EnvironmentFile=/opt/telegram-video-compressor/.env
ExecStart=/opt/telegram-video-compressor/.venv/bin/python -m compressor
Restart=on-failure
User=bot

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable --now video-compressor
```

### روش ۴) اجرا روی GitHub Actions (رایگان، بدون VPS) ⭐

کل فرایند (دانلود از تلگرام ← پردازش ← آپلود) می‌تواند روی runner های رایگان GitHub اجرا شود — بدون هیچ سروری:

**سازوکار:** هر «جلسه» بات تا ۵ ساعت روی runner گیت‌هاب اجرا می‌شود و **قبل از پایان، جلسه بعدی را خودش می‌سازد** (زنجیره relay با `workflow_dispatch` — طبق مستندات گیت‌هاب این استثناي قانون «اجرای بازگشتی ممنوع» است). نتیجه: جلسه‌ها بدون وقفه به هم وصل می‌شوند و بات عملاً **۲۴/۷ آنلاین** است (فاصله چرخش فقط چند ثانیه است). یک `schedule` هر ۵ دقیقه هم به‌عنوان **بازیاب** باقی می‌ماند: اگر زنجیره به هر دلیلی قطع شود، cron آن را دوباره روشن می‌کند (لازم به دانستن: scheduler خود گیت‌هاب از اوت ۲۰۲۶ گاهی ساعت‌ها تأخیر دارد یا اجراها را می‌اندازد — به همین دلیل زنجیره relay مکانیزم اصلی است، نه cron). هر `push` به `main` (یعنی هر merge) هم می‌تواند زنجیره را از صفر شروع کند. پیام‌هایی که در فاصله خاموشی کوتاه برسند نزد تلگرام می‌مانند (۲۴ ساعت) و با روشن شدن بات تحویل داده می‌شوند.

**تنظیمات لازم** (Settings → Secrets and variables → Actions → New repository secret):

| Secret | وضعیت |
|---|---|
| `BOT_TOKEN` | **اجباری** |
| `TELEGRAM_API_ID` و `TELEGRAM_API_HASH` | اختیاری — با وجود آن‌ها مسیر Local Bot API (تا ۲GB) فعال می‌شود؛ بدون آن‌ها سقف دانلود ۲۰MB است |

**نکته‌ها:**

- مخزن باید **عمومی (public)** باشد تا دقایق Actions رایگان و نامحدود بماند (این مخزن عمومی است ✅)
- runner های گیت‌هاب GPU ندارند؛ پردازش با CPU انجام می‌شود (در workflow با `HARDWARE_ENCODER=cpu` انتخاب شده تا سریع بالا بیاید)
- سرور Local Bot API یک‌بار ساخته می‌شود و باینری‌اش بین جلسات کش می‌شود (`actions/cache`)
- همزمان بات را جای دیگری (مثلاً VPS) اجرا نکن — تلگرام به یک polling بیشتر اجازه نمی‌دهد (خطای 409)
- اگر زنجیره relay به هر دلیلی قطع شود (مثلاً قطعی موقت API)، cron هر ۵ دقیقه آن را بازیابی می‌کند؛ برای شروع دستی هم دکمه **Run workflow** در تب Actions کافی است
- گیت‌هاب پس از ۶۰ روز بدون فعالیت در مخزن، cron را غیرفعال می‌کند (زنجیره relay را نه)؛ یک کامیت ساده دوباره فعالش می‌کند
- برای استفاده شخصی/سبک مناسب است؛ برای تجاری سنگین، VPS پایدارتر است

---

## Local Bot API Server — جزئیات

### روش الف) داخل docker-compose (توصیه‌شده)

همان `--profile local` بالا. سرویس `local-bot-api` خودش از منبع رسمی `tdlib/telegram-bot-api` ساخته می‌شود و:

- با `--local` اجرا می‌شود (دانلود بدون محدودیت، آپلود تا ۲۰۰۰MB)
- فایل‌های دانلودشده را در volume مشترک `botapi-data` می‌ریزد (مسیر `/var/lib/telegram-bot-api`)
- ربات همان volume را **فقط‌خواندنی** mount می‌کند تا `getFile` بتواند فایل را مستقیم بخواند

### روش ب) بدون Docker — اسکریپت اختصاصی

```bash
export TELEGRAM_API_ID=123456
export TELEGRAM_API_HASH=012345...
./scripts/run_local_bot_api.sh
```

اسکریپت مخزن را clone می‌کند، با cmake می‌سازد (پیش‌نیاز: `build-essential cmake git gperf libssl-dev zlib1g-dev`) و با `--local --dir=.local-bot-api --http-port=8081` اجرا می‌کند. چون ربات روی همین هاست اجرا می‌شود، سیستم‌فایل مشترک است و فقط `BOT_API_BASE=http://localhost:8081` لازم است.

### نکته‌های مهم سرور Local

- **ساخت اولیه tdlib** به چند گیگابایت RAM نیاز دارد (فقط هنگام build اولیه image)
- **رم در حال اجرا** بسته به اندازه ویدیوها ممکن است بالا برود؛ به `docker stats` نگاه کنید
- **پاک‌سازی فایل‌های دانلودشده** — سرور Local فایل‌ها را خودش پاک نمی‌کند؛ درصورت استفاده زیاد این cron را اضافه کنید:
  ```cron
  0 4 * * * docker compose -f /opt/telegram-video-compressor/docker-compose.yml exec local-bot-api find /var/lib/telegram-bot-api -type f -mtime +1 -delete
  ```
- سرور فقط **HTTP** سرو می‌کند؛ برای دسترسی از بیرون هاست به TLS نیاز ندارید چون ربات از داخل به `localhost`/شبکه docker وصل می‌شود

---

## تشخیص سخت‌افزار GPU در عمل

| خروجی لاگ در استارت | معنی |
|---|---|
| `encoder: nvenc (h264_nvenc)` | گرافیک NVIDIA در دسترس و تست شد ✅ |
| `encoder: vaapi (h264_vaapi)` | VAAPI (AMD یا iGPU اینتل) ✅ |
| `encoder: qsv (h264_qsv)` | Quick Sync اینتل ✅ |
| `encoder: cpu (libx264)` | فقط پردازشگر — یا GPU نیست یا درایور/دسترسی ندارد |

**NVIDIA در Docker:** نیاز به [nvidia-container-toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html) و بازکردن بخش `deploy` مربوطه در `docker-compose.yml`.

**VAAPI در Docker:** بازکردن بخش `devices: - /dev/dri:/dev/dri`.

**بدون Docker:** هیچ کاری لازم نیست؛ ربات مستقیم `nvidia-smi`/`/dev/dri` را چک می‌کند.

اگر GPU بالا نیامد: `HARDWARE_ENCODER=cpu` بگذارید تا مطمئن شوید مشکل از تشخیص نیست، سپس درایور را بررسی کنید.

---

## متغیرهای محیطی (کامل)

| متغیر | پیش‌فرض | توضیح |
|---|---|---|
| `BOT_TOKEN` | — | **اجباری.** توکن ربات از @BotFather |
| `BOT_API_MODE` | `auto` | `official` / `local` / `auto` (auto: اگر `BOT_API_BASE` باشد local) |
| `BOT_API_BASE` | — | آدرس سرور Local مثلاً `http://localhost:8081` |
| `TELEGRAM_API_ID` / `TELEGRAM_API_HASH` | — | فقط برای راه‌اندازی سرور Local (my.telegram.org) |
| `HARDWARE_ENCODER` | `auto` | `auto`/`nvenc`/`vaapi`/`qsv`/`cpu` |
| `FFMPEG_PATH` / `FFPROBE_PATH` | `ffmpeg`/`ffprobe` | مسیر سفارشی ابزارها |
| `MAX_HEIGHT` | `720` | حداکثر ارتفاع خروجی (۱۴۴–۴۳۲۰) |
| `MAX_FPS` | `60` | سقف نرخ فریم خروجی |
| `X264_PRESET` | `veryfast` | ultrafast…veryslow |
| `CRF` | `23` | کیفیت x264 حالت «با تغییر کیفیت» (۰–۵۱؛ کمتر = بهتر) |
| `CRF_LOSSLESS` | `18` | کیفیت x264 حالت «بدون افت کیفیت» (۰–۵۱) |
| `NVENC_CQ` | `25` | کیفیت NVENC |
| `QSV_GLOBAL_QUALITY` | `26` | کیفیت QSV |
| `VAAPI_QP` | `28` | کیفیت VAAPI |
| `AUDIO_BITRATE` | `128k` | بیت‌ریت صوت خروجی |
| `COPY_BELOW_BITRATE_KBPS` | `1200` | آستانه «نیازی به بازکدگذاری نیست» (kbps) |
| `MAX_CONCURRENT_JOBS` | `1` | ویدیوهای همزمان |
| `STATUS_EDIT_INTERVAL` | `2` | حداقل فاصله بین به‌روزرسانی‌های وضعیت (ثانیه) |
| `OFFICIAL_MAX_DOWNLOAD` | `20971520` | سقف دانلود حالت official (بایت) |
| `OFFICIAL_MAX_UPLOAD` | `52428800` | سقف آپلود حالت official (بایت) |
| `API_TIMEOUT` | `3600` | timeout کل درخواست‌های HTTP تلگرام (ثانیه) |
| `DOWNLOAD_TIMEOUT` | `3600` | timeout دانلود فایل (ثانیه) |
| `TEMP_DIR` | موقت سیستم | پوشه کار فایل‌ها حین پردازش |
| `LOG_LEVEL` | `INFO` | `DEBUG`…`CRITICAL` |

---

## ساختار پروژه

```
├── compressor/
│   ├── bot.py            # نقطه ورود: پیکربندی، تشخیص انکودر، polling
│   ├── config.py         # خواندن و اعتبارسنجی .env
│   ├── handlers.py       # دستورات و پیام‌های ویدیو
│   ├── jobs.py           # صف، workerها و خط لوله پردازش
│   ├── transcoder.py     # ffprobe، برنامه ریزی فرمان و اجرای FFmpeg با پیشرفت
│   ├── hardware.py       # تشخیص و تست واقعی انکودرها
│   ├── downloader.py     # دانلود استریمی (HTTP و دیسک مشترک)
│   ├── texts.py          # همه متن‌های فارسی ربات
│   ├── utils.py          # قالب‌بندی حجم/زمان/نوار پیشرفت
│   └── exceptions.py     # خطاهای قابل نمایش به کاربر
├── tests/                # ۶۵ تست: واحد + یکپارچگی FFmpeg + سرتاسری
├── scripts/run_local_bot_api.sh
├── Dockerfile / Dockerfile.local-bot-api / docker-compose.yml
├── .env.example
└── .github/workflows/ci.yml
```

---

## تست

```bash
pip install -r requirements-dev.txt
pytest              # تست‌های واحد + یکپارچگی FFmpeg واقعی + تست سرتاسری
ruff check .        # لینت
ruff format .       # فرمت
```

تست‌ها به FFmpeg واقعی نمونه تولید و بازکدگذاری می‌کنند، لغو وسط پردازش را شبیه‌سازی می‌کنند و کل خط لوله (دانلود → ffprobe → ffmpeg → ارسال → پاک‌سازی) را با یک تلگرام ساختگی اجرا می‌کنند.

---

## عیب‌یابی

| مشکل | راه‌حل |
|---|---|
| `❌ ابزار موردنیاز یافت نشد` | `sudo apt install ffmpeg` یا مسیر را در `FFMPEG_PATH`/`FFPROBE_PATH` بدهید |
| `❌ BOT_TOKEN نامعتبر` | توکن را از @BotFather دوباره کپی کنید |
| پیام «حجم فایل زیاد است» | حالت official سقف ۲۰MB دارد؛ `BOT_API_MODE=local` + سرور Local را فعال کنید |
| `encoder: cpu` با وجود GPU | درایور را چک کنید (`nvidia-smi` یا `/dev/dri`)، در Docker ابزار passthrough را نصب کنید، یا `HARDWARE_ENCODER` را دستی بگذارید |
| `local file not found` | ربات و سرور Local سیستم‌فایل مشترک ندارند — در compose از volume استفاده کنید یا هر دو را روی یک هاست اجرا کنید |
| کمبود RAM هنگام پردازش | `MAX_CONCURRENT_JOBS=1`، `X264_PRESET=ultrafast`، `MAX_HEIGHT=480` |
| کمبود دیسک | `TEMP_DIR` را به دیسک بزرگ‌تر ببرید؛ برای ویدیوی ۲GB به ~۴GB فضا نیاز است |
| ربات بعد از جابه‌جایی به Local آپدیت نمی‌گیرد | یک‌بار `logOut` بزنید (بالا توضیح داده شد) |
| پیام وضعیت دیر به‌روز می‌شود | `STATUS_EDIT_INTERVAL` را کم کنید (مثلاً `1`) — در حالت پیش‌فرض آگاهانه محدود شده تا تلگرام فلود ندهد |

---

## لایسینس

MIT

</div>
