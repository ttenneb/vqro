//! Private, directory-handle-bound diagnostic storage and offline readers.
//! Mutations belong only to detached workers; open_existing/read_file never mutate.
//! Shared from the reviewed bridge timing directory implementation; no pathname mutations after setup.
//! Windows relative opens: learn.microsoft.com/windows/win32/api/winternl/nf-winternl-ntcreatefile
//! Relative rename: learn.microsoft.com/windows/win32/api/winbase/ns-winbase-file_rename_info
use std::{fs::File,io,path::{Path,PathBuf,Component}};

fn refused()->io::Error {io::Error::new(io::ErrorKind::PermissionDenied,"unsafe diagnostic destination")}
fn linked(metadata:&std::fs::Metadata)->bool {
    #[cfg(unix)] {metadata.file_type().is_symlink()}
    #[cfg(windows)] {
        use std::os::windows::fs::MetadataExt;
        metadata.file_attributes()&windows_sys::Win32::Storage::FileSystem::FILE_ATTRIBUTE_REPARSE_POINT!=0
    }
}

pub(crate) struct Directory {handle:File,names:&'static [&'static str]}
impl Directory {
    /// Offline reader: no creation, permission repair, write access or pathname re-resolution.
    pub(crate) fn open_existing(root:&Path,names:&'static [&'static str])->io::Result<Self> {
        if names.iter().any(|name|name.is_empty()||name.contains(['/', '\\', '\0'])||*name=="."||*name=="..") {return Err(refused());}
        let absolute=if root.is_absolute(){root.to_path_buf()}else{std::env::current_dir()?.join(root)};
        let handle=open_directory_chain(&absolute)?;
        #[cfg(unix)] {
            use std::os::unix::fs::MetadataExt;
            let metadata=handle.metadata()?;
            if metadata.uid()!=unsafe{libc::geteuid()} || metadata.mode()&0o022!=0 {return Err(refused());}
        }
        #[cfg(windows)] windows_security(|descriptor|verify_windows(&handle,true,descriptor))?;
        Ok(Self {handle,names})
    }
    pub(crate) fn read_file(&self,name:&str)->io::Result<File> {self.open_file(name,false,false)}
    pub(crate) fn new(root:&Path,names:&'static [&'static str])->io::Result<Self> {
        if names.iter().any(|name|name.is_empty()||name.contains(['/', '\\', '\0'])||*name=="."||*name=="..") {return Err(refused());}
        let parent=if root.is_absolute(){root.to_path_buf()}else{std::env::current_dir()?.join(root)};
        // Only directory creation uses paths. No diagnostic entry is opened until the final directory
        // handle is verified. After that, ancestor replacement cannot redirect any entry operation.
        let mut current=PathBuf::new();
        for part in parent.components() {
            if matches!(part,Component::ParentDir){return Err(refused());}
            current.push(part.as_os_str());
            let metadata=match std::fs::symlink_metadata(&current) {
                Ok(metadata)=>metadata,
                Err(error) if error.kind()==io::ErrorKind::NotFound=>{create_directory(&current)?;std::fs::symlink_metadata(&current)?},
                Err(error)=>return Err(error),
            };
            if linked(&metadata)||!metadata.is_dir(){return Err(refused());}
        }
        #[cfg(unix)]
        let handle={
            use std::os::unix::fs::{OpenOptionsExt,MetadataExt};
            let file=std::fs::OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW|libc::O_DIRECTORY|libc::O_CLOEXEC).open(&parent)?;
            let metadata=file.metadata()?;
            if !metadata.is_dir()||metadata.uid()!=unsafe{libc::geteuid()}||metadata.mode()&0o022!=0{return Err(refused());}
            file
        };
        #[cfg(windows)]
        let handle={
            use std::os::windows::fs::OpenOptionsExt;
            use windows_sys::Win32::Storage::FileSystem::{FILE_FLAG_OPEN_REPARSE_POINT,FILE_FLAG_BACKUP_SEMANTICS,FILE_GENERIC_READ,FILE_GENERIC_WRITE,FILE_GENERIC_EXECUTE};
            let file=std::fs::OpenOptions::new().access_mode(FILE_GENERIC_READ|FILE_GENERIC_WRITE|FILE_GENERIC_EXECUTE).custom_flags(FILE_FLAG_OPEN_REPARSE_POINT|FILE_FLAG_BACKUP_SEMANTICS).open(&parent)?;
            windows_security(|descriptor|verify_windows(&file,true,descriptor))?;file
        };
        let directory=Self{handle,names};directory.validate()?;Ok(directory)
    }
    pub(crate) fn validate(&self)->io::Result<()> {
        for name in self.names {
            match self.open_name(name,false,false) {
                Ok(_)=>{},Err(error) if error.kind()==io::ErrorKind::NotFound=>{},Err(error)=>return Err(error),
            }
        }
        Ok(())
    }
    pub(crate) fn open_file(&self,name:&str,create:bool,append:bool)->io::Result<File> {
        if !self.names.contains(&name){return Err(refused());}self.open_name(name,create,append)
    }

    #[cfg(unix)]
    fn open_name(&self,name:&str,create:bool,append:bool)->io::Result<File> {
        use std::{ffi::CString,os::{fd::{AsRawFd,FromRawFd},unix::fs::{MetadataExt,PermissionsExt}}};
        let name=CString::new(name).map_err(|_|refused())?;
        let flags=libc::O_NOFOLLOW|libc::O_NONBLOCK|libc::O_CLOEXEC
            |if create{libc::O_RDWR|libc::O_CREAT}else{libc::O_RDONLY}
            |if append{libc::O_APPEND}else{0};
        // SAFETY: owned directory descriptor and fixed leaf name; O_NOFOLLOW prevents leaf traversal.
        let fd=unsafe{libc::openat(self.handle.as_raw_fd(),name.as_ptr(),flags,0o600)};
        if fd<0{return Err(io::Error::last_os_error());}
        let file=unsafe{File::from_raw_fd(fd)};let metadata=file.metadata()?;
        if !metadata.is_file()||metadata.uid()!=unsafe{libc::geteuid()}||metadata.nlink()!=1{return Err(refused());}
        if create {
            // Parent-approved legacy repair: strictly remove permissions, never add any existing bit.
            let tightened=metadata.mode()&0o600;
            if metadata.mode()&0o7777!=tightened {file.set_permissions(std::fs::Permissions::from_mode(tightened))?;}
        }
        Ok(file)
    }

    #[cfg(windows)]
    fn open_name(&self,name:&str,create:bool,append:bool)->io::Result<File> {self.open_mode(name,create,append,create)}
    #[cfg(windows)]
    fn open_name_for_mutation(&self,name:&str)->io::Result<File> {self.open_mode(name,false,false,true)}
    #[cfg(windows)]
    fn open_mode(&self,name:&str,create:bool,append:bool,mutate:bool)->io::Result<File> {
        use std::{os::windows::io::{AsRawHandle,FromRawHandle},ptr};
        use windows_sys::{Wdk::{Foundation::OBJECT_ATTRIBUTES,Storage::FileSystem::{NtCreateFile,FILE_OPEN,FILE_OPEN_IF,FILE_NON_DIRECTORY_FILE,FILE_OPEN_REPARSE_POINT,FILE_SYNCHRONOUS_IO_NONALERT}},Win32::{Foundation::{UNICODE_STRING,OBJ_CASE_INSENSITIVE,RtlNtStatusToDosError},Storage::FileSystem::{FILE_GENERIC_READ,FILE_GENERIC_WRITE,FILE_SHARE_READ,FILE_SHARE_WRITE,FILE_SHARE_DELETE,FILE_ATTRIBUTE_NORMAL,DELETE},System::IO::IO_STATUS_BLOCK}};
        let mut name:Vec<u16>=name.encode_utf16().collect();
        let length=u16::try_from(name.len()*2).map_err(|_|refused())?;
        let name=UNICODE_STRING{Length:length,MaximumLength:length,Buffer:name.as_mut_ptr()};
        windows_security(|descriptor| {
            let attributes=OBJECT_ATTRIBUTES{Length:std::mem::size_of::<OBJECT_ATTRIBUTES>() as u32,
                RootDirectory:self.handle.as_raw_handle(),ObjectName:&name,Attributes:OBJ_CASE_INSENSITIVE,
                SecurityDescriptor:descriptor.cast(),SecurityQualityOfService:ptr::null()};
            let mut status:IO_STATUS_BLOCK=unsafe{std::mem::zeroed()};let mut handle=ptr::null_mut();
            // SAFETY: NtCreateFile resolves this single leaf RELATIVE to the retained directory handle.
            // The descriptor makes newly created files private at creation. Existing ACLs are not replaced.
            let result=unsafe{NtCreateFile(&mut handle,FILE_GENERIC_READ|if mutate{FILE_GENERIC_WRITE|DELETE}else{0},
                &attributes,&mut status,ptr::null(),FILE_ATTRIBUTE_NORMAL,FILE_SHARE_READ|FILE_SHARE_WRITE|FILE_SHARE_DELETE,
                if create{FILE_OPEN_IF}else{FILE_OPEN},FILE_NON_DIRECTORY_FILE|FILE_OPEN_REPARSE_POINT|FILE_SYNCHRONOUS_IO_NONALERT,ptr::null(),0)};
            if result<0{return Err(io::Error::from_raw_os_error(unsafe{RtlNtStatusToDosError(result)} as i32));}
            let mut file=unsafe{File::from_raw_handle(handle)};verify_windows(&file,false,descriptor)?;
            if append {use std::io::{Seek,SeekFrom};file.seek(SeekFrom::End(0))?;}
            Ok(file)
        })
    }
}
impl Directory {
    #[cfg(unix)]
    pub(crate) fn remove_file(&self,name:&str)->io::Result<()> {
        if !self.names.contains(&name){return Err(refused());}
        drop(self.open_name(name,false,false)?);
        use std::{ffi::CString,os::fd::AsRawFd};let name=CString::new(name).unwrap();
        if unsafe{libc::unlinkat(self.handle.as_raw_fd(),name.as_ptr(),0)}==0{Ok(())}else{Err(io::Error::last_os_error())}
    }
    #[cfg(unix)]
    pub(crate) fn rename_file(&self,source:&str,destination:&str)->io::Result<()> {
        if !self.names.contains(&source)||!self.names.contains(&destination){return Err(refused());}
        drop(self.open_name(source,false,false)?);
        match self.open_name(destination,false,false){Ok(file)=>drop(file),Err(e) if e.kind()==io::ErrorKind::NotFound=>{},Err(e)=>return Err(e)}
        use std::{ffi::CString,os::fd::AsRawFd};let a=CString::new(source).unwrap();let b=CString::new(destination).unwrap();
        if unsafe{libc::renameat(self.handle.as_raw_fd(),a.as_ptr(),self.handle.as_raw_fd(),b.as_ptr())}==0{Ok(())}else{Err(io::Error::last_os_error())}
    }
    #[cfg(windows)]
    pub(crate) fn remove_file(&self,name:&str)->io::Result<()> {
        if !self.names.contains(&name){return Err(refused());}
        use std::os::windows::io::AsRawHandle;
        use windows_sys::Win32::Storage::FileSystem::{SetFileInformationByHandle,FILE_DISPOSITION_INFO,FileDispositionInfo};
        // Open existing only: never create a backup as a side effect of deletion.
        let file=self.open_name_for_mutation(name)?;
        let disposition=FILE_DISPOSITION_INFO{DeleteFile:true};
        if unsafe{SetFileInformationByHandle(file.as_raw_handle(),FileDispositionInfo,(&disposition as *const FILE_DISPOSITION_INFO).cast(),std::mem::size_of_val(&disposition) as u32)}!=0{Ok(())}else{Err(io::Error::last_os_error())}
    }
    #[cfg(windows)]
    pub(crate) fn rename_file(&self,source:&str,destination:&str)->io::Result<()> {
        if !self.names.contains(&source)||!self.names.contains(&destination){return Err(refused());}
        match self.open_name(destination,false,false){Ok(file)=>drop(file),Err(e) if e.kind()==io::ErrorKind::NotFound=>{},Err(e)=>return Err(e)}
        use std::os::windows::io::AsRawHandle;
        use windows_sys::Win32::Storage::FileSystem::{SetFileInformationByHandle,FILE_RENAME_INFO,FileRenameInfo};
        let file=self.open_name_for_mutation(source)?;let name:Vec<u16>=destination.encode_utf16().collect();
        let size=std::mem::offset_of!(FILE_RENAME_INFO,FileName)+(name.len()+1)*2;
        // u64 allocation provides alignment for the variable-size FILE_RENAME_INFO header.
        let mut buffer=vec![0u64;size.div_ceil(8)];let info=buffer.as_mut_ptr().cast::<FILE_RENAME_INFO>();
        // SAFETY: buffer is aligned and sized for header + UTF-16 filename; rename destination is
        // relative to the same retained directory, not a freshly resolved ancestor pathname.
        unsafe{
            (*info).RootDirectory=self.handle.as_raw_handle();(*info).FileNameLength=(name.len()*2) as u32;
            std::ptr::copy_nonoverlapping(name.as_ptr(),(*info).FileName.as_mut_ptr(),name.len());
            if SetFileInformationByHandle(file.as_raw_handle(),FileRenameInfo,info.cast(),size as u32)!=0{Ok(())}else{Err(io::Error::last_os_error())}
        }
    }
}

#[cfg(unix)]
fn open_directory_chain(path:&Path)->io::Result<File> {
    use std::{ffi::CString,os::{fd::{AsRawFd,FromRawFd},unix::ffi::OsStrExt},os::unix::fs::OpenOptionsExt};
    let flags=libc::O_RDONLY|libc::O_DIRECTORY|libc::O_NOFOLLOW|libc::O_NONBLOCK|libc::O_CLOEXEC;
    let mut directory=std::fs::OpenOptions::new().read(true).custom_flags(flags).open("/")?;
    for component in path.components() {
        match component {
            Component::RootDir|Component::CurDir=>{},
            Component::Normal(name)=>{
                let name=CString::new(name.as_bytes()).map_err(|_|refused())?;
                // Each ancestor is opened relative to the preceding verified directory handle.
                let fd=unsafe{libc::openat(directory.as_raw_fd(),name.as_ptr(),flags)};
                if fd<0{return Err(io::Error::last_os_error());}
                directory=unsafe{File::from_raw_fd(fd)};
            },
            _=>return Err(refused()),
        }
    }
    Ok(directory)
}
#[cfg(windows)]
fn open_directory_chain(path:&Path)->io::Result<File> {
    use std::{os::windows::{fs::OpenOptionsExt,ffi::OsStrExt,io::{AsRawHandle,FromRawHandle}},ptr};
    use windows_sys::{Wdk::{Foundation::OBJECT_ATTRIBUTES,Storage::FileSystem::{NtCreateFile,FILE_OPEN,FILE_DIRECTORY_FILE,FILE_OPEN_REPARSE_POINT,FILE_SYNCHRONOUS_IO_NONALERT}},Win32::{Foundation::{UNICODE_STRING,OBJ_CASE_INSENSITIVE,RtlNtStatusToDosError},Storage::FileSystem::{FILE_GENERIC_READ,FILE_GENERIC_EXECUTE,FILE_SHARE_READ,FILE_SHARE_WRITE,FILE_SHARE_DELETE,FILE_FLAG_OPEN_REPARSE_POINT,FILE_FLAG_BACKUP_SEMANTICS,FILE_ATTRIBUTE_NORMAL},System::IO::IO_STATUS_BLOCK}};
    let mut base=PathBuf::new();let mut leaves=Vec::new();
    for component in path.components() {match component {
        Component::Prefix(_) | Component::RootDir=>base.push(component.as_os_str()),
        Component::CurDir=>{},Component::Normal(name)=>leaves.push(name),_=>return Err(refused()),
    }}
    let mut directory=std::fs::OpenOptions::new().access_mode(FILE_GENERIC_READ|FILE_GENERIC_EXECUTE)
        .share_mode(FILE_SHARE_READ|FILE_SHARE_WRITE|FILE_SHARE_DELETE)
        .custom_flags(FILE_FLAG_OPEN_REPARSE_POINT|FILE_FLAG_BACKUP_SEMANTICS).open(base)?;
    if linked(&directory.metadata()?)||!directory.metadata()?.is_dir(){return Err(refused());}
    for leaf in leaves {
        let mut units:Vec<u16>=leaf.encode_wide().collect();let length=u16::try_from(units.len()*2).map_err(|_|refused())?;
        let name=UNICODE_STRING{Length:length,MaximumLength:length,Buffer:units.as_mut_ptr()};
        let attributes=OBJECT_ATTRIBUTES{Length:std::mem::size_of::<OBJECT_ATTRIBUTES>() as u32,RootDirectory:directory.as_raw_handle(),ObjectName:&name,Attributes:OBJ_CASE_INSENSITIVE,SecurityDescriptor:ptr::null_mut(),SecurityQualityOfService:ptr::null()};
        let mut status:IO_STATUS_BLOCK=unsafe{std::mem::zeroed()};let mut handle=ptr::null_mut();
        let result=unsafe{NtCreateFile(&mut handle,FILE_GENERIC_READ|FILE_GENERIC_EXECUTE,&attributes,&mut status,ptr::null(),FILE_ATTRIBUTE_NORMAL,FILE_SHARE_READ|FILE_SHARE_WRITE|FILE_SHARE_DELETE,FILE_OPEN,FILE_DIRECTORY_FILE|FILE_OPEN_REPARSE_POINT|FILE_SYNCHRONOUS_IO_NONALERT,ptr::null(),0)};
        if result<0{return Err(io::Error::from_raw_os_error(unsafe{RtlNtStatusToDosError(result)} as i32));}
        directory=unsafe{File::from_raw_handle(handle)};
        if linked(&directory.metadata()?)||!directory.metadata()?.is_dir(){return Err(refused());}
    }
    Ok(directory)
}
#[cfg(unix)]
fn create_directory(path:&Path)->io::Result<()> {
    use std::os::unix::fs::DirBuilderExt;
    match std::fs::DirBuilder::new().mode(0o700).create(path){Err(error) if error.kind()==io::ErrorKind::AlreadyExists=>Ok(()),result=>result}
}
#[cfg(windows)]
fn windows_security<T>(work:impl FnOnce(*mut std::ffi::c_void)->io::Result<T>)->io::Result<T> {
    use std::ptr;use windows_sys::Win32::{Foundation::LocalFree,Security::Authorization::ConvertStringSecurityDescriptorToSecurityDescriptorW};
    let sddl=crate::transport::user_only_sddl()?;
    unsafe{
        let mut descriptor=ptr::null_mut();
        if ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl.as_ptr(),1,&mut descriptor,ptr::null_mut())==0{return Err(io::Error::last_os_error());}
        let result=work(descriptor);LocalFree(descriptor);result
    }
}
#[cfg(windows)]
fn create_directory(path:&Path)->io::Result<()> {
    use std::os::windows::ffi::OsStrExt;use windows_sys::Win32::{Security::SECURITY_ATTRIBUTES,Storage::FileSystem::CreateDirectoryW};
    let name:Vec<u16>=path.as_os_str().encode_wide().chain(Some(0)).collect();
    windows_security(|descriptor|{
        let attributes=SECURITY_ATTRIBUTES{nLength:std::mem::size_of::<SECURITY_ATTRIBUTES>() as u32,lpSecurityDescriptor:descriptor,bInheritHandle:0};
        if unsafe{CreateDirectoryW(name.as_ptr(),&attributes)}!=0{Ok(())}else{let error=io::Error::last_os_error();if error.kind()==io::ErrorKind::AlreadyExists{Ok(())}else{Err(error)}}
    })
}
// Keep the ACL admission predicate executable in portable unit tests as well as native inspection.
#[cfg(any(windows,test))]
fn unsafe_grant(directory:bool,mask:u32,writes:u32,owner:bool,privileged:bool)->bool {
    (!directory||mask&writes!=0)&&!owner&&!privileged
}
#[cfg(windows)]
fn verify_windows(file:&File,directory:bool,expected:*mut std::ffi::c_void)->io::Result<()> {
    use std::{os::windows::io::AsRawHandle,ptr};
    use windows_sys::Win32::{Foundation::{LocalFree,GENERIC_ALL,GENERIC_WRITE},Security::{Authorization::{GetSecurityInfo,SE_FILE_OBJECT},*},Storage::FileSystem::*};
    let metadata=file.metadata()?;
    if linked(&metadata)||(directory&&!metadata.is_dir())||(!directory&&!metadata.is_file()){return Err(refused());}
    // SAFETY: file owns the inspected handle; Windows allocates descriptor owning all ACL/SID pointers.
    unsafe{
        let mut info:BY_HANDLE_FILE_INFORMATION=std::mem::zeroed();if GetFileInformationByHandle(file.as_raw_handle(),&mut info)==0{return Err(io::Error::last_os_error());}
        if !directory&&info.nNumberOfLinks!=1{return Err(refused());}
        let(mut owner,mut dacl,mut descriptor)=(ptr::null_mut(),ptr::null_mut(),ptr::null_mut());
        if GetSecurityInfo(file.as_raw_handle(),SE_FILE_OBJECT,OWNER_SECURITY_INFORMATION|DACL_SECURITY_INFORMATION,&mut owner,ptr::null_mut(),&mut dacl,ptr::null_mut(),&mut descriptor)!=0{return Err(refused());}
        let result=(||{
            let mut user=ptr::null_mut();let mut defaulted=0;
            if GetSecurityDescriptorOwner(expected,&mut user,&mut defaulted)==0||owner.is_null()||EqualSid(owner,user)==0||dacl.is_null(){return Err(refused());}
            let writes=FILE_WRITE_DATA|FILE_APPEND_DATA|FILE_WRITE_EA|FILE_WRITE_ATTRIBUTES|FILE_DELETE_CHILD|DELETE|WRITE_DAC|WRITE_OWNER|GENERIC_ALL|GENERIC_WRITE;
            for index in 0..(*dacl).AceCount{
                let mut ace=ptr::null_mut();if GetAce(dacl,u32::from(index),&mut ace)==0{return Err(refused());}
                let header=&*ace.cast::<ACE_HEADER>();
                // Win32 simple deny=1 / allow=0. Unknown ACL forms fail closed, not guessed.
                if header.AceType==1{continue;}if header.AceType!=0{return Err(refused());}
                let ace=&*ace.cast::<ACCESS_ALLOWED_ACE>();let sid=(&ace.SidStart as *const u32).cast_mut().cast();
                // Privileged SYSTEM/Administrators are outside D22. Ordinary foreign read access is
                // also refused for files. Existing ACLs are never replaced or broadened.
                if unsafe_grant(directory,ace.Mask,writes,EqualSid(sid,user)!=0,
                    IsWellKnownSid(sid,WinLocalSystemSid)!=0||IsWellKnownSid(sid,WinBuiltinAdministratorsSid)!=0){return Err(refused());}
            }
            Ok(())
        })();LocalFree(descriptor);result
    }
}

#[cfg(test)]
mod acl_tests {
    use super::*;
    #[test]
    fn unsafe_foreign_acl_grants_are_refused_without_changing_permissions() {
        // Abstract masks exercise the production predicate, not guessed platform constants.
        let (read,write,other_write)=(1,2,4);let writes=write|other_write;
        assert!(unsafe_grant(false,read,writes,false,false),"ordinary foreign read leaks diagnostic files");
        assert!(unsafe_grant(false,write,writes,false,false));
        assert!(unsafe_grant(true,write,writes,false,false),"foreign writer can replace directory entries");
        assert!(unsafe_grant(true,other_write,writes,false,false));
        assert!(!unsafe_grant(true,read,writes,false,false),"read-only directory access grants no replacement right");
        for directory in [false,true] {
            assert!(!unsafe_grant(directory,read|writes,writes,true,false));
            assert!(!unsafe_grant(directory,read|writes,writes,false,true),"privileged SYSTEM/Admin outside D22");
        }
    }
}

#[cfg(all(test,windows))]
mod tests {
    use super::*;
    #[test]
    fn newly_created_timing_file_has_explicit_user_only_acl() {
        use std::{os::windows::io::AsRawHandle,ptr};
        use windows_sys::Win32::{Foundation::LocalFree,Security::{Authorization::{GetSecurityInfo,ConvertSecurityDescriptorToStringSecurityDescriptorW,SE_FILE_OBJECT},OWNER_SECURITY_INFORMATION,DACL_SECURITY_INFORMATION}};
        let root=tempfile::tempdir().unwrap();let directory=Directory::new(&root.path().join("private"),&["fixture.log"]).unwrap();
        let file=directory.open_file("fixture.log",true,true).unwrap();
        unsafe {
            let (mut owner,mut dacl,mut descriptor)=(ptr::null_mut(),ptr::null_mut(),ptr::null_mut());
            assert_eq!(GetSecurityInfo(file.as_raw_handle(),SE_FILE_OBJECT,OWNER_SECURITY_INFORMATION|DACL_SECURITY_INFORMATION,&mut owner,ptr::null_mut(),&mut dacl,ptr::null_mut(),&mut descriptor),0);
            assert!(!owner.is_null());assert!(!dacl.is_null());assert_eq!((*dacl).AceCount,1);
            let mut text=ptr::null_mut();assert_ne!(ConvertSecurityDescriptorToStringSecurityDescriptorW(descriptor,1,OWNER_SECURITY_INFORMATION|DACL_SECURITY_INFORMATION,&mut text,ptr::null_mut()),0);
            let mut len=0;while *text.add(len)!=0{len+=1;}
            let actual=String::from_utf16_lossy(std::slice::from_raw_parts(text,len));LocalFree(text.cast());LocalFree(descriptor);
            let expected=crate::transport::user_only_sddl().unwrap();let expected=String::from_utf16_lossy(&expected[..expected.len()-1]);
            assert!(actual.starts_with(expected.split("D:").next().unwrap()),"{actual}");
            assert!(actual.contains("D:P(A;"),"{actual}");assert!(actual.ends_with(expected.split(";;;").nth(1).unwrap()),"{actual}");
        }
    }
}
