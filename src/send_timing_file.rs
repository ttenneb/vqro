//! Private execution-host diagnostic files. Called only by the detached timing worker.
use std::{fs::File, io, path::Path};

pub(super) fn prepare_parent(path: &Path) -> io::Result<()> {
    let parent = path.parent().ok_or_else(||io::Error::other("missing diagnostic directory"))?;
    let mut builder = std::fs::DirBuilder::new();
    builder.recursive(true);
    #[cfg(unix)]
    { use std::os::unix::fs::DirBuilderExt; builder.mode(0o700); }
    builder.create(parent)
}

#[cfg(unix)]
pub(super) fn open(path: &Path, append: bool) -> io::Result<File> {
    use std::os::unix::fs::{OpenOptionsExt, PermissionsExt};
    let file = std::fs::OpenOptions::new().create(true).truncate(false).read(true).write(true)
        .append(append).mode(0o600).open(path)?;
    // Also repair legacy permissions via the opened handle; do not depend on umask.
    file.set_permissions(std::fs::Permissions::from_mode(0o600))?;
    Ok(file)
}

#[cfg(windows)]
pub(super) fn open(path: &Path, append: bool) -> io::Result<File> {
    use std::{os::windows::{ffi::OsStrExt, io::{FromRawHandle, AsRawHandle}}, ptr};
    use windows_sys::Win32::{
        Foundation::{INVALID_HANDLE_VALUE, LocalFree},
        Security::{Authorization::ConvertStringSecurityDescriptorToSecurityDescriptorW,
            SetKernelObjectSecurity, SECURITY_ATTRIBUTES, OWNER_SECURITY_INFORMATION,
            DACL_SECURITY_INFORMATION, PROTECTED_DACL_SECURITY_INFORMATION},
        Storage::FileSystem::{CreateFileW, FILE_GENERIC_READ, FILE_GENERIC_WRITE,
            FILE_SHARE_READ, FILE_SHARE_WRITE, FILE_SHARE_DELETE, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL,
            WRITE_DAC, WRITE_OWNER},
    };
    let sddl = crate::transport::user_only_sddl()?;
    let name: Vec<u16> = path.as_os_str().encode_wide().chain(Some(0)).collect();
    // SAFETY: descriptor/name/attributes live through CreateFileW. Windows copies the descriptor;
    // SetKernelObjectSecurity also repairs pre-existing files on this opened handle before any write.
    unsafe {
        let mut descriptor = ptr::null_mut();
        if ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl.as_ptr(),1,&mut descriptor,ptr::null_mut()) == 0 {
            return Err(io::Error::last_os_error());
        }
        let attributes = SECURITY_ATTRIBUTES {nLength:std::mem::size_of::<SECURITY_ATTRIBUTES>() as u32,
            lpSecurityDescriptor:descriptor,bInheritHandle:0};
        // READ_CONTROL / WRITE_DAC / WRITE_OWNER permit enforcing the same owner-only descriptor on
        // existing files. The open is deliberately shared for bounded readers and overlapping writers.
        let handle = CreateFileW(name.as_ptr(),FILE_GENERIC_READ|FILE_GENERIC_WRITE|WRITE_DAC|WRITE_OWNER,
            FILE_SHARE_READ|FILE_SHARE_WRITE|FILE_SHARE_DELETE,&attributes,OPEN_ALWAYS,FILE_ATTRIBUTE_NORMAL,ptr::null_mut());
        let result = if handle == INVALID_HANDLE_VALUE { Err(io::Error::last_os_error()) } else {
            let file = File::from_raw_handle(handle);
            if SetKernelObjectSecurity(file.as_raw_handle(),OWNER_SECURITY_INFORMATION|DACL_SECURITY_INFORMATION|PROTECTED_DACL_SECURITY_INFORMATION,descriptor) == 0 {
                Err(io::Error::last_os_error())
            } else { Ok(file) }
        };
        LocalFree(descriptor);
        // The shared append helper serializes writes and reopens each append. Seek on this worker only.
        if append {
            use std::io::{Seek, SeekFrom};
            let mut file = result?;
            file.seek(SeekFrom::End(0))?;
            Ok(file)
        } else { result }
    }
}

#[cfg(all(test,windows))]
mod tests {
    use super::*;
    #[test]
    fn timing_files_and_lock_have_only_the_current_user_acl() {
        use std::{os::windows::io::AsRawHandle,ptr};
        use windows_sys::Win32::{Foundation::LocalFree,Security::{
            Authorization::{ConvertSecurityDescriptorToStringSecurityDescriptorW,GetSecurityInfo,SE_FILE_OBJECT},
            DACL_SECURITY_INFORMATION,OWNER_SECURITY_INFORMATION,
        }};
        let root=tempfile::tempdir().unwrap();
        for name in ["bridge-timing.log","bridge-timing.log.lock"] {
            let path=root.path().join(name);
            std::fs::write(&path,b"legacy").unwrap();
            let file=open(&path,true).unwrap();
            // SAFETY: file owns the live handle; GetSecurityInfo owns the descriptor and DACL;
            // converted Windows strings/descriptors are released with LocalFree.
            unsafe {
                let (mut owner,mut dacl,mut descriptor)=(ptr::null_mut(),ptr::null_mut(),ptr::null_mut());
                assert_eq!(GetSecurityInfo(file.as_raw_handle(),SE_FILE_OBJECT,
                    OWNER_SECURITY_INFORMATION|DACL_SECURITY_INFORMATION,&mut owner,ptr::null_mut(),
                    &mut dacl,ptr::null_mut(),&mut descriptor),0);
                assert!(!owner.is_null());assert!(!dacl.is_null());assert_eq!((*dacl).AceCount,1);
                let mut text=ptr::null_mut();
                assert_ne!(ConvertSecurityDescriptorToStringSecurityDescriptorW(descriptor,1,
                    OWNER_SECURITY_INFORMATION|DACL_SECURITY_INFORMATION,&mut text,ptr::null_mut()),0);
                let mut len=0;while *text.add(len)!=0 {len+=1;}
                let actual=String::from_utf16_lossy(std::slice::from_raw_parts(text,len));
                LocalFree(text.cast());LocalFree(descriptor);
                let expected=crate::transport::user_only_sddl().unwrap();
                let expected=String::from_utf16_lossy(&expected[..expected.len()-1]);
                let owner=expected.split("D:").next().unwrap();
                let sid=expected.split(";;;").nth(1).unwrap();
                assert!(actual.starts_with(owner),"{actual}");
                assert!(actual.contains("D:P(A;"),"{actual}");
                assert!(actual.ends_with(sid),"{actual}");
            }
        }
    }
}
