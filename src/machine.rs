//! D23 OS-machine facts. Raw OS identifiers never leave detection/probing.
//! Identity is an observation, not hardware attestation or proof against cloning.
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
pub struct Machine {
    pub id: Option<String>,
    pub os_family: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub name: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub source: Option<String>,
}
impl Default for Machine {
    fn default() -> Self { Self { id: None, os_family: "unknown".into(), name: None, source: None } }
}
impl Machine {
    pub fn from_source(os: &str, raw: &str) -> Self {
        Self::from_canonical(os, canonical_id(os, raw).as_deref())
    }
    pub(crate) fn from_canonical(os: &str, canonical: Option<&str>) -> Self {
        let family = match os { "linux" | "macos" => "posix", "windows" => "windows", _ => return Self::default() };
        let id = canonical.map(|canonical| {
            let mut digest = Sha256::new();
            digest.update(b"vqro.machine.v1\0");
            digest.update(os.as_bytes());
            digest.update(b"\0");
            digest.update(canonical.as_bytes());
            format!("{:x}", digest.finalize())
        });
        Self { id, os_family: family.into(), name: None, source: None }
    }
    pub fn valid(&self) -> bool {
        self.id.as_ref().is_none_or(|id| id.len() == 64 && id.bytes().all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase()))
            && !self.os_family.is_empty() && self.os_family.len() <= 32
            && self.os_family.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
            && self.name.as_ref().is_none_or(|name| name.len() <= 256 && !name.chars().any(char::is_control))
            && self.source.as_ref().is_none_or(|s| !s.is_empty() && s.len() <= 64 && s.bytes().all(|b| b.is_ascii_graphic()))
    }
}

pub fn canonical_id(os: &str, text: &str) -> Option<String> {
    let text = text.trim();
    let value = match os {
        "linux" if text.len() == 32 => text.to_ascii_lowercase(),
        "macos" | "windows" if text.len() == 36 && [8, 13, 18, 23].iter().all(|at| text.as_bytes()[*at] == b'-') => {
            text.chars().filter(|c| *c != '-').collect::<String>().to_ascii_lowercase()
        }
        _ => return None,
    };
    (value.len() == 32 && value.bytes().all(|b| b.is_ascii_hexdigit()) && value.bytes().any(|b| b != b'0')).then_some(value)
}

pub fn parse_ioreg(text: &str) -> Option<String> {
    let mut matches = text.lines().filter_map(|line| {
        let (key, value) = line.split_once('=')?;
        if key.trim().trim_start_matches('|').trim() != "\"IOPlatformUUID\"" { return None; }
        canonical_id("macos", value.trim().strip_prefix('"')?.strip_suffix('"')?)
    });
    let id = matches.next()?;
    matches.next().is_none().then_some(id)
}

pub fn parse_registry(text: &str) -> Option<String> {
    let mut matches = text.lines().filter_map(|line| {
        let parts: Vec<_> = line.split_whitespace().collect();
        (parts.len() == 3 && parts[0] == "MachineGuid" && parts[1] == "REG_SZ")
            .then(|| canonical_id("windows", parts[2])).flatten()
    });
    let id = matches.next()?;
    matches.next().is_none().then_some(id)
}

#[cfg(target_os = "linux")]
fn linux_id(paths: &[&std::path::Path]) -> Option<String> {
    use std::io::Read;
    paths.iter().find_map(|path| {
        let mut bytes = Vec::new();
        std::fs::File::open(path).ok()?.take(129).read_to_end(&mut bytes).ok()?;
        if bytes.len() > 128 { return None; }
        canonical_id("linux", std::str::from_utf8(&bytes).ok()?)
    })
}

/// Read once at core construction; never log or persist the raw id.
pub fn detect() -> Machine {
    #[cfg(target_os = "linux")]
    { return Machine::from_canonical("linux", linux_id(&[std::path::Path::new("/etc/machine-id"), std::path::Path::new("/var/lib/dbus/machine-id")]).as_deref()); }
    #[cfg(target_os = "macos")]
    { return Machine::from_source("macos", &macos_id().unwrap_or_default()); }
    #[cfg(windows)]
    { return Machine::from_source("windows", &windows_id().unwrap_or_default()); }
    #[allow(unreachable_code)]
    Machine::default()
}

#[cfg(windows)]
fn windows_id() -> Option<String> {
    use windows_sys::Win32::System::Registry::{RegGetValueW, HKEY_LOCAL_MACHINE, RRF_RT_REG_SZ, RRF_SUBKEY_WOW6464KEY};
    let key: Vec<u16> = "SOFTWARE\\Microsoft\\Cryptography\0".encode_utf16().collect();
    let name: Vec<u16> = "MachineGuid\0".encode_utf16().collect();
    let mut buffer = [0u16; 128];
    let mut bytes = std::mem::size_of_val(&buffer) as u32;
    let result = unsafe { RegGetValueW(HKEY_LOCAL_MACHINE, key.as_ptr(), name.as_ptr(), RRF_RT_REG_SZ | RRF_SUBKEY_WOW6464KEY, std::ptr::null_mut(), buffer.as_mut_ptr().cast(), &mut bytes) };
    if result != 0 || bytes < 2 || bytes as usize > std::mem::size_of_val(&buffer) || bytes % 2 != 0 { return None; }
    let units = &buffer[..bytes as usize / 2];
    if units.last() != Some(&0) { return None; }
    String::from_utf16(&units[..units.len() - 1]).ok()
}

#[cfg(target_os = "macos")]
fn macos_id() -> Option<String> {
    use std::ffi::{c_char, c_void};
    macro_rules! framework {
        ($name:literal, {$($decl:tt)*}) => {
            #[link(name = $name, kind = "framework")]
            unsafe extern "C" { $($decl)* }
        }
    }
    framework!("IOKit", {
        fn IOServiceMatching(name: *const c_char) -> *mut c_void;
        fn IOServiceGetMatchingService(port: u32, matching: *mut c_void) -> u32;
        fn IORegistryEntryCreateCFProperty(entry: u32, key: *const c_void, allocator: *const c_void, options: u32) -> *const c_void;
        fn IOObjectRelease(object: u32) -> i32;
    });
    framework!("CoreFoundation", {
        fn CFStringCreateWithCString(allocator: *const c_void, text: *const c_char, encoding: u32) -> *const c_void;
        fn CFStringGetCString(value: *const c_void, buffer: *mut c_char, size: isize, encoding: u32) -> u8;
        fn CFGetTypeID(value: *const c_void) -> usize;
        fn CFStringGetTypeID() -> usize;
        fn CFRelease(value: *const c_void);
    });
    // UTF-8 CoreFoundation encoding, from CFString.h. Release every returned object.
    const UTF8: u32 = 0x08000100;
    unsafe {
        let matching = IOServiceMatching(c"IOPlatformExpertDevice".as_ptr());
        if matching.is_null() { return None; }
        let service = IOServiceGetMatchingService(0, matching);
        if service == 0 { return None; }
        let key = CFStringCreateWithCString(std::ptr::null(), c"IOPlatformUUID".as_ptr(), UTF8);
        if key.is_null() { IOObjectRelease(service); return None; }
        let value = IORegistryEntryCreateCFProperty(service, key, std::ptr::null(), 0);
        CFRelease(key);
        IOObjectRelease(service);
        if value.is_null() { return None; }
        let mut buffer = [0u8; 128];
        let ok = CFGetTypeID(value) == CFStringGetTypeID() && CFStringGetCString(value, buffer.as_mut_ptr().cast(), buffer.len() as isize, UTF8) != 0;
        CFRelease(value);
        if !ok { return None; }
        let end = buffer.iter().position(|byte| *byte == 0)?;
        std::str::from_utf8(&buffer[..end]).ok().map(str::to_owned)
    }
}

#[cfg(all(test, target_os = "linux"))]
mod tests {
    use super::*;
    #[test]
    fn unreadable_or_invalid_primary_only_falls_back_to_explicit_source() {
        let root = tempfile::tempdir().unwrap();
        let missing = root.path().join("missing");
        let fallback = root.path().join("dbus");
        assert!(linux_id(&[&missing, &fallback]).is_none());
        std::fs::write(&fallback, "0123456789abcdef0123456789abcdef\n").unwrap();
        assert!(linux_id(&[&missing, &fallback]).is_some());
        std::fs::write(&fallback, "uninitialized\n").unwrap();
        assert!(linux_id(&[&fallback]).is_none());
    }
}
