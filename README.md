<div align="center">

<picture>
  <img src="docs/assets/hero-banner.svg" alt="leeeed — Obsidian Pulse Studio" width="100%" />
</picture>

<br/>

**🇷🇺 Русский** &nbsp;·&nbsp; **[🇬🇧 English](README.en.md)**

<br/>

[![GitHub Release](https://img.shields.io/github/v/release/serwtyanatoli-jpg/leeeed?style=for-the-badge&color=ff1644&labelColor=0b0e16)](https://github.com/serwtyanatoli-jpg/leeeed/releases/latest)
[![CI](https://img.shields.io/github/actions/workflow/status/serwtyanatoli-jpg/leeeed/ci.yml?style=for-the-badge&label=CI&labelColor=0b0e16)](https://github.com/serwtyanatoli-jpg/leeeed/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-1c76ff?style=for-the-badge&labelColor=0b0e16)](LICENSE)
[![Platform](https://img.shields.io/badge/Windows%2010%2F11%20%2B%20Android-00e6ff?style=for-the-badge&labelColor=0b0e16)](https://github.com/serwtyanatoli-jpg/leeeed/releases)
[![Stars](https://img.shields.io/github/stars/serwtyanatoli-jpg/leeeed?style=for-the-badge&color=b01eff&labelColor=0b0e16)](https://github.com/serwtyanatoli-jpg/leeeed/stargazers)

<br/>

**Кроссплатформенная студия управления Bluetooth LE LED-лентами в стиле Obsidian Pulse**

*50 FPS BLE · Zero-Freeze DXGI Ambilight · 12 режимов цветомузыки (Кик / Снейр / 808 / Дроп) · 41 сцены + Конструктор · Яндекс Алиса · Android 120 FPS UI*

<br/>

[Скачать `leeeed.exe` и `leeeed.apk`](https://github.com/serwtyanatoli-jpg/leeeed/releases/latest) &nbsp;·&nbsp; [Возможности](#возможности) &nbsp;·&nbsp; [Быстрый старт](#быстрый-старт) &nbsp;·&nbsp; [BLE-протоколы](shared/protocol.md) &nbsp;·&nbsp; [История версий](CHANGELOG.md)

</div>

---

## Интерфейс

<table>
  <tr>
    <td width="68%" valign="top">
      <img src="docs/assets/preview-studio.png" alt="leeeed Desktop Studio — Палитра света и быстрые сцены" />
      <br/>
      <img src="docs/assets/preview-music.png" alt="leeeed Studio Music DSP — 12 режимов с детекторами Kick / Snare / Drop" />
    </td>
    <td width="32%" valign="top" align="center">
      <img src="docs/assets/preview-mobile.png" alt="leeeed Android App — Obsidian Pulse 120 FPS" />
      <sub><b>Android-приложение</b> — прямой BLE + Wi-Fi Пульт ПК + Quick Tile и виджет 4×1</sub>
    </td>
  </tr>
</table>

---

## Возможности

### 50–60 FPS BLE-движок и поддержка популярных лент
- **Умное подключение на Windows (WinRT)**: автоопределение типа BLE-адреса (`public` / `random`), отсев неподключаемых BLE-маяков, мягкий сброс BT-адаптера одной кнопкой, фоновый **Watchdog** с бесконечным автопереподключением и адаптивный FPS под слабый RSSI.
- **Поддерживаемые контроллеры (автоопределение GATT)**:
  - **ELK-BLEDOM / Lotus Lantern / MELK / duoCo StripX / XSL** (`fff0` / `fff3`, включая зашифрованные `ELK-*`)
  - **Triones / HappyLighting / LEDBlue / QHM / MagicHome BLE** (`ffd5` / `ffd9`, `ffe5` / `ffe9`)
  - **Govee** (`ihoment_H61xx` / `GBK_H61xx`, 20-байтные XOR-пакеты)
  - **BJ-LED / MohuanLED** (`ee01` / `ee02`)
  - Fallback на записываемую характеристику для совместимых контроллеров (`ffe0`, `ae30`, `ffb0`).
- **Студийная калибровка цвета**: Soft-Toe гамма без ступенек на низкой яркости, баланс каналов R/G/B, программный и аппаратный порядок пинов (`RGB`, `GRB`, `BRG` и др.), пипетка с экрана и OKLab-кроссфейд.

### Smart Music для Яндекс Музыки

В разделе «Музыка» выберите «Цвета обложки» или «Автоматический», нажмите «Запустить» и включите трек в приложении Яндекс Музыки на том же устройстве. Поддерживаются локальные приложения Windows и Android. На Android для чтения медиасессии откройте настройки по кнопке в карточке и разрешите leeeed доступ к уведомлениям. Этот системный доступ шире данных плеера. В коде нет обработчиков содержимого уведомлений.

- **Цвета обложки** заменяют палитру на время воспроизведения. Если обложки нет, сохраняется выбранная палитра. Режим «Спектр» сам задаёт оттенок.
- **Автоматический** дополнительно выбирает стиль и плавность по ритму и энергии частотных диапазонов. Первое решение принимается через 3 секунды, для смены стиля нужны два совпадающих окна. BPM приблизительный и появляется только при устойчивом ритме бочки. Для постоянного стиля выберите его в поле «Стиль для этого трека». Для сброса выберите «Подбирать автоматически».
- Название, исполнитель и обложка поступают из системного плеера. Через Wi-Fi-пульт они недоступны. На диск сохраняются режим и закреплённые стили по хешу исполнителя и названия. Записи с одинаковыми данными используют общий стиль.
- Источником анализа остаётся выбранный в цветомузыке звук, включая другие звуки на том же выходе. Пауза, закрытие плеера и выключение Smart Music возвращают обычную цветомузыку. Для остановки самой цветомузыки нажмите «Остановить».

### Студийная цветомузыка (12 режимов + 10 палитр)
- **Прямой цифровой захват без микрофона**: на ПК через **WASAPI Loopback** (колонки, наушники, USB-ЦАП и Bluetooth-колонки с компенсацией задержки `0..250 мс`), на Android — через системный аудиомикс или микрофон.
- **16-полосный эквалайзер** позволяет настроить усиление каждой полосы и проверить её на ленте. В режиме «808 / Саб-бас» вспышку бочки можно отключить.
- **Настроить ударные** — отдельные регуляторы для бочки, снейра, хэта, райда и крэша. В режиме «Вокал + тарелки» для каждой тарелки используется свой цветовой акцент и время затухания. [Тесты распознавания и ограничения](docs/CYMBALS_BENCHMARK.md).
- **Режимы подсветки**
  - **Только кик** (`kick_only`) — чёткая вспышка строго на удары бочки (35–118 Гц), игнорируя вокал и хэты.
  - **Кик + Снейр** (`kick_snare`) — двухканальные ударные: бочка цветом Баса, снейр/клэп цветом Верха.
  - **Удар баса** (`bass_punch`) — атмосферный фон средних/верхов + сочный удар на кики.
  - **808 / Саб-бас** (`sub_808`) — глубокая волна на саб-бас 24–92 Гц (фонк, трэп, DnB).
  - **Кик-сайчейн** (`kick_invert`) — клубный дакинг: ровное свечение проседает на каждый кик и выплывает обратно.
  - **Дроп-взрыв** (`drop_rush`) — спокойный свет на куплетах и цветовой взрыв на дропах.
  - **На бит**, **Частоты**, **Вокал + тарелки**, **Рейв / Строб**, **Спектр**, **Чилл / Lo-Fi**.

### Zero-Freeze DXGI Ambilight (ПК)
- Аппаратный захват экрана через GPU (`dxcam` + резерв `mss`) без просадок FPS в играх.
- Выбор зоны захвата (*Весь экран / Края / Верх / Низ / Центр*), защита от чёрных полос 21:9 и панели задач, вывод сглаживается на 50 FPS.

### Сцены, редактор и умные режимы
- **41 готовые сцены** + **визуальный конструктор таймлайнов и генераторов** (Catmull-Rom / OKLab поток, импорт/экспорт JSON, живой предпросмотр прямо на ленте).
- **Живые режимы**: Биоритм дня (24ч), Рассвет по будильнику, Таймер сна, Световой Помодоро, Живая погода (Open-Meteo), Пульс ПК (температура GPU / загрузка CPU), Реакция на клавиатуру и мышь.
- **Умный ПК**: световые уведомления (Telegram, Discord, Steam, WhatsApp), мульти-профили под активные `.exe`, режим «Отошёл от ПК», **плавающий мини-пульт HUD** поверх игр (`Ctrl+Alt+Space`).

### Яндекс Алиса, Wi-Fi Пульт и Android 120 FPS
- **Приватный навык Яндекс Умного дома v1.0** (`/yandex`, OAuth2, `HEAD /v1.0`, `POST /v1.0/user/unlink`, RGB, яркость, Кельвины, 16 сцен + виртуальные кнопки *Режим кино*, *Цветомузыка*, *Красная комната*, *Живая погода*).
- **Встроенный MQTT-клиент** для **WQTT.RU** / Mosquitto — управление через Алису без туннелей и проброса портов.
- **Wi-Fi Пульт с QR-кодом**: управляйте лентой, Ambilight и цветомузыкой ПК прямо со смартфона в локальной сети.
- **Оптимизированный Android WebView**: неблокирующий Wi-Fi-прокси, GPU-рендер колеса цвета и спектра, плитка в шторке (**Quick Settings Tile**) и виджет **4×1** на рабочий стол.

---

## Быстрый старт

### Вариант 1: Готовые сборки (рекомендуется)
Скачайте последний релиз со страницы [**GitHub Releases**](https://github.com/serwtyanatoli-jpg/leeeed/releases/latest):
- **`leeeed.exe`** — переносная версия для Windows 10/11 (не требует установки Python).
- **`leeeed.apk`** — приложение для Android 8.0+.

### Вариант 2: Запуск ПК-версии из исходников (Windows 10/11)

```powershell
git clone https://github.com/serwtyanatoli-jpg/leeeed.git
cd leeeed

python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r pc\requirements.txt

python pc\run.py
```

#### Сборка переносного `leeeed.exe`
```powershell
pip install pyinstaller
powershell -ExecutionPolicy Bypass -File pc\build_exe.ps1
# Готовый файл: pc\dist\leeeed.exe
```

### Вариант 3: Сборка Android-приложения (`leeeed.apk`)
Требуется Android SDK (`ANDROID_HOME`) и Gradle 8+ (или Android Studio):
```powershell
powershell -ExecutionPolicy Bypass -File android\build_apk.ps1
# Готовый файл: android\leeeed.apk
```

---

## Горячие клавиши Windows

| Комбинация | Действие |
|---|---|
| `Ctrl + Alt + L` | Включить / выключить ленту |
| `Ctrl + Alt + A` | Включить / выключить Ambilight |
| `Ctrl + Alt + M` | Включить / выключить цветомузыку |
| `Ctrl + Alt + Space` | Показать / скрыть плавающий мини-пульт (HUD) |
| `Ctrl + Alt + 1..5` | Запуск закреплённых быстрых сцен |

---

## Структура проекта

```text
leeeed/
├── pc/                     # Windows-приложение (Python + PyWebView + Bleak)
│   ├── run.py              # Точка входа (окно, трей, HUD-оверлей, логи)
│   ├── build_exe.ps1       # Сборка standalone EXE через PyInstaller
│   ├── requirements.txt    # Зависимости Python
│   ├── lumina/             # Ядро: BLE, протоколы, Audio DSP, DXGI Ambilight, Алиса, Smart PC
│   ├── web/                # Единый Web UI (Obsidian Pulse HTML/CSS/JS + splash-экран)
│   └── tests/              # Юнит-тесты и интеграционные проверки
├── android/                # Android-приложение (Kotlin + BLE GATT + Quick Tile + Widget)
│   └── build_apk.ps1       # Синхронизация Web UI и сборка APK
├── shared/                 # Общие ресурсы для ПК и Android
│   ├── default_scenes.json # Библиотека из 41 сцен
│   └── protocol.md         # Спецификация поддерживаемых BLE-протоколов
└── docs/assets/            # Баннер и превью интерфейса
```

---

## Тестирование и вклад в проект

```powershell
python pc\tests\test_core.py
```

- Подробная спецификация BLE-протоколов: [shared/protocol.md](shared/protocol.md)
- Гайд для контрибьюторов (добавление новой ленты или аудио-режима): [CONTRIBUTING.md](CONTRIBUTING.md)
- История изменений: [CHANGELOG.md](CHANGELOG.md)

## Лицензия

Проект распространяется под свободной лицензией **MIT** — см. файл [LICENSE](LICENSE).
