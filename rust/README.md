# PROJECTZ GS1 DataMatrix 6.0 — Rust core

Development milestone for parity with Windows release 5.2.0. The crate covers
normalization, validation, clipboard lists, label composition and PNG/PDF/ZPL
export. It uses the existing Zint bridge to generate symbols and a ZXing-C++
bridge to verify both the GS1 symbology identifier and all payload bytes. The CLI
is a test harness. The Windows 6.0 desktop uses the Rust library through a C ABI
from the existing Qt frontend. See `CONTRIBUTING.md` for the desktop build.

## Build

From the repository root:

```sh
cargo build --locked --manifest-path rust/Cargo.toml --features native-zint
```

The optional feature loads the existing project bridge through its C ABI. The
bridge is built from `native/zint_bridge.c` and the Zint source pinned in
`CONTRIBUTING.md`. Linux uses `native/libprojectz_zint.so`. Windows uses
`native/projectz_zint.dll`.

## Compare with 5.2.0

Run with a Python 3.11 environment containing the reference application's
dependencies:

```sh
python rust/tests/compare_reference.py rust/target/debug/projectz-gs1 \
  --zint native/libprojectz_zint.so
```

For a comparison on a newer Python, record expected parser results with Python
3.11 using `--record reference.json` and pass `--baseline reference.json` to
the same command. Python versions differ on some irregularly padded AI 92
values. The Rust port follows Python 3.11, used by the released Windows EXE.
The raster check uses the reference Zint and independently reads the result
with ZXing-C++.


## Build and check export

Use CMake with ZXing-C++ v3.2.2 sources and a C++20 toolchain. Configure only
the reader bridge and build it for the same target as the Rust executable:

```sh
cmake -S native/reader -B /tmp/projectz-zxing -DZXING_SOURCE=/path/to/zxing-cpp -DCMAKE_BUILD_TYPE=Release
cmake --build /tmp/projectz-zxing --config Release --target projectz_zxing
cargo build --locked --manifest-path rust/Cargo.toml --features native-export
python rust/tests/check_export.py rust/target/debug/projectz-gs1 \
  native/libprojectz_zint.so /tmp/projectz-zxing/libprojectz_zxing.so /path/to/font.ttf
```

The check uses the reference Python dependencies and Ghostscript. On Windows
the reader is `projectz_zxing.dll`. For a Windows CLI launched by a Wine wrapper,
pass `--wine-paths` to convert input paths. Use a font with Cyrillic coverage
when testing captions in Russian. Caption rasterization depends on the
supplied font.

The export engine supports label-sized PDFs, single labels on A4, A4 grids,
PNG with DPI metadata, and monochrome ZPL. The engine validates finished
label rasters before committing files. It stages output beside its destination,
then uses a no-replace move on Windows or hard links on Unix. Unix export
requires a destination filesystem that supports hard links.
