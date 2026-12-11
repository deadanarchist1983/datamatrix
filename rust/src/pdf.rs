//! Stream unscaled grayscale label rasters into PDF pages.
use crate::label::Label;
use flate2::{write::ZlibEncoder, Compression};
use std::{
    fs::File,
    io::{self, BufWriter, Seek, Write},
    path::Path,
};

pub struct Pdf {
    file: BufWriter<File>,
    offsets: Vec<u64>,
    pages: Vec<usize>,
    images: Vec<(usize, [f64; 4])>,
    width: f64,
    height: f64,
}

impl Pdf {
    pub fn new(path: &Path, width: f64, height: f64) -> io::Result<Self> {
        let mut file = BufWriter::new(File::create(path)?);
        file.write_all(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")?;
        Ok(Self {
            file,
            offsets: vec![0; 3],
            pages: Vec::new(),
            images: Vec::new(),
            width,
            height,
        })
    }

    fn object(&mut self, id: usize) -> io::Result<()> {
        if id == self.offsets.len() {
            self.offsets.push(0);
        }
        self.offsets[id] = self.file.stream_position()?;
        writeln!(self.file, "{id} 0 obj")
    }

    pub fn image(&mut self, label: &Label, rectangle: [f64; 4]) -> io::Result<()> {
        let mut encoded = ZlibEncoder::new(Vec::new(), Compression::fast());
        encoded.write_all(&label.pixels)?;
        let data = encoded.finish()?;
        let id = self.offsets.len();
        self.object(id)?;
        writeln!(self.file, "<< /Type /XObject /Subtype /Image /Width {} /Height {} /ColorSpace /DeviceGray /BitsPerComponent 8 /Interpolate false /Filter /FlateDecode /Length {} >>\nstream",
                 label.width, label.height, data.len())?;
        self.file.write_all(&data)?;
        self.file.write_all(b"\nendstream\nendobj\n")?;
        self.images.push((id, rectangle));
        Ok(())
    }

    pub fn page(&mut self) -> io::Result<()> {
        if self.images.is_empty() {
            return Ok(());
        }
        let mut content = String::new();
        let mut resource = String::new();
        use std::fmt::Write as _;
        for (id, [x, y, width, height]) in self.images.drain(..) {
            writeln!(
                content,
                "q {width:.8} 0 0 {height:.8} {x:.8} {y:.8} cm /I{id} Do Q"
            )
            .unwrap();
            write!(resource, "/I{id} {id} 0 R ").unwrap();
        }
        let stream_id = self.offsets.len();
        self.object(stream_id)?;
        writeln!(
            self.file,
            "<< /Length {} >>\nstream\n{}endstream\nendobj",
            content.len(),
            content
        )?;
        let page_id = self.offsets.len();
        self.object(page_id)?;
        writeln!(self.file, "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {:.8} {:.8}] /Resources << /XObject << {resource} >> >> /Contents {stream_id} 0 R >>\nendobj", self.width, self.height)?;
        self.pages.push(page_id);
        Ok(())
    }

    pub fn finish(mut self) -> io::Result<()> {
        self.page()?;
        self.object(1)?;
        writeln!(self.file, "<< /Type /Catalog /Pages 2 0 R >>\nendobj")?;
        self.object(2)?;
        write!(
            self.file,
            "<< /Type /Pages /Count {} /Kids [",
            self.pages.len()
        )?;
        for page in &self.pages {
            write!(self.file, "{page} 0 R ")?;
        }
        writeln!(self.file, "] >>\nendobj")?;
        let xref = self.file.stream_position()?;
        writeln!(
            self.file,
            "xref\n0 {}\n0000000000 65535 f ",
            self.offsets.len()
        )?;
        for offset in &self.offsets[1..] {
            if *offset > 9_999_999_999 {
                return Err(io::Error::other("PDF exceeds xref offset limits"));
            }
            writeln!(self.file, "{offset:010} 00000 n ")?;
        }
        writeln!(
            self.file,
            "trailer\n<< /Size {} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF",
            self.offsets.len()
        )?;
        self.file.flush()
    }
}
