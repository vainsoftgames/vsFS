//! Optional x64 vsfs-peer v1 adapter. Only the clean session is shared.
use super::*;
use std::{ffi::{CString,c_char},io::{Read,Seek,SeekFrom,Write},time::Instant};
use windows_sys::Win32::System::LibraryLoader::*;

type Str=*const c_char;
struct Api {
    identity:unsafe extern "C" fn(Str,Str,*mut c_char)->i32,
    start:unsafe extern "C" fn(Str,Str,Str,Str,i32)->u64,
    stop:unsafe extern "C" fn(u64),
    fetch:unsafe extern "C" fn(u64,Str,u64,u64,u64,u64,*mut u8,u32)->i32,
    learn:unsafe extern "C" fn(u64,Str,u64,u64,u64,u64,Str,*const u8,u32,u64),
    stats:unsafe extern "C" fn(u64,*mut u64)->i32,
}
fn invalid()->io::Error {io::Error::other("Invalid peer settings or incompatible DLL")}
fn string(s:&str)->io::Result<CString>{CString::new(s).map_err(|_|invalid())}
fn valid_id(s:&str)->bool{s.len()==64 && s.bytes().all(|b|b.is_ascii_hexdigit())}

impl Api {
    fn load()->io::Result<Self>{
        let path=std::env::current_exe()?.with_file_name("vsfs-peer.dll");
        if !path.is_absolute() || path.symlink_metadata()?.file_attributes()&0x400!=0{return Err(invalid())}
        // Hold the verified file against replacement through LoadLibraryExW.
        // Only the test binary can use the separate loopback fixture.
        #[cfg(not(test))]
        let mut pinned=OpenOptions::new().read(true).share_mode(1).custom_flags(0x00200000).open(&path)?;
        #[cfg(not(test))]
        {
            let hash=baseline::sha256(&mut pinned,None)?.iter().map(|b|format!("{b:02x}")).collect::<String>();
            if hash!=include_str!("../initiator.sha256").trim(){
                return Err(io::Error::other("Unexpected Bonjour DLL. Install the matching Windows initiator."));
            }
        }
        let wide:Vec<_>=path.as_os_str().encode_wide().chain(Some(0)).collect();
        // Keep the Go runtime loaded until process exit. Never search PATH or cwd.
        unsafe {
            let module=LoadLibraryExW(wide.as_ptr(),std::ptr::null_mut(),LOAD_LIBRARY_SEARCH_SYSTEM32|LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR);
            if module.is_null(){return Err(io::Error::last_os_error())}
            let mut loaded=vec![0u16;32768];
            let len=GetModuleFileNameW(module,loaded.as_mut_ptr(),loaded.len() as u32) as usize;
            if loaded[..len]!=wide[..wide.len()-1]{return Err(invalid())}
            macro_rules! symbol {
                ($name:literal)=>{std::mem::transmute(GetProcAddress(module,concat!($name,"\0").as_ptr()).ok_or_else(invalid)?)};
            }
            Ok(Self{identity:symbol!("VsPeerID"),start:symbol!("VsPeerStart"),
                stop:symbol!("VsPeerStop"),fetch:symbol!("VsPeerFetch"),
                learn:symbol!("VsPeerLearn"),stats:symbol!("VsPeerStats")})
        }
    }
}

pub fn check_install()->io::Result<()>{
    Api::load()?;
    println!("Verified six peer exports from {}",std::env::current_exe()?.with_file_name("vsfs-peer.dll").display());
    Ok(())
}

pub fn validate_paths(hot:&str,cold:&str)->io::Result<()>{
    let hp=Path::new(hot);
    if !hp.is_absolute() || !hp.is_dir() || !Path::new(cold).is_absolute(){return Err(invalid())}
    for (path,expected) in [(hp,3),(Path::new(cold),4)] {
        let root=path.ancestors().last().ok_or_else(invalid)?;
        let w:Vec<_>=root.as_os_str().encode_wide().chain(Some(0)).collect();
        if unsafe{GetDriveTypeW(w.as_ptr())}!=expected {
            return Err(io::Error::other("Bonjour requires local HOT and a Windows network share"))
        }
    }
    Ok(())
}

pub fn identity(hot:&str,cold:&str)->io::Result<String>{
    let api=Api::load()?;
    let mut output=[0u8;65];
    if unsafe{(api.identity)(string(hot)?.as_ptr(),string(cold)?.as_ptr(),output.as_mut_ptr().cast())}!=1 {
        return Err(io::Error::other("Could not create local peer identity"))
    }
    let id=std::str::from_utf8(&output[..64]).map_err(|_|invalid())?;
    if !valid_id(id) || output[64]!=0{return Err(invalid())}
    Ok(id.to_owned())
}

pub struct Peer {api:Api,id:u64}
impl Drop for Peer {fn drop(&mut self){unsafe{(self.api.stop)(self.id)}}}
pub fn matches(m:&fs::Metadata,i:&FileInfo)->bool{
    m.is_file() && m.file_attributes()&0x400==0 && m.len()==i.file_size &&
    m.creation_time()==i.creation_time && m.last_write_time()==i.last_write_time
}
impl Peer {
    pub fn start(hot:&str,cold:&str,session:&Path,pin:&str)->io::Result<Self>{
        if !valid_id(pin){return Err(invalid())}
        let api=Api::load()?;
        let clean=string(session.to_str().ok_or_else(invalid)?)?;
        let id=unsafe{(api.start)(string(hot)?.as_ptr(),string(cold)?.as_ptr(),clean.as_ptr(),string(pin)?.as_ptr(),i32::from(cfg!(test)))};
        if id==0{return Err(io::Error::other("Peer service could not start"))}
        Ok(Self{api,id})
    }
    pub fn stats(&self)->[u64;6]{
        let mut stats=[0;6];
        unsafe{(self.api.stats)(self.id,stats.as_mut_ptr())};
        stats
    }
    pub fn copy(&self,n:&Node,out:&mut File)->io::Result<()>{
        let mut src=OpenOptions::new().read(true).share_mode(1).custom_flags(0x00200000).open(&n.path)?;
        let info=&n.info;
        let check=|f:&File|->io::Result<()>{
            let mut ids=[0u32;13];
            if unsafe{GetFileInformationByHandle(f.as_raw_handle(),&mut ids)}==0{return Err(io::Error::last_os_error())}
            if !matches(&f.metadata()?,info) || ((ids[11] as u64)<<32|ids[12] as u64)!=info.index_number {
                return Err(io::Error::other("SMB generation changed"))
            }
            Ok(())
        };
        check(&src)?;
        let rel=string(&n.rel.to_str().ok_or_else(invalid)?.replace('\\',"/"))?;
        let key=string(&n.key)?;
        let (size,mtime,birth)=(info.file_size,info.last_write_time,info.creation_time);
        fill(&mut src,out,size,
            |offset,block|unsafe{
                (self.api.fetch)(self.id,rel.as_ptr(),size,mtime,birth,offset,block.as_mut_ptr(),block.len() as u32)==1
            },
            |offset,block,ns|unsafe{
                (self.api.learn)(self.id,rel.as_ptr(),size,mtime,birth,offset,key.as_ptr(),block.as_ptr(),block.len() as u32,ns)
            })?;
        check(&src)
    }
}

fn fill(src:&mut (impl Read+Seek),out:&mut impl Write,size:u64,
        mut fetch:impl FnMut(u64,&mut [u8])->bool,
        mut learn:impl FnMut(u64,&[u8],u64))->io::Result<()>{
    let mut offset=0;
    let mut buf=vec![0u8;size.min(4<<20) as usize];
    while offset<size {
        let count=(size-offset).min(buf.len() as u64) as usize;
        let block=&mut buf[..count];
        if !fetch(offset,block) {
            let start=Instant::now();
            src.seek(SeekFrom::Start(offset))?;
            src.read_exact(block)?;
            learn(offset,block,start.elapsed().as_nanos() as u64);
        }
        out.write_all(block)?;
        offset+=count as u64;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn mixed_ranges(){
        let mut input=vec![1u8;4<<20];
        input.extend(vec![2u8;4<<20]);
        input.extend(vec![3u8;12345]);
        let mut output=vec![];
        let mut learned=vec![];
        let mut source=io::Cursor::new(&input);
        fill(&mut source,&mut output,input.len() as u64,
            |off,block|{
                if off==0 {block.fill(1);true} else {block.fill(0xff);false}
            },
            |off,block,_|learned.push((off,block.len()))).unwrap();
        assert_eq!(output,input);
        assert_eq!(learned,vec![(4<<20,4<<20),(8<<20,12345)]);
        let mut cold=io::Cursor::new(Vec::<u8>::new());
        let mut output=vec![];
        fill(&mut cold,&mut output,512<<10,|_,b|{b.fill(7);true},|_,_,_|panic!()).unwrap();
        assert_eq!(output,vec![7;512<<10]);
        assert!(fill(&mut cold,&mut output,100,|_,_|false,|_,_,_|panic!()).is_err());
    }
    #[test]
    #[ignore="run via tests/bonjour_native.py with an isolated LOCALAPPDATA"]
    fn loopback(){
        let dir=PathBuf::from(std::env::var_os("VSFS_TEST_DIR").unwrap());
        assert_eq!(dir.join("identity"),PathBuf::from(std::env::var_os("LOCALAPPDATA").unwrap()));
        let cold=dir.join("cold");
        let a=dir.join("a");let b=dir.join("b");
        let ca=a.join(".vsfs-1-1");let cb=b.join(".vsfs-2-2");
        for p in [&cold,&ca,&cb]{fs::create_dir_all(p).unwrap()}
        let (ha,hb,c)=(a.to_str().unwrap(),b.to_str().unwrap(),cold.to_str().unwrap());
        let ia=identity(ha,c).unwrap();
        let ib=identity(hb,c).unwrap();
        assert_ne!(ia,ib);
        assert_eq!(ia,identity(ha,c).unwrap());
        assert!(Peer::start(ha,c,&ca,"invalid").is_err());
        let left=Peer::start(ha,c,&ca,&ib).unwrap();
        let right=Peer::start(hb,c,&cb,&ia).unwrap();
        let path=cold.join("café.bin");
        let data:Vec<u8>=(0..(4*1024*1024+12345)).map(|i|(i%251) as u8).collect();
        fs::write(&path,&data).unwrap();
        let mut meta=info(&path.metadata().unwrap());
        let mut ids=[0u32;13];
        let f=File::open(&path).unwrap();
        assert_ne!(unsafe{GetFileInformationByHandle(f.as_raw_handle(),&mut ids)},0);
        meta.index_number=(ids[11] as u64)<<32|ids[12] as u64;
        let node=Node{remote:None,rel:"café.bin".into(),info:meta,path:path.clone(),_guards:vec![],key:"obj-1-2-3-4-5".into()};
        let copy=|peer:&Peer,dir:&Path|{
            let tmp=dir.join("one.partial");
            let mut out=File::create_new(&tmp).unwrap();
            peer.copy(&node,&mut out).unwrap();
            drop(out);
            assert_eq!(fs::read(&tmp).unwrap(),data);
            tmp
        };
        let tmp=copy(&left,&ca);
        let start=Instant::now();
        while left.stats()[0]==0 || right.stats()[0]==0 {
            assert!(start.elapsed().as_secs()<40,"No reciprocal loopback discovery");
            std::thread::sleep(std::time::Duration::from_millis(200));
        }
        let read=|peer:&Peer,len:usize|{
            let mut buf=vec![0u8;len];
            let rel=string("café.bin").unwrap();
            let m=&node.info;
            let ok=unsafe{(peer.api.fetch)(peer.id,rel.as_ptr(),m.file_size,m.last_write_time,m.creation_time,0,buf.as_mut_ptr(),len as u32)};
            if ok==1 {assert_eq!(buf,data[..len])}
            ok==1
        };
        assert!(!read(&right,512<<10)); // still partial
        let object=ca.join(&node.key);
        fs::rename(tmp,&object).unwrap();
        std::thread::sleep(std::time::Duration::from_millis(2200));
        let copy_b=copy(&right,&cb);
        eprintln!("mixed {:?}",right.stats());
        assert_eq!(right.stats()[1],4<<20); // exact tail from source
        assert!(read(&right,512<<10));
        // A peer-supplied window is never learned by the recipient.
        fs::rename(copy_b,cb.join(&node.key)).unwrap();
        assert!(!read(&left,512<<10));
        fs::remove_file(cb.join(&node.key)).unwrap();
        fs::remove_file(&object).unwrap();
        let tmp=copy(&right,&cb); // SMB when the first generation is evicted
        fs::rename(tmp,cb.join(&node.key)).unwrap();
        std::thread::sleep(std::time::Duration::from_millis(2300));
        assert!(read(&left,512<<10));
        eprintln!("left {:?} right {:?}",left.stats(),right.stats());
        drop(left);
        fs::remove_file(cb.join(&node.key)).unwrap();
        copy(&right,&cb);
        fs::write(&path,b"changed").unwrap();
        assert!(right.copy(&node,&mut File::create_new(cb.join("reject")).unwrap()).is_err());
    }
}
