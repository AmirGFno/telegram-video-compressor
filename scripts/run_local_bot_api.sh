#!/usr/bin/env bash
# ساخت و اجرای Local Bot API Server روی همین سرور — بدون Docker
#
# پیش‌نیازها: git, cmake, g++, gperf, libssl-dev, zlib1g-dev
#   مثال دبیان/اوبونتو:
#   sudo apt install build-essential cmake git gperf libssl-dev zlib1g-dev
#
# خروجی: سرور روی http://localhost:8081 با فلگ --local
# نکته: ربات باید به همان مسیر DIR دسترسی داشته باشد (در همین سرور اجرا
# می‌شود، پس به‌صورت پیش‌فرض مشترک است).

set -euo pipefail

: "${TELEGRAM_API_ID:?متغیر TELEGRAM_API_ID را تنظیم کنید — از my.telegram.org}"
: "${TELEGRAM_API_HASH:?متغیر TELEGRAM_API_HASH را تنظیم کنید — از my.telegram.org}"

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="$ROOT/third_party/telegram-bot-api"
PORT="${BOT_API_PORT:-8081}"
DIR="${BOT_API_DIR:-$ROOT/.local-bot-api}"

for tool in git cmake g++ gperf; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "❌ ابزار $tool نصب نیست." >&2
    exit 1
  fi
done

if [ ! -d "$SRC/.git" ]; then
  echo "⬇️  دریافت مخزن tdlib/telegram-bot-api ..."
  git clone --recursive https://github.com/tdlib/telegram-bot-api.git "$SRC"
fi

echo "⚙️  ساخت (cmake) — ممکن است چند دقیقه طول بکشد..."
cmake -S "$SRC" -B "$SRC/build" -DCMAKE_BUILD_TYPE=Release
cmake --build "$SRC/build" -j"$(nproc)"

mkdir -p "$DIR"
echo "✅ Local Bot API: http://localhost:$PORT (dir=$DIR)"
exec "$SRC/build/telegram-bot-api" \
  --local \
  --dir="$DIR" \
  --http-port="$PORT"
