use flate2::read::GzDecoder;
use projectz_gs1::{normalize_code, read_code_list, validate_code, verify_batch};
use serde::Deserialize;
use serde_json::{json, Value};
use std::sync::OnceLock;

#[derive(Deserialize)]
struct Case {
    input: String,
    #[serde(default)]
    batch: bool,
    #[serde(default)]
    verify: bool,
    strict_gtin: Option<bool>,
}

#[derive(Deserialize)]
struct Fixtures {
    parser: Vec<(Case, Value)>,
    #[cfg(feature = "native-export")]
    raster: Vec<(String, String)>,
}

fn fixtures() -> &'static Fixtures {
    static FIXTURES: OnceLock<Fixtures> = OnceLock::new();
    FIXTURES.get_or_init(|| {
        let data = include_bytes!("compatibility.json.gz");
        serde_json::from_reader(GzDecoder::new(data.as_slice())).unwrap()
    })
}

#[test]
fn matches_recorded_parser_and_batch_results() {
    assert_eq!(fixtures().parser.len(), 4430);
    for (index, (case, expected)) in fixtures().parser.iter().enumerate() {
        let actual = if case.batch {
            let items = read_code_list(&case.input);
            if case.verify {
                json!(verify_batch(&items))
            } else {
                json!(items)
            }
        } else {
            let code = normalize_code(&case.input);
            let validation = validate_code(&code, case.strict_gtin.unwrap_or(true));
            let payload = validation.parts.as_ref().map(|parts| parts.payload());
            json!({"normalized": code, "validation": validation, "payload": payload})
        };
        assert_eq!(&actual, expected, "reference case {}", index + 1);
    }
}

#[cfg(feature = "native-export")]
mod native {
    use super::*;
    use fontdue::{Font, FontSettings};
    use projectz_gs1::label::{compose, LabelOptions, Reader};
    use projectz_gs1::symbol::Encoder;
    use std::{env, path::Path};

    #[test]
    fn validates_label_dimensions_before_allocating_pixels() {
        let mut options = LabelOptions {
            width_mm: 58.,
            height_mm: 30.,
            dpi: 300,
            show_caption: true,
        };
        assert_eq!(options.pixel_size().unwrap(), (685, 354));
        options.width_mm = 210.;
        options.height_mm = 297.;
        options.dpi = 600;
        assert_eq!(options.pixel_size().unwrap(), (4961, 7016));
        options.width_mm = 10000.;
        options.height_mm = 10000.;
        assert!(options
            .pixel_size()
            .unwrap_err()
            .contains("Этикетка слишком велика"));
    }

    #[test]
    #[ignore = "requires PROJECTZ_ZINT_LIBRARY and PROJECTZ_ZXING_LIBRARY"]
    fn decodes_recorded_rasters_byte_for_byte() {
        let encoder = env::var_os("PROJECTZ_ZINT_LIBRARY").expect("set PROJECTZ_ZINT_LIBRARY");
        let reader = env::var_os("PROJECTZ_ZXING_LIBRARY").expect("set PROJECTZ_ZXING_LIBRARY");
        // Test configuration supplies the project bridges for the host platform.
        let encoder = unsafe { Encoder::load(Path::new(&encoder)) }.unwrap();
        let reader = unsafe { Reader::load(Path::new(&reader)) }.unwrap();
        let font = Font::from_bytes(
            include_bytes!("../../native/LiberationSans-Regular.ttf").as_slice(),
            FontSettings::default(),
        )
        .unwrap();
        let options = LabelOptions {
            width_mm: 58.,
            height_mm: 40.,
            dpi: 300,
            show_caption: true,
        };
        assert_eq!(fixtures().raster.len(), 392);
        for (index, (source, payload)) in fixtures().raster.iter().enumerate() {
            let code = normalize_code(source);
            let result = validate_code(&code, true);
            assert!(result.ok, "reference raster case {}", index + 1);
            assert_eq!(result.parts.unwrap().payload(), *payload);
            let matrix = encoder.matrix(payload).unwrap();
            let label = compose(&matrix, options, "EXAMPLE", Some(&font)).unwrap();
            reader
                .verify(&label, payload)
                .unwrap_or_else(|error| panic!("reference raster case {}: {error}", index + 1));
        }
    }
}
