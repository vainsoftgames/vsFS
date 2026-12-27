//! Desktop library with a private HOT write overlay.
mod stage;
mod peer;
mod baseline;
mod nfs41;
use std::{ffi::c_void,fs::{self,File,OpenOptions},io,os::windows::{ffi::OsStrExt,fs::{MetadataExt,OpenOptionsExt},io::AsRawHandle},path::{Path,PathBuf},sync::{Arc,Mutex}};
use vsfs_cache::{Cache,Generation};
use winfsp::{filesystem::*,host::{FileSystemHost,VolumeParams},FspError,U16CStr};
fn status(n:u32)->FspError{FspError::NTSTATUS(n as i32)}
#[link(name="advapi32")]
unsafe extern "system" {
 fn GetTokenInformation(token:isize,class:u32,out:*mut c_void,len:u32,needed:*mut u32)->i32;
 fn ConvertSidToStringSidW(sid:*mut c_void,out:*mut *mut u16)->i32;
 fn ConvertStringSecurityDescriptorToSecurityDescriptorW(s:*const u16,rev:u32,out:*mut *mut u8,size:*mut u32)->i32;
}
#[link(name="kernel32")]
unsafe extern "system" {
 fn LocalFree(p:*mut c_void)->*mut c_void;
 fn GetLogicalDrives()->u32;
 fn GetDriveTypeW(path:*const u16)->u32;
 fn GetDiskFreeSpaceExW(path:*const u16,free:*mut u64,total:*mut u64,unused:*mut u64)->i32;
 fn GetFileInformationByHandle(h:*mut c_void,info:*mut [u32;13])->i32;
}
fn descriptor()->io::Result<Vec<u8>> {
 // TOKEN_USER begins with a SID pointer into the caller-owned aligned buffer.
 unsafe {
 let mut token=[0usize;128]; let mut len=0;
 if GetTokenInformation(-4,1,token.as_mut_ptr().cast(),std::mem::size_of_val(&token) as u32,&mut len)==0{return Err(io::Error::last_os_error())}
 let mut sid=std::ptr::null_mut();
 if ConvertSidToStringSidW(token[0] as *mut _,&mut sid)==0{return Err(io::Error::last_os_error())}
 let user=U16CStr::from_ptr_str(sid).to_string_lossy(); LocalFree(sid.cast());
 let s:Vec<_>=format!("O:{user}G:BAD:P(A;;0x1301bf;;;{user})").encode_utf16().chain(Some(0)).collect();
 let mut ptr=std::ptr::null_mut();
 if ConvertStringSecurityDescriptorToSecurityDescriptorW(s.as_ptr(),1,&mut ptr,&mut len)==0{return Err(io::Error::last_os_error())}
 let bytes=std::slice::from_raw_parts(ptr,len as usize).to_vec();LocalFree(ptr.cast());Ok(bytes)
 }
}
fn valid(s:&str)->bool{
 !s.is_empty() && !s.ends_with([' ','.']) && !s.chars().any(|c|c<' ' || r#"\/:*?"<>|"#.contains(c))
 && !matches!(s.split('.').next().unwrap().trim_end().to_ascii_uppercase().as_str(),"CON"|"AUX"|"NUL"|"PRN"|"CONIN$"|"CONOUT$")
 && !s.to_ascii_lowercase().starts_with(".vsfs-")
}
// Hold ancestors without FILE_SHARE_DELETE during path operations. Open each
// component itself, never follow a junction or symbolic link under the root.
fn guard(path:&Path)->io::Result<File>{
 let f=OpenOptions::new().access_mode(0x80).share_mode(3).custom_flags(0x02200000).open(path)?;
 if f.metadata()?.file_attributes() & 0x400 != 0{return Err(io::ErrorKind::PermissionDenied.into())}
 Ok(f)
}
fn info(m:&fs::Metadata)->FileInfo{
 let size=if m.is_dir(){0}else{m.len()};
 FileInfo{file_attributes:if m.is_dir(){16}else{32},file_size:size,allocation_size:size.div_ceil(4096)*4096,
 creation_time:m.creation_time(),last_write_time:m.last_write_time(),change_time:m.last_write_time(),last_access_time:m.last_access_time(),..Default::default()}
}
#[cfg(test)]
mod directory_tests {
    use super::*;

    fn fill(buffer:&DirBuffer,budget:&mut DirectoryBudget)->winfsp::Result<()> {
        let lock=buffer.acquire(true,None)?;
        budget.entry(4).map_err(directory_error)?;
        let mut item=DirInfo::<255>::new();
        item.set_name("file")?;
        lock.write(&mut item)?;
        Ok(())
    }

    #[test]
    fn retained_buffers_and_failed_rewind() {
        let _init=winfsp::winfsp_init_or_die();
        let pool=Arc::new(Mutex::new(Limits{bytes:16384,entries:1}));
        let (mut a,mut b)=(None,None);
        snapshot(&mut a,&pool,true,fill).unwrap();
        snapshot(&mut a,&pool,false,|_,_|panic!("continuation rebuilt")).unwrap();
        let err=snapshot(&mut b,&pool,true,fill).unwrap_err();
        assert_eq!(err.to_ntstatus() as u32,0xc000009a);
        assert!(b.is_none());
        let err=snapshot(&mut a,&pool,true,|buffer,budget|{
            fill(buffer,budget)?;
            budget.entry(1).map_err(directory_error)
        }).unwrap_err();
        assert_eq!(err.to_ntstatus() as u32,0xc000009a);
        assert!(a.is_none());
        assert_eq!(pool.lock().unwrap().bytes,16384);
        snapshot(&mut b,&pool,false,fill).unwrap();
        drop(b);
        assert_eq!(pool.lock().unwrap().entries,1);
    }

    #[test]
    fn local_limits_and_checked_size() {
        let mut budget=DirectoryBudget::new(Arc::new(Mutex::new(MOUNT)));
        budget.limit=Limits{bytes:1024,entries:2};
        assert!(budget.entry(usize::MAX).is_err());
        budget.charge(1024,2).unwrap();
        assert!(budget.charge(1,0).is_err());
        assert!(budget.charge(0,1).is_err());
    }

    #[test]
    fn shared_bytes_released_on_close() {
        let pool=Arc::new(Mutex::new(Limits{bytes:1024,entries:8}));
        let mut first=DirectoryBudget::new(pool.clone());
        let mut second=DirectoryBudget::new(pool);
        first.entry(8).unwrap();
        assert_eq!(second.entry(8).unwrap_err().kind(),io::ErrorKind::OutOfMemory);
        drop(first);
        second.entry(8).unwrap();
    }
}
struct Node{remote:Option<nfs41::Meta>,rel:PathBuf,path:PathBuf,info:FileInfo,_guards:Vec<File>,key:String}
// One reservation spans all pages, both layers and the published buffer.
// Keep conservative temporary charges until WinFsp releases the snapshot.
#[derive(Clone, Copy)]
struct Limits { bytes:usize, entries:usize }
const LIST:Limits=Limits{bytes:64<<20,entries:65_536};
const MOUNT:Limits=Limits{bytes:256<<20,entries:262_144};
type Pool=Arc<Mutex<Limits>>;
struct DirectoryBudget { pool:Pool, limit:Limits, used:Limits }
fn exhausted()->io::Error {
    io::Error::new(io::ErrorKind::OutOfMemory,"Directory listing exceeds byte or entry budget")
}
impl DirectoryBudget {
    fn new(pool:Pool)->Self {
        Self{pool,limit:LIST,used:Limits{bytes:0,entries:0}}
    }
    fn charge(&mut self,bytes:usize,entries:usize)->io::Result<()> {
        let mut free=self.pool.lock().unwrap();
        if bytes>self.limit.bytes-self.used.bytes || entries>self.limit.entries-self.used.entries
            || bytes>free.bytes || entries>free.entries {return Err(exhausted())}
        free.bytes-=bytes;
        free.entries-=entries;
        self.used.bytes+=bytes;
        self.used.entries+=entries;
        Ok(())
    }
    fn entry(&mut self,len:usize)->io::Result<()> {
        // Allow for vector/hash table slack, metadata, lowercase keys and UTF-16.
        let bytes=len.checked_mul(12).and_then(|n|n.checked_add(512)).ok_or_else(exhausted)?;
        self.charge(bytes,1)
    }
}
impl Drop for DirectoryBudget {
    fn drop(&mut self) {
        let mut free=self.pool.lock().unwrap();
        free.bytes+=self.used.bytes;
        free.entries+=self.used.entries;
    }
}
fn directory_error(e:io::Error)->FspError {
    if e.kind()==io::ErrorKind::OutOfMemory {status(0xc000009a)} else {e.into()}
}
struct Snapshot { buffer:DirBuffer, _budget:DirectoryBudget }
fn snapshot<'a>(current:&'a mut Option<Snapshot>,pool:&Pool,reset:bool,
    fill:impl FnOnce(&DirBuffer,&mut DirectoryBudget)->winfsp::Result<()>)
    ->winfsp::Result<&'a DirBuffer> {
    if reset || current.is_none() {
        // Drop the previous allocation before reserving a replacement. Never
        // make a failed fill visible, even on a subsequent marker read.
        *current=None;
        let mut budget=DirectoryBudget::new(pool.clone());
        budget.charge(4096,0).map_err(directory_error)?;
        let buffer=DirBuffer::new();
        fill(&buffer,&mut budget)?;
        *current=Some(Snapshot{buffer,_budget:budget});
    }
    Ok(&current.as_ref().unwrap().buffer)
}
struct Open{writer:Mutex<Option<stage::Writer>>,node:Node,dir:Mutex<Option<Snapshot>>,lease:Mutex<Option<Arc<Generation>>>}
struct Library{peer:Arc<std::sync::OnceLock<peer::Peer>>,label:String,nfs:Option<Arc<Mutex<nfs41::Client>>>,root:PathBuf,cache:Arc<Cache>,sd:Vec<u8>,stage:stage::Stage,
 directories:Pool,paths:Mutex<std::collections::HashMap<PathBuf,usize>>}
impl Library{
 fn lookup(&self,name:&U16CStr)->winfsp::Result<Node>{
 let name=name.to_string().map_err(|_|status(0xc0000033))?;
 let rel=name.strip_prefix('\\').ok_or(status(0xc0000033))?;
 if let Some(client)=&self.nfs {
    if !rel.is_empty() && !rel.split('\\').all(valid){return Err(status(0xc0000033))}
    let relative=PathBuf::from(rel);
    let path=self.stage.tree.join(&relative);
    let mut guards=Vec::new();
    let mut prefix=self.stage.tree.clone();
    for part in relative.iter(){
        prefix.push(part);
        if !prefix.try_exists()?{break}
        guards.push(guard(&prefix)?);
    }
    if !rel.is_empty() && path.try_exists()?{
        return Ok(Node{remote:None,rel:relative,info:info(&path.metadata()?),path,_guards:guards,key:String::new()})
    }
    let (_,m)=client.lock().unwrap().lookup(&relative)?;
    let mut paths=self.paths.lock().unwrap();
    let next=paths.len();
    let number=paths.entry(relative.clone()).or_insert(next);
    let key=format!("nfs-{number}-{}-{}-{}",m.id,m.change,m.len);
    return Ok(Node{remote:Some(m.clone()),rel:relative,info:m.info(),path,_guards:guards,key})
 }
 let mut path=self.root.clone();let mut guards=vec![guard(&path)?];
 let mut relative=PathBuf::new();
 if !rel.is_empty(){for part in rel.split('\\'){
 if !valid(part){return Err(status(0xc0000033))}
 relative.push(part);
 let staged=self.stage.tree.join(&relative);
 path=if staged.try_exists()?{staged}else{self.root.join(&relative)};
 if !path.starts_with(&self.stage.tree) {
     let mut ancestor=self.root.clone();
     for p in relative.parent().unwrap().iter(){ancestor.push(p);guards.push(guard(&ancestor)?);}
 }
 guards.push(guard(&path)?);
 }}
 let f=guards.last().unwrap();let mut meta=info(&f.metadata()?);
 let mut id=[0u32;13];
 if unsafe{GetFileInformationByHandle(f.as_raw_handle(),&mut id)}==0{return Err(io::Error::last_os_error().into())}
 meta.index_number=(id[11] as u64)<<32|id[12] as u64;
 // Some SMB exports report identical or zero file IDs for different paths.
 let mut paths=self.paths.lock().map_err(|_|status(0xc00000e9))?;
 let next=paths.len();
 let number=paths.entry(path.clone()).or_insert(next);
 let key=format!("obj-{number}-{}-{}-{}-{}",meta.index_number,meta.creation_time,meta.last_write_time,meta.file_size);
 Ok(Node{remote:None,rel:relative,path,info:meta,_guards:guards,key})
 }
 fn security(&self,b:Option<&mut [c_void]>)->winfsp::Result<u64>{
 if let Some(b)=b{if b.len()<self.sd.len(){return Err(status(0xc0000023))}
 unsafe{std::ptr::copy_nonoverlapping(self.sd.as_ptr(),b.as_mut_ptr().cast(),self.sd.len())}}
 Ok(self.sd.len() as u64)
 }
}
impl FileSystemContext for Library{
 type FileContext=Open;
 fn get_security_by_name(&self,name:&U16CStr,b:Option<&mut [c_void]>,_:impl FnOnce(&U16CStr)->Option<FileSecurity>)->winfsp::Result<FileSecurity>{
 let node=self.lookup(name)?;
 Ok(FileSecurity{reparse:false,attributes:node.info.file_attributes,sz_security_descriptor:self.security(b)?})
 }
 fn get_security(&self,_:&Open,b:Option<&mut [c_void]>)->winfsp::Result<u64>{self.security(b)}
 fn open(&self,name:&U16CStr,options:u32,access:u32,out:&mut OpenFileInfo)->winfsp::Result<Open>{
 if access&0xc0000!=0 || options&0x1000!=0{return Err(status(0xc0000022))}
 let node=self.lookup(name)?;
 if node.info.file_attributes==16 && options&0x40!=0{return Err(status(0xc00000ba))}
 if node.info.file_attributes!=16 && options&1!=0{return Err(status(0xc0000103))}
 *out.as_mut()=node.info.clone();
 Ok(Open{writer:Mutex::new(None),node,dir:Mutex::new(None),lease:Mutex::new(None)})
 }
 fn cleanup(&self,c:&Open,_:Option<&U16CStr>,_:u32){
    // A later paging write may reopen the backing file.
    c.writer.lock().unwrap().take();
 }
 fn close(&self,_:Open){}
 fn get_file_info(&self,c:&Open,out:&mut FileInfo)->winfsp::Result<()>{*out=self.current(c)?;Ok(())}
 fn get_volume_info(&self,out:&mut VolumeInfo)->winfsp::Result<()>{
 let (total,free)=match &self.nfs{Some(n)=>n.lock().unwrap().space()?,None=>stage::space(&self.root)?};
 out.set_volume_label(&self.label);out.total_size=total;out.free_size=free;Ok(())}
 fn create(&self,name:&U16CStr,options:u32,_:u32,attrs:u32,_:Option<&[c_void]>,allocation:u64,extra:Option<&[u8]>,_:bool,out:&mut OpenFileInfo)->winfsp::Result<Open>{
 if options&0x1000!=0 || attrs&0x400!=0 || extra.is_some_and(|e|!e.is_empty()){return Err(status(0xc0000022))}
 let _lock=self.stage.gate.lock().unwrap();
 let s=name.to_string().map_err(|_|status(0xc0000033))?;
 let rel=s.strip_prefix('\\').ok_or(status(0xc0000033))?;
 if !rel.split('\\').all(valid){return Err(status(0xc0000033))}
 let rel=Path::new(rel);
 let parent=widestring::U16CString::from_str(format!("\\{}",rel.parent().unwrap().display())).unwrap();
 let dir=self.lookup(&parent)?;
 if dir.info.file_attributes!=16{return Err(status(0xc0000103))}
 let exists=match &self.nfs {
    Some(n)=>match n.lock().unwrap().lookup(rel){Ok(_)=>true,Err(e) if e.kind()==io::ErrorKind::NotFound=>false,Err(e)=>return Err(e.into())},
    None=>self.root.join(rel).try_exists()?
 };
 if exists || self.stage.tree.join(rel).try_exists()?{return Err(status(0xc0000035))}
 self.stage.reserve(allocation)?;
 let _guards=self.stage.parents(rel)?;
 let path=self.stage.tree.join(rel);
 if options&1!=0 || attrs&16!=0 {fs::create_dir(path)?;}else{File::create_new(path)?.sync_all()?;}
 self.open(name,options,0,out)
 }
 fn overwrite(&self,c:&Open,_:u32,_:bool,size:u64,_:Option<&[u8]>,out:&mut FileInfo)->winfsp::Result<()>{
 let _lock=self.stage.gate.lock().unwrap();
 self.stage.reserve(size)?;
 *out=info(&self.writable(c,true)?.file.metadata()?);Ok(())}
 fn write(&self,c:&Open,b:&[u8],offset:u64,eof:bool,constrained:bool,out:&mut FileInfo)->winfsp::Result<u32>{
 self.write_data(c,b,offset,eof,constrained,out)}
 fn set_file_size(&self,c:&Open,size:u64,alloc:bool,out:&mut FileInfo)->winfsp::Result<()>{
 let _lock=self.stage.gate.lock().unwrap();
 let writer=self.writable(c,false)?;let f=&writer.file;let len=f.metadata()?.len();
 self.stage.reserve(size.saturating_sub(len))?;
 if !alloc || size<len {f.set_len(size)?;}
 *out=info(&f.metadata()?);Ok(())}
 fn flush(&self,c:Option<&Open>,out:&mut FileInfo)->winfsp::Result<()>{
 if let Some(c)=c{
 let _lock=self.stage.gate.lock().unwrap();
 let writer=c.writer.lock().unwrap().take();
 if let Some(writer)=writer {writer.file.sync_all()?;}
 else if self.staged(c)?.is_some(){self.writable(c,false)?.file.sync_all()?;}
 *out=self.current(c)?;
 }Ok(())}
 fn read_directory(&self,c:&Open,_:Option<&U16CStr>,marker:DirMarker,b:&mut[u8])->winfsp::Result<u32>{
 if c.node.info.file_attributes!=16{return Err(status(0xc0000103))}
 let mut current=c.dir.lock().map_err(|_|status(0xc00000e9))?;
 let buffer=snapshot(&mut current,&self.directories,marker.is_none(),|buffer,budget|{
 let lock=buffer.acquire(true,None)?;
 let mut seen=std::collections::HashSet::new();
 for folder in [self.stage.tree.join(&c.node.rel),self.root.join(&c.node.rel)] {
 if let Some(n)=&self.nfs {
    if folder==self.root.join(&c.node.rel){
        let list=match n.lock().unwrap().list(&c.node.rel,budget){
            Ok(l)=>l,Err(e) if e.kind()==io::ErrorKind::NotFound && !c.node.rel.as_os_str().is_empty()=>continue,
            Err(e)=>return Err(directory_error(e))
        };
        for (name,meta) in list{
            if !seen.insert(name.to_lowercase()){continue}
            let mut item=DirInfo::<255>::new();item.set_name(name)?;*item.file_info_mut()=meta.info();lock.write(&mut item)?;
        }
        continue
    }
 }
 if !folder.try_exists()?{continue}
 let mut guards=Vec::new();
 let mut dir=if folder.starts_with(&self.root){self.root.clone()}else{self.stage.tree.clone()};
 for part in c.node.rel.iter(){dir.push(part);guards.push(guard(&dir)?);}
 for entry in fs::read_dir(&folder)?{
 let entry=entry?;let name=entry.file_name();
 budget.entry(name.len()).map_err(directory_error)?;
 if !name.to_str().is_some_and(valid){continue}
 let m=entry.metadata()?;if m.file_attributes()&0x400!=0{continue}
 if !seen.insert(name.to_string_lossy().to_lowercase()){continue}
 let mut item=DirInfo::<255>::new();item.set_name(&name)?;*item.file_info_mut()=info(&m);lock.write(&mut item)?;
 }
 }
 Ok(())
 })?;
 Ok(buffer.read(marker,b))
 }
 fn read(&self,c:&Open,b:&mut[u8],offset:u64)->winfsp::Result<u32>{
 let n=&c.node;
 if n.info.file_attributes==16{return Err(status(0xc00000ba))}
 if b.is_empty(){return Ok(0)}
 if let Some(count)=self.read_pending(c,b,offset)?{return Ok(count)}
 if offset>=n.info.file_size{return Err(status(0xc0000011))}
 let mut lease=c.lease.lock().map_err(|_|status(0xc00000e9))?;
 if lease.is_none(){
 if let (Some(client),Some(m))=(&self.nfs,&n.remote){
    *lease=Some(self.cache.acquire_stream(&n.key,m.len,|f|client.lock().unwrap().copy(&n.rel,m,f),
        |p|if p.metadata()?.len()==m.len{Ok(())}else{Err(io::Error::other("bad NFS cache length"))})?);
 }else{
 let m=fs::metadata(&n.path)?;
 if m.len()!=n.info.file_size || m.last_write_time()!=n.info.last_write_time{return Err(status(0xc0000098))}
 let verify=|p:&Path|->io::Result<()>{
    if p.metadata()?.len()!=n.info.file_size || !peer::matches(&n.path.metadata()?,&n.info){
        return Err(io::Error::other("version changed"))
    }
    Ok(())
 };
 *lease=Some(if let Some(peer)=self.peer.get().filter(|_|n.path.starts_with(&self.root)){
    self.cache.acquire_stream(&n.key,n.info.file_size,|out|peer.copy(n,out),verify)?
 }else{
    self.cache.acquire(&n.key,&n.path,verify)?
 });
 }
 }
 let count=b.len().min((n.info.file_size-offset) as usize);
 let got=lease.as_ref().unwrap().read_at(&mut b[..count],offset)?;
 if got==0{return Err(status(0xc00000e9))}
 Ok(got as u32)
 }
}

fn main()->Result<(),Box<dyn std::error::Error>>{
 let _init=winfsp::winfsp_init_or_die();
 let args:Vec<_>=std::env::args().collect();
 if args.len()==2 && args[1]=="--check-peer" {
    peer::check_install()?;
    return Ok(())
 }
 if args.len()==4 && args[1]=="--peer-id" {
    peer::validate_paths(&args[2],&args[3])?;
    println!("{}",peer::identity(&args[2],&args[3])?);
    return Ok(())
 }
 if args.len()==3 && args[1]=="--discover" {
    let mut client=nfs41::Client::connect(&format!("nfs://{}/",args[2])).map_err(|e|format!("Opening NFS root: {e}"))?;
    let mut budget=DirectoryBudget::new(Arc::new(Mutex::new(LIST)));
    for (name,m) in client.list(Path::new(""),&mut budget).map_err(|e|format!("Listing NFS root: {e}"))? {
        if m.kind==2 && !name.contains(['?','#','%']) && client.readable(Path::new(&name)).is_ok(){
            println!("{name}");
        }
    }
    return Ok(())
 }
 let ttl=std::env::var("VSFS_IDLE_SECONDS").unwrap_or_default().parse::<u64>().unwrap_or(0);
 if !(4..=5).contains(&args.len()){return Err("Expected COLD HOT LETTER [NAME]".into())}
 let label=args.get(4).map_or("vsFS",String::as_str).trim().to_owned();
 if label.is_empty() || label.encode_utf16().count()>32 || label.chars().any(|c|c.is_control() || "\\/:*?\"<>|".contains(c)){
    return Err("Invalid volume name".into())
 }
 let letter=args[3].to_ascii_uppercase();
 if letter.len()!=2 || !letter.as_bytes()[0].is_ascii_uppercase() || !letter.ends_with(':'){return Err("Invalid drive letter".into())}
 if unsafe{GetLogicalDrives()}&(1<<(letter.as_bytes()[0]-b'A'))!=0{return Err(format!("{letter} is occupied").into())}
 let progress=|step:&str|if std::env::var_os("VSFS_PROGRESS").is_some(){eprintln!("STEP {step}")};
 progress("Connecting to COLD");
 // Bound potentially blocking network calls before creating any local state.
 let (tx,rx)=std::sync::mpsc::sync_channel(0);
 let (stop,shutdown)=std::sync::mpsc::channel();
 std::thread::spawn(move || {
    let mut line=String::new();
    let _=stop.send(io::stdin().read_line(&mut line));
 });
 let watchdog=std::thread::spawn(move || {
    let start=std::time::Instant::now();
    loop {
        if shutdown.try_recv().is_ok(){std::process::exit(0)}
        if start.elapsed().as_secs()>=30{
            eprintln!("COLD connection timed out after 30 seconds. Check the network and export path.");
            std::process::exit(1)
        }
        match rx.recv_timeout(std::time::Duration::from_millis(100)){
            Ok(())=>return shutdown,
            Err(std::sync::mpsc::RecvTimeoutError::Disconnected)=>return shutdown,
            Err(_)=>{}
        }
    }
 });
 let (root,nfs)=if args[1].starts_with("nfs://"){
    let mut client=nfs41::Client::connect(&args[1]).map_err(|e|format!("NFSv4.1 connection: {e}"))?;
    client.space()?;
    let session=Arc::new(Mutex::new(client));
    let weak=Arc::downgrade(&session);
    std::thread::spawn(move || loop {
        std::thread::sleep(std::time::Duration::from_secs(5));
        let Some(session)=weak.upgrade() else {break};
        if let Ok(mut c)=session.try_lock(){
            if let Err(e)=c.keep_alive(){eprintln!("NFS lease renewal failed: {e}");break}
        }
    });
    (PathBuf::from(&args[1]),Some(session))
 }else{
 let root=fs::canonicalize(&args[1]).map_err(|e|format!("COLD {}: {e}",args[1]))?;
 fs::read_dir(&root).map_err(|e|format!("COLD: {e}"))?;
 (root,None)};
 tx.send(())?;
 let shutdown=watchdog.join().map_err(|_|"Startup monitor failed")?;
 progress("Checking HOT storage");
 let hot=fs::canonicalize(&args[2]).map_err(|e|format!("HOT {}: {e}",args[2]))?;
 let a=PathBuf::from(root.to_string_lossy().to_lowercase());let b=PathBuf::from(hot.to_string_lossy().to_lowercase());
 if a.starts_with(&b)||b.starts_with(&a){return Err("HOT and COLD overlap".into())}
 let volume:Vec<_>=hot.ancestors().last().unwrap().as_os_str().encode_wide().chain(Some(0)).collect();
 if unsafe{GetDriveTypeW(volume.as_ptr())}!=3{return Err("HOT must be a fixed local volume".into())}
 let mut free=0;let mut total=0;
 let w:Vec<_>=hot.as_os_str().encode_wide().chain(Some(0)).collect();
 if unsafe{GetDiskFreeSpaceExW(w.as_ptr(),&mut free,&mut total,std::ptr::null_mut())}==0{return Err(io::Error::last_os_error().into())}
 let capacity=free.saturating_sub(2<<30);
 if capacity==0{return Err("HOT needs more than 2 GiB free".into())}
 let stage=stage::Stage::start(&hot,&root).map_err(|e|format!("HOT staging: {e}"))?;
 let session=hot.join(format!(".vsfs-{}-{}",std::process::id(),std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)?.as_nanos()));
 let cache=Arc::new(Cache::create(&session,capacity).map_err(|e|format!("HOT cache creation: {e}"))?);
 if nfs.is_none() && std::env::var_os("VSFS_SYNC").is_some(){
    eprintln!("ROOTS\t{}\t{}",stage.tree.display(),root.display());
 }
 let mut params=VolumeParams::new();
 params.filesystem_name("vsFS").sector_size(512).sectors_per_allocation_unit(8).case_preserved_names(true).unicode_on_disk(true).persistent_acls(true).read_only_volume(false).pass_query_directory_pattern(false);
 let sharing=Arc::new(std::sync::OnceLock::new());
 let mut host:FileSystemHost<Library>=FileSystemHost::new(params,Library{peer:sharing.clone(),label,nfs,root,cache:cache.clone(),sd:descriptor()?,stage,directories:Arc::new(Mutex::new(MOUNT)),paths:Mutex::default()})?;
 progress("Attaching WinFsp drive");
 host.mount(std::ffi::OsStr::new(&letter))?;host.start()?;
 let result=(||->io::Result<()>{
 progress("Checking drive access");
 let mount=format!("{letter}\\");
 for attempt in 0..=30 {
    match fs::metadata(&mount) {
        Ok(m) if m.is_dir()=>break,
        Ok(_)=>return Err(io::Error::other("Mount point is not a directory")),
        Err(e) if attempt==30=>return Err(io::Error::other(format!("Cannot access {mount}: {e}"))),
        Err(_)=>std::thread::sleep(std::time::Duration::from_millis(100)),
    }
 }
 if let Ok(pin)=std::env::var("VSFS_PEER_PIN"){
    match peer::validate_paths(&args[2],&args[1]).and_then(|_|peer::Peer::start(&args[2],&args[1],&session,&pin)){
        Ok(peer)=>{let _=sharing.set(peer);},
        Err(e)=>eprintln!("PEER Unavailable ({e}). Using COLD.")
    }
 }
 println!("READY {letter}");
 if ttl==0 && sharing.get().is_none() {shutdown.recv().map_err(io::Error::other)??;} else {
    use std::sync::mpsc::RecvTimeoutError;
    let mut previous=None;
    let interval=if sharing.get().is_some(){2}else{ttl.min(30)};
    let mut sweep=std::time::Instant::now();
    loop {
        if let Some(peer)=sharing.get(){
            let stats=peer.stats();
            if previous!=Some(stats){
                println!("PEERSTAT {} {} {} {} {} {}",stats[0],stats[1],stats[2],stats[3],stats[4],stats[5]);
                previous=Some(stats);
            }
        }
        match shutdown.recv_timeout(std::time::Duration::from_secs(interval)) {
            Ok(result)=>{result?;break},
            Err(RecvTimeoutError::Timeout)=>if ttl!=0 && sweep.elapsed().as_secs()>=ttl.min(30){
                cache.expire(std::time::Duration::from_secs(ttl))?;
                sweep=std::time::Instant::now();
            },
            Err(RecvTimeoutError::Disconnected)=>break,
        }
    }
 }
 Ok(())
 })();
 host.stop();host.unmount();drop(host);drop(sharing);
 eprintln!("fills={}",cache.fills());
 Arc::try_unwrap(cache).map_err(|_|"dispatcher still owns cache")?.finish_session()?;result?;Ok(())
}
