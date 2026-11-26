#!/usr/bin/env bash
# Установка: venv, оффлайн-модель EN->RU, ярлык и горячая клавиша Meta+Y в KDE.
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
SHORTCUT="${1:-Meta+Y}"
MODEL_URL="https://argos-net.com/v1/translate-en_ru-1_9.argosmodel"
DESKTOP="$HOME/.local/share/applications/translate-selection.desktop"

for cmd in python3 wl-paste wl-copy notify-send curl; do
    command -v "$cmd" >/dev/null || { echo "Не найдено: $cmd"; exit 1; }
done

echo "==> venv и зависимости"
python3 -m venv "$DIR/.venv"
"$DIR/.venv/bin/pip" install -q --disable-pip-version-check -r "$DIR/requirements.txt"

if [ ! -f "$DIR/models/en_ru/model/model.bin" ]; then
    echo "==> Скачиваю модель (~190 МБ)"
    tmp="$(mktemp -d)"
    trap 'rm -rf "$tmp"' EXIT
    curl -fL --progress-bar -o "$tmp/model.zip" "$MODEL_URL"
    python3 -m zipfile -e "$tmp/model.zip" "$tmp/x"
    src="$(find "$tmp/x" -maxdepth 1 -mindepth 1 -type d | head -1)"
    mkdir -p "$DIR/models/en_ru"
    mv "$src/model" "$src/sentencepiece.model" "$DIR/models/en_ru/"
fi

echo "==> Ярлык и горячая клавиша $SHORTCUT"
mkdir -p "$(dirname "$DESKTOP")"
cat > "$DESKTOP" <<DESK
[Desktop Entry]
Type=Application
Name=Перевести выделенное
Comment=Вкл/выкл оффлайн-перевод выделенного текста EN → RU
Exec=$DIR/.venv/bin/python $DIR/translate.py
Icon=accessories-dictionary
Terminal=false
NoDisplay=true
StartupNotify=false
X-KDE-Shortcuts=$SHORTCUT
DESK

if command -v kwriteconfig6 >/dev/null; then
    kwriteconfig6 --file kglobalshortcutsrc --group services \
        --group translate-selection.desktop --key _launch "$SHORTCUT"
    echo "Готово. Нажми $SHORTCUT, чтобы включить переводчик."
else
    echo "Готово. KDE не найден: назначь горячую клавишу на команду"
    echo "  $DIR/.venv/bin/python $DIR/translate.py"
fi
