//! JSON Lines driver for comparing Rust against the released implementation.
use projectz_gs1::{normalize_code, read_code_list, validate_code, verify_batch};
use serde::Deserialize;
use serde_json::json;
use std::io::{self, BufRead, Write};

#[derive(Deserialize)]
struct Request {
    input: String,
    #[serde(default)]
    batch: bool,
    #[serde(default)]
    verify: bool,
    #[serde(default = "strict")]
    strict_gtin: bool,
}

fn strict() -> bool {
    true
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    #[cfg(feature = "native-export")]
    if std::env::args_os()
        .nth(1)
        .is_some_and(|argument| argument == "--export")
    {
        return export_request();
    }
    #[cfg(feature = "native-zint")]
    if let Some(path) = std::env::args_os().nth(1) {
        return raster(&path);
    }
    let mut output = io::BufWriter::new(io::stdout().lock());
    for line in io::stdin().lock().lines() {
        let request: Request = serde_json::from_str(&line?)?;
        let result = if request.batch {
            let items = read_code_list(&request.input);
            if request.verify {
                json!(verify_batch(&items))
            } else {
                json!(items)
            }
        } else {
            let code = normalize_code(&request.input);
            let validation = validate_code(&code, request.strict_gtin);
            let payload = validation.parts.as_ref().map(|parts| parts.payload());
            json!({"normalized": code, "validation": validation, "payload": payload})
        };
        serde_json::to_writer(&mut output, &result)?;
        writeln!(output)?;
    }
    output.flush()?;
    Ok(())
}

#[cfg(feature = "native-zint")]
fn raster(path: &std::ffi::OsStr) -> Result<(), Box<dyn std::error::Error>> {
    use std::{io::Read, path::Path};
    let mut input = String::new();
    io::stdin().read_to_string(&mut input)?;
    let code = normalize_code(&input);
    let result = validate_code(&code, true);
    if !result.ok {
        return Err(result.messages.join("\n").into());
    }
    // The test driver receives only the explicitly supplied project bridge.
    let encoder = unsafe { projectz_gs1::symbol::Encoder::load(Path::new(path)) }?;
    let payload = result.parts.unwrap().payload();
    io::stdout().write_all(&encoder.pgm(&payload)?)?;
    Ok(())
}

#[cfg(feature = "native-export")]
fn export_request() -> Result<(), Box<dyn std::error::Error>> {
    use projectz_gs1::{
        export::{export, Options},
        label::Reader,
        symbol::Encoder,
    };
    use std::{fs, io::Read, path::PathBuf};
    #[derive(Deserialize)]
    struct ExportRequest {
        input: String,
        encoder: PathBuf,
        reader: PathBuf,
        font: Option<PathBuf>,
        options: Options,
        #[serde(default)]
        cancel: bool,
    }
    let mut input = Vec::new();
    io::stdin().read_to_end(&mut input)?;
    let request: ExportRequest = serde_json::from_slice(&input)?;
    let encoder = unsafe { Encoder::load(&request.encoder) }?;
    let reader = unsafe { Reader::load(&request.reader) }?;
    let font = request
        .font
        .map(
            |path| -> Result<fontdue::Font, Box<dyn std::error::Error>> {
                let data = fs::read(path)?;
                Ok(fontdue::Font::from_bytes(
                    data,
                    fontdue::FontSettings::default(),
                )?)
            },
        )
        .transpose()?;
    let result = export(
        &encoder,
        &reader,
        &read_code_list(&request.input),
        &request.options,
        font.as_ref(),
        |_| {},
        || false,
        || !request.cancel,
    )?;
    serde_json::to_writer(io::stdout().lock(), &result)?;
    Ok(())
}
