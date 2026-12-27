//! Isolated synthetic fixture volume. Never point this executable at production data.
use std::{ffi::c_void, path::PathBuf, sync::{Arc, Mutex}};
use vsfs_cache::{Cache, Generation};
use winfsp::{filesystem::*, host::{FileSystemHost, VolumeParams}, FspError, U16CStr};
const CONTENT: &[u8] = b"vsFS cached fixture\n";
fn status(n: u32) -> FspError { FspError::NTSTATUS(n as i32) }
struct Open { root: bool, dir: DirBuffer, lease: Mutex<Option<Arc<Generation>>> }
struct Fixture { source: PathBuf, cache: Arc<Cache>, security: Vec<u8> }
impl Fixture {
    fn node(name: &U16CStr) -> winfsp::Result<bool> {
        match name.to_string_lossy().to_ascii_lowercase().as_str() {
            "\\" => Ok(true), "\\fixture.bin" => Ok(false), _ => Err(status(0xc0000034))
        }
    }
    fn info(root: bool) -> FileInfo {
        FileInfo { file_attributes: if root {16} else {1}, file_size: if root {0} else {CONTENT.len() as u64},
            allocation_size: if root {0} else {4096}, index_number: if root {1} else {2}, ..Default::default() }
    }
    fn security(&self, buffer: Option<&mut [c_void]>) -> winfsp::Result<u64> {
        if let Some(buffer) = buffer {
            if buffer.len() < self.security.len() { return Err(status(0xc0000023)); }
            // WinFsp exposes the security descriptor as a byte-sized c_void slice.
            unsafe { std::ptr::copy_nonoverlapping(self.security.as_ptr(), buffer.as_mut_ptr().cast::<u8>(), self.security.len()); }
        }
        Ok(self.security.len() as u64)
    }
}
impl FileSystemContext for Fixture {
    type FileContext = Open;
    fn get_security_by_name(&self, name: &U16CStr, buffer: Option<&mut [c_void]>, _: impl FnOnce(&U16CStr)->Option<FileSecurity>) -> winfsp::Result<FileSecurity> {
        let root = Self::node(name)?;
        if let Some(buffer) = buffer {
            self.security(Some(buffer))?;
        }
        Ok(FileSecurity { reparse: false, attributes: Self::info(root).file_attributes, sz_security_descriptor: self.security.len() as u64 })
    }
    fn open(&self, name: &U16CStr, options: u32, access: u32, info: &mut OpenFileInfo) -> winfsp::Result<Open> {
        let root = Self::node(name)?;
        if access & (0x2|0x4|0x10|0x100|0x10000|0x40000|0x80000) != 0 || options & 0x1000 != 0 { return Err(status(0xc00000a2)); }
        if root && options & 0x40 != 0 { return Err(status(0xc00000ba)); }
        if !root && options & 1 != 0 { return Err(status(0xc0000103)); }
        *info.as_mut() = Self::info(root);
        Ok(Open { root, dir: DirBuffer::new(), lease: Mutex::new(None) })
    }
    fn close(&self, _: Open) {}
    fn get_file_info(&self, c: &Open, info: &mut FileInfo) -> winfsp::Result<()> { *info=Self::info(c.root); Ok(()) }
    fn get_security(&self, _: &Open, buffer: Option<&mut [c_void]>) -> winfsp::Result<u64> { self.security(buffer) }
    fn get_volume_info(&self, info: &mut VolumeInfo) -> winfsp::Result<()> { info.total_size=4096; info.free_size=0; Ok(()) }
    fn flush(&self, c: Option<&Open>, info: &mut FileInfo) -> winfsp::Result<()> { if let Some(c)=c { *info=Self::info(c.root); } Ok(()) }
    fn read_directory(&self, c: &Open, _: Option<&U16CStr>, marker: DirMarker, buffer: &mut [u8]) -> winfsp::Result<u32> {
        if !c.root { return Err(status(0xc0000103)); }
        match c.dir.acquire(marker.is_none(), None) {
            Ok(lock) => { let mut item=DirInfo::<255>::new(); item.set_name("fixture.bin")?;
                *item.file_info_mut()=Self::info(false); lock.write(&mut item)?; }
            Err(e) if e.to_ntstatus()==0 => (), Err(e) => return Err(e),
        }
        Ok(c.dir.read(marker, buffer))
    }
    fn read(&self, c: &Open, buffer: &mut [u8], offset: u64) -> winfsp::Result<u32> {
        if c.root { return Err(status(0xc00000ba)); }
        if buffer.is_empty() { return Ok(0); }
        if offset >= CONTENT.len() as u64 { return Err(status(0xc0000011)); }
        let mut lease=c.lease.lock().map_err(|_| status(0xc00000e9))?;
        if lease.is_none() {
            *lease=Some(self.cache.acquire("fixture-v1", &self.source, |p| {
                if std::fs::read(p)? == CONTENT { Ok(()) } else { Err(std::io::Error::other("fixture mismatch")) }
            })?);
        }
        let n=lease.as_ref().unwrap().read_at(buffer,offset)?;
        eprintln!("read bytes={n} fills={}",self.cache.fills());
        Ok(n as u32)
    }
}
#[link(name="advapi32")]
unsafe extern "system" { fn ConvertStringSecurityDescriptorToSecurityDescriptorW(s:*const u16, revision:u32, result:*mut *mut c_void, size:*mut u32)->i32; }
#[link(name="kernel32")]
unsafe extern "system" { fn LocalFree(p:*mut c_void)->*mut c_void; fn GetLogicalDrives()->u32; }
fn main() -> Result<(), Box<dyn std::error::Error>> {
    let _init=winfsp::winfsp_init_or_die();
    let root=PathBuf::from(std::env::args_os().nth(1).ok_or("provide new isolated fixture directory")?);
    let letter=std::env::args().nth(2).unwrap_or_else(|| "V:".into()).to_ascii_uppercase();
    if letter.len()!=2 || !letter.as_bytes()[0].is_ascii_uppercase() || !letter.ends_with(':') { return Err("drive must be a letter such as V:".into()); }
    if unsafe { GetLogicalDrives() } & (1 << (letter.as_bytes()[0]-b'A')) != 0 { return Err(format!("{letter} is already occupied").into()); }
    std::fs::create_dir(&root)?;
    let source=root.join("source.bin"); std::fs::write(&source,CONTENT)?;
    let cache=Arc::new(Cache::create(&root.join("hot"),4096)?);
    let mut ptr=std::ptr::null_mut(); let mut size=0;
    let sddl:Vec<u16>="O:BAG:BAD:P(A;;0x1200a9;;;WD)".encode_utf16().chain(Some(0)).collect();
    let security=unsafe {
        if ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl.as_ptr(),1,&mut ptr,&mut size)==0 { return Err(std::io::Error::last_os_error().into()); }
        let bytes=std::slice::from_raw_parts(ptr.cast::<u8>(),size as usize).to_vec(); LocalFree(ptr); bytes
    };
    let mut params=VolumeParams::new(); params.filesystem_name("vsFS-fixture").sector_size(512).sectors_per_allocation_unit(8).case_preserved_names(true).unicode_on_disk(true).persistent_acls(true).read_only_volume(true).pass_query_directory_pattern(false);
    let mut host: FileSystemHost<Fixture>=FileSystemHost::new(params,Fixture {source,cache,security})?;
    host.mount(std::ffi::OsStr::new(&letter))?; host.start()?;
    let mount=PathBuf::from(format!("{letter}\\"));
    if let Err(e) = std::fs::read_dir(&mount).and_then(|entries| entries.collect::<Result<Vec<_>,_>>()) {
        host.stop(); host.unmount(); return Err(format!("Drive mounted but readiness check failed: {e}").into());
    }
    println!("READY {} (read-only fixture)",mount.display());
    let mut line=String::new(); std::io::stdin().read_line(&mut line)?;
    host.stop(); host.unmount(); Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn metadata_is_lazy_and_repeated_reads_use_one_fill() {
        let _init=winfsp::winfsp_init_or_die();
        let root=std::env::temp_dir().join(format!("vsfs-adapter-{}",std::process::id()));
        std::fs::create_dir(&root).unwrap();
        let source=root.join("source"); std::fs::write(&source,CONTENT).unwrap();
        let cache=Arc::new(Cache::create(&root.join("hot"),4096).unwrap());
        let fs=Fixture { source, cache:cache.clone(), security:vec![] };
        let c=Open {root:false,dir:DirBuffer::new(),lease:Mutex::new(None)};
        let mut info=FileInfo::default(); fs.get_file_info(&c,&mut info).unwrap();
        assert_eq!(info.file_size,CONTENT.len() as u64); assert_eq!(cache.fills(),0);
        for _ in 0..2 { let mut buffer=[0;CONTENT.len()]; assert_eq!(fs.read(&c,&mut buffer,0).unwrap(),CONTENT.len() as u32); assert_eq!(&buffer,CONTENT); }
        assert_eq!(cache.fills(),1);
        fs.cleanup(&c,None,0);
        assert!(c.lease.lock().unwrap().is_some());
        fs.close(c); drop(fs); drop(cache);
        std::fs::remove_dir_all(root).unwrap();
    }
}
