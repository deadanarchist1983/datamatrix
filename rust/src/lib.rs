//! GS1 input compatibility with PROJECTZ GS1 DataMatrix 5.2.0.
use base64::{engine::general_purpose::STANDARD, Engine};
use regex::{Captures, Regex};
use serde::{Deserialize, Serialize};
use std::sync::LazyLock;

#[cfg(feature = "native-zint")]
pub mod symbol;

// The published Windows build uses Python 3.11 (Unicode 14).
// Keep its decimal digit ranges even when the regex crate updates Unicode.
const REFERENCE_DIGITS: &str = r"[\x{30}-\x{39}\x{660}-\x{669}\x{6F0}-\x{6F9}\x{7C0}-\x{7C9}\x{966}-\x{96F}\x{9E6}-\x{9EF}\x{A66}-\x{A6F}\x{AE6}-\x{AEF}\x{B66}-\x{B6F}\x{BE6}-\x{BEF}\x{C66}-\x{C6F}\x{CE6}-\x{CEF}\x{D66}-\x{D6F}\x{DE6}-\x{DEF}\x{E50}-\x{E59}\x{ED0}-\x{ED9}\x{F20}-\x{F29}\x{1040}-\x{1049}\x{1090}-\x{1099}\x{17E0}-\x{17E9}\x{1810}-\x{1819}\x{1946}-\x{194F}\x{19D0}-\x{19D9}\x{1A80}-\x{1A89}\x{1A90}-\x{1A99}\x{1B50}-\x{1B59}\x{1BB0}-\x{1BB9}\x{1C40}-\x{1C49}\x{1C50}-\x{1C59}\x{A620}-\x{A629}\x{A8D0}-\x{A8D9}\x{A900}-\x{A909}\x{A9D0}-\x{A9D9}\x{A9F0}-\x{A9F9}\x{AA50}-\x{AA59}\x{ABF0}-\x{ABF9}\x{FF10}-\x{FF19}\x{104A0}-\x{104A9}\x{10D30}-\x{10D39}\x{11066}-\x{1106F}\x{110F0}-\x{110F9}\x{11136}-\x{1113F}\x{111D0}-\x{111D9}\x{112F0}-\x{112F9}\x{11450}-\x{11459}\x{114D0}-\x{114D9}\x{11650}-\x{11659}\x{116C0}-\x{116C9}\x{11730}-\x{11739}\x{118E0}-\x{118E9}\x{11950}-\x{11959}\x{11C50}-\x{11C59}\x{11D50}-\x{11D59}\x{11DA0}-\x{11DA9}\x{16A60}-\x{16A69}\x{16AC0}-\x{16AC9}\x{16B50}-\x{16B59}\x{1D7CE}-\x{1D7FF}\x{1E140}-\x{1E149}\x{1E2F0}-\x{1E2F9}\x{1E950}-\x{1E959}\x{1FBF0}-\x{1FBF9}]";

pub const GS: char = '\x1d';

macro_rules! pattern {
    ($name:ident, $value:literal) => {
        static $name: LazyLock<Regex> =
            LazyLock::new(|| Regex::new(&$value.replace(r"\d", REFERENCE_DIGITS)).unwrap());
    };
}

pattern!(
    BRACKETS,
    r"(?s)\A\[01\](\d{14})\[21\](.*?)\[91\](.{4})\[92\](.+)\z"
);
pattern!(
    RAW,
    r"\A01([0-9]{14})21([\x20-\x7e]*)\x1d91([\x20-\x7e]{4})\x1d92([\x20-\x7e]+)\z"
);
pattern!(SCANNER, r"\A[^\x00-\x7f]01[0-9]{14}21");
pattern!(FNC1, r"(?i)\A(?:\{FNC1\}|<FNC1>)");
pattern!(
    MARKERS,
    r"(?si)\A01(\d{14})21(.*?)(?:\{GS\}|<GS>|\x1d)91(.{4})(?:\{GS\}|<GS>|\x1d)92(.+)\z"
);
pattern!(
    SPACED,
    r"(?s)\A01(\d{14})21(.+?)[\s\x1c-\x1f]+91(.{4})[\s\x1c-\x1f]+92(.+)\z"
);
pattern!(COMPACT, r"(?s)\A01(\d{14})21(.+?)91(.{4})92(.+)\z");
pattern!(BASE64, r"\A[A-Za-z0-9+/]+={0,2}\z");
pattern!(DECIMAL, r"\A\d\z");

#[derive(Debug, PartialEq, Eq, Serialize)]
pub struct CodeParts<'a> {
    pub gtin: &'a str,
    pub serial: &'a str,
    pub key91: &'a str,
    pub crypto92: &'a str,
}

impl<'a> CodeParts<'a> {
    fn from_captures(matches: Captures<'a>) -> Self {
        let [gtin, serial, key91, crypto92] = matches.extract().1;
        Self {
            gtin,
            serial,
            key91,
            crypto92,
        }
    }

    fn bracketed(&self) -> String {
        format!(
            "[01]{}[21]{}[91]{}[92]{}",
            self.gtin, self.serial, self.key91, self.crypto92
        )
    }

    pub fn payload(&self) -> String {
        format!(
            "01{}21{}{GS}91{}{GS}92{}",
            self.gtin, self.serial, self.key91, self.crypto92
        )
    }
}

pub fn parse_code(code: &str) -> Option<CodeParts<'_>> {
    BRACKETS.captures(code).map(CodeParts::from_captures)
}

fn normalize_raw(raw: &str) -> Option<String> {
    let normalized = CodeParts::from_captures(RAW.captures(raw)?).bracketed();
    (parse_code(&normalized)?.payload() == raw).then_some(normalized)
}

fn python_whitespace(ch: char) -> bool {
    ch.is_whitespace() || ('\x1c'..='\x1f').contains(&ch)
}

fn normalize_direct(input: &str) -> String {
    let mut input = input.strip_prefix("]d2").unwrap_or(input);
    if SCANNER.is_match(input) {
        input = &input[input.chars().next().unwrap().len_utf8()..];
    }
    if let Some(raw) = normalize_raw(input) {
        return raw;
    }
    if BRACKETS.is_match(input) {
        return input.to_owned();
    }
    let mut input = input
        .replace("(01)", "[01]")
        .replace("(21)", "[21]")
        .replace("(91)", "[91]")
        .replace("(92)", "[92]");
    if BRACKETS.is_match(&input) {
        return input;
    }
    if let Some(found) = FNC1.find(&input) {
        input.drain(..found.end());
    }
    if let Some(matches) = MARKERS.captures(&input) {
        return CodeParts::from_captures(matches).bracketed();
    }
    if let Some(matches) = SPACED.captures(&input) {
        let mut parts = CodeParts::from_captures(matches);
        parts.serial = parts.serial.trim_end_matches(python_whitespace);
        parts.crypto92 = parts.crypto92.trim_matches(python_whitespace);
        return parts.bracketed();
    }
    if !input.contains(GS) {
        if let Some(matches) = COMPACT.captures(&input) {
            return CodeParts::from_captures(matches).bracketed();
        }
    }
    let bracketed = input
        .replace("{GS}", "")
        .replace("<GS>", "")
        .replace(GS, "");
    if BRACKETS.is_match(&bracketed) {
        bracketed
    } else {
        input
    }
}

pub fn normalize_code(input: &str) -> String {
    let without_lines = input.replace(['\r', '\n'], "");
    let value = without_lines.trim_matches([' ', '\t']);
    let direct = normalize_direct(value);
    if parse_code(&direct).is_some() || !BASE64.is_match(value) {
        return direct;
    }
    let Ok(bytes) = STANDARD.decode(value) else {
        return direct;
    };
    if !bytes.is_ascii() || STANDARD.encode(&bytes) != value {
        return direct;
    }
    normalize_raw(std::str::from_utf8(&bytes).unwrap()).unwrap_or(direct)
}

#[derive(Debug, PartialEq, Eq, Serialize)]
pub struct Validation<'a> {
    pub ok: bool,
    pub messages: Vec<String>,
    pub parts: Option<CodeParts<'a>>,
}

fn printable(value: &str) -> bool {
    value.bytes().all(|byte| (32..=126).contains(&byte))
}

fn loose_base64(value: &str) -> Option<&'static str> {
    if value.is_empty() {
        return Some("Поле AI 92 не может быть пустым.");
    }
    if !value
        .bytes()
        .all(|b| b.is_ascii_alphanumeric() || b"+/=_-".contains(&b))
    {
        return Some("AI 92 содержит символы вне Base64/Base64URL.");
    }

    // Follow the reference's permissive binascii decoder, including its
    // early termination after sufficient padding and acceptance of URL-safe characters.
    let mut quartet = 0;
    let mut padding = 0;
    for byte in value
        .bytes()
        .chain(std::iter::repeat(b'=').take((4 - value.len() % 4) % 4))
    {
        if byte == b'=' {
            if quartet >= 2 {
                padding += 1;
                if quartet + padding == 4 {
                    return None;
                }
            }
        } else {
            quartet = (quartet + 1) % 4;
            padding = 0;
        }
    }
    (quartet != 0).then_some("AI 92 не удалось интерпретировать как Base64.")
}

fn decimal_digit(ch: char) -> u32 {
    if let Some(digit) = ch.to_digit(10) {
        return digit;
    }
    // Unicode Nd ranges are sequences of ten digits, sometimes consecutive.
    let mut start = u32::from(ch);
    let mut encoded = [0; 4];
    while let Some(previous) = char::from_u32(start - 1) {
        if !DECIMAL.is_match(previous.encode_utf8(&mut encoded)) {
            break;
        }
        start -= 1;
    }
    (u32::from(ch) - start) % 10
}

pub fn validate_code(code: &str, strict_gtin: bool) -> Validation<'_> {
    let Some(parts) = parse_code(code) else {
        return Validation {
            ok: false,
            messages: vec![concat!(
                "Ожидаемый формат: [01]14 цифр GTIN[21]серийный номер[91]4 символа[92]криптохвост ",
                "или полный код в Base64 с двумя ASCII GS (29)."
            )
            .into()],
            parts: None,
        };
    };
    let mut messages = Vec::new();
    match parts.serial.chars().count() {
        0 => messages.push("AI 21 не может быть пустым.".into()),
        length if length > 20 => messages.push(format!("AI 21 длиннее 20 символов: {length}.")),
        _ if !printable(parts.serial) => {
            messages.push("AI 21 содержит управляющие или не-ASCII символы.".into())
        }
        _ => (),
    }
    if !printable(parts.key91) {
        messages.push("AI 91 содержит недопустимые символы.".into());
    }
    if let Some(message) = loose_base64(parts.crypto92) {
        messages.push(message.into());
    }
    if strict_gtin {
        let mut digits = parts.gtin.chars().rev().map(decimal_digit);
        let actual = digits.next().unwrap();
        let total: u32 = digits
            .enumerate()
            .map(|(i, n)| n * if i % 2 == 0 { 3 } else { 1 })
            .sum();
        let expected = (10 - total % 10) % 10;
        if actual != expected {
            messages.push(format!(
                "Неверная контрольная цифра GTIN: указана {actual}, ожидается {expected}."
            ));
        }
    }
    if ![parts.serial, parts.key91, parts.crypto92]
        .into_iter()
        .all(printable)
    {
        messages.push("В переменных полях есть управляющие или не-ASCII символы.".into());
    }
    let ok = messages.is_empty();
    if ok {
        messages.push("Структура и поля корректны.".into());
    }
    Validation {
        ok,
        messages,
        parts: Some(parts),
    }
}

#[derive(Debug, PartialEq, Eq, Deserialize, Serialize)]
pub struct BatchItem {
    pub row_no: usize,
    pub source_code: String,
    pub caption: String,
}

pub fn read_code_list(text: &str) -> Vec<BatchItem> {
    let text = text.replace("\r\n", "\n").replace('\r', "\n");
    let lines: Vec<_> = text.split('\n').collect();
    let mut items = Vec::new();
    let mut index = 0;
    while index < lines.len() {
        let row_no = index + 1;
        let (source, mut caption) = lines[index].split_once('\t').unwrap_or((lines[index], ""));
        index += 1;
        let source = source.trim_matches(' ');
        if source.is_empty() && caption.trim_matches(python_whitespace).is_empty() {
            continue;
        }
        let mut code = normalize_code(source);
        if source.starts_with("MDE") && code == source && caption.is_empty() {
            let mut combined = source.to_owned();
            for (next, line) in lines.iter().enumerate().skip(index) {
                let pair = line.split_once('\t');
                let (fragment, next_caption) = pair.unwrap_or((line, ""));
                let fragment = fragment.trim_matches(' ');
                if !BASE64.is_match(fragment) || normalize_code(fragment) != fragment {
                    break;
                }
                combined.push_str(fragment);
                let candidate = normalize_code(&combined);
                if candidate != combined && validate_code(&candidate, false).ok {
                    code = candidate;
                    caption = next_caption;
                    index = next + 1;
                }
                if pair.is_some() || fragment.ends_with('=') {
                    break;
                }
            }
        }
        items.push(BatchItem {
            row_no,
            source_code: code,
            caption: caption.trim_matches(python_whitespace).to_owned(),
        });
    }
    items
}

#[derive(Debug, PartialEq, Eq, Serialize)]
pub struct VerifiedRow<'a> {
    pub row_no: usize,
    pub caption: &'a str,
    pub filename: String,
    pub duplicate: bool,
    pub validation: Validation<'a>,
}

pub fn verify_batch(items: &[BatchItem]) -> Vec<VerifiedRow<'_>> {
    use std::collections::{HashMap, HashSet};

    let mut names = HashSet::<String>::new();
    let mut suffixes = HashMap::<String, usize>::new();
    let mut payloads = HashSet::new();
    let mut rows = Vec::with_capacity(items.len());

    for item in items {
        let validation = validate_code(&item.source_code, true);
        let mut row = VerifiedRow {
            row_no: item.row_no,
            caption: &item.caption,
            filename: String::new(),
            duplicate: false,
            validation,
        };
        if let Some(parts) = row.validation.parts.as_ref().filter(|_| row.validation.ok) {
            row.duplicate = !payloads.insert(parts.payload());
            if row.caption.trim_matches(python_whitespace).is_empty() {
                row.caption = parts.serial;
            }
            let name = format!("{}_{}", parts.gtin, parts.serial);
            let cleaned: String = name
                .chars()
                .map(|ch| {
                    if ch <= '\u{1f}' || "<>:\"/\\|?*".contains(ch) {
                        '_'
                    } else {
                        ch
                    }
                })
                .collect();
            let base: String = cleaned
                .trim_matches([' ', '.', '_'])
                .chars()
                .take(120)
                .collect();
            let key = base.to_ascii_lowercase();
            if names.insert(key.clone()) {
                row.filename = base;
            } else {
                let suffix = suffixes.entry(key.clone()).or_insert(2);
                loop {
                    let current = *suffix;
                    *suffix += 1;
                    if names.insert(format!("{key}_{current}")) {
                        row.filename = format!("{base}_{current}");
                        break;
                    }
                }
            }
        }
        rows.push(row);
    }
    rows
}

#[cfg(feature = "native-export")]
pub mod export;
#[cfg(feature = "native-export")]
pub mod label;
#[cfg(feature = "native-export")]
mod pdf;

#[cfg(feature = "native-export")]
mod desktop;
