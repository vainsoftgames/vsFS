use super::*;
use std::io::{Write,Seek,SeekFrom};
use std::os::windows::fs::FileExt;

pub fn space(path:&Path)->io::Result<(u64,u64)>{
    let w:Vec<_>=path.as_os_str().encode_wide().chain(Some(0)).collect();
    let (mut free,mut total)=(0,0);
    if unsafe{GetDiskFreeSpaceExW(w.as_ptr(),&mut free,&mut total,std::ptr::null_mut())}==0 {
        return Err(io::Error::last_os_error())
    }
    Ok((total,free))
}

pub struct Stage {
    pub tree:PathBuf,
    _owner:File,
    _guards:Vec<File>,
    pub gate:Mutex<()>,
    budget:Mutex<Option<(std::time::Instant,u64)>>,
}

impl Stage {
    pub fn start(hot:&Path,cold:&Path)->io::Result<Self>{
        let base=hot.join(".vsfs-pending");
        let mut guards=vec![guard(hot)?];
        let fresh=match fs::create_dir(&base){
            Ok(())=>true,
            Err(e) if e.kind()==io::ErrorKind::AlreadyExists=>false,
            Err(e)=>return Err(e),
        };
        guards.push(guard(&base)?);
        let binding=base.join("source.txt");
        if !fresh { guards.push(guard(&binding)?); }
        let mut owner=OpenOptions::new().read(true).write(fresh).create_new(fresh)
            .share_mode(1).custom_flags(0x00200000).open(&binding)?;
        owner.try_lock().map_err(|_|io::Error::other("HOT already mounted or locked"))?;
        let identity=if cold.to_string_lossy().starts_with("nfs://"){cold.to_string_lossy().into_owned()}else{cold.to_string_lossy().to_lowercase()};
        if fresh {
            owner.write_all(identity.as_bytes())?;
            owner.sync_all()?;
        } else {
            let mut actual=String::new();
            std::io::Read::read_to_string(&mut owner,&mut actual)?;
            if actual!=identity {return Err(io::Error::other("HOT already belongs to another COLD library. Choose a separate HOT folder."))}
        }
        let tree=base.join("files");
        if !tree.try_exists()? {fs::create_dir(&tree)?;}
        guards.push(guard(&tree)?);
        Ok(Self{tree,_owner:owner,_guards:guards,gate:Mutex::new(()),budget:Mutex::new(None)})
    }

    pub fn reserve(&self,growth:u64)->winfsp::Result<()>{
        if growth==0 {return Ok(())}
        // Share a bounded growth allowance across all writers. Near the
        // reserve or on a large allocation always query the volume directly.
        const BATCH:u64=16<<20;
        let mut budget=self.budget.lock().unwrap();
        if let Some((stamp,left))=budget.as_mut() {
            if stamp.elapsed().as_millis()<100 && growth<=*left {
                *left-=growth;
                return Ok(())
            }
        }
        *budget=None;
        let available=space(&self.tree)?.1.saturating_sub(2<<30);
        if growth>available {return Err(status(0xc000007f))}
        if growth<BATCH && available>256<<20 {
            *budget=Some((std::time::Instant::now(),BATCH-growth));
        }
        Ok(())
    }

    // Create mirror directories only for a validated, existing parent.
    pub fn parents(&self,rel:&Path)->io::Result<Vec<File>>{
        let mut path=self.tree.clone();
        let mut guards=Vec::new();
        for part in rel.parent().unwrap_or(Path::new("")).iter(){
            path.push(part);
            if !path.try_exists()? {fs::create_dir(&path)?;}
            guards.push(guard(&path)?);
        }
        Ok(guards)
    }
}

// Keep the validated path pinned for the lifetime of the write stream.
pub struct Writer {
    pub file:File,
    _parents:Vec<File>,
}

impl Library{
    pub fn staged(&self,c:&Open)->winfsp::Result<Option<File>>{
        if c.node.info.file_attributes==16 {return Ok(None)}
        let path=self.stage.tree.join(&c.node.rel);
        if !path.try_exists()? {return Ok(None)}
        let _guards=self.stage.parents(&c.node.rel)?;
        let file=OpenOptions::new().read(true).custom_flags(0x00200000).open(path)?;
        if file.metadata()?.file_attributes() & 0x400!=0{return Err(status(0xc0000022))}
        Ok(Some(file))
    }

    // Caller holds the staging gate. Only a verified copy or a new empty
    // replacement becomes visible. Never open a COLD path for writing.
    pub fn writable(&self,c:&Open,truncate:bool)->winfsp::Result<Writer>{
        if c.node.info.file_attributes==16{return Err(status(0xc00000ba))}
        let _guards=self.stage.parents(&c.node.rel)?;
        let path=self.stage.tree.join(&c.node.rel);
        if !path.try_exists()? {
            let temp=self.stage.tree.parent().unwrap().join(format!("copy-{}-{}",std::process::id(),
                std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()));
            let mut out=File::create_new(&temp)?;
            let result=(||->winfsp::Result<()>{
                if !truncate && c.node.remote.is_some() {
                    let meta=c.node.remote.as_ref().unwrap();
                    self.stage.reserve(meta.len)?;
                    self.nfs.as_ref().unwrap().lock().unwrap().copy(&c.node.rel,meta,&mut out)?;
                } else if c.node.remote.is_none() {
                    let mut src=OpenOptions::new().read(true).share_mode(1).open(&c.node.path)?;
                    let m=src.metadata()?;
                    if m.len()!=c.node.info.file_size || m.last_write_time()!=c.node.info.last_write_time{
                        return Err(status(0xc0000098))
                    }
                    if !truncate {self.stage.reserve(m.len())?;}
                    baseline::capture(&self.stage.tree,&c.node.rel,&mut src,(!truncate).then_some(&mut out))?;
                }
                out.sync_all()?;
                drop(out);
                fs::hard_link(&temp,&path)?;
                Ok(())
            })();
            fs::remove_file(temp)?;
            result?;
        }
        let file=OpenOptions::new().read(true).write(true).share_mode(3).custom_flags(0x00200000).open(path)?;
        let mut id=[0u32;13];
        if unsafe{GetFileInformationByHandle(file.as_raw_handle(),&mut id)}==0 ||
            id[10]!=1 || id[0]&0x400!=0 {return Err(status(0xc0000022))}
        if truncate {file.set_len(0)?;}
        Ok(Writer{file,_parents:_guards})
    }

    pub fn current(&self,c:&Open)->winfsp::Result<FileInfo>{
        Ok(match self.staged(c)?{
            Some(f)=>info(&f.metadata()?),
            None=>c.node.info.clone()
        })
    }

    pub fn write_data(&self,c:&Open,b:&[u8],offset:u64,append:bool,constrained:bool,out:&mut FileInfo)->winfsp::Result<u32>{
        let _lock=self.stage.gate.lock().unwrap();
        let mut slot=c.writer.lock().unwrap();
        if slot.is_none(){*slot=Some(self.writable(c,false)?);}
        let f=&mut slot.as_mut().unwrap().file;
        let size=f.metadata()?.len();
        let pos=if append{size}else{offset};
        let count=if constrained{b.len().min(size.saturating_sub(pos) as usize)}else{b.len()};
        if count>0{
            let end=pos.checked_add(count as u64).ok_or(status(0xc000000d))?;
            self.stage.reserve(end.saturating_sub(size))?;
            f.seek(SeekFrom::Start(pos))?;
            f.write_all(&b[..count])?;
            // Windows can defer timestamp updates until close. Make same-size
            // writes observable by the publisher even on a long-lived stream.
            if end<=size {f.set_modified(std::time::SystemTime::now())?;}
        }
        *out=info(&f.metadata()?);
        Ok(count as u32)
    }
    pub fn read_pending(&self,c:&Open,b:&mut[u8],offset:u64)->winfsp::Result<Option<u32>>{
        if let Some(f)=self.staged(c)?{
            if offset>=f.metadata()?.len(){return Err(status(0xc0000011))}
            return Ok(Some(f.seek_read(b,offset)? as u32))
        }
        Ok(None)
    }
}

