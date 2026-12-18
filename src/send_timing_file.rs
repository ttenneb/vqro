//! Private execution-host diagnostic files. Called only by the detached timing worker.
use std::{fs::File, io, path::{Path,PathBuf,Component}};

fn unsafe_path()->io::Error {io::Error::new(io::ErrorKind::PermissionDenied,"unsafe diagnostic path")}
fn linked(metadata:&std::fs::Metadata)->bool {
    #[cfg(unix)] {metadata.file_type().is_symlink()}
    #[cfg(windows)] {
        use std::os::windows::fs::MetadataExt;
        metadata.file_attributes() & windows_sys::Win32::Storage::FileSystem::FILE_ATTRIBUTE_REPARSE_POINT != 0
    }
}

pub(super) fn prepare_parent(path: &Path) -> io::Result<()> {
    let parent = path.parent().filter(|p|!p.as_os_str().is_empty()).ok_or_else(unsafe_path)?;
    let parent=if parent.is_absolute() {parent.to_path_buf()} else {std::env::current_dir()?.join(parent)};
    let mut current=PathBuf::new();
    for component in parent.components() {
        if matches!(component,Component::ParentDir) {return Err(unsafe_path());}
        current.push(component.as_os_str());
        let metadata=match std::fs::symlink_metadata(&current) {
            Ok(metadata)=>metadata,
            Err(error) if error.kind()==io::ErrorKind::NotFound=>{
                create_directory(&current)?;std::fs::symlink_metadata(&current)?
            },
            Err(error)=>return Err(error),
        };
        if linked(&metadata) || !metadata.is_dir() {return Err(unsafe_path());}
        #[cfg(unix)] {
            use std::os::unix::fs::MetadataExt;
            // A sticky system temp root is safe for its user-owned children. Other writable ancestors
            // would let another user replace the selected directory despite a secure leaf.
            if metadata.mode()&0o022!=0 && !(metadata.mode()&0o1000!=0 && metadata.uid()==0) {return Err(unsafe_path());}
        }
    }
    validate_directory(&parent)?;
    validate_entries(path)
}

pub(super) fn validate_entries(path:&Path)->io::Result<()> {
    validate_directory(path.parent().ok_or_else(unsafe_path)?)?;
    for entry in [path.to_path_buf(),path.with_extension("log.lock"),path.with_extension("log.1")] {
        match std::fs::symlink_metadata(&entry) {
            Ok(metadata)=>{
                if linked(&metadata) || !metadata.is_file() {return Err(unsafe_path());}
                #[cfg(unix)] {
                    use std::os::unix::fs::MetadataExt;
                    if metadata.uid()!=unsafe {libc::geteuid()} || metadata.nlink()!=1 {return Err(unsafe_path());}
                }
                #[cfg(windows)] {inspect_windows(&entry,false)?;}
            },
            Err(error) if error.kind()==io::ErrorKind::NotFound=>{},
            Err(error)=>return Err(error),
        }
    }
    Ok(())
}

#[cfg(unix)]
fn create_directory(path:&Path)->io::Result<()> {
    use std::os::unix::fs::DirBuilderExt;
    match std::fs::DirBuilder::new().mode(0o700).create(path) {
        Err(error) if error.kind()==io::ErrorKind::AlreadyExists=>Ok(()),result=>result,
    }
}
#[cfg(unix)]
fn validate_directory(path:&Path)->io::Result<()> {
    use std::os::unix::fs::{OpenOptionsExt,MetadataExt};
    let directory=std::fs::OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW|libc::O_DIRECTORY).open(path)?;
    let metadata=directory.metadata()?;
    if !metadata.is_dir() || metadata.uid()!=unsafe {libc::geteuid()} || metadata.mode()&0o022!=0 {return Err(unsafe_path());}
    Ok(())
}

#[cfg(unix)]
pub(super) fn open(path: &Path, append: bool) -> io::Result<File> {
    use std::os::unix::fs::{OpenOptionsExt, PermissionsExt};
    let file = std::fs::OpenOptions::new().create(true).truncate(false).read(true).write(true)
        .append(append).mode(0o600).custom_flags(libc::O_NOFOLLOW|libc::O_NONBLOCK).open(path)?;
    use std::os::unix::fs::MetadataExt;
    let metadata=file.metadata()?;
    if !metadata.is_file() || metadata.uid()!=unsafe {libc::geteuid()} || metadata.nlink()!=1 {return Err(unsafe_path());}
    // Fresh files are private at creation. Repair only a verified regular, exclusively linked owned file.
    file.set_permissions(std::fs::Permissions::from_mode(0o600))?;
    Ok(file)
}

#[cfg(windows)]
fn windows_security<T>(work:impl FnOnce(*mut std::ffi::c_void)->io::Result<T>)->io::Result<T> {
    use std::ptr;
    use windows_sys::Win32::{Foundation::LocalFree,Security::Authorization::ConvertStringSecurityDescriptorToSecurityDescriptorW};
    let sddl=crate::transport::user_only_sddl()?;
    // SAFETY: the allocated descriptor lives for the callback and is always freed afterward.
    unsafe {
        let mut descriptor=ptr::null_mut();
        if ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl.as_ptr(),1,&mut descriptor,ptr::null_mut())==0 {return Err(io::Error::last_os_error());}
        let result=work(descriptor);LocalFree(descriptor);result
    }
}

#[cfg(windows)]
fn create_directory(path:&Path)->io::Result<()> {
    use std::{os::windows::ffi::OsStrExt,ptr};
    use windows_sys::Win32::{Security::SECURITY_ATTRIBUTES,Storage::FileSystem::CreateDirectoryW};
    let name:Vec<u16>=path.as_os_str().encode_wide().chain(Some(0)).collect();
    windows_security(|descriptor| {
        let attributes=SECURITY_ATTRIBUTES {nLength:std::mem::size_of::<SECURITY_ATTRIBUTES>() as u32,lpSecurityDescriptor:descriptor,bInheritHandle:0};
        // SAFETY: name/attributes/descriptor remain valid during creation; no inherited broad ACL window.
        if unsafe {CreateDirectoryW(name.as_ptr(),&attributes)}!=0 {Ok(())} else {
            let error=io::Error::last_os_error();if error.kind()==io::ErrorKind::AlreadyExists {Ok(())} else {Err(error)}
        }
    })
}

#[cfg(windows)]
fn validate_directory(path:&Path)->io::Result<()> {inspect_windows(path,true)}
#[cfg(windows)]
fn inspect_windows(path:&Path,directory:bool)->io::Result<()> {
    use std::os::windows::fs::OpenOptionsExt;
    use windows_sys::Win32::Storage::FileSystem::{FILE_FLAG_OPEN_REPARSE_POINT,FILE_FLAG_BACKUP_SEMANTICS};
    let file=std::fs::OpenOptions::new().read(true).custom_flags(FILE_FLAG_OPEN_REPARSE_POINT|FILE_FLAG_BACKUP_SEMANTICS).open(path)?;
    windows_security(|expected|verify_windows(&file,directory,expected))
}

#[cfg(windows)]
fn verify_windows(file:&File,directory:bool,expected:*mut std::ffi::c_void)->io::Result<()> {
    use std::{os::windows::io::AsRawHandle,ptr};
    use windows_sys::Win32::{Foundation::{LocalFree,GENERIC_ALL,GENERIC_WRITE},
        Security::{Authorization::{GetSecurityInfo,SE_FILE_OBJECT},*,},Storage::FileSystem::*};
    let metadata=file.metadata()?;
    if linked(&metadata) || (directory && !metadata.is_dir()) || (!directory && !metadata.is_file()) {return Err(unsafe_path());}
    // SAFETY: descriptors own their SID/ACL pointers throughout inspection; GetAce returns a pointer
    // into the allocated ACL, and known simple ACEs contain an inline valid SID. Unknown ACEs refuse.
    unsafe {
        let mut info:BY_HANDLE_FILE_INFORMATION=std::mem::zeroed();
        if GetFileInformationByHandle(file.as_raw_handle(),&mut info)==0 {return Err(io::Error::last_os_error());}
        if !directory && info.nNumberOfLinks!=1 {return Err(unsafe_path());}
        let (mut owner,mut dacl,mut descriptor)=(ptr::null_mut(),ptr::null_mut(),ptr::null_mut());
        if GetSecurityInfo(file.as_raw_handle(),SE_FILE_OBJECT,OWNER_SECURITY_INFORMATION|DACL_SECURITY_INFORMATION,
            &mut owner,ptr::null_mut(),&mut dacl,ptr::null_mut(),&mut descriptor)!=0 {return Err(unsafe_path());}
        let result=(|| {
            let mut user=ptr::null_mut();let mut defaulted=0;
            if GetSecurityDescriptorOwner(expected,&mut user,&mut defaulted)==0 || owner.is_null() || EqualSid(owner,user)==0 || dacl.is_null() {return Err(unsafe_path());}
            if directory {
                let writes=FILE_WRITE_DATA|FILE_APPEND_DATA|FILE_WRITE_EA|FILE_WRITE_ATTRIBUTES|FILE_DELETE_CHILD|DELETE|WRITE_DAC|WRITE_OWNER|GENERIC_ALL|GENERIC_WRITE;
                for index in 0..(*dacl).AceCount {
                    let mut ace=ptr::null_mut();if GetAce(dacl,u32::from(index),&mut ace)==0 {return Err(unsafe_path());}
                    let header=&*ace.cast::<ACE_HEADER>();
                    // Win32 ACCESS_DENIED_ACE_TYPE=1 / ACCESS_ALLOWED_ACE_TYPE=0. Other ACL forms
                    // require separate qualification; do not guess whether they permit writes.
                    if header.AceType==1 {continue;}
                    if header.AceType!=0 {return Err(unsafe_path());}
                    let ace=&*ace.cast::<ACCESS_ALLOWED_ACE>();let sid=(&ace.SidStart as *const u32).cast_mut().cast();
                    // Administrators/SYSTEM are privileged outside the same-user boundary (D22).
                    if ace.Mask&writes!=0 && EqualSid(sid,user)==0 && IsWellKnownSid(sid,WinLocalSystemSid)==0 && IsWellKnownSid(sid,WinBuiltinAdministratorsSid)==0 {return Err(unsafe_path());}
                }
            }
            Ok(())
        })();
        LocalFree(descriptor);result
    }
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
            FILE_FLAG_OPEN_REPARSE_POINT, WRITE_DAC, WRITE_OWNER},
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
            FILE_SHARE_READ|FILE_SHARE_WRITE|FILE_SHARE_DELETE,&attributes,OPEN_ALWAYS,FILE_ATTRIBUTE_NORMAL|FILE_FLAG_OPEN_REPARSE_POINT,ptr::null_mut());
        let result = if handle == INVALID_HANDLE_VALUE { Err(io::Error::last_os_error()) } else {
            let file = File::from_raw_handle(handle);
            match verify_windows(&file,false,descriptor) {
                Err(error)=>Err(error),
                Ok(())=>if SetKernelObjectSecurity(file.as_raw_handle(),OWNER_SECURITY_INFORMATION|DACL_SECURITY_INFORMATION|PROTECTED_DACL_SECURITY_INFORMATION,descriptor)==0 {Err(io::Error::last_os_error())} else {Ok(file)},
            }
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
