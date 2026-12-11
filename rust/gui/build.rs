fn main() -> std::io::Result<()> {
    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() != Ok("windows") {
        return Ok(());
    }

    let mut resource = winresource::WindowsResource::new();
    resource
        .set("ProductName", "PROJECTZ GS1 DataMatrix")
        .set("FileDescription", "PROJECTZ GS1 DataMatrix")
        .set("OriginalFilename", "PROJECTZ GS1 DataMatrix.exe");
    if std::env::var("TARGET").as_deref() == Ok("x86_64-pc-windows-gnu")
        && std::env::var("HOST").as_deref() != Ok("x86_64-pc-windows-gnu")
    {
        resource
            .set_windres_path("x86_64-w64-mingw32-windres")
            .set_ar_path("x86_64-w64-mingw32-ar");
    }
    resource.compile()
}
