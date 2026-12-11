//! Native bridge to the same Zint backend as the 5.2.0 release.
use libloading::{Library, Symbol};
use std::{
    ffi::{c_char, CStr},
    path::Path,
};

const MAX_SIDE: usize = 144;
const MODULE: usize = 4;
const BORDER: usize = 8;

type Encode = unsafe extern "C" fn(*const u8, i32, *mut u8, i32, *mut c_char, i32) -> i32;

pub struct Encoder(Library);

impl Encoder {
    /// Load the trusted project-specific Zint bridge.
    ///
    /// # Safety
    /// The library must implement the ABI in native/zint_bridge.c.
    pub unsafe fn load(path: &Path) -> Result<Self, libloading::Error> {
        unsafe { Library::new(path) }.map(Self)
    }

    /// Generate the same grayscale raster as 5.2.0 at its default module scale.
    pub fn pgm(&self, payload: &str) -> Result<Vec<u8>, String> {
        let matrix = self.matrix(payload)?;
        let side = matrix.side;
        let pixels = matrix.pixels;
        let width = side * MODULE + 2 * BORDER;
        let mut image = format!("P5\n{width} {width}\n255\n").into_bytes();
        let start = image.len();
        image.resize(start + width * width, 255);
        let area = &mut image[start..];
        for (y, row) in area
            .chunks_exact_mut(width)
            .skip(BORDER)
            .take(side * MODULE)
            .enumerate()
        {
            let modules = &pixels[(y / MODULE) * side..][..side];
            for (cell, &pixel) in row[BORDER..BORDER + side * MODULE]
                .chunks_exact_mut(MODULE)
                .zip(modules)
            {
                cell.fill(pixel);
            }
        }
        Ok(image)
    }

    pub fn matrix(&self, payload: &str) -> Result<Matrix, String> {
        if !payload.is_ascii() {
            return Err("Данные для Zint должны быть в ASCII.".into());
        }
        let length =
            i32::try_from(payload.len()).map_err(|_| "Данные превышают допустимый размер.")?;
        let mut pixels = [0_u8; MAX_SIDE * MAX_SIDE];
        let mut error = [0 as c_char; 200];
        // The bridge receives the exact buffer lengths and returns a bounded side.
        let result = unsafe {
            let encode: Symbol<Encode> = self.0.get(b"gs1_encode\0").map_err(|e| e.to_string())?;
            encode(
                payload.as_ptr(),
                length,
                pixels.as_mut_ptr(),
                pixels.len() as i32,
                error.as_mut_ptr(),
                error.len() as i32,
            )
        };
        let Ok(side @ 1..=MAX_SIDE) = usize::try_from(result) else {
            return Err(unsafe { CStr::from_ptr(error.as_ptr()) }
                .to_string_lossy()
                .into_owned());
        };
        Ok(Matrix {
            side,
            pixels: pixels[..side * side].to_vec(),
        })
    }
}

pub struct Matrix {
    pub(crate) side: usize,
    pub(crate) pixels: Vec<u8>,
}
