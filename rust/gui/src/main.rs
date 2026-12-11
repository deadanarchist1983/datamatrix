#![cfg_attr(windows, windows_subsystem = "windows")]

mod backend;
mod dialogs;

use backend::{copy_items, Backend, Report};
use egui::{Align, Color32, Context, Layout, RichText, Ui};
use egui_extras::{Column, TableBuilder};
use projectz_gs1::{label::LabelOptions, read_code_list, BatchItem};
use serde::{Deserialize, Serialize};
use std::{
    path::{Path, PathBuf},
    sync::{
        mpsc::{self, Receiver},
        Arc,
    },
    thread,
    time::Duration,
};

const TITLE: &str = "PROJECTZ GS1 DataMatrix";
const VERSION: &str = env!("CARGO_PKG_VERSION");
const THEMES: [&str; 3] = ["Системная", "Светлая", "Тёмная"];
const FILTERS: [&str; 4] = ["Все статусы", "Готов", "Ошибка", "Дубликат"];
const PRESETS: [(&str, f64, f64); 6] = [
    ("100 × 73 мм", 100., 73.),
    ("58 × 30 мм", 58., 30.),
    ("58 × 40 мм", 58., 40.),
    ("43 × 25 мм", 43., 25.),
    ("30 × 20 мм", 30., 20.),
    ("Пользовательский", 0., 0.),
];
const DPIS: [u32; 3] = [203, 300, 600];
const ZOOMS: [&str; 5] = ["По размеру окна", "50%", "100%", "150%", "200%"];
const COLUMNS: [&str; 5] = ["№", "GTIN", "Серийный номер", "Подпись", "Статус"];

#[derive(Clone, Serialize, Deserialize)]
#[serde(default)]
struct Settings {
    window_size: [f32; 2],
    theme: usize,
    compact: bool,
    preset: usize,
    width: f64,
    height: f64,
    dpi: usize,
    show_caption: bool,
    export: dialogs::ExportSettings,
}

impl Default for Settings {
    fn default() -> Self {
        Self {
            window_size: [1140., 750.],
            theme: 0,
            compact: false,
            preset: 1,
            width: 58.,
            height: 30.,
            dpi: 1,
            show_caption: true,
            export: Default::default(),
        }
    }
}

impl Settings {
    fn label(&self) -> LabelOptions {
        LabelOptions {
            width_mm: self.width,
            height_mm: self.height,
            dpi: DPIS[self.dpi],
            show_caption: self.show_caption,
        }
    }

    fn load() -> Self {
        if let Some(directory) = data_directory() {
            if let Ok(bytes) = std::fs::read(directory.join("rust-settings.json")) {
                if let Ok(settings) = serde_json::from_slice(&bytes) {
                    return settings;
                }
            }
        }
        if let Some(root) = std::env::var_os("APPDATA") {
            let path = PathBuf::from(root)
                .join("PROJECTZ GS1 DataMatrix Rust")
                .join("data")
                .join("app.ron");
            if let Ok(text) = std::fs::read_to_string(path) {
                if let Ok(entries) =
                    ron::from_str::<std::collections::HashMap<String, String>>(&text)
                {
                    if let Some(settings) = entries
                        .get("settings")
                        .and_then(|value| ron::from_str(value).ok())
                    {
                        return settings;
                    }
                }
            }
        }
        let mut settings = Self::default();
        if let Some(root) = std::env::var_os("LOCALAPPDATA") {
            let path = PathBuf::from(root).join(TITLE).join("qt-settings.ini");
            if let Ok(contents) = std::fs::read_to_string(path) {
                let mut section = "";
                for line in contents.lines().map(str::trim) {
                    if line.starts_with('[') {
                        section = line;
                    } else if let Some((key, value)) = line.split_once('=') {
                        match (section, key) {
                            ("[appearance]", "theme") => {
                                settings.theme = match value {
                                    "light" => 1,
                                    "dark" => 2,
                                    _ => 0,
                                }
                            }
                            ("[appearance]", "compact") => settings.compact = value == "true",
                            ("[options]", "width") => settings.width = value.parse().unwrap_or(58.),
                            ("[options]", "height") => {
                                settings.height = value.parse().unwrap_or(30.)
                            }
                            ("[options]", "dpi") => {
                                settings.dpi = DPIS
                                    .iter()
                                    .position(|dpi| dpi.to_string() == value)
                                    .unwrap_or(1)
                            }
                            ("[options]", "show_caption") => {
                                settings.show_caption = value != "false"
                            }
                            _ => settings.export.migrate(section, key, value),
                        }
                    }
                }
                settings.preset = PRESETS
                    .iter()
                    .position(|&(_, w, h)| (w, h) == (settings.width, settings.height))
                    .unwrap_or(5);
            }
        }
        settings
    }

    fn save(&self) -> Result<(), Box<dyn std::error::Error>> {
        let Some(directory) = data_directory() else {
            return Ok(());
        };
        std::fs::create_dir_all(&directory)?;
        let mut file = tempfile::NamedTempFile::new_in(&directory)?;
        serde_json::to_writer_pretty(file.as_file_mut(), self)?;
        file.persist(directory.join("rust-settings.json"))?;
        Ok(())
    }

    fn apply_theme(&self, context: &Context) {
        context.set_theme(match self.theme {
            1 => egui::ThemePreference::Light,
            2 => egui::ThemePreference::Dark,
            _ => egui::ThemePreference::System,
        });
    }
}

struct Batch {
    items: Vec<BatchItem>,
    reports: Vec<Report>,
    select: usize,
    status: String,
    errors: Vec<String>,
}

type Preview = Result<(projectz_gs1::label::Label, String), String>;

struct Desktop {
    backend: Arc<Backend>,
    settings: Settings,
    items: Vec<BatchItem>,
    reports: Vec<Report>,
    visible: Vec<usize>,
    filter_dirty: bool,
    query: String,
    filter: usize,
    sort: (usize, bool),
    selected: Option<usize>,
    editing: Option<(usize, String)>,
    ready_count: usize,
    duplicate_count: usize,
    manual: bool,
    manual_text: String,
    zoom: usize,
    details: bool,
    texture: Option<egui::TextureHandle>,
    payload: Option<String>,
    preview_note: String,
    preview_error: String,
    preview_dirty: bool,
    preview_job: Option<Receiver<Preview>>,
    batch_job: Option<Receiver<Batch>>,
    status: String,
    notice: Option<String>,
    help: Option<usize>,
    preferences: Option<Settings>,
    export: Option<dialogs::ExportDialog>,
}

impl Desktop {
    fn new(context: &Context, backend: Arc<Backend>, mut settings: Settings) -> Self {
        let mut fonts = egui::FontDefinitions::default();
        fonts.font_data.insert(
            "Liberation Sans".into(),
            Arc::new(egui::FontData::from_static(include_bytes!(
                "../../../native/LiberationSans-Regular.ttf"
            ))),
        );
        for family in fonts.families.values_mut() {
            family.push("Liberation Sans".into());
        }
        context.set_fonts(fonts);
        style(context);
        settings.theme = settings.theme.min(THEMES.len() - 1);
        settings.preset = settings.preset.min(PRESETS.len() - 1);
        settings.dpi = settings.dpi.min(DPIS.len() - 1);
        settings.apply_theme(context);
        Self {
            backend,
            settings,
            items: vec![],
            reports: vec![],
            visible: vec![],
            filter_dirty: true,
            query: String::new(),
            filter: 0,
            sort: (0, true),
            selected: None,
            editing: None,
            ready_count: 0,
            duplicate_count: 0,
            manual: false,
            manual_text: String::new(),
            zoom: 0,
            details: false,
            texture: None,
            payload: None,
            preview_note: String::new(),
            preview_error: String::new(),
            preview_dirty: true,
            preview_job: None,
            batch_job: None,
            status: "Готово к работе".into(),
            notice: None,
            help: None,
            preferences: None,
            export: None,
        }
    }

    fn batch(
        &mut self,
        context: &Context,
        select: usize,
        note: &str,
        work: impl FnOnce(&mut Vec<BatchItem>) -> (String, Vec<String>) + Send + 'static,
    ) {
        let mut items = copy_items(&self.items);
        self.editing = None;
        let (tx, rx) = mpsc::channel();
        self.batch_job = Some(rx);
        self.status = note.into();
        let context = context.clone();
        thread::spawn(move || {
            let (status, errors) = work(&mut items);
            for (index, item) in items.iter_mut().enumerate() {
                item.row_no = index + 1;
            }
            let reports = backend::reports(&items);
            let _ = tx.send(Batch {
                items,
                reports,
                select,
                status,
                errors,
            });
            context.request_repaint();
        });
    }

    fn add_text(&mut self, context: &Context, text: String) {
        if text.trim().is_empty() {
            self.status = "Список для добавления пуст.".into();
            return;
        }
        self.batch(
            context,
            self.items.len(),
            "Проверка кодов…",
            move |items| {
                let added = read_code_list(&text);
                let count = added.len();
                items.extend(added);
                (format!("Добавлено строк: {count}"), vec![])
            },
        );
    }

    fn paste(&mut self, context: &Context) {
        match arboard::Clipboard::new().and_then(|mut board| board.get_text()) {
            Ok(text) => self.add_text(context, text),
            Err(_) => self.status = "В буфере обмена нет текста.".into(),
        }
    }

    fn import(&mut self, context: &Context, paths: Vec<PathBuf>) {
        if paths.is_empty() {
            return;
        }
        self.batch(
            context,
            self.items.len(),
            "Чтение файлов и проверка кодов…",
            move |items| {
                let before = items.len();
                let mut errors = vec![];
                for path in paths {
                    match backend::import(&path) {
                        Ok(imported) => items.extend(imported),
                        Err(error) => errors.push(format!("{}: {error}", path.display())),
                    }
                }
                (
                    format!("Импортировано строк: {}", items.len() - before),
                    errors,
                )
            },
        );
    }

    fn poll_batch(&mut self) {
        let Some(job) = &self.batch_job else {
            return;
        };
        match job.try_recv() {
            Ok(batch) => {
                self.items = batch.items;
                self.reports = batch.reports;
                self.ready_count = self.reports.iter().filter(|report| report.ready).count();
                self.duplicate_count = self
                    .reports
                    .iter()
                    .filter(|report| report.duplicate)
                    .count();
                self.filter_dirty = true;
                self.selected =
                    (!self.items.is_empty()).then(|| batch.select.min(self.items.len() - 1));
                self.invalidate_preview();
                self.status = batch.status;
                if !batch.errors.is_empty() {
                    self.notice = Some(batch.errors.join("\n"));
                }
                self.batch_job = None;
            }
            Err(mpsc::TryRecvError::Disconnected) => {
                self.status = "Обработка списка завершилась с ошибкой.".into();
                self.batch_job = None;
            }
            Err(mpsc::TryRecvError::Empty) => {}
        }
    }

    fn invalidate_preview(&mut self) {
        self.texture = None;
        self.payload = None;
        self.preview_note.clear();
        self.preview_error.clear();
        self.preview_dirty = true;
    }

    fn select(&mut self, row: Option<usize>) {
        if self.selected != row {
            self.selected = row;
            self.invalidate_preview();
        }
    }

    fn poll_preview(&mut self, context: &Context) {
        if let Some(job) = &self.preview_job {
            match job.try_recv() {
                Ok(result) => {
                    self.preview_job = None;
                    if !self.preview_dirty {
                        match result {
                            Ok((label, payload)) => {
                                let image = egui::ColorImage::from_gray(
                                    [label.width, label.height],
                                    &label.pixels,
                                );
                                self.texture = Some(context.load_texture(
                                    "label",
                                    image,
                                    egui::TextureOptions::NEAREST,
                                ));
                                self.payload = Some(payload);
                                self.preview_note = "DataMatrix проверен".into();
                            }
                            Err(error) => {
                                self.preview_note = "Ошибка проверки этикетки".into();
                                self.preview_error = error;
                            }
                        }
                    }
                }
                Err(mpsc::TryRecvError::Empty) => return,
                Err(mpsc::TryRecvError::Disconnected) => {
                    self.preview_job = None;
                    self.preview_note = "Ошибка проверки этикетки".into();
                }
            }
        }
        if !self.preview_dirty {
            return;
        }
        self.preview_dirty = false;
        let Some(index) = self.selected else {
            self.preview_note = "Выберите строку для проверки изображения".into();
            return;
        };
        if !self.reports[index].ready {
            self.preview_note = "Код не прошёл проверку".into();
            return;
        }
        let mut options = self.settings.label();
        if let Err(error) = options.pixel_size() {
            self.preview_note = "Проверьте размеры этикетки".into();
            self.preview_error = error;
            return;
        }
        let limit = (1600. * 25.4 / options.width_mm.max(options.height_mm)) as u32;
        options.dpi = options.dpi.min(limit.max(1));
        let code = self.items[index].source_code.clone();
        let caption = self.items[index].caption.clone();
        let backend = Arc::clone(&self.backend);
        let context = context.clone();
        let (tx, rx) = mpsc::channel();
        self.preview_job = Some(rx);
        self.preview_note = "Проверка изображения…".into();
        thread::spawn(move || {
            let _ = tx.send(backend.preview(&code, &caption, options));
            context.request_repaint();
        });
    }

    fn rebuild_visible(&mut self) {
        if !std::mem::take(&mut self.filter_dirty) {
            return;
        }
        let query = self.query.trim().to_lowercase();
        self.visible = self
            .reports
            .iter()
            .enumerate()
            .filter_map(|(index, report)| {
                ((self.filter == 0 || report.status() == FILTERS[self.filter])
                    && report.search.contains(&query))
                .then_some(index)
            })
            .collect();
        let (column, ascending) = self.sort;
        self.visible.sort_by(|&a, &b| {
            let left = &self.reports[a];
            let right = &self.reports[b];
            let order = match column {
                1 => left.gtin.cmp(&right.gtin),
                2 => left.serial.cmp(&right.serial),
                3 => self.items[a].caption.cmp(&self.items[b].caption),
                4 => left.status().cmp(right.status()),
                _ => self.items[a].row_no.cmp(&self.items[b].row_no),
            };
            if ascending {
                order
            } else {
                order.reverse()
            }
        });
        if self
            .selected
            .is_some_and(|selected| !self.visible.contains(&selected))
        {
            self.select(self.visible.first().copied());
        }
    }

    fn toolbar(&mut self, ui: &mut Ui, context: &Context) {
        ui.horizontal(|ui| {
            ui.heading(TITLE);
            ui.label(RichText::new(VERSION).weak());
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                if ui.button("Справка").clicked() {
                    self.help = Some(0);
                }
                ui.menu_button("Тема", |ui| {
                    for (index, name) in THEMES.into_iter().enumerate() {
                        if ui
                            .selectable_value(&mut self.settings.theme, index, name)
                            .clicked()
                        {
                            self.settings.apply_theme(context);
                            ui.close();
                        }
                    }
                });
                if ui.button("Настройки").clicked() {
                    self.preferences = Some(self.settings.clone());
                }
            });
        });
        ui.separator();
        let ready = self.batch_job.is_none();
        let has_items = !self.items.is_empty();
        ui.horizontal(|ui| {
            if ui
                .add_enabled(ready, egui::Button::new("Вставить"))
                .clicked()
            {
                self.paste(context);
            }
            if ui.add_enabled(ready, egui::Button::new("Импорт")).clicked() {
                if let Some(paths) = rfd::FileDialog::new()
                    .add_filter("Файлы кодов", &["txt", "csv", "tsv"])
                    .pick_files()
                {
                    self.import(context, paths);
                }
            }
            if ui
                .add_enabled(ready && has_items, egui::Button::new("Проверить"))
                .clicked()
            {
                self.batch(
                    context,
                    self.selected.unwrap_or(0),
                    "Проверка списка…",
                    |_| ("Проверка списка завершена".into(), vec![]),
                );
            }
            if ui
                .add_enabled(ready && has_items, egui::Button::new("Очистить"))
                .clicked()
            {
                self.manual_text.clear();
                self.batch(context, 0, "Обновление списка…", |items| {
                    items.clear();
                    ("Список очищен".into(), vec![])
                });
            }
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                let button = egui::Button::new(RichText::new("Экспорт").color(Color32::WHITE))
                    .fill(Color32::from_rgb(29, 83, 183));
                if ui
                    .add_enabled(ready && self.ready_count > 0, button)
                    .clicked()
                {
                    self.export = Some(dialogs::ExportDialog::new(
                        self.settings.export.clone(),
                        self.settings.label(),
                    ));
                }
            });
        });
        ui.separator();
        ui.horizontal(|ui| {
            ui.label(format!("Всего  {}", self.items.len()));
            ui.label(format!("Корректные  {}", self.ready_count));
            ui.label(format!("Ошибки  {}", self.items.len() - self.ready_count));
            ui.label(format!("Дубликаты  {}", self.duplicate_count));
        });
    }

    fn table(&mut self, ui: &mut Ui, context: &Context) {
        ui.horizontal(|ui| {
            let width = (ui.available_width() - 240.).max(100.);
            self.filter_dirty |= ui
                .add_sized(
                    [width, 22.],
                    egui::TextEdit::singleline(&mut self.query)
                        .hint_text("Поиск по кодам и подписям"),
                )
                .changed();
            let previous = self.filter;
            choice(ui, "filter", &mut self.filter, &FILTERS);
            self.filter_dirty |= previous != self.filter;
            ui.toggle_value(&mut self.manual, "Ручной ввод");
        });
        if self.manual {
            ui.add(
                egui::TextEdit::multiline(&mut self.manual_text)
                    .desired_rows(3)
                    .desired_width(f32::INFINITY)
                    .hint_text("Один код на строку. Код и подпись можно разделить табуляцией."),
            );
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                if ui
                    .add_enabled(
                        self.batch_job.is_none(),
                        egui::Button::new("Добавить в список"),
                    )
                    .clicked()
                    && !self.manual_text.trim().is_empty()
                {
                    let text = std::mem::take(&mut self.manual_text);
                    self.add_text(context, text);
                }
            });
        }
        self.rebuild_visible();
        if self.visible.is_empty() {
            ui.centered_and_justified(|ui| {
                ui.label(if self.items.is_empty() {
                    "Вставьте коды, откройте файл или перетащите сюда TXT, CSV или TSV."
                } else {
                    "По заданным условиям ничего не найдено."
                })
            });
            return;
        }

        let mut select = None;
        let mut edit = None;
        let mut delete = None;
        let mut copy = None;
        let mut sort = self.sort;
        if self.batch_job.is_none()
            && !context.egui_wants_keyboard_input()
            && self.help.is_none()
            && self.preferences.is_none()
            && self.export.is_none()
            && self.notice.is_none()
            && self.editing.is_none()
        {
            let key = context.input(|input| {
                [egui::Key::ArrowUp, egui::Key::ArrowDown, egui::Key::F2]
                    .into_iter()
                    .find(|key| input.key_pressed(*key))
            });
            let current = self
                .selected
                .and_then(|row| self.visible.iter().position(|&index| index == row));
            select = match (key, current) {
                (Some(egui::Key::ArrowUp), Some(index)) => {
                    Some(self.visible[index.saturating_sub(1)])
                }
                (Some(egui::Key::ArrowDown), Some(index)) => {
                    Some(self.visible[(index + 1).min(self.visible.len() - 1)])
                }
                (Some(egui::Key::ArrowUp | egui::Key::ArrowDown), None) => {
                    self.visible.first().copied()
                }
                (Some(egui::Key::F2), _) => {
                    edit = self.selected;
                    None
                }
                _ => None,
            };
        }
        TableBuilder::new(ui)
            .striped(true)
            .resizable(true)
            .sense(egui::Sense::click())
            .column(Column::initial(42.).at_least(32.))
            .column(Column::initial(116.).at_least(80.))
            .column(Column::initial(126.).at_least(68.))
            .column(Column::remainder().at_least(65.))
            .column(Column::initial(82.).at_least(68.))
            .header(28., |mut header| {
                for (column, title) in COLUMNS.into_iter().enumerate() {
                    header.col(|ui| {
                        let mark = if column == self.sort.0 {
                            if self.sort.1 {
                                " ↑"
                            } else {
                                " ↓"
                            }
                        } else {
                            ""
                        };
                        if ui.small_button(format!("{title}{mark}")).clicked() {
                            sort = (column, column != self.sort.0 || !self.sort.1);
                        }
                    });
                }
            })
            .body(|body| {
                body.rows(
                    if self.settings.compact { 24. } else { 29. },
                    self.visible.len(),
                    |mut row| {
                        let index = self.visible[row.index()];
                        let item = &self.items[index];
                        let report = &self.reports[index];
                        row.set_selected(self.selected == Some(index));
                        let number = item.row_no.to_string();
                        for value in [&number, &report.gtin, &report.serial] {
                            row.col(|ui| {
                                ui.add(egui::Label::new(value).truncate()).on_hover_text(
                                    if value.is_empty() {
                                        &item.source_code
                                    } else {
                                        value
                                    },
                                );
                            });
                        }
                        row.col(|ui| {
                            let response = ui.add(
                                egui::Label::new(if item.caption.is_empty() {
                                    " "
                                } else {
                                    &item.caption
                                })
                                .truncate()
                                .sense(egui::Sense::click()),
                            );
                            if response.clicked() {
                                select = Some(index);
                            }
                            if response.double_clicked() {
                                edit = Some(index);
                            }
                        });
                        row.col(|ui| {
                            let color = if report.duplicate {
                                Color32::from_rgb(170, 111, 20)
                            } else if report.ready {
                                Color32::from_rgb(43, 136, 78)
                            } else {
                                ui.visuals().error_fg_color
                            };
                            ui.colored_label(color, report.status())
                                .on_hover_text(&report.detail);
                        });
                        let response = row.response();
                        if response.clicked() {
                            select = Some(index);
                        }
                        response.context_menu(|ui| {
                            if ui
                                .add_enabled(
                                    self.selected == Some(index) && self.payload.is_some(),
                                    egui::Button::new("Копировать код"),
                                )
                                .clicked()
                            {
                                copy = Some(false);
                                ui.close();
                            }
                            if ui
                                .add_enabled(
                                    self.selected == Some(index) && self.payload.is_some(),
                                    egui::Button::new("Копировать структуру"),
                                )
                                .clicked()
                            {
                                copy = Some(true);
                                ui.close();
                            }
                            if ui.button("Изменить подпись").clicked() {
                                edit = Some(index);
                                ui.close();
                            }
                            if ui.button("Удалить строку").clicked() {
                                delete = Some(index);
                                ui.close();
                            }
                        });
                        if response.secondary_clicked() {
                            select = Some(index);
                        }
                    },
                )
            });
        if sort != self.sort {
            self.sort = sort;
            self.filter_dirty = true;
        }
        if let Some(index) = select {
            self.select(Some(index));
        }
        if self.batch_job.is_none() {
            if let Some(index) = edit {
                self.editing = Some((index, self.items[index].caption.clone()));
            }
            if let Some(index) = delete {
                self.batch(
                    context,
                    index,
                    "Обновление списка…",
                    move |items| {
                        items.remove(index);
                        ("Строка удалена".into(), vec![])
                    },
                );
            }
        }
        if let Some(structure) = copy {
            self.copy_code(context, structure);
        }
    }

    fn copy_code(&mut self, context: &Context, structure: bool) {
        if let Some(payload) = &self.payload {
            if structure {
                context.copy_text(format!("{{FNC1}}{}", payload.replace('\x1d', "{GS}")));
                self.status = "Структура кода скопирована".into();
            } else {
                let verified = arboard::Clipboard::new()
                    .and_then(|mut clipboard| {
                        clipboard.set_text(payload)?;
                        Ok(clipboard.get_text()? == *payload)
                    })
                    .unwrap_or(false);
                self.status = if verified {
                    "Код скопирован с двумя разделителями ASCII GS"
                } else {
                    "Не удалось подтвердить содержимое буфера обмена."
                }
                .into();
            }
        }
    }

    fn sidebar(&mut self, ui: &mut Ui, context: &Context) {
        ui.horizontal(|ui| {
            ui.heading("Предпросмотр");
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                choice(ui, "zoom", &mut self.zoom, &ZOOMS);
            });
        });
        let height = (ui.available_height() - if self.details { 322. } else { 242. }).max(70.);
        egui::Frame::group(ui.style())
            .fill(ui.visuals().faint_bg_color)
            .show(ui, |ui| {
                ui.set_min_size(egui::vec2(ui.available_width(), height));
                if let Some(texture) = &self.texture {
                    let image = texture.size_vec2();
                    let available = egui::vec2(ui.available_width(), height);
                    let fit = ((available.x - 20.) / image.x).min((available.y - 20.) / image.y);
                    let scale = if self.zoom == 0 {
                        fit
                    } else {
                        let actual_dpi = image.x * 25.4 / self.settings.width as f32;
                        96. / actual_dpi * [0., 0.5, 1., 1.5, 2.][self.zoom]
                    };
                    egui::ScrollArea::both().max_height(height).show(ui, |ui| {
                        let size = image * scale;
                        let (rect, _) =
                            ui.allocate_exact_size(size.max(available), egui::Sense::hover());
                        let target = egui::Rect::from_center_size(rect.center(), size);
                        ui.painter().image(
                            texture.id(),
                            target,
                            egui::Rect::from_min_max(egui::Pos2::ZERO, egui::pos2(1., 1.)),
                            Color32::WHITE,
                        );
                    });
                } else {
                    let (rect, _) = ui.allocate_exact_size(
                        egui::vec2(ui.available_width(), height),
                        egui::Sense::hover(),
                    );
                    ui.painter().text(
                        rect.center(),
                        egui::Align2::CENTER_CENTER,
                        "Выберите корректный код",
                        egui::TextStyle::Body.resolve(ui.style()),
                        ui.visuals().weak_text_color(),
                    );
                }
            });
        let label = self.settings.label();
        ui.label(format!(
            "{} × {} мм  ·  {} DPI",
            label.width_mm, label.height_mm, label.dpi
        ));
        ui.label(&self.preview_note);
        ui.separator();
        ui.strong("Параметры этикетки");
        let preset = self.settings.preset;
        let preset_names = PRESETS.map(|(name, _, _)| name);
        let mut changed = false;
        egui::Grid::new("label_options").show(ui, |ui| {
            ui.label("Шаблон");
            choice(ui, "preset", &mut self.settings.preset, &preset_names);
            if preset != self.settings.preset && self.settings.preset < PRESETS.len() - 1 {
                let (_, width, height) = PRESETS[self.settings.preset];
                self.settings.width = width;
                self.settings.height = height;
                changed = true;
            }
            ui.end_row();
            ui.label("Размер");
            ui.horizontal(|ui| {
                let size = ui
                    .add(
                        egui::DragValue::new(&mut self.settings.width)
                            .speed(0.5)
                            .range(0.01..=10000.),
                    )
                    .changed()
                    | ui.add(
                        egui::DragValue::new(&mut self.settings.height)
                            .speed(0.5)
                            .range(0.01..=10000.)
                            .prefix("× "),
                    )
                    .changed();
                if size {
                    self.settings.preset = PRESETS.len() - 1;
                    changed = true;
                }
            });
            ui.end_row();
            ui.label("DPI");
            ui.horizontal(|ui| {
                let old = self.settings.dpi;
                choice(ui, "dpi", &mut self.settings.dpi, &["203", "300", "600"]);
                changed |= old != self.settings.dpi;
                changed |= ui
                    .checkbox(&mut self.settings.show_caption, "Печатать подпись")
                    .changed();
            });
            ui.end_row();
        });
        if changed {
            self.invalidate_preview();
        }
        ui.horizontal(|ui| {
            if ui
                .add_enabled(self.payload.is_some(), egui::Button::new("Код"))
                .clicked()
            {
                self.copy_code(context, false);
            }
            if ui
                .add_enabled(self.payload.is_some(), egui::Button::new("Структура"))
                .clicked()
            {
                self.copy_code(context, true);
            }
            ui.toggle_value(&mut self.details, "Проверка");
        });
        if self.details {
            egui::ScrollArea::vertical().max_height(74.).show(ui, |ui| {
                if let Some(row) = self.selected {
                    ui.label(&self.reports[row].detail);
                }
                if self.payload.is_some() {
                    ui.label("AIM ]d2 · Считанные данные полностью совпадают");
                }
                if !self.preview_error.is_empty() {
                    ui.label(&self.preview_error);
                }
            });
        }
    }
}

fn style(context: &Context) {
    let color = |rgb: u32| Color32::from_rgb((rgb >> 16) as u8, (rgb >> 8) as u8, rgb as u8);
    context.all_styles_mut(|style| {
        style.spacing.item_spacing = egui::vec2(8., 8.);
        style.spacing.button_padding = egui::vec2(10., 5.);
        style.spacing.interact_size.y = 28.;
    });
    for (theme, surface, canvas, line, hover, selected, foreground) in [
        (
            egui::Theme::Light,
            0xFFFFFF,
            0xE9EEF6,
            0xDCE3EF,
            0xEDF2FB,
            0xDFEAFF,
            0x172033,
        ),
        (
            egui::Theme::Dark,
            0x1F2937,
            0x141E2D,
            0x344155,
            0x29374B,
            0x30476A,
            0xF1F5FA,
        ),
    ] {
        context.style_mut_of(theme, |style| {
            let visuals = &mut style.visuals;
            visuals.panel_fill = color(surface);
            visuals.window_fill = color(surface);
            visuals.faint_bg_color = color(canvas);
            visuals.override_text_color = Some(color(foreground));
            visuals.selection.bg_fill = color(selected);
            visuals.selection.stroke = egui::Stroke::new(1.0_f32, color(foreground));
            visuals.widgets.inactive.weak_bg_fill = color(surface);
            visuals.widgets.inactive.bg_stroke = egui::Stroke::new(1.0_f32, color(line));
            visuals.widgets.hovered.weak_bg_fill = color(hover);
            visuals.widgets.active.weak_bg_fill = color(selected);
            for widget in [
                &mut visuals.widgets.inactive,
                &mut visuals.widgets.hovered,
                &mut visuals.widgets.active,
            ] {
                widget.corner_radius = egui::CornerRadius::same(7);
            }
        });
    }
}

fn choice(ui: &mut Ui, id: &str, value: &mut usize, options: &[&str]) {
    *value = (*value).min(options.len() - 1);
    egui::ComboBox::from_id_salt(id)
        .selected_text(options[*value])
        .show_ui(ui, |ui| {
            for (index, label) in options.iter().enumerate() {
                ui.selectable_value(value, index, *label);
            }
        });
}

impl egui_software_backend::App for Desktop {
    fn on_exit(&mut self, _context: &Context) {
        if let Some(export) = &mut self.export {
            export.finish_on_exit(&mut self.settings.export, &mut self.status);
        }
        if let Err(error) = self.settings.save() {
            let _ = startup_log(&format!("Ошибка сохранения настроек: {error}"), true);
        }
    }

    fn ui(&mut self, root: &mut Ui, _backend: &mut egui_software_backend::SoftwareBackend) {
        let context = &root.ctx().clone();
        let size = root.max_rect().size();
        if size.x >= 820. && size.y >= 590. {
            self.settings.window_size = [size.x, size.y];
        }
        self.poll_batch();
        self.poll_preview(context);
        let modal = self.help.is_some()
            || self.preferences.is_some()
            || self.export.is_some()
            || self.notice.is_some()
            || self.editing.is_some();
        if self.batch_job.is_some() || self.export.as_ref().is_some_and(|dialog| dialog.running()) {
            context.request_repaint_after(Duration::from_millis(110));
        }
        if !modal && self.batch_job.is_none() {
            let dropped = context.input(|input| {
                input
                    .raw
                    .dropped_files
                    .iter()
                    .filter_map(|file| file.path.clone())
                    .filter(|path| {
                        path.extension().is_some_and(|ext| {
                            ["txt", "csv", "tsv"]
                                .iter()
                                .any(|kind| ext.eq_ignore_ascii_case(kind))
                        })
                    })
                    .collect::<Vec<_>>()
            });
            if !dropped.is_empty() {
                self.import(context, dropped);
            } else if context.input_mut(|input| {
                input.consume_key(
                    egui::Modifiers::COMMAND | egui::Modifiers::SHIFT,
                    egui::Key::V,
                )
            }) {
                self.paste(context);
            }
        }
        egui::Panel::top("toolbar").show_inside(root, |ui| {
            ui.add_enabled_ui(!modal, |ui| self.toolbar(ui, context));
        });
        egui::Panel::bottom("status").show_inside(root, |ui| {
            ui.horizontal(|ui| {
                ui.label(&self.status);
                if self.batch_job.is_some() {
                    ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                        ui.spinner();
                    });
                }
            });
        });
        let width = root.available_width();
        egui::Panel::right("preview")
            .resizable(true)
            .default_size(width * 0.38)
            .size_range(315. ..=(width - 455.).max(315.))
            .show_inside(root, |ui| {
                ui.add_enabled_ui(!modal, |ui| self.sidebar(ui, context));
            });
        egui::CentralPanel::default().show_inside(root, |ui| {
            ui.add_enabled_ui(!modal, |ui| self.table(ui, context));
        });
        dialogs::show(self, context);
    }
}

fn self_test(backend: &Backend, destination: &Path) -> Result<(), String> {
    use projectz_gs1::export::{Format, Options, PageMode, Position};
    let directory = destination
        .parent()
        .filter(|path| !path.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let items = read_code_list("[01]04602322013476[21]5n2wdl(iVFd8([91]EE11[92]TnOUjY60KSfpW290LByTGoAtveyffIm2zEmPZlbBrqY=");
    let label = Settings::default().label();
    backend.preview(&items[0].source_code, "Образец", label)?;
    for (format, filename) in [
        (Format::Pdf, "self-test.pdf"),
        (Format::Png, "png"),
        (Format::Zpl, "zpl"),
    ] {
        let path = directory.join(filename);
        if !matches!(format, Format::Pdf) {
            std::fs::create_dir_all(&path).map_err(|e| e.to_string())?;
        }
        let options = Options {
            format,
            path,
            label,
            pdf_mode: PageMode::Label,
            position: Position::Center,
            margin_mm: 0.,
            gap_mm: 0.,
        };
        let outcome = backend.export(&items, &options, |_| {}, || false, || true)?;
        if outcome.succeeded != 1 || !outcome.errors.is_empty() {
            return Err("Ошибка самопроверки экспорта.".into());
        }
    }
    std::fs::write(
        destination,
        format!("OK\nVERSION={VERSION}\nAIM=]d2\nEXPORT=PDF,PNG,ZPL\n"),
    )
    .map_err(|error| error.to_string())
}

fn data_directory() -> Option<PathBuf> {
    let directory = if cfg!(windows) {
        PathBuf::from(std::env::var_os("LOCALAPPDATA")?)
    } else {
        std::env::var_os("XDG_STATE_HOME")
            .map(PathBuf::from)
            .or_else(|| {
                std::env::var_os("HOME").map(|home| PathBuf::from(home).join(".local/state"))
            })?
    };
    Some(directory.join(TITLE))
}

fn startup_log(message: &str, append: bool) -> std::io::Result<PathBuf> {
    use std::io::Write;
    let directory = data_directory().unwrap_or_else(std::env::temp_dir);
    std::fs::create_dir_all(&directory)?;
    let path = directory.join("startup.log");
    let mut file = std::fs::OpenOptions::new()
        .create(true)
        .write(true)
        .append(append)
        .truncate(!append)
        .open(&path)?;
    writeln!(file, "{message}")?;
    Ok(path)
}

fn startup_error(error: &str) {
    let message = format!("Не удалось запустить {TITLE} {VERSION}.\n{error}");
    let description = match startup_log(&message, true) {
        Ok(path) => format!("{message}\n\nЖурнал: {}", path.display()),
        Err(_) => message,
    };
    rfd::MessageDialog::new()
        .set_title(TITLE)
        .set_description(description)
        .set_level(rfd::MessageLevel::Error)
        .show();
}

fn main() -> std::process::ExitCode {
    use std::process::ExitCode;
    let mut args = std::env::args_os().skip(1);
    if args.next().as_deref() == Some(std::ffi::OsStr::new("--self-test")) {
        let Some(path) = args.next().map(PathBuf::from) else {
            return ExitCode::from(2);
        };
        return match Backend::load().and_then(|backend| self_test(&backend, &path)) {
            Ok(()) => ExitCode::SUCCESS,
            Err(error) => {
                let _ = std::fs::write(path, error);
                ExitCode::FAILURE
            }
        };
    }

    let _ = startup_log(
        &format!("{TITLE} {VERSION}: запуск, программная отрисовка"),
        false,
    );
    std::panic::set_hook(Box::new(|_| {
        let _ = startup_log("Необработанная ошибка приложения.", true);
    }));
    let result = std::panic::catch_unwind(|| {
        let backend = Arc::new(Backend::load()?);
        let _ = startup_log("Ядро, генератор и считыватель загружены.", true);
        let settings = Settings::load();
        let size = settings.window_size;
        let config = egui_software_backend::SoftwareBackendAppConfiguration::new()
            .viewport_builder(
                egui::ViewportBuilder::default()
                    .with_title(format!("{TITLE} {VERSION}"))
                    .with_inner_size(size)
                    .with_min_inner_size([820., 590.])
                    .with_drag_and_drop(true)
                    .with_app_id("PROJECTZ GS1 DataMatrix Rust"),
            );
        egui_software_backend::run_app_with_software_backend(config, move |context| {
            let _ = startup_log("Окно и поверхность отрисовки созданы.", true);
            Desktop::new(&context, Arc::clone(&backend), settings.clone())
        })
        .map_err(|error| error.to_string())
    });
    let error = match result {
        Ok(Ok(())) => return ExitCode::SUCCESS,
        Ok(Err(error)) => error,
        Err(_) => "Необработанная ошибка интерфейса.".into(),
    };
    startup_error(&error);
    ExitCode::FAILURE
}
