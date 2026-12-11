# Работа с исходниками и релизами

## Правило расположения

Не использовать абсолютные пути к каталогу проекта. Корень репозитория всегда определяется через Git:

```powershell
$repoRoot = (git rev-parse --show-toplevel).Trim()
Set-Location $repoRoot
```

Все пути внутри команд строятся от `$repoRoot` через `Join-Path`.

Проверка подключения к GitHub:

```powershell
git remote -v
git branch --show-current
```

Основная ветка: `main`.

## Начало работы

Из каталога репозитория выполнить:

```powershell
$repoRoot = (git rev-parse --show-toplevel).Trim()
Set-Location $repoRoot
git status --short
git branch --show-current
git remote -v
git log -3 --oneline --decorate
```

Незакоммиченные изменения считаются пользовательскими. Не использовать `git reset --hard`, `git clean` и массовое восстановление файлов.

## Сборка интерфейса 6.x на Python и Qt

Сборка интерфейса 6.x выполняется через `build_one_exe.bat`. Скрипт использует собственный каталог расположения через `%~dp0`, поэтому не зависит от имени и места расположения репозитория.

Для ручной сборки из PowerShell:

```powershell
$repoRoot = (git rev-parse --show-toplevel).Trim()
$python = Join-Path $repoRoot '.build311fresh\Scripts\python.exe'
$spec = Join-Path $repoRoot 'PROJECTZ GS1 DataMatrix 6.0.2.spec'

cargo build --release --locked --manifest-path rust/Cargo.toml --lib --features native-export
& $python -m PyInstaller --noconfirm --clean $spec
```

Текущая сборочная среда — `.build311fresh`. Каталоги `build/`, `dist/`, `tmp/` и виртуальные окружения не публикуются в Git.

### Нативный генератор Zint

Используется открытый backend libzint из закреплённого коммита
`556fa719f87ee45568f7ef5dac0c4a9fb2333131` с поддержкой сырых GS1-данных.
Исходники доступны на https://github.com/zint/zint/tree/556fa719f87ee45568f7ef5dac0c4a9fb2333131.
В Windows из корня проекта и с доступным CMake и компилятором x64:

```powershell
$zintSource = 'C:\path\to\zint-source'
cmake -S native -B build/zint -A x64 "-DZINT_SOURCE=$zintSource"
cmake --build build/zint --config Release
Copy-Item build/zint/Release/projectz_zint.dll native/projectz_zint.dll
```

Готовый мост можно указать переменной `PROJECTZ_ZINT_LIBRARY`.
На Linux собери `libprojectz_zint.so` тем же CMake без `-A x64` и
положи в `native/` или задай полный путь переменной окружения.
Лицензия backend включается в EXE из `native/ZINT-LICENSE.txt`.

## Интерфейс на Rust 7.x

Выполняй из корня проекта на Debian с Rust 1.92 или новее,
добавленной целью `x86_64-pc-windows-gnu` и компоновщиком MinGW-w64 x86-64.
Сначала собери мосты Windows x64 из закреплённых исходников Zint и ZXing-C++ по инструкциям в этом файле. Помести `projectz_zint.dll` и `projectz_zxing.dll` в `native/`. Для кросс-сборки мостов на Debian передай CMake toolchain Windows x64 вместо `-A x64`.

```sh
cargo build --locked --release --target x86_64-pc-windows-gnu --manifest-path rust/gui/Cargo.toml
```

На выходе `rust/gui/target/x86_64-pc-windows-gnu/release/projectz-gs1-desktop.exe`.
На Windows с MSVC и Windows SDK достаточно команды без `--target`.
EXE включает обе DLL и шрифт. Интерфейс вызывает функции Rust-ядра напрямую. Окно отрисовывается на CPU и выводится через softbuffer.
Обновляй версию Windows-приложения в `rust/gui/Cargo.toml` и его Cargo.lock.
Подготовь пустую временную папку и передай абсолютный путь к отчёту в
`--self-test` готового EXE. Проверь запуск интерфейса, размещение кнопок,
импорт, предпросмотр, поиск, справку и диалог экспорта под Wine.

## Изменение версии 6.x

При выпуске новой версии синхронно проверить:

- `APP_VERSION` в `gs1_core.py` и версия в `rust/Cargo.toml`;
- версии в `version_info.txt`;
- имя и `name` в новом spec-файле;
- номер версии в README и build-скриптах.

Старые EXE, build-кэши и временные QA-файлы не являются исходниками релиза.

## Проверки перед commit

```powershell
$repoRoot = (git rev-parse --show-toplevel).Trim()
Set-Location $repoRoot

& .\.build311fresh\Scripts\python.exe -m unittest discover -s tests -v
$env:PROJECTZ_RUST_LIBRARY = Join-Path $repoRoot 'rust/target/release/projectz_gs1.dll'
$env:PYTHONPATH = $repoRoot
& .\.build311fresh\Scripts\python.exe app.py --self-test "$env:TEMP\gs1-self-test.txt"
& .\.build311fresh\Scripts\python.exe tests/check_desktop.py

git diff --check
git status --short
```

GUI-сценарий после изменений:

1. Запустить актуальный EXE. Проверить пустое рабочее пространство.
2. Вставить и импортировать коды. Проверить поиск, фильтры, выбор строки и обратное чтение.
3. Открыть «Экспорт», проверить раскладку PDF, сохранение PNG/PDF/ZPL и отмену.
4. Закрыть и снова открыть окно. Проверить тему, размеры колонок, разделитель и параметры.

Интерфейс находится в `qt_app.py`, `qt_models.py`, `qt_export.py`, `qt_style.py` и `theme.qss`.
Связь интерфейса с Rust реализована в `desktop_backend.py`. Реализация Python в `gs1_core.py` и `label_export.py` используется как эталон для регрессионных проверок. Эти же модули содержат общие структуры и CSV-импорт.

## Не публиковать

В Git не добавлять:

- EXE и установщики Python;
- `build/` и `dist/`;
- `.build*/`, `venv/` и другие виртуальные окружения;
- `tmp/` и `__pycache__/`;
- старые копии исходников;
- снятый с поддержки Win7-комплект;
- секреты и локальные конфигурации.

## Ядро Rust 6.0

Исходники ядра и экспорта находятся в `rust/`, нативный мост проверки ZXing-C++ — в `native/reader/`. Команды сборки и сравнительной проверки приведены в `rust/README.md`. Эталон для сравнения — Windows-сборка 5.2.0 на Python 3.11.


Для сборки Windows x64 подготовь обе DLL. Мост Zint собирается по инструкции
выше. Для моста ZXing-C++ используй исходники v3.2.2 и CMake с компилятором
C++20. Из корня проекта в PowerShell:

```powershell
$zxingSource = 'C:\path\to\zxing-cpp-3.2.2'
cmake -S native/reader -B build/zxing -A x64 "-DZXING_SOURCE=$zxingSource"
cmake --build build/zxing --config Release --target projectz_zxing
Copy-Item build/zxing/Release/projectz_zxing.dll native/projectz_zxing.dll
```

Для интерфейса 6.x скрипт `build_one_exe.bat` собирает DLL Rust через Cargo, упаковывает три библиотеки вместе с GUI,
запускает самопроверку EXE с генерацией и экспортом, затем копирует EXE
в заданную папку. Для сборки с заранее подготовленными DLL можно указывать
`PROJECTZ_RUST_LIBRARY`, `PROJECTZ_ZINT_LIBRARY` и `PROJECTZ_ZXING_LIBRARY`.
Для запуска из исходников без BAT укажи `PROJECTZ_RUST_LIBRARY` либо положи
библиотеку ядра в `native/`. Этикетки используют включённый в ядро
Liberation Sans. Лицензии шрифта и библиотек упакованы в EXE.

## Журнал работы Windows

`diagnose.bat` запускает обычный Windows EXE и пишет журнал всей сессии.
Переносимый `PROJECTZ Monitor.exe` лежит рядом с BAT. Параметры запуска
и наблюдения за папкой экспорта описаны в `diagnostics/README.md`.
Сборка монитора отделена от сборки приложения.


## Windows Server 2016

Запуск Windows x64 EXE 7.0.1 проверен на Windows Server 2016. Интерфейс использует программную отрисовку через softbuffer. Журнал запуска находится в `%LOCALAPPDATA%\PROJECTZ GS1 DataMatrix\startup.log`.

Единый `PROJECTZ GS1 DataMatrix 6.0.2.exe` собирается с Qt 6.5.3 из
`requirements.txt` для настольных Windows x64 и Server 2016. В Qt 6.8.3
есть прямой импорт `SetThreadDescription`, который блокирует загрузку
интерфейса на Server 2016. Требования Qt 6.8 к Windows описаны на
https://doc.qt.io/qt-6.8/windows.html. Предпросмотр использует `QImage`.
Порядок сборки через `build_one_exe.bat` общий.
