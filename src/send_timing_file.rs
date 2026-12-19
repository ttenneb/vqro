//! Execution-host timing logs (bridge-timing.log, client-timing.log). Detached worker only.
//! Every operation is bound to one verified private directory handle through the shared
//! src/diagnostic_files.rs mechanism (the same one the flight recorder uses): no pathname
//! re-resolution after setup, no symlink or reparse-point following, user-only creation,
//! and existing permissions only ever tightened (Windows ACLs are never replaced).
use std::{fs::File,io,path::Path};
use crate::diagnostic_files::Directory as Private;

const BRIDGE:[&str;3]=["bridge-timing.log","bridge-timing.log.1","bridge-timing.log.lock"];
const CLIENT:[&str;3]=["client-timing.log","client-timing.log.1","client-timing.log.lock"];

pub(super) struct Directory {private:Private,names:&'static [&'static str;3]}
impl Directory {
    /// `path` names the active log; its parent becomes the verified directory.
    fn open(path:&Path,names:&'static [&'static str;3])->io::Result<Self> {
        let refused=||io::Error::new(io::ErrorKind::PermissionDenied,"unsafe diagnostic destination");
        if path.file_name().and_then(|n|n.to_str())!=Some(names[0]) {return Err(refused());}
        let parent=path.parent().filter(|p|!p.as_os_str().is_empty()).ok_or_else(refused)?;
        Ok(Self{private:Private::new(parent,names)?,names})
    }
    pub(super) fn new(path:&Path)->io::Result<Self> {Self::open(path,&BRIDGE)}
    pub(super) fn client(path:&Path)->io::Result<Self> {Self::open(path,&CLIENT)}
    pub(super) fn validate(&self)->io::Result<()> {self.private.validate()}
    pub(super) fn lock_file(&self)->io::Result<File> {self.private.open_file(self.names[2],true,false)}
}
impl crate::ext_log::Destination for Directory {
    fn open(&self)->io::Result<File> {self.private.open_file(self.names[0],true,true)}
    fn trim(&self,file:&File)->io::Result<()> {
        // This is the SAME verified write-capable handle, including on Windows. Never reopen a path.
        file.set_len(crate::ext_log::LOG_BYTES)
    }
    fn remove_backup(&self)->io::Result<()> {self.private.remove_file(self.names[1])}
    fn rotate(&self)->io::Result<()> {self.private.rename_file(self.names[0],self.names[1])}
}
