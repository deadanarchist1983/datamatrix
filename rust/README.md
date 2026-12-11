# Ядро PROJECTZ GS1 DataMatrix

Ядро обрабатывает списки, нормализует и проверяет коды, формирует этикетки
и экспортирует PDF, PNG и ZPL. Для генерации используется Zint, для проверки
растра — ZXing-C++. Интерфейс в `rust/gui/` вызывает функции ядра напрямую.
Сборка приложения описана в `CONTRIBUTING.md`.

## Проверки совместимости

```sh
cargo test --locked --manifest-path rust/Cargo.toml --features native-export
```

Файл `tests/compatibility.json.gz` содержит записанные эталонные входы и
результаты для 4 430 проверок нормализации, валидации и пакетного разбора,
а также входы и ожидаемые данные для 392 проверок растра. Эталон записан
с прежней реализации на Python 3.11. Тесты выполняются через Cargo.

Для побайтовой проверки растра собери нативные мосты для текущей системы
и задай абсолютные пути к ним. Пример для Linux:

```sh
export PROJECTZ_ZINT_LIBRARY="$PWD/native/libprojectz_zint.so"
export PROJECTZ_ZXING_LIBRARY="/path/to/libprojectz_zxing.so"
cargo test --locked --manifest-path rust/Cargo.toml --features native-export \
  --test compatibility -- --ignored
```

Готовый Windows EXE поддерживает `--self-test` для проверки чтения DataMatrix
и записи PDF, PNG и ZPL.
