"""All user-facing strings of the bot (Persian).

Templates are plain Python strings; builders assemble them so that callers
never have to remember placeholder names.  Dynamic values that come from the
user (file names, ffmpeg errors) must be HTML-escaped by the caller because
the bot sends messages with HTML parse mode.
"""

from __future__ import annotations

from .utils import progress_bar

WELCOME = (
    "سلام! 👋\n\n"
    "با من می‌تونی ویدیوهات رو با حفظ کیفیت، حجم‌شون رو کم کنی.\n\n"
    "▶️ کافیه یک ویدیو بفرستی تا شروع کنم.\n"
    "ℹ️ جزئیات بیشتر: /help"
)

HELP = (
    "📖 <b>راهنما</b>\n\n"
    "▶️ یک ویدیو برایم بفرست تا فشرده‌اش کنم و دوباره برایت بفرستم.\n\n"
    "⚙️ ویژگی‌ها:\n"
    "• منوی اصلی: ⚡ <b>فشرده‌سازی</b> عملیات را شروع می‌کند؛ 🎚 تغییر کیفیت و "
    "✂️ برش ویدیو فقط تنظیمات را عوض می‌کنند (کیفیت، رزولوشن، بازهٔ زمانی)\n"
    "• دریافت و ارسال ویدیوهای بزرگ تا ۲ گیگابایت (با Local Bot API)\n"
    "• تشخیص خودکار GPU و استفاده از سریع‌ترین روش پردازش\n"
    "• نمایش زنده پیشرفت، سرعت و زمان باقی‌مانده\n\n"
    "🛠 دستورات:\n"
    "/cancel — لغو انتخاب یا پردازش در حال اجرا\n"
    "/help — نمایش همین راهنما\n\n"
    "💡 برای ویدیوهای بیش از ۲۰ مگابایت باید Local Bot API روی سرور "
    "فعال باشد (توضیح کامل در README پروژه)."
)

BUSY = (
    "⏳ یک ویدیوی دیگر از شما در حال پردازش است؛ لطفاً تا پایان آن صبر کنید یا با /cancel لغو کنید."
)

CANCELLED = "✖️ پردازش لغو شد."

# --- pre-flight selection (quality + resolution menus) ----------------------

# --- main menu ---------------------------------------------------------------

BTN_QUALITY = "🎚 تغییر کیفیت"
BTN_TRIM = "✂️ برش ویدیو"
BTN_COMPRESS = "⚡ فشرده‌سازی"
BTN_BACK = "🔙 بازگشت به منو"

Q_BTN_LOSSLESS = "📉 بدون افت کیفیت"
Q_BTN_STANDARD = "🎚 با تغییر کیفیت"
CANCEL_BTN = "✖️ انصراف"


QUALITY_AUTO = "خودکار (بدون افت کیفیت، رزولوشن خودِ ویدیو)"
QUALITY_LOSSLESS = "بدون افت کیفیت — رزولوشن خودِ ویدیو"
TRIM_WHOLE = "کل ویدیو"


def quality_standard(height: int) -> str:
    return f"با تغییر کیفیت — {height}p"


def main_menu(*, name: str, size: str, quality: str, trim: str) -> str:
    """First screen of every video: the settings plus the start button."""
    return "\n".join(
        [
            "🎛 <b>چه کاری برای این ویدیو انجام بدهم؟</b>",
            "",
            f"📁 <code>{name}</code>",
            f"📦 حجم: {size}",
            "",
            "⚙️ <b>تنظیمات فعلی</b>",
            f" • کیفیت: {quality}",
            f" • برش: {trim}",
            "",
            f"{BTN_TRIM} و {BTN_QUALITY} فقط تنظیمات را عوض می‌کنند؛ "
            f"برای اجرا {BTN_COMPRESS} را بزن.",
        ]
    )


def ask_trim(duration: str | None = None) -> str:
    lines = [
        "✂️ <b>برش ویدیو</b>",
        "",
        "زمان شروع و پایان را در یک پیام بفرست:",
        "<code>00:30 01:20</code> یا <code>30 80</code> (ثانیه)",
        "",
        "بازه ذخیره می‌شود و هنگام «⚡ فشرده‌سازی» اعمال می‌شود.",
    ]
    if duration:
        lines += ["", f"⏱ طول ویدیو: {duration}"]
    return "\n".join(lines)


TRIM_INVALID = (
    "❌ نفهمیدم! زمان شروع و پایان را با فاصله بفرست؛ مثال:\n"
    "<code>00:30 01:20</code> یا <code>30 80</code>"
)


def trim_out_of_range(duration: str) -> str:
    return f"❌ بازهٔ خواسته‌شده از طول ویدیو ({duration}) بیشتر است؛ زمان‌های دیگری بفرست."


def trimmed_caption(
    *, range_text: str, size: str, old_size: str, method: str, reduction: int
) -> str:
    return "\n".join(
        [
            f"✂️ <b>برش خورد: {range_text}</b>",
            "",
            f"📦 حجم: {old_size} → {size} (-{reduction}٪)",
            f"🎬 روش: {method}",
        ]
    )


SELECTION_CANCELLED = "✖️ انتخاب لغو شد؛ ویدیو پردازش نمی‌شود."
SELECTION_REPLACED = "🔄 با درخواست جدیدتر جایگزین شد."


def ask_quality() -> str:
    return "\n".join(
        [
            "🎯 <b>کیفیت خروجی را انتخاب کن</b>",
            "",
            "📉 <b>بدون افت کیفیت</b>: رزولوشن خودِ ویدیو حفظ می‌شود و با سقف بیت‌ریت، "
            "خروجی همیشه کوچک‌تر از ورودی است.",
            "🎚 <b>با تغییر کیفیت</b>: حجم بهینه‌تر؛ رزولوشن را در مرحله بعد انتخاب می‌کنی.",
            "",
            "انتخاب تو در منوی اصلی ذخیره می‌شود؛ اجرا با «⚡ فشرده‌سازی» است.",
        ]
    )


def ask_resolution(height: int) -> str:
    return "\n".join(
        [
            "📐 <b>رزولوشن خروجی را انتخاب کن</b>",
            "",
            f"حداکثر اندازهٔ خود ویدیو: <b>{height}p</b>",
            "همهٔ گزینه‌ها کوچکتر یا مساوی رزولوشن اصلی هستند؛",
            "رزولوشن هیچ‌وقت بزرگتر از خود ویدیو نمی‌شود.",
        ]
    )


CHECKING_RESOLUTION = "\n".join(
    [
        "🔎 <b>در حال بررسی رزولوشن ویدیو</b>",
        "",
        "برای این فایل ابتدا اطلاعات موجود نیست؛",
        "در حال دریافت تا اندازهٔ دقیقش را ببینم... ⏳",
    ]
)

NO_VIDEO = "❌ در این فایل ویدیویی پیدا نشد."

ERROR_DOWNLOAD = "❌ خطا در دریافت فایل از تلگرام؛ لطفاً دوباره تلاش کنید."

ERROR_SEND = "❌ خطا در ارسال فایل نهایی؛ لطفاً دوباره تلاش کنید."

ERROR_UNEXPECTED = "❌ خطای غیرمنتظره‌ای رخ داد؛ لطفاً دوباره تلاش کنید."

NO_BENEFIT = (
    "👍 نیازی به فشرده‌سازی نبود\n\nکیفیت ویدیو از حد بهینه بهتر بود؛ فایل اصلی بدون تغییر ارسال شد."
)


def received(name: str, size: str, position: int | None = None) -> str:
    lines = [
        "📥 <b>فایل دریافت شد</b>",
        "",
        f"📁 نام: <code>{name}</code>",
        f"📦 حجم: {size}",
    ]
    if position is not None and position > 1:
        lines += ["", f"⏳ در صف پردازش — رتبه: {position}"]
    else:
        lines += ["", "⏳ به‌زودی پردازش می‌شود..."]
    return "\n".join(lines)


def fetching() -> str:
    return "\n".join(
        [
            "📥 <b>دریافت فایل از تلگرام</b>",
            "",
            "فایل ابتدا روی سرور Local دانلود می‌شود؛",
            "برای ویدیوهای بزرگ ممکن است چند دقیقه طول بکشد. ⏳",
        ]
    )


def downloading(percent: float, downloaded: str, total: str, speed: str) -> str:
    return "\n".join(
        [
            "📥 <b>در حال دریافت فایل</b>",
            "",
            f"{progress_bar(percent)} <b>{percent:.0f}%</b>",
            f"📦 {downloaded} از {total}",
            f"⚡️ سرعت: {speed}",
        ]
    )


def downloading_unknown(downloaded: str, speed: str) -> str:
    return "\n".join(
        [
            "📥 <b>در حال دریافت فایل</b>",
            "",
            f"📦 دریافت‌شده: {downloaded}",
            f"⚡️ سرعت: {speed}",
        ]
    )


def compressing(
    *,
    method: str,
    resolution: str,
    percent: float | None,
    elapsed: str,
    eta: str,
    fps: str,
    speed: str,
    out_size: str,
    heading: str = "⚙️ <b>در حال فشرده‌سازی</b>",
) -> str:
    lines = [
        heading,
        "",
        f"🎬 روش: {method}",
        f"📐 رزولوشن: {resolution}",
    ]
    if percent is not None:
        lines.append(f"{progress_bar(percent)} <b>{percent:.0f}%</b>")
    lines += [
        f"⏱ سپری‌شده: {elapsed} | باقی‌مانده: {eta}",
        f"🎞 سرعت: {fps} fps ×{speed}",
        f"📦 حجم خروجی: {out_size}",
    ]
    return "\n".join(lines)


def uploading(size: str) -> str:
    return "\n".join(
        [
            "📤 <b>در حال ارسال فایل نهایی</b>",
            "",
            f"📦 حجم: {size}",
            "لطفاً صبر کنید... ممکن است کمی طول بکشد.",
        ]
    )


def done_caption(
    *,
    new_size: str,
    old_size: str,
    reduction: int,
    resolution: str,
    method: str,
    elapsed: str,
) -> str:
    return "\n".join(
        [
            "✅ <b>فشرده‌سازی انجام شد</b>",
            "",
            f"📦 حجم: <b>{new_size}</b> ← {old_size} ({reduction}% کاهش)",
            f"📐 رزولوشن: {resolution}",
            f"🎬 روش: {method}",
            f"⏱ زمان پردازش: {elapsed}",
        ]
    )


def original_caption(*, size: str, lossless: bool = False) -> str:
    lines = ["👍 <b>فایل اصلی ارسال شد</b>", ""]
    if lossless:
        lines.append(
            "ویدیو از قبل بهینه بود؛ هر روشی که کیفیت را دست‌نخورده نگه دارد حجم را کمتر نمی‌کند."
        )
    else:
        lines.append("کیفیت ویدیو از حد بهینه بهتر بود؛ فایل اصلی بدون تغییر ارسال شد.")
    lines.append(f"📦 حجم: {size}")
    if lossless:
        lines.append("")
        lines.append("💡 برای حجم کمتر، «با تغییر کیفیت» را انتخاب کن.")
    return "\n".join(lines)


def copied_caption(*, size: str) -> str:
    return "\n".join(
        [
            "✂️ <b>بدون بازکدگذاری</b>",
            "",
            "ویدیو از قبل بهینه بود؛ فقط ساختار فایل (remux) بازسازی شد و "
            "کیفیت دست‌نخورده ماند — حجم هم عملاً همان است.",
            f"📦 حجم: {size}",
            "",
            "💡 برای حجم کمتر، «با تغییر کیفیت» را انتخاب کن.",
        ]
    )


def done_final(elapsed: str) -> str:
    return f"✅ ارسال شد — کل زمان: {elapsed}"


def error(detail: str) -> str:
    return f"❌ پردازش با خطا مواجه شد؛ لطفاً دوباره تلاش کنید.\n<code>{detail}</code>"


def official_download_limit(size: str, limit: str) -> str:
    return "\n".join(
        [
            "🚫 <b>حجم فایل زیاد است</b>",
            "",
            f"این ویدیو {size} است و سقف دریافت با Bot API رسمی {limit} می‌باشد.",
            "",
            "برای دریافت و ارسال ویدیوهای تا ۲ گیگابایت باید Local Bot API Server راه‌اندازی شود.",
            "📖 راهنما: بخش «Local Bot API» در README پروژه.",
        ]
    )


def official_upload_limit(size: str, limit: str) -> str:
    return "\n".join(
        [
            "🚫 <b>حجم فایل خروجی زیاد است</b>",
            "",
            f"فایل خروجی {size} است و سقف ارسال با Bot API رسمی {limit} می‌باشد.",
            "",
            "برای ارسال فایل‌های بزرگ، Local Bot API Server را فعال کنید.",
            "📖 راهنما: بخش «Local Bot API» در README پروژه.",
        ]
    )
