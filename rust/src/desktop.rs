//! C ABI used by the desktop Qt adapter. Both native bridges live for the process.
use crate::{
    export::{export, Layout, Options},
    label::{compose, LabelOptions, Reader},
    normalize_code, read_code_list,
    symbol::Encoder,
    validate_code, verify_batch, BatchItem,
};
use base64::{engine::general_purpose::STANDARD, Engine};
use fontdue::{Font, FontSettings};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    error::Error,
    ffi::{c_char, CStr, CString},
    fs,
    panic::catch_unwind,
    path::PathBuf,
    sync::OnceLock,
};

const FONT: &[u8] = include_bytes!("../../native/LiberationSans-Regular.ttf");

struct Backend {
    encoder: Encoder,
    reader: Reader,
    font: Font,
}

static BACKEND: OnceLock<Backend> = OnceLock::new();

#[derive(Deserialize)]
#[serde(tag = "operation", rename_all = "snake_case")]
enum Request {
    Init {
        encoder: PathBuf,
        reader: PathBuf,
    },
    List {
        text: String,
    },
    Verify {
        items: Vec<BatchItem>,
    },
    Preview {
        item: BatchItem,
        options: LabelOptions,
    },
    Layout {
        options: Options,
    },
    Export {
        items: Vec<BatchItem>,
        options: Options,
    },
}

// 0 reports progress, 1 polls cancellation, 2 requests permission to publish.
type Callback = extern "C" fn(u32, usize) -> i32;

fn backend() -> Result<&'static Backend, &'static str> {
    BACKEND.get().ok_or("Ядро GS1 не инициализировано.")
}

fn execute(request: Request, callback: Option<Callback>) -> Result<Value, Box<dyn Error>> {
    match request {
        Request::Init { encoder, reader } => {
            if BACKEND.get().is_none() {
                let encoder = unsafe { Encoder::load(&fs::canonicalize(encoder)?) }?;
                let reader = unsafe { Reader::load(&fs::canonicalize(reader)?) }?;
                let font = Font::from_bytes(FONT, FontSettings::default())?;
                let _ = BACKEND.set(Backend {
                    encoder,
                    reader,
                    font,
                });
            }
            Ok(json!({"version": env!("CARGO_PKG_VERSION")}))
        }
        Request::List { text } => Ok(json!(read_code_list(&text))),
        Request::Verify { mut items } => {
            for item in &mut items {
                item.source_code = normalize_code(&item.source_code);
            }
            let reports = verify_batch(&items);
            Ok(json!(items
                .iter()
                .zip(reports)
                .map(|(item, report)| json!({
                    "source_code": item.source_code,
                    "report": report,
                }))
                .collect::<Vec<_>>()))
        }
        Request::Preview { item, options } => {
            let engine = backend()?;
            let validation = validate_code(&item.source_code, true);
            if !validation.ok {
                return Err(validation.messages.join("\n").into());
            }
            let parts = validation.parts.unwrap();
            let payload = parts.payload();
            let caption = if item.caption.trim().is_empty() {
                parts.serial
            } else {
                &item.caption
            };
            let label = compose(
                &engine.encoder.matrix(&payload)?,
                options,
                caption,
                Some(&engine.font),
            )?;
            engine.reader.verify(&label, &payload)?;
            Ok(json!({
                "width": label.width, "height": label.height,
                "pixels": STANDARD.encode(label.pixels), "payload": payload, "aim": "]d2"
            }))
        }
        Request::Layout { options } => {
            let layout = Layout::new(&options)?;
            let (columns, rows, origin, gap) = layout.preview();
            let [_, _, width, height] = layout.rectangle(0);
            Ok(json!({
                "page": [layout.page_width, layout.page_height], "label": [width, height],
                "columns": columns, "rows": rows, "origin": origin, "gap": gap
            }))
        }
        Request::Export { items, options } => {
            let engine = backend()?;
            let outcome = export(
                &engine.encoder,
                &engine.reader,
                &items,
                &options,
                Some(&engine.font),
                |done| {
                    if let Some(update) = callback {
                        update(0, done);
                    }
                },
                || callback.is_some_and(|test| test(1, 0) != 0),
                || callback.is_none_or(|commit| commit(2, 0) != 0),
            )?;
            Ok(serde_json::to_value(outcome)?)
        }
    }
}

/// Requests are UTF-8 JSON and must point to a valid terminated string.
/// The caller releases the returned string using gs1_desktop_free.
#[no_mangle]
pub unsafe extern "C" fn gs1_desktop_call(
    request: *const c_char,
    callback: Option<Callback>,
) -> *mut c_char {
    let result = catch_unwind(|| {
        let request = unsafe { CStr::from_ptr(request) };
        let result = serde_json::from_slice(request.to_bytes())
            .map_err(Into::into)
            .and_then(|request| execute(request, callback));
        match result {
            Ok(value) => json!({"ok": value}),
            Err(error) => json!({"error": error.to_string()}),
        }
        .to_string()
    });
    CString::new(result.unwrap_or_else(|_| r#"{"error":"Внутренняя ошибка ядра GS1."}"#.into()))
        .expect("JSON escapes embedded NUL bytes")
        .into_raw()
}

/// Release a response pointer returned by gs1_desktop_call exactly once.
#[no_mangle]
pub unsafe extern "C" fn gs1_desktop_free(response: *mut c_char) {
    if !response.is_null() {
        drop(unsafe { CString::from_raw(response) });
    }
}
