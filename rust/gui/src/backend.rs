use encoding_rs::WINDOWS_1251;
use fontdue::{Font, FontSettings};
use projectz_gs1::{
    export::{self, Options, Outcome},
    label::{compose, Label, LabelOptions, Reader},
    normalize_code, read_code_list,
    symbol::Encoder,
    validate_code, verify_batch, BatchItem,
};
use std::{fs, path::Path};

pub struct Backend {
    encoder: Encoder,
    reader: Reader,
    font: Font,
    #[cfg(windows)]
    _libraries: tempfile::TempDir,
}

impl Backend {
    pub fn load() -> Result<Self, String> {
        #[cfg(windows)]
        let (encoder_path, reader_path, libraries) = {
            let libraries = tempfile::tempdir().map_err(|error| error.to_string())?;
            let encoder = libraries.path().join("projectz_zint.dll");
            let reader = libraries.path().join("projectz_zxing.dll");
            fs::write(
                &encoder,
                include_bytes!("../../../native/projectz_zint.dll"),
            )
            .and_then(|_| {
                fs::write(
                    &reader,
                    include_bytes!("../../../native/projectz_zxing.dll"),
                )
            })
            .map_err(|error| error.to_string())?;
            (encoder, reader, libraries)
        };
        #[cfg(not(windows))]
        let (encoder_path, reader_path) = (
            std::env::var_os("PROJECTZ_ZINT_LIBRARY")
                .map(Into::into)
                .unwrap_or_else(|| {
                    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../native/libprojectz_zint.so")
                }),
            std::env::var_os("PROJECTZ_ZXING_LIBRARY")
                .map(Into::into)
                .ok_or("Укажите путь к libprojectz_zxing.so в PROJECTZ_ZXING_LIBRARY.")?,
        );
        Ok(Self {
            // The Windows DLLs originate from this build. Linux paths are for development.
            encoder: unsafe { Encoder::load(&encoder_path) }.map_err(|error| error.to_string())?,
            reader: unsafe { Reader::load(&reader_path) }?,
            font: Font::from_bytes(
                include_bytes!("../../../native/LiberationSans-Regular.ttf").as_slice(),
                FontSettings::default(),
            )?,
            #[cfg(windows)]
            _libraries: libraries,
        })
    }

    pub fn preview(
        &self,
        code: &str,
        caption: &str,
        options: LabelOptions,
    ) -> Result<(Label, String), String> {
        options.pixel_size()?;
        let validation = validate_code(code, true);
        let parts = validation
            .parts
            .filter(|_| validation.ok)
            .ok_or_else(|| validation.messages.join("\n"))?;
        let payload = parts.payload();
        let caption = if caption.trim().is_empty() {
            parts.serial
        } else {
            caption
        };
        let label = compose(
            &self.encoder.matrix(&payload)?,
            options,
            caption,
            Some(&self.font),
        )?;
        self.reader.verify(&label, &payload)?;
        Ok((label, payload))
    }

    pub fn export(
        &self,
        items: &[BatchItem],
        options: &Options,
        progress: impl FnMut(usize),
        cancelled: impl Fn() -> bool,
        commit: impl FnOnce() -> bool,
    ) -> Result<Outcome, String> {
        export::export(
            &self.encoder,
            &self.reader,
            items,
            options,
            Some(&self.font),
            progress,
            cancelled,
            commit,
        )
        .map_err(|error| error.to_string())
    }
}

pub fn import(path: &Path) -> Result<Vec<BatchItem>, String> {
    let bytes = fs::read(path).map_err(|error| error.to_string())?;
    let text = if let Some((encoding, bom_len)) = encoding_rs::Encoding::for_bom(&bytes) {
        encoding
            .decode_without_bom_handling_and_without_replacement(&bytes[bom_len..])
            .ok_or("Недопустимая кодировка файла.")?
    } else if let Ok(text) = std::str::from_utf8(&bytes) {
        text.into()
    } else {
        WINDOWS_1251.decode_without_bom_handling(&bytes).0
    };

    if !path
        .extension()
        .is_some_and(|ext| ext.eq_ignore_ascii_case("csv"))
    {
        return Ok(read_code_list(&text));
    }

    // Compare actual CSV records so quoted commas, tabs and multiline fields
    // do not affect delimiter detection.
    let reader = |delimiter| {
        csv::ReaderBuilder::new()
            .delimiter(delimiter)
            .has_headers(false)
            .flexible(true)
            .from_reader(text.as_bytes())
    };
    let delimiter = [b'\t', b';', b',']
        .into_iter()
        .max_by_key(|&delimiter| {
            let widths: Vec<_> = reader(delimiter)
                .records()
                .take(12)
                .filter_map(Result::ok)
                .map(|record| record.len())
                .collect();
            let consistent = widths
                .first()
                .filter(|&&width| width > 1)
                .is_some_and(|width| widths.iter().all(|other| other == width));
            (
                consistent,
                widths.iter().filter(|&&width| width == 2).count(),
            )
        })
        .unwrap_or(b',');
    let mut items = Vec::new();
    for row in reader(delimiter).records() {
        let row = row.map_err(|error| error.to_string())?;
        if row.iter().all(|field| field.trim().is_empty()) {
            continue;
        }
        let code = row.get(0).unwrap_or_default().trim_matches([' ', '\t']);
        if items.is_empty()
            && matches!(
                code.to_lowercase().as_str(),
                "код" | "код маркировки" | "code" | "datamatrix"
            )
        {
            continue;
        }
        items.push(BatchItem {
            row_no: row
                .position()
                .map_or(1, |position| position.line() as usize),
            source_code: normalize_code(code),
            caption: row.get(1).unwrap_or_default().trim().to_owned(),
        });
    }
    Ok(items)
}

pub struct Report {
    pub gtin: String,
    pub serial: String,
    pub detail: String,
    pub ready: bool,
    pub duplicate: bool,
    pub search: String,
}

impl Report {
    pub fn status(&self) -> &'static str {
        if self.duplicate {
            "Дубликат"
        } else if self.ready {
            "Готов"
        } else {
            "Ошибка"
        }
    }
}

pub fn reports(items: &[BatchItem]) -> Vec<Report> {
    verify_batch(items)
        .into_iter()
        .zip(items)
        .map(|(row, item)| {
            let (gtin, serial) = row
                .validation
                .parts
                .map_or(("", ""), |parts| (parts.gtin, parts.serial));
            let mut report = Report {
                gtin: gtin.to_owned(),
                serial: serial.to_owned(),
                detail: row.validation.messages.join("\n"),
                ready: row.validation.ok,
                duplicate: row.duplicate,
                search: String::new(),
            };
            report.search = format!(
                "{}\n{gtin}\n{serial}\n{}\n{}\n{}",
                item.row_no,
                item.caption,
                report.status(),
                item.source_code
            )
            .to_lowercase();
            report
        })
        .collect()
}

pub fn copy_items(items: &[BatchItem]) -> Vec<BatchItem> {
    items
        .iter()
        .map(|item| BatchItem {
            row_no: item.row_no,
            source_code: item.source_code.clone(),
            caption: item.caption.clone(),
        })
        .collect()
}
