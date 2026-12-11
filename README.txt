PROJECTZ GS1 DataMatrix 7.0.1

Приложение Windows x64 для создания и локальной проверки GS1 DataMatrix,
пакетной обработки кодов и экспорта этикеток в PDF, PNG и ZPL.

Интерфейс написан на Rust с egui и находится в rust/gui/.
Ядро обработки GS1 и экспорта находится в rust/src/.
Мосты генерации Zint и чтения ZXing-C++ находятся в native/.

• Окно отрисовывается на CPU через softbuffer.
• Запуск 7.0.1 подтверждён на Windows Server 2016.
• Журнал запуска находится в %LOCALAPPDATA%\PROJECTZ GS1 DataMatrix\startup.log.
• Сборка EXE через Cargo описана в CONTRIBUTING.md.
