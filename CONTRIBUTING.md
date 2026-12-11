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

## Подготовка нативных мостов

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

### Нативный считыватель ZXing-C++

Для сборки Windows x64 подготовь обе DLL. Мост Zint собирается по инструкции
выше. Для моста ZXing-C++ используй исходники v3.2.2 и CMake с компилятором
C++20. Из корня проекта в PowerShell:

```powershell
$zxingSource = 'C:\path\to\zxing-cpp-3.2.2'
cmake -S native/reader -B build/zxing -A x64 "-DZXING_SOURCE=$zxingSource"
cmake --build build/zxing --config Release --target projectz_zxing
Copy-Item build/zxing/Release/projectz_zxing.dll native/projectz_zxing.dll
```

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

## Проверки перед отправкой изменений

```sh
cargo test --locked --manifest-path rust/Cargo.toml --features native-export
git diff --check
git status --short
```

Побайтовую проверку DataMatrix с нативными мостами запускай по
инструкции в `rust/README.md`.

GUI-сценарий после изменений:

1. Запустить актуальный EXE. Проверить пустое рабочее пространство.
2. Вставить и импортировать коды. Проверить поиск, фильтры, выбор строки и обратное чтение.
3. Открыть «Экспорт», проверить раскладку PDF, сохранение PNG/PDF/ZPL и отмену.
4. Закрыть и снова открыть окно. Проверить тему, размеры колонок, разделитель и параметры.

## Не публиковать

В Git не добавлять:

- EXE и установщики Python;
- `build/` и `dist/`;
- `.build*/`, `venv/` и другие виртуальные окружения;
- `tmp/` и `__pycache__/`;
- старые копии исходников;
- снятый с поддержки Win7-комплект;
- секреты и локальные конфигурации.

## Windows Server 2016

Запуск Windows x64 EXE 7.0.1 проверен на Windows Server 2016. Интерфейс использует программную отрисовку через softbuffer. Журнал запуска находится в `%LOCALAPPDATA%\PROJECTZ GS1 DataMatrix\startup.log`.
