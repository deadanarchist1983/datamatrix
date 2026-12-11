#include "Barcode.h"
#include "ReadBarcode.h"
#include <algorithm>
#include <cstdint>

#if defined(_WIN32)
#define GS1_EXPORT __declspec(dllexport)
#else
#define GS1_EXPORT __attribute__((visibility("default")))
#endif

extern "C" GS1_EXPORT int gs1_verify(const uint8_t* pixels, int width, int height,
                                      const uint8_t* expected, int length) noexcept {
    try {
        const auto options = ZXing::ReaderOptions()
            .setFormats(ZXing::BarcodeFormat::DataMatrix)
            .setTryRotate(true).setTryDownscale(true).setTryInvert(true);
        const auto barcode = ZXing::ReadBarcode(
            ZXing::ImageView(pixels, width, height, ZXing::ImageFormat::Lum), options);
        if (!barcode.isValid()) return 1;
        if (barcode.symbologyIdentifier() != "]d2") return 2;
        const auto& actual = barcode.bytes();
        return std::equal(actual.begin(), actual.end(), expected, expected + length) ? 0 : 3;
    } catch (...) {
        return 4;
    }
}
