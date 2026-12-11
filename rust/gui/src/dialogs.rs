use super::{choice, Backend, Context, Desktop, Settings, THEMES, TITLE, VERSION};
use egui::{Color32, Modal, Ui};
use projectz_gs1::{
    export::{Format, Layout, Options, Outcome, PageMode, Position},
    label::LabelOptions,
    BatchItem,
};
use serde::{Deserialize, Serialize};
use std::{
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicU8, AtomicUsize, Ordering},
        mpsc::{self, Receiver},
        Arc,
    },
    thread,
};

const FORMATS: [&str; 3] = ["PDF", "PNG", "ZPL"];
const MODES: [&str; 3] = [
    "Одна этикетка — страница по размеру",
    "Одна этикетка на A4",
    "Сетка на A4",
];
const POSITIONS: [&str; 3] = ["По центру", "Сверху слева", "Сверху справа"];
const WORKING: u8 = 0;
const CANCELLED: u8 = 1;
const PUBLISHING: u8 = 2;

#[derive(Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct ExportSettings {
    format: usize,
    mode: usize,
    position: usize,
    margin: f64,
    gap: f64,
    directory: PathBuf,
}

impl Default for ExportSettings {
    fn default() -> Self {
        let home = std::env::var_os(if cfg!(windows) { "USERPROFILE" } else { "HOME" })
            .map(PathBuf::from)
            .unwrap_or_else(|| PathBuf::from("."));
        let downloads = home.join("Downloads");
        let directory = if downloads.is_dir() { downloads } else { home };
        Self {
            format: 0,
            mode: 0,
            position: 0,
            margin: 12.,
            gap: 5.,
            directory,
        }
    }
}

impl ExportSettings {
    pub fn migrate(&mut self, section: &str, key: &str, value: &str) {
        let value = value.trim_matches('"');
        match (section, key) {
            ("[options]", "pdf_mode") => {
                self.mode = MODES.iter().position(|name| *name == value).unwrap_or(0)
            }
            ("[options]", "pdf_position") => {
                self.position = POSITIONS
                    .iter()
                    .position(|name| *name == value)
                    .unwrap_or(0)
            }
            ("[options]", "pdf_margin") => self.margin = value.parse().unwrap_or(12.),
            ("[options]", "pdf_gap") => self.gap = value.parse().unwrap_or(5.),
            ("[export]", "format") => {
                self.format = FORMATS.iter().position(|name| *name == value).unwrap_or(0)
            }
            ("[export]", "directory") if Path::new(value).is_dir() => self.directory = value.into(),
            _ => {}
        }
    }
}

struct Job {
    result: Receiver<Result<Outcome, String>>,
    progress: Arc<AtomicUsize>,
    stage: Arc<AtomicU8>,
}

pub struct ExportDialog {
    settings: ExportSettings,
    label: LabelOptions,
    path: String,
    job: Option<Job>,
    result: Option<String>,
}

impl ExportDialog {
    pub fn new(settings: ExportSettings, label: LabelOptions) -> Self {
        let mut dialog = Self {
            settings,
            label,
            path: String::new(),
            job: None,
            result: None,
        };
        dialog.reset_path();
        dialog
    }

    pub fn running(&self) -> bool {
        self.job.is_some()
    }

    fn default_name(&self) -> String {
        format!(
            "GS1_DataMatrix_{}x{}.pdf",
            self.label.width_mm, self.label.height_mm
        )
    }

    fn reset_path(&mut self) {
        let path = if self.settings.format == 0 {
            self.settings.directory.join(self.default_name())
        } else {
            self.settings.directory.clone()
        };
        self.path = path.to_string_lossy().into_owned();
    }

    fn options(&self) -> Options {
        let format = [Format::Pdf, Format::Png, Format::Zpl][self.settings.format.min(2)];
        let mut path = PathBuf::from(self.path.trim());
        if matches!(format, Format::Pdf)
            && !path.as_os_str().is_empty()
            && !path
                .extension()
                .is_some_and(|ext| ext.eq_ignore_ascii_case("pdf"))
        {
            let mut filename = path.into_os_string();
            filename.push(".pdf");
            path = filename.into();
        }
        Options {
            format,
            path,
            label: self.label,
            pdf_mode: [PageMode::Label, PageMode::OneA4, PageMode::GridA4]
                [self.settings.mode.min(2)],
            position: [Position::Center, Position::UpperLeft, Position::UpperRight]
                [self.settings.position.min(2)],
            margin_mm: self.settings.margin,
            gap_mm: self.settings.gap,
        }
    }

    fn start(&mut self, backend: Arc<Backend>, items: Vec<BatchItem>, context: &Context) {
        let options = self.options();
        let directory = if matches!(options.format, Format::Pdf) {
            options
                .path
                .parent()
                .filter(|path| !path.as_os_str().is_empty())
                .unwrap_or(Path::new("."))
        } else {
            &options.path
        };
        if self.path.trim().is_empty() || !directory.is_dir() {
            self.result = Some("Укажите существующую папку экспорта.".into());
            return;
        }
        let directory = directory.to_owned();
        self.settings.directory = directory;
        let (tx, result) = mpsc::channel();
        let stage = Arc::new(AtomicU8::new(WORKING));
        let progress = Arc::new(AtomicUsize::new(0));
        self.job = Some(Job {
            result,
            stage: Arc::clone(&stage),
            progress: Arc::clone(&progress),
        });
        self.result = None;
        let context = context.clone();
        thread::spawn(move || {
            let outcome = backend.export(
                &items,
                &options,
                |done| {
                    progress.store(done, Ordering::Relaxed);
                },
                || stage.load(Ordering::Acquire) == CANCELLED,
                || {
                    stage
                        .compare_exchange(WORKING, PUBLISHING, Ordering::AcqRel, Ordering::Acquire)
                        .is_ok()
                },
            );
            let _ = tx.send(outcome);
            context.request_repaint();
        });
    }

    pub fn finish_on_exit(&mut self, saved: &mut ExportSettings, status: &mut String) {
        if let Some(job) = &self.job {
            let _ =
                job.stage
                    .compare_exchange(WORKING, CANCELLED, Ordering::AcqRel, Ordering::Acquire);
            while self.job.is_some() {
                self.poll(saved, status);
                if self.job.is_some() {
                    thread::sleep(std::time::Duration::from_millis(20));
                }
            }
        }
    }

    fn poll(&mut self, saved: &mut ExportSettings, status: &mut String) {
        let Some(job) = &self.job else {
            return;
        };
        let result = match job.result.try_recv() {
            Ok(result) => result,
            Err(mpsc::TryRecvError::Empty) => return,
            Err(mpsc::TryRecvError::Disconnected) => Err("Экспорт завершился с ошибкой.".into()),
        };
        self.job = None;
        match result {
            Ok(outcome) => {
                if outcome.succeeded > 0 {
                    *saved = self.settings.clone();
                }
                *status = format!(
                    "Экспортировано этикеток: {} · Ошибок: {}",
                    outcome.succeeded,
                    outcome.errors.len()
                );
                let mut lines = vec![status.clone()];
                lines.extend(
                    outcome
                        .errors
                        .into_iter()
                        .map(|error| format!("Строка {}. {}", error.row, error.reason)),
                );
                self.result = Some(lines.join("\n"));
            }
            Err(error) => {
                status.clone_from(&error);
                self.result = Some(error);
            }
        }
    }

    fn controls(&mut self, ui: &mut Ui) {
        egui::Grid::new("export-options").show(ui, |ui| {
            ui.label("Формат");
            let old = self.settings.format;
            choice(ui, "format", &mut self.settings.format, &FORMATS);
            if old != self.settings.format {
                self.reset_path();
            }
            ui.end_row();
            if self.settings.format == 0 {
                ui.label("Страницы PDF");
                choice(ui, "mode", &mut self.settings.mode, &MODES);
                ui.end_row();
                if self.settings.mode != 0 {
                    ui.label("Выравнивание");
                    choice(ui, "position", &mut self.settings.position, &POSITIONS);
                    ui.end_row();
                    ui.label("Поля");
                    ui.add(
                        egui::DragValue::new(&mut self.settings.margin)
                            .range(0.0..=50.)
                            .speed(0.5)
                            .suffix(" мм"),
                    );
                    ui.end_row();
                }
                if self.settings.mode == 2 {
                    ui.label("Отступ между этикетками");
                    ui.add(
                        egui::DragValue::new(&mut self.settings.gap)
                            .range(0.0..=50.)
                            .speed(0.5)
                            .suffix(" мм"),
                    );
                    ui.end_row();
                }
            }
            ui.label("Место сохранения");
            ui.horizontal(|ui| {
                ui.add(egui::TextEdit::singleline(&mut self.path).desired_width(250.));
                if ui.button("Обзор…").clicked() {
                    let picker = rfd::FileDialog::new().set_directory(&self.settings.directory);
                    let picked = if self.settings.format == 0 {
                        picker
                            .add_filter("PDF", &["pdf"])
                            .set_file_name(self.default_name())
                            .save_file()
                    } else {
                        picker.pick_folder()
                    };
                    if let Some(path) = picked {
                        self.path = path.to_string_lossy().into_owned();
                    }
                }
            });
            ui.end_row();
        });
    }

    fn show(&mut self, context: &Context, desktop: &mut Desktop) -> bool {
        self.poll(&mut desktop.settings.export, &mut desktop.status);
        let mut close = false;
        let response = Modal::new(egui::Id::new("export-dialog")).show(context, |ui| {
            ui.set_width(520.);
            ui.heading("Экспорт этикеток");
            ui.add_enabled_ui(self.job.is_none(), |ui| self.controls(ui));
            let options = self.options();
            let count = desktop.ready_count;
            let valid = if matches!(options.format, Format::Pdf) {
                match Layout::new(&options) {
                    Ok(layout) => {
                        paper_preview(ui, &layout, count, desktop.texture.as_ref());
                        ui.label(format!(
                            "Этикеток: {count}  ·  Страниц: {}",
                            count.div_ceil(layout.capacity())
                        ));
                        true
                    }
                    Err(error) => {
                        ui.colored_label(ui.visuals().error_fg_color, error);
                        false
                    }
                }
            } else {
                ui.label(format!("Этикеток: {count}"));
                true
            };
            if let Some(result) = &self.result {
                egui::ScrollArea::vertical()
                    .max_height(120.)
                    .show(ui, |ui| {
                        ui.label(result);
                    });
            }
            if let Some(job) = &self.job {
                let done = job.progress.load(Ordering::Relaxed);
                ui.add(
                    egui::ProgressBar::new(done as f32 / count.max(1) as f32)
                        .text(format!("{done} из {count}")),
                );
                if ui
                    .add_enabled(
                        job.stage.load(Ordering::Acquire) == WORKING,
                        egui::Button::new("Отменить"),
                    )
                    .clicked()
                {
                    let _ = job.stage.compare_exchange(
                        WORKING,
                        CANCELLED,
                        Ordering::AcqRel,
                        Ordering::Acquire,
                    );
                }
            } else {
                ui.horizontal(|ui| {
                    close = ui.button("Закрыть").clicked();
                    if ui
                        .add_enabled(valid, egui::Button::new("Экспортировать"))
                        .clicked()
                    {
                        let items = super::copy_items(&desktop.items)
                            .into_iter()
                            .zip(&desktop.reports)
                            .filter_map(|(item, report)| report.ready.then_some(item))
                            .collect();
                        self.start(Arc::clone(&desktop.backend), items, context);
                    }
                });
            }
        });
        self.job.is_none() && (close || response.should_close())
    }
}

fn paper_preview(
    ui: &mut Ui,
    layout: &Layout,
    count: usize,
    thumbnail: Option<&egui::TextureHandle>,
) {
    let (rect, _) =
        ui.allocate_exact_size(egui::vec2(ui.available_width(), 190.), egui::Sense::hover());
    let painter = ui.painter_at(rect);
    painter.rect_filled(rect, 3., ui.visuals().faint_bg_color);
    let scale = ((rect.width() - 20.) / layout.page_width as f32)
        .min((rect.height() - 20.) / layout.page_height as f32);
    let size = egui::vec2(layout.page_width as f32, layout.page_height as f32) * scale;
    let paper = egui::Rect::from_center_size(rect.center(), size);
    painter.rect_filled(paper, 0., Color32::WHITE);
    for slot in 0..count.min(layout.capacity()).min(300) {
        let [x, y, w, h] = layout.rectangle(slot);
        let min = paper.min + egui::vec2(x as f32, (layout.page_height - y - h) as f32) * scale;
        let label = egui::Rect::from_min_size(min, egui::vec2(w as f32, h as f32) * scale);
        if let Some(texture) = thumbnail {
            painter.image(
                texture.id(),
                label,
                egui::Rect::from_min_max(egui::Pos2::ZERO, egui::pos2(1., 1.)),
                Color32::WHITE,
            );
        }
        painter.rect_stroke(
            label,
            0.,
            egui::Stroke::new(0.8_f32, Color32::from_gray(145)),
            egui::StrokeKind::Inside,
        );
    }
}

pub fn show(desktop: &mut Desktop, context: &Context) {
    if let Some(mut tab) = desktop.help.take() {
        let response = Modal::new(egui::Id::new("help-dialog")).show(context, |ui| {
            ui.set_width(580.);
            ui.heading("Справка");
            ui.horizontal(|ui| {
                ui.selectable_value(&mut tab, 0, "Как пользоваться");
                ui.selectable_value(&mut tab, 1, "О программе");
            });
            ui.separator();
            egui::ScrollArea::vertical().max_height(370.).show(ui, |ui| {
                if tab == 0 {
                    for (title, text) in [
                        ("Добавьте коды.", "Вставьте их из буфера, импортируйте TXT, CSV или TSV либо перетащите файл в окно. В TXT и TSV укажите один код на строку, отделяя подпись табуляцией. В CSV код находится в первой колонке, подпись — во второй."),
                        ("Проверьте коды.", "При добавлении проверка запускается автоматически. Для повторной проверки нажмите «Проверить». Ошибки и дубликаты отмечаются в таблице."),
                        ("Настройте этикетку.", "Выберите размер и DPI, проверьте предпросмотр. Подпись можно изменить двойным щелчком."),
                        ("Экспортируйте этикетки.", "Выберите PNG, PDF или ZPL. В экспорт входят все корректные строки, включая дубликаты и строки, скрытые фильтром."),
                    ] { ui.strong(title); ui.label(text); ui.add_space(5.); }
                } else {
                    ui.heading(format!("{TITLE} {VERSION}"));
                    ui.label("Разработчик — deadanarchist1983");
                    ui.label("Инструменты разработки — OpenAI Codex и ChatGPT");
                    ui.hyperlink_to("Репозиторий проекта", "https://github.com/deadanarchist1983/datamatrix");
                    ui.separator();
                    ui.strong("Компоненты сборки");
                    ui.label("Rust и egui 0.34.3 — приложение и интерфейс.");
                    ui.label("Zint (BSD-3-Clause) — генерация GS1 DataMatrix.");
                    ui.label("ZXing-C++ (Apache-2.0) — считывание и проверка данных.");
                    ui.label("Liberation Sans — шрифт интерфейса и подписей.");
                    ui.label("Программная отрисовка интерфейса — egui_software_backend и softbuffer.");
                    ui.label("Cargo — сборка Windows x64 EXE.");
                    ui.collapsing("Лицензии компонентов", |ui| {
                        for (title, text) in [
                            ("Zint", include_str!("../../../native/ZINT-LICENSE.txt")),
                            ("ZXing-C++", include_str!("../../../native/reader/ZXING-LICENSE.txt")),
                            ("Liberation Sans", include_str!("../../../native/LIBERATION-LICENSE.txt")),
                        ] { ui.collapsing(title, |ui| { ui.label(text); }); }
                    });
                }
            });
            ui.button("Закрыть").clicked()
        });
        if !(response.inner || response.should_close()) {
            desktop.help = Some(tab);
        }
    }

    if let Some(mut draft) = desktop.preferences.take() {
        let response = Modal::new(egui::Id::new("settings-dialog")).show(context, |ui| {
            ui.heading("Настройки");
            ui.horizontal(|ui| {
                ui.label("Цветовая тема");
                choice(ui, "settings-theme", &mut draft.theme, &THEMES);
            });
            ui.checkbox(&mut draft.compact, "Компактные строки таблицы");
            ui.horizontal(|ui| {
                (
                    ui.button("Применить").clicked(),
                    ui.button("Отмена").clicked(),
                )
            })
            .inner
        });
        let (apply, cancel) = response.inner;
        if apply {
            let Settings { theme, compact, .. } = draft;
            desktop.settings.theme = theme;
            desktop.settings.compact = compact;
            desktop.settings.apply_theme(context);
        } else if !(cancel || response.should_close()) {
            desktop.preferences = Some(draft);
        }
    }

    if let Some((row, mut caption)) = desktop.editing.take() {
        let response = Modal::new(egui::Id::new("caption-dialog")).show(context, |ui| {
            ui.heading("Изменить подпись");
            let editor = ui.add(egui::TextEdit::singleline(&mut caption).desired_width(330.));
            if !editor.has_focus() && !editor.lost_focus() {
                editor.request_focus();
            }
            let enter =
                editor.lost_focus() && ui.input(|input| input.key_pressed(egui::Key::Enter));
            ui.horizontal(|ui| {
                (
                    ui.button("Применить").clicked() || enter,
                    ui.button("Отмена").clicked(),
                )
            })
            .inner
        });
        let (apply, cancel) = response.inner;
        if apply {
            desktop.batch(
                context,
                row,
                "Обновление списка…",
                move |items| {
                    items[row].caption = caption.trim().to_owned();
                    ("Подпись обновлена".into(), vec![])
                },
            );
        } else if !(cancel || response.should_close()) {
            desktop.editing = Some((row, caption));
        }
    }

    if let Some(notice) = desktop.notice.take() {
        let response = Modal::new(egui::Id::new("notice-dialog")).show(context, |ui| {
            ui.heading("Импорт");
            ui.label(&notice);
            ui.button("Закрыть").clicked()
        });
        if !(response.inner || response.should_close()) {
            desktop.notice = Some(notice);
        }
    }

    if let Some(mut export) = desktop.export.take() {
        if !export.show(context, desktop) {
            desktop.export = Some(export);
        }
    }
}
