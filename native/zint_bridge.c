#include <stdio.h>
#include <zint.h>

#if defined(_WIN32)
#define GS1_EXPORT __declspec(dllexport)
#else
#define GS1_EXPORT __attribute__((visibility("default")))
#endif

/* Keep the Zint structure private to the bridge. The ABI returns a square
 * array of 8-bit grayscale modules or zero with an error message. */
GS1_EXPORT int gs1_encode(const unsigned char *payload, int length,
                         unsigned char *pixels, int pixel_capacity,
                         char *error, int error_capacity) {
    struct zint_symbol *symbol = ZBarcode_Create();
    if (!symbol) {
        snprintf(error, error_capacity, "Zint could not allocate a symbol");
        return 0;
    }
    symbol->symbology = BARCODE_DATAMATRIX;
    symbol->input_mode = GS1_MODE | GS1RAW_MODE | GS1NOCHECK_MODE;
    symbol->output_options = GS1_GS_SEPARATOR;
    symbol->option_3 = DM_SQUARE;

    const int status = ZBarcode_Encode(symbol, payload, length);
    const int side = symbol->width;
    if (status >= ZINT_ERROR || side <= 0 || symbol->rows != side ||
            side * side > pixel_capacity) {
        snprintf(error, error_capacity, "%s",
                 symbol->errtxt[0] ? symbol->errtxt : "Unexpected DataMatrix dimensions");
        ZBarcode_Delete(symbol);
        return 0;
    }
    for (int y = 0; y < side; ++y) {
        for (int x = 0; x < side; ++x) {
            const int black = (symbol->encoded_data[y][x >> 3] >> (x & 7)) & 1;
            pixels[y * side + x] = black ? 0 : 255;
        }
    }
    ZBarcode_Delete(symbol);
    return side;
}
