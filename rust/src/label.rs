//! Compose lossless labels and verify the raster before handing it to a writer.
use crate::symbol::Matrix;
use fontdue::{
    layout::{CoordinateSystem, Layout, TextStyle},
    Font,
};
use libloading::{Library, Symbol};
use serde::Deserialize;
use std::path::Path;

#[derive(Clone, Copy, Deserialize)]
pub struct LabelOptions {
    pub width_mm: f64,
    pub height_mm: f64,
    pub dpi: u32,
    pub show_caption: bool,
}

impl LabelOptions {
    pub fn pixel_size(self) -> Result<(usize, usize), String> {
        let width = (self.width_mm / 25.4 * f64::from(self.dpi)).round_ties_even();
        let height = (self.height_mm / 25.4 * f64::from(self.dpi)).round_ties_even();
        if self.dpi == 0
            || !width.is_finite()
            || !height.is_finite()
            || self.width_mm <= 0.0
            || self.height_mm <= 0.0
        {
            return Err("Укажите положительный размер этикетки и DPI.".into());
        }
        let (width, height) = (width.max(1.0), height.max(1.0));
        if width.max(height) > 12_000.0 || width * height > 40_000_000.0 {
            return Err("Этикетка слишком велика. Уменьшите размер или DPI.".into());
        }
        Ok((width as usize, height as usize))
    }
}

pub struct Label {
    pub width: usize,
    pub height: usize,
    pub pixels: Vec<u8>,
}

type Verify = unsafe extern "C" fn(*const u8, i32, i32, *const u8, i32) -> i32;
pub struct Reader(Library);

impl Reader {
    /// # Safety
    /// Load only the trusted bridge implementing the project C ABI.
    pub unsafe fn load(path: &Path) -> Result<Self, String> {
        unsafe { Library::new(path) }
            .map(Self)
            .map_err(|error| error.to_string())
    }

    pub fn verify(&self, label: &Label, expected: &str) -> Result<(), String> {
        let w = i32::try_from(label.width).map_err(|e| e.to_string())?;
        let h = i32::try_from(label.height).map_err(|e| e.to_string())?;
        let length = i32::try_from(expected.len()).map_err(|e| e.to_string())?;
        if w <= 0 || h <= 0 || label.width.checked_mul(label.height) != Some(label.pixels.len()) {
            return Err("Недействительный размер растра.".into());
        }
        let result = unsafe {
            let verify: Symbol<Verify> = self.0.get(b"gs1_verify\0").map_err(|e| e.to_string())?;
            verify(label.pixels.as_ptr(), w, h, expected.as_ptr(), length)
        };
        match result {
            0 => Ok(()),
            1 => Err("Контрольное считывание DataMatrix не выполнено.".into()),
            2 => Err("Считанный символ не является GS1 DataMatrix (]d2).".into()),
            3 => Err("Считанные данные не совпадают с исходным кодом.".into()),
            _ => Err("Ошибка декодера ZXing-C++.".into()),
        }
    }
}

fn caption_layout(
    text: &str,
    font: &Font,
    limits: (usize, usize),
    dpi: u32,
) -> Result<(Layout, i32, i32, i32, i32), String> {
    // Bound layout work by the available pixels. A caption larger than the
    // entire label at the minimum font size cannot be printed in full.
    if text.chars().take(limits.0 * 4 + 1).count() > limits.0 * 4 {
        return Err("Подпись не помещается на этикетке.".into());
    }
    let mut layout = Layout::new(CoordinateSystem::PositiveYDown);
    for size in
        (8..=((2.5 / 25.4 * f64::from(dpi)).round() as usize).clamp(10, limits.1.max(10))).rev()
    {
        layout.clear();
        layout.append(&[font], &TextStyle::new(text, size as f32, 0));
        let mut bounds: Option<(i32, i32, i32, i32)> = None;
        for glyph in layout
            .glyphs()
            .iter()
            .filter(|glyph| glyph.width != 0 && glyph.height != 0)
        {
            let x = glyph.x as i32;
            let y = glyph.y as i32;
            let right = x + glyph.width as i32;
            let bottom = y + glyph.height as i32;
            bounds = Some(match bounds {
                None => (x, y, right, bottom),
                Some((left, top, r, b)) => (left.min(x), top.min(y), r.max(right), b.max(bottom)),
            });
        }
        let (left, top, right, bottom) = bounds.unwrap_or((0, 0, 0, 0));
        if (right - left) as usize <= limits.0 && (bottom - top) as usize <= limits.1 {
            return Ok((layout, left, top, right, bottom));
        }
    }
    Err("Подпись не помещается на этикетке.".into())
}

pub fn compose(
    matrix: &Matrix,
    options: LabelOptions,
    caption: &str,
    font: Option<&Font>,
) -> Result<Label, String> {
    let (width, height) = options.pixel_size()?;
    let to_pixel = |mm: f64| (mm / 25.4 * f64::from(options.dpi)).round_ties_even() as usize;
    let margin = to_pixel(1.5).max(6);
    let gap = to_pixel(0.6).max(2);
    let available_width = width.saturating_sub(2 * margin);
    let available_height = height.saturating_sub(2 * margin);
    let side = matrix.side + 4; // Two white modules on every side.
    if available_width < side || available_height < side {
        return Err("Размер этикетки слишком мал для DataMatrix.".into());
    }
    let text = if options.show_caption && !caption.is_empty() {
        let font = font.ok_or("Для печати подписи нужен доступный шрифт.")?;
        let height_limit = available_height.saturating_sub(side + gap);
        Some((
            font,
            caption_layout(caption, font, (available_width, height_limit), options.dpi)?,
        ))
    } else {
        None
    };
    let text_height = text.as_ref().map_or(0, |(_, (_, _, top, _, bottom))| {
        (bottom - top) as usize + gap
    });
    let pixel_scale =
        (available_width / side).min(available_height.saturating_sub(text_height) / side);
    if pixel_scale == 0 {
        return Err("Размер этикетки слишком мал для DataMatrix и подписи.".into());
    }
    let pixel_scale = if pixel_scale >= 4 {
        pixel_scale / 4 * 4
    } else {
        pixel_scale
    };
    let symbol_px = side * pixel_scale;
    let first_x = (width - symbol_px) / 2 + 2 * pixel_scale;
    let first_y = (height - symbol_px - text_height) / 2 + 2 * pixel_scale;
    let mut pixels = vec![255; width * height];
    for y in 0..matrix.side * pixel_scale {
        let output = (first_y + y) * width + first_x;
        let source = (y / pixel_scale) * matrix.side;
        for (module, pixel) in pixels[output..output + matrix.side * pixel_scale]
            .chunks_exact_mut(pixel_scale)
            .zip(&matrix.pixels[source..source + matrix.side])
        {
            module.fill(*pixel);
        }
    }
    if let Some((font, (layout, left, top, right, _))) = text {
        let x_offset = (width - (right - left) as usize) as i32 / 2 - left;
        let y_offset = ((height - symbol_px - text_height) / 2 + symbol_px + gap) as i32 - top;
        for glyph in layout.glyphs() {
            let (_, bitmap) = font.rasterize_config(glyph.key);
            if glyph.width == 0 {
                continue;
            }
            let x = (glyph.x as i32 + x_offset) as usize;
            let y = (glyph.y as i32 + y_offset) as usize;
            for (row, coverage) in bitmap.chunks_exact(glyph.width).enumerate() {
                let offset = (y + row) * width + x;
                for (pixel, gray) in pixels[offset..offset + glyph.width]
                    .iter_mut()
                    .zip(coverage)
                {
                    *pixel = (*pixel).min(255 - *gray);
                }
            }
        }
    }
    Ok(Label {
        width,
        height,
        pixels,
    })
}

impl Label {
    pub fn monochrome(&mut self) {
        for pixel in &mut self.pixels {
            *pixel = if *pixel < 128 { 0 } else { 255 };
        }
    }

    pub fn zpl(&self) -> String {
        use std::fmt::Write;
        let row_bytes = self.width.div_ceil(8);
        let total_bytes = row_bytes * self.height;
        let mut output = format!(
            "^XA\n^PW{}\n^LL{}\n^FO0,0\n^GFA,{total_bytes},{total_bytes},{row_bytes},",
            self.width, self.height
        );
        for row in self.pixels.chunks_exact(self.width) {
            for block in row.chunks(8) {
                let byte = block.iter().enumerate().fold(0u8, |value, (bit, pixel)| {
                    value | (u8::from(*pixel == 0) << (7 - bit))
                });
                write!(&mut output, "{byte:02X}").unwrap();
            }
        }
        output.push_str("\n^FS\n^XZ\n");
        output
    }
}
