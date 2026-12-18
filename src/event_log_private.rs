//! Owner-only recorder files. Worker-only; failure disables recording rather than widening access.
use std::{fs::File,io,path::Path};

#[cfg(unix)]
pub(super) fn private_file(path:&Path)->io::Result<File> {
    use std::os::unix::fs::{OpenOptionsExt,PermissionsExt};
    let file=std::fs::OpenOptions::new().read(true).write(true).create(true).truncate(false)
        .mode(0o600).custom_flags(libc::O_NOFOLLOW).open(path)?;
    if !file.metadata()?.is_file() {return Err(io::Error::other("recorder destination is not a file"));}
    file.set_permissions(std::fs::Permissions::from_mode(0o600))?;Ok(file)
}

#[cfg(windows)]
pub(super) fn private_file(path:&Path)->io::Result<File> {
    use std::{os::windows::{ffi::OsStrExt,io::FromRawHandle},ptr};
    use windows_sys::Win32::{Foundation::{CloseHandle,INVALID_HANDLE_VALUE,LocalFree,GENERIC_READ,GENERIC_WRITE},Security::{Authorization::{ConvertSidToStringSidW,ConvertStringSecurityDescriptorToSecurityDescriptorW},GetTokenInformation,TokenUser,TOKEN_QUERY,TOKEN_USER,SECURITY_ATTRIBUTES,SetKernelObjectSecurity,DACL_SECURITY_INFORMATION,OWNER_SECURITY_INFORMATION,PROTECTED_DACL_SECURITY_INFORMATION},Storage::FileSystem::{CreateFileW,FILE_SHARE_READ,FILE_SHARE_WRITE,FILE_SHARE_DELETE,OPEN_ALWAYS,FILE_ATTRIBUTE_NORMAL,FILE_FLAG_OPEN_REPARSE_POINT,FILE_ATTRIBUTE_REPARSE_POINT,GetFileInformationByHandle,BY_HANDLE_FILE_INFORMATION,WRITE_DAC,WRITE_OWNER},System::Threading::{GetCurrentProcess,OpenProcessToken}};
    // Match transport's TokenUser (not default/group owner) construction. All buffers/handles stay live
    // until their native consumers finish; no descriptor or token enters a diagnostic record.
    unsafe {
        let mut token=ptr::null_mut();if OpenProcessToken(GetCurrentProcess(),TOKEN_QUERY,&mut token)==0 {return Err(io::Error::last_os_error());}
        let mut size=0;GetTokenInformation(token,TokenUser,ptr::null_mut(),0,&mut size);
        let mut storage=vec![0usize;(size as usize).div_ceil(std::mem::size_of::<usize>())];
        if GetTokenInformation(token,TokenUser,storage.as_mut_ptr().cast(),size,&mut size)==0 {CloseHandle(token);return Err(io::Error::last_os_error());}CloseHandle(token);
        let user=&*storage.as_ptr().cast::<TOKEN_USER>();let mut sid=ptr::null_mut();
        if ConvertSidToStringSidW(user.User.Sid,&mut sid)==0 {return Err(io::Error::last_os_error());}
        let mut len=0;while *sid.add(len)!=0 {len+=1;}
        let text=String::from_utf16_lossy(std::slice::from_raw_parts(sid,len));LocalFree(sid.cast());
        let sddl=format!("O:{text}D:P(A;;GA;;;{text})").encode_utf16().chain(Some(0)).collect::<Vec<_>>();
        let mut descriptor=ptr::null_mut();if ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl.as_ptr(),1,&mut descriptor,ptr::null_mut())==0 {return Err(io::Error::last_os_error());}
        let attributes=SECURITY_ATTRIBUTES {nLength:std::mem::size_of::<SECURITY_ATTRIBUTES>() as u32,lpSecurityDescriptor:descriptor,bInheritHandle:0};
        let name=path.as_os_str().encode_wide().chain(Some(0)).collect::<Vec<_>>();
        let handle=CreateFileW(name.as_ptr(),GENERIC_READ|GENERIC_WRITE|WRITE_DAC|WRITE_OWNER,FILE_SHARE_READ|FILE_SHARE_WRITE|FILE_SHARE_DELETE,&attributes,OPEN_ALWAYS,FILE_ATTRIBUTE_NORMAL|FILE_FLAG_OPEN_REPARSE_POINT,ptr::null_mut());
        if handle==INVALID_HANDLE_VALUE {LocalFree(descriptor);return Err(io::Error::last_os_error());}
        let file=File::from_raw_handle(handle);
        let mut info:BY_HANDLE_FILE_INFORMATION=std::mem::zeroed();
        if GetFileInformationByHandle(handle,&mut info)==0 || info.dwFileAttributes&FILE_ATTRIBUTE_REPARSE_POINT!=0 {LocalFree(descriptor);return Err(io::Error::other("invalid recorder destination"));}
        let secured=SetKernelObjectSecurity(handle,OWNER_SECURITY_INFORMATION|DACL_SECURITY_INFORMATION|PROTECTED_DACL_SECURITY_INFORMATION,descriptor);LocalFree(descriptor);
        if secured==0 {return Err(io::Error::last_os_error());}Ok(file)
    }
}
