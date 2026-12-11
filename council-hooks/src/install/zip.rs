//! A zip of the few files of Council's plugin for Claude Desktop: stored, not compressed — the
//! archive is two texts of a few kilobytes and the person uploads it once.
//!
//! No crate for it: `flate2` (already carried for the hooks archive) computes the CRC, and a writer
//! of stored entries is four structures written straight. The time and date of every entry are the
//! epoch of the format (1980-01-01 00:00), so the same two texts always give the same bytes and an
//! install that changes nothing rewrites nothing.

use flate2::Crc;

/// The DOS date of 1980-01-01, the earliest the format holds.
const EPOCH_DATE: u16 = 0x0021;
const VERSION: u16 = 20;
const MODE_FILE: u32 = 0o100_644 << 16;

/// `files`, each as (path inside the archive, contents), as a zip with stored entries.
pub fn stored(files: &[(&str, &[u8])]) -> Vec<u8> {
    let mut archive = Vec::new();
    let mut central = Vec::new();
    for (name, contents) in files {
        let offset = archive.len() as u32;
        let size = contents.len() as u32;
        let sum = crc32(contents);
        entry_header(&mut archive, name, size, sum);
        archive.extend_from_slice(contents);
        central_entry(&mut central, name, size, sum, offset);
    }
    let start = archive.len() as u32;
    archive.extend_from_slice(&central);
    end_record(
        &mut archive,
        files.len() as u16,
        central.len() as u32,
        start,
    );
    archive
}

fn crc32(contents: &[u8]) -> u32 {
    let mut crc = Crc::new();
    crc.update(contents);
    crc.sum()
}

fn put16(out: &mut Vec<u8>, value: u16) {
    out.extend_from_slice(&value.to_le_bytes());
}

fn put32(out: &mut Vec<u8>, value: u32) {
    out.extend_from_slice(&value.to_le_bytes());
}

/// The local file header: signature, versions, method, the same time and date for every entry, the
/// CRC and sizes a reader checks the contents against, then the name.
fn entry_header(out: &mut Vec<u8>, name: &str, size: u32, crc: u32) {
    put32(out, 0x0403_4b50);
    put16(out, VERSION);
    put16(out, 0);
    put16(out, 0);
    put16(out, 0);
    put16(out, EPOCH_DATE);
    put32(out, crc);
    put32(out, size);
    put32(out, size);
    put16(out, name.len() as u16);
    put16(out, 0);
    out.extend_from_slice(name.as_bytes());
}

/// The central directory's record of one entry: what a reader lists and where its header is.
fn central_entry(out: &mut Vec<u8>, name: &str, size: u32, crc: u32, offset: u32) {
    put32(out, 0x0201_4b50);
    put16(out, VERSION);
    put16(out, VERSION);
    put16(out, 0);
    put16(out, 0);
    put16(out, 0);
    put16(out, EPOCH_DATE);
    put32(out, crc);
    put32(out, size);
    put32(out, size);
    put16(out, name.len() as u16);
    put16(out, 0);
    put16(out, 0);
    put16(out, 0);
    put16(out, 0);
    put32(out, MODE_FILE);
    put32(out, offset);
    out.extend_from_slice(name.as_bytes());
}

/// The record that closes the archive: where the central directory is and how many entries it holds.
fn end_record(out: &mut Vec<u8>, entries: u16, size: u32, start: u32) {
    put32(out, 0x0605_4b50);
    put16(out, 0);
    put16(out, 0);
    put16(out, entries);
    put16(out, entries);
    put32(out, size);
    put32(out, start);
    put16(out, 0);
}

#[cfg(test)]
mod tests {
    use super::stored;

    /// The archive is the one a reader takes: its first record is a stored entry and its last one
    /// closes the archive over two entries. The contents are held whole beside it; a reader that
    /// unpacks them is the Python test of the installer.
    #[test]
    fn the_archive_holds_stored_entries_and_closes_over_them() {
        let zip = stored(&[("a/x.json", b"{\"a\":1}"), ("b.json", b"[1]")]);
        assert_eq!(zip[..4], [0x50, 0x4b, 3, 4]);
        assert!(zip.windows(6).any(|at| at == b"a/x.js"));
        assert_eq!(&zip[zip.len() - 22..zip.len() - 18], [0x50, 0x4b, 5, 6]);
        let entries = u16::from_le_bytes([zip[zip.len() - 12], zip[zip.len() - 11]]);
        assert_eq!(entries, 2);
    }

    /// The same files give the same bytes: an install that changes nothing leaves the archive alone.
    #[test]
    fn the_same_files_give_the_same_bytes() {
        let one = stored(&[("a.json", b"{\"a\":1}")]);
        let other = stored(&[("a.json", b"{\"a\":1}")]);
        assert_eq!(one, other);
    }
}
