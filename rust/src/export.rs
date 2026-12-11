//! Stage exports, validate each finished raster, and publish without replacing files.
use crate::{
    label::{compose, Label, LabelOptions, Reader},
    pdf::Pdf,
    symbol::Encoder,
    verify_batch, BatchItem,
};
use fontdue::Font;
use serde::{Deserialize, Serialize};
use std::{
    error::Error,
    fs::{self, File},
    io::{self, BufWriter},
    path::{Path, PathBuf},
};

const POINTS_PER_MM: f64 = 72.0 / 25.4;

#[derive(Clone, Copy, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Format {
    Png,
    Pdf,
    Zpl,
}

#[derive(Clone, Copy, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PageMode {
    Label,
    OneA4,
    GridA4,
}

#[derive(Clone, Copy, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Position {
    Center,
    UpperLeft,
    UpperRight,
}

#[derive(Deserialize)]
pub struct Options {
    pub format: Format,
    pub path: PathBuf,
    pub label: LabelOptions,
    pub pdf_mode: PageMode,
    pub position: Position,
    pub margin_mm: f64,
    pub gap_mm: f64,
}

#[derive(Serialize)]
pub struct Outcome {
    pub files: Vec<PathBuf>,
    pub succeeded: usize,
    pub errors: Vec<RowError>,
}

#[derive(Serialize)]
pub struct RowError {
    pub row: usize,
    pub reason: String,
}

pub struct Layout {
    pub page_width: f64,
    pub page_height: f64,
    columns: usize,
    rows: usize,
    left: f64,
    top: f64,
    width: f64,
    height: f64,
    gap: f64,
}

impl Layout {
    pub fn new(options: &Options) -> Result<Self, String> {
        options.label.pixel_size()?;
        let width = options.label.width_mm * POINTS_PER_MM;
        let height = options.label.height_mm * POINTS_PER_MM;
        let (page_width, page_height, margin, gap) = match options.pdf_mode {
            PageMode::Label => (width, height, 0.0, 0.0),
            PageMode::OneA4 => (
                210.0 * POINTS_PER_MM,
                297.0 * POINTS_PER_MM,
                options.margin_mm * POINTS_PER_MM,
                0.0,
            ),
            PageMode::GridA4 => (
                210.0 * POINTS_PER_MM,
                297.0 * POINTS_PER_MM,
                options.margin_mm * POINTS_PER_MM,
                options.gap_mm * POINTS_PER_MM,
            ),
        };
        if ![margin, gap].into_iter().all(|n| n.is_finite() && n >= 0.0) {
            return Err("Поля и интервал PDF должны быть неотрицательными.".into());
        }
        if width > page_width - 2.0 * margin + 1e-8 || height > page_height - 2.0 * margin + 1e-8 {
            return Err("Этикетка не помещается на странице с выбранными полями.".into());
        }
        let (columns, rows) = if matches!(options.pdf_mode, PageMode::GridA4) {
            (
                ((page_width - 2.0 * margin + gap + 1e-8) / (width + gap)).floor() as usize,
                ((page_height - 2.0 * margin + gap + 1e-8) / (height + gap)).floor() as usize,
            )
        } else {
            (1, 1)
        };
        if columns == 0 || rows == 0 || columns.checked_mul(rows).is_none() {
            return Err("Недопустимый размер сетки PDF.".into());
        }
        let across = columns as f64 * width + columns.saturating_sub(1) as f64 * gap;
        let down = rows as f64 * height + rows.saturating_sub(1) as f64 * gap;
        let (left, top) = match options.position {
            Position::Center => ((page_width - across) / 2.0, (page_height + down) / 2.0),
            Position::UpperLeft => (margin, page_height - margin),
            Position::UpperRight => (page_width - margin - across, page_height - margin),
        };
        Ok(Self {
            page_width,
            page_height,
            columns,
            rows,
            left,
            top,
            width,
            height,
            gap,
        })
    }

    pub(crate) fn preview(&self) -> (usize, usize, [f64; 2], f64) {
        (self.columns, self.rows, [self.left, self.top], self.gap)
    }

    pub fn capacity(&self) -> usize {
        self.columns * self.rows
    }

    pub fn rectangle(&self, slot: usize) -> [f64; 4] {
        [
            self.left + (slot % self.columns) as f64 * (self.width + self.gap),
            self.top - self.height - (slot / self.columns) as f64 * (self.height + self.gap),
            self.width,
            self.height,
        ]
    }
}

fn write_png(path: &Path, label: &Label, dpi: u32) -> Result<(), Box<dyn Error>> {
    let mut png = png::Encoder::new(
        BufWriter::new(File::create(path)?),
        label.width as u32,
        label.height as u32,
    );
    png.set_color(png::ColorType::Grayscale);
    png.set_depth(png::BitDepth::Eight);
    let pixels_per_meter = (f64::from(dpi) / 0.0254).round() as u32;
    png.set_pixel_dims(Some(png::PixelDimensions {
        xppu: pixels_per_meter,
        yppu: pixels_per_meter,
        unit: png::Unit::Meter,
    }));
    let mut writer = png.write_header()?;
    writer.write_image_data(&label.pixels)?;
    writer.finish()?;
    Ok(())
}

#[cfg(not(windows))]
fn publish_file(source: &Path, target: &Path) -> io::Result<()> {
    fs::hard_link(source, target)
}

#[cfg(windows)]
fn publish_file(source: &Path, target: &Path) -> io::Result<()> {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::Storage::FileSystem::MoveFileW;

    let source: Vec<_> = source.as_os_str().encode_wide().chain([0]).collect();
    let target: Vec<_> = target.as_os_str().encode_wide().chain([0]).collect();
    // MoveFileW without replacement fails atomically if the destination exists.
    if unsafe { MoveFileW(source.as_ptr(), target.as_ptr()) } == 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

fn publish(staged: &[PathBuf], destination: &Path) -> Result<Vec<PathBuf>, Box<dyn Error>> {
    use same_file::Handle;

    let mut published = Vec::new();
    let result = (|| -> io::Result<()> {
        for path in staged {
            let identity = Handle::from_path(path)?;
            let name = path.file_name().unwrap_or_default();
            let stem = path.file_stem().unwrap_or_default().to_string_lossy();
            let ext = path.extension().unwrap_or_default().to_string_lossy();
            for suffix in 1.. {
                let target = if suffix == 1 {
                    destination.join(name)
                } else {
                    destination.join(format!("{stem}_{suffix}.{ext}"))
                };
                match publish_file(path, &target) {
                    Ok(()) => {
                        published.push((target, identity));
                        break;
                    }
                    Err(error) if error.kind() == io::ErrorKind::AlreadyExists => continue,
                    Err(error) => return Err(error),
                }
            }
        }
        Ok(())
    })();
    if let Err(error) = result {
        let mut leftovers = Vec::new();
        for (path, identity) in published.into_iter().rev() {
            let removed = match Handle::from_path(&path) {
                Ok(current) if current == identity => fs::remove_file(&path),
                Ok(_) => continue,
                Err(error) => Err(error),
            };
            if removed.is_err_and(|error| error.kind() != io::ErrorKind::NotFound) {
                leftovers.push(path);
            }
        }
        return Err(
            format!("Не удалось опубликовать экспорт: {error}. Не удалены: {leftovers:?}").into(),
        );
    }
    Ok(published.into_iter().map(|(path, _)| path).collect())
}

pub fn export(
    encoder: &Encoder,
    reader: &Reader,
    items: &[BatchItem],
    options: &Options,
    font: Option<&Font>,
    mut progress: impl FnMut(usize),
    cancelled: impl Fn() -> bool,
    commit: impl FnOnce() -> bool,
) -> Result<Outcome, Box<dyn Error>> {
    options.label.pixel_size()?;
    let destination = if matches!(options.format, Format::Pdf) {
        options
            .path
            .parent()
            .filter(|path| !path.as_os_str().is_empty())
            .unwrap_or(Path::new("."))
    } else {
        &options.path
    };
    let temporary = tempfile::Builder::new()
        .prefix(".gs1-export-")
        .tempdir_in(destination)?;
    let mut pdf = if matches!(options.format, Format::Pdf) {
        let layout = Layout::new(options)?;
        let file = temporary
            .path()
            .join(options.path.file_name().ok_or("Укажите имя PDF.")?);
        Some((
            Pdf::new(&file, layout.page_width, layout.page_height)?,
            layout,
            file,
        ))
    } else {
        None
    };
    let mut outcome = Outcome {
        files: Vec::new(),
        succeeded: 0,
        errors: Vec::new(),
    };
    let mut staged = Vec::new();
    for (index, row) in verify_batch(items).into_iter().enumerate() {
        if cancelled() {
            return Err("Экспорт отменён.".into());
        }
        let label = (|| {
            if !row.validation.ok {
                return Err(row.validation.messages.join(" "));
            }
            let parts = row.validation.parts.as_ref().unwrap();
            let expected = parts.payload();
            let caption = if row.caption.is_empty() {
                parts.serial
            } else {
                row.caption
            };
            let mut label = compose(&encoder.matrix(&expected)?, options.label, caption, font)?;
            if matches!(options.format, Format::Zpl) {
                label.monochrome();
            }
            reader.verify(&label, &expected)?;
            Ok(label)
        })();
        match label {
            Ok(label) => {
                if let Some((file, layout, _)) = &mut pdf {
                    let slot = outcome.succeeded % layout.capacity();
                    if slot == 0 {
                        file.page()?;
                    }
                    file.image(&label, layout.rectangle(slot))?;
                } else {
                    let extension = if matches!(options.format, Format::Png) {
                        "png"
                    } else {
                        "zpl"
                    };
                    let path = temporary
                        .path()
                        .join(format!("{}.{extension}", row.filename));
                    if matches!(options.format, Format::Png) {
                        write_png(&path, &label, options.label.dpi)?;
                    } else {
                        fs::write(&path, label.zpl())?;
                    }
                    staged.push(path);
                }
                outcome.succeeded += 1;
            }
            Err(reason) => outcome.errors.push(RowError {
                row: row.row_no,
                reason,
            }),
        }
        progress(index + 1);
    }
    if let Some((file, _, path)) = pdf {
        if outcome.succeeded > 0 {
            file.finish()?;
            staged.push(path);
        }
    }
    if cancelled() || !commit() {
        return Err("Экспорт отменён.".into());
    }
    outcome.files = publish(&staged, destination)?;
    Ok(outcome)
}
