# Участие в разработке leeeed (Contributing)

Мы рады любым улучшениям, новым сценам, режимам цветомузыки и поддержке новых BLE LED-контроллеров!

## Настройка окружения (Windows)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r pc\requirements.txt
python pc\run.py
```

## Запуск тестов

Перед отправкой Pull Request убедитесь, что все тесты проходят:

```powershell
python pc\tests\test_core.py
```

## Выпуск обновления для Windows

1. Обновите `__version__` в `pc/lumina/__init__.py` и опишите изменения в `CHANGELOG.md`. Формат версии — три целых числа, например `4.3.1`.
2. Запустите `python pc/tests/test_updates.py` и в PowerShell на Windows выполните `.\pc\tests\test_updater.ps1`. Тест замены и отката использует временные файлы и отдельный ключ.
3. Из профиля Windows владельца ключа выполните `.\pc\build_exe.ps1 -Sign`. Сборка использует контейнер RSA `leeeed.windows.releases.v1` текущего пользователя и сверяет его с `pc/release-public.xml`. Храните резервную копию ключа в защищённом месте. Обычная сборка без `-Sign` подходит для разработки.
4. Создайте черновик GitHub Release с тегом `v4.3.1` для версии `4.3.1`. Приложите `pc/dist/leeeed.exe` и `pc/dist/leeeed.exe.sig` из одной сборки, заполните описание и опубликуйте как последний стабильный выпуск. Подпись охватывает версию и SHA-256 всего EXE. Изменение файла после сборки делает подпись недействительной.

## Выпуск обновления для Android

Повышайте `versionCode` и обновляйте `versionName` в `android/app/build.gradle.kts`. Для установки поверх старых APK с GitHub нужен тот же сертификат. На машине издателя из каталога `android` выполните `gradle -PleeeedUseExistingApkCertificate=true :app:testReleaseUnitTest :app:assembleRelease`. Этот параметр подключает исторический сертификат Android Debug для подписи сборки release с отключённой отладкой. Обычная сборка release остаётся неподписанной.

Проверьте `app/build/outputs/apk/release/app-release.apk` командой `apksigner verify --print-certs`. SHA-256 сертификата опубликованного APK из v4.1.0 — `90bb31149174211548a1e6cadfd03c3014759282ba105f31cb3a7ea2c47a856d`. Убедитесь, что сертификат совпадает, пакет называется `com.luminaled.app`, а `aapt dump badging` не показывает `application-debuggable`. Загрузите APK под именем `leeeed.apk`.

## Добавление нового BLE LED-протокола

1. Добавьте UUID сервисов/характеристик и префиксы имён в `pc/lumina/protocol.py` (и при возможности зеркально в `android/app/src/main/java/com/luminaled/app/BleProtocol.kt`).
2. Добавьте обработку нового `proto` в `cmd_color`, `cmd_power`, `cmd_brightness`, `cmd_mode`.
3. Добавьте определение характеристики в `_pick_write_char` (`pc/lumina/ble_manager.py`) и в `onServicesDiscovered` (`BleGattManager.kt`).
4. Опишите формат пакетов в `shared/protocol.md` и добавьте юнит-тест в `pc/tests/test_core.py`.

## Синхронизация Web UI между ПК и Android

Единый интерфейс разрабатывается в `pc/web/`. После правок HTML/CSS/JS скопируйте файлы в Android-ассеты (или запустите `android/build_apk.ps1`, который делает это автоматически):

```powershell
Copy-Item "pc\web\*" "android\app\src\main\assets\web\" -Force
```

## Сообщения об ошибках BLE

Если ваша BLE-лента не подключается или не реагирует на цвета, приложите к Issue файл `%APPDATA%\LuminaLED\leeeed.log` — в нём автоматически записываются найденные устройства, `address_type`, флаги подключаемости и полная GATT-таблица устройства.
