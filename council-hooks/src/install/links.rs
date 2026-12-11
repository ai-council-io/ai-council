//! The links the installer makes: to a directory (Council's skill, a checkout's hook packages) and to
//! a file (a slash command). On Linux and macOS both are symbolic links. On Windows a symbolic link
//! needs Developer Mode or an administrator, so a directory gets a junction — which any user may
//! make and Claude Code reads as the directory (measured 2026-11-26, HK-4.1 step 0) — and a file a
//! symbolic link where Windows allows one, else a hard link.
//!
//! What it does not do: tell a hard link from a copy, since nothing in a hard link points anywhere.
//! A hard-linked command is recognised as Council's by its name and bytes beside the package's file
//! (`is_copy_of`); one the package no longer ships is not recognised at all and stays.

use std::fs;
use std::io;
use std::path::{Path, PathBuf};

/// A link at `link` to the directory `target`.
pub fn dir(target: &Path, link: &Path) -> io::Result<()> {
    #[cfg(unix)]
    return std::os::unix::fs::symlink(target, link);
    #[cfg(windows)]
    return junction::make(target, link);
}

/// A link at `link` to the file `target`; `target` may be relative to `link`'s directory.
pub fn file(target: &Path, link: &Path) -> io::Result<()> {
    #[cfg(unix)]
    return std::os::unix::fs::symlink(target, link);
    #[cfg(windows)]
    return std::os::windows::fs::symlink_file(target, link).or_else(|_| {
        let target = link
            .parent()
            .map_or(target.to_path_buf(), |dir| dir.join(target));
        fs::hard_link(target, link)
    });
}

/// Where the link at `link` points, as a plain path: a junction reads back as `\\?\C:\…`, and a
/// path compared with what the installer joined must not carry that prefix.
pub fn target_of(link: &Path) -> Option<PathBuf> {
    fs::read_link(link).ok().map(plain_path)
}

/// Whether `path` is a link — on Windows a junction counts.
pub fn is_link(path: &Path) -> bool {
    path.is_symlink()
}

/// The link at `link` taken out, never what it points at: a file link by `remove_file`, a junction
/// (a directory to Windows) by `remove_dir`.
pub fn remove(link: &Path) -> io::Result<()> {
    fs::remove_file(link).or_else(|_| fs::remove_dir(link))
}

/// Whether `place` holds the same bytes as `original` — how a hard-linked command is known as one.
pub fn is_copy_of(place: &Path, original: &Path) -> bool {
    match (fs::read(place), fs::read(original)) {
        (Ok(here), Ok(there)) => here == there,
        _ => false,
    }
}

/// `path` without Windows' verbatim prefix: `\\?\C:\x` → `C:\x`, `\\?\UNC\host\share` →
/// `\\host\share`. Any other path is returned as it is.
pub fn plain_path(path: PathBuf) -> PathBuf {
    let text = path.to_string_lossy();
    if let Some(rest) = text.strip_prefix(r"\\?\UNC\") {
        return PathBuf::from(format!(r"\\{rest}"));
    }
    match text.strip_prefix(r"\\?\") {
        Some(rest) => PathBuf::from(rest),
        None => path,
    }
}

/// A junction: a directory whose reparse point names the target (`FSCTL_SET_REPARSE_POINT` with
/// `IO_REPARSE_TAG_MOUNT_POINT`). The target must be a local directory, given absolute.
#[cfg(windows)]
mod junction {
    use std::ffi::c_void;
    use std::fs;
    use std::io;
    use std::os::windows::ffi::OsStrExt;
    use std::path::Path;

    type Handle = *mut c_void;

    const GENERIC_WRITE: u32 = 0x4000_0000;
    const OPEN_EXISTING: u32 = 3;
    const FILE_FLAG_OPEN_REPARSE_POINT: u32 = 0x0020_0000;
    const FILE_FLAG_BACKUP_SEMANTICS: u32 = 0x0200_0000;
    const FSCTL_SET_REPARSE_POINT: u32 = 0x0009_00A4;
    const IO_REPARSE_TAG_MOUNT_POINT: u32 = 0xA000_0003;

    #[link(name = "kernel32")]
    extern "system" {
        fn CreateFileW(
            name: *const u16,
            access: u32,
            share: u32,
            security: *mut c_void,
            disposition: u32,
            flags: u32,
            template: Handle,
        ) -> Handle;
        fn DeviceIoControl(
            device: Handle,
            code: u32,
            input: *const c_void,
            input_size: u32,
            output: *mut c_void,
            output_size: u32,
            returned: *mut u32,
            overlapped: *mut c_void,
        ) -> i32;
        fn CloseHandle(handle: Handle) -> i32;
    }

    pub fn make(target: &Path, link: &Path) -> io::Result<()> {
        let target = super::plain_path(std::path::absolute(target)?);
        let data = reparse_data(&target)?;
        fs::create_dir(link)?;
        let set = set_reparse_point(link, &data);
        if set.is_err() {
            let _ = fs::remove_dir(link);
        }
        set
    }

    fn wide(text: &std::ffi::OsStr) -> Vec<u16> {
        text.encode_wide().collect()
    }

    /// `REPARSE_DATA_BUFFER` of a mount point: tag, data length, reserved, then the substitute
    /// name (`\??\<target>`) and the print name (`<target>`), each counted in bytes and ended by a
    /// NUL that the counts leave out.
    fn reparse_data(target: &Path) -> io::Result<Vec<u8>> {
        let print = wide(target.as_os_str());
        let mut substitute = wide(std::ffi::OsStr::new(r"\??\"));
        substitute.extend_from_slice(&print);
        let bytes = |units: &[u16]| u16::try_from(units.len() * 2);
        let too_long = |_| io::Error::new(io::ErrorKind::InvalidInput, "junction target too long");
        let (sub_len, print_len) = (
            bytes(&substitute).map_err(too_long)?,
            bytes(&print).map_err(too_long)?,
        );
        let data_len = u16::try_from(8 + usize::from(sub_len) + usize::from(print_len) + 4)
            .map_err(too_long)?;
        let mut out = Vec::with_capacity(8 + usize::from(data_len));
        out.extend_from_slice(&IO_REPARSE_TAG_MOUNT_POINT.to_le_bytes());
        out.extend_from_slice(&data_len.to_le_bytes());
        out.extend_from_slice(&0u16.to_le_bytes());
        for field in [0, sub_len, sub_len + 2, print_len] {
            out.extend_from_slice(&field.to_le_bytes());
        }
        for unit in substitute.iter().chain([&0]).chain(&print).chain([&0]) {
            out.extend_from_slice(&unit.to_le_bytes());
        }
        Ok(out)
    }

    fn set_reparse_point(link: &Path, data: &[u8]) -> io::Result<()> {
        let size = u32::try_from(data.len())
            .map_err(|_| io::Error::new(io::ErrorKind::InvalidInput, "reparse data too long"))?;
        let handle = open_for_reparse(link)?;
        let mut returned = 0u32;
        // SAFETY: `handle` is open and closed once below; `data` outlives the call and `size` is
        // its length; no output buffer is passed.
        let (set, error) = unsafe {
            let set = DeviceIoControl(
                handle,
                FSCTL_SET_REPARSE_POINT,
                data.as_ptr().cast(),
                size,
                std::ptr::null_mut(),
                0,
                &mut returned,
                std::ptr::null_mut(),
            );
            let error = io::Error::last_os_error();
            CloseHandle(handle);
            (set, error)
        };
        if set == 0 {
            return Err(error);
        }
        Ok(())
    }

    /// The empty directory `link`, opened to write its reparse point.
    fn open_for_reparse(link: &Path) -> io::Result<Handle> {
        let mut name = wide(link.as_os_str());
        name.push(0);
        // SAFETY: `name` is a NUL-ended UTF-16 path; null security and template are allowed.
        let handle = unsafe {
            CreateFileW(
                name.as_ptr(),
                GENERIC_WRITE,
                0,
                std::ptr::null_mut(),
                OPEN_EXISTING,
                FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_BACKUP_SEMANTICS,
                std::ptr::null_mut(),
            )
        };
        if handle as isize == -1 {
            return Err(io::Error::last_os_error());
        }
        Ok(handle)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_verbatim_prefix_is_taken_off() {
        assert_eq!(
            plain_path(PathBuf::from(r"\\?\C:\Users\a\.claude\hooks")),
            PathBuf::from(r"C:\Users\a\.claude\hooks")
        );
        assert_eq!(
            plain_path(PathBuf::from(r"\\?\UNC\host\share\x")),
            PathBuf::from(r"\\host\share\x")
        );
        assert_eq!(
            plain_path(PathBuf::from("/home/a/x")),
            PathBuf::from("/home/a/x")
        );
    }

    #[test]
    fn a_directory_link_is_read_back_and_taken_out_alone() {
        let tmp = tempfile::tempdir().unwrap();
        let target = tmp.path().join("skill");
        fs::create_dir(&target).unwrap();
        fs::write(target.join("SKILL.md"), "x").unwrap();
        let link = tmp.path().join("link");
        dir(&target, &link).unwrap();
        assert!(is_link(&link));
        assert_eq!(target_of(&link).as_deref(), Some(target.as_path()));
        assert!(link.join("SKILL.md").is_file());
        remove(&link).unwrap();
        assert!(!link.exists() && !is_link(&link));
        assert!(target.join("SKILL.md").is_file(), "the target stays");
    }

    #[test]
    fn a_file_link_carries_the_file() {
        let tmp = tempfile::tempdir().unwrap();
        let target = tmp.path().join("command.md");
        fs::write(&target, "body").unwrap();
        let link = tmp.path().join("out").join("command.md");
        fs::create_dir(link.parent().unwrap()).unwrap();
        file(&target, &link).unwrap();
        assert!(is_copy_of(&link, &target));
        remove(&link).unwrap();
        assert!(target.is_file());
    }
}
