//! Capture the version being edited before a staged file becomes visible.
use super::*;
use std::io::{Read, Write};

#[link(name="bcrypt")]
unsafe extern "system" {
    fn BCryptOpenAlgorithmProvider(out:*mut usize, name:*const u16, provider:*const u16, flags:u32)->i32;
    fn BCryptCloseAlgorithmProvider(alg:usize, flags:u32)->i32;
    fn BCryptCreateHash(alg:usize, hash:*mut usize, obj:*mut u8, len:u32, key:*const u8, size:u32, flags:u32)->i32;
    fn BCryptHashData(hash:usize, data:*const u8, size:u32, flags:u32)->i32;
    fn BCryptFinishHash(hash:usize, out:*mut u8, size:u32, flags:u32)->i32;
    fn BCryptDestroyHash(hash:usize)->i32;
}

struct Digest(usize,usize);
impl Drop for Digest {
    fn drop(&mut self) {
        unsafe {
            if self.1!=0 { BCryptDestroyHash(self.1); }
            if self.0!=0 { BCryptCloseAlgorithmProvider(self.0,0); }
        }
    }
}

fn check(code:i32)->io::Result<()> {
    if code<0 {Err(io::Error::other(format!("SHA256 failed {code:x}")))} else {Ok(())}
}

pub fn sha256(src:&mut File, mut copy:Option<&mut File>)->io::Result<[u8;32]> {
    let mut hash=Digest(0,0);
    let name:Vec<_>="SHA256".encode_utf16().chain(Some(0)).collect();
    unsafe {
        check(BCryptOpenAlgorithmProvider(&mut hash.0,name.as_ptr(),std::ptr::null(),0))?;
        check(BCryptCreateHash(hash.0,&mut hash.1,std::ptr::null_mut(),0,std::ptr::null(),0,0))?;
    }
    let mut block=vec![0;1024*1024];
    let mut count=0;
    loop {
        let n=src.read(&mut block)?;
        if n==0 {break}
        unsafe {check(BCryptHashData(hash.1,block.as_ptr(),n as u32,0))?;}
        if let Some(out)=copy.as_mut(){out.write_all(&block[..n])?;}
        count+=n as u64;
    }
    if count!=src.metadata()?.len(){return Err(io::ErrorKind::UnexpectedEof.into())}
    let mut digest=[0;32];
    unsafe {check(BCryptFinishHash(hash.1,digest.as_mut_ptr(),32,0))?;}
    Ok(digest)
}

pub fn capture(tree:&Path, rel:&Path, src:&mut File, copy:Option<&mut File>)->io::Result<()> {
    let digest=sha256(src,copy)?;
    let mut dir=tree.parent().unwrap().to_owned();
    let mut guards=Vec::new();
    for part in Path::new("originals").iter().chain(rel.parent().unwrap().iter()){
        dir.push(part);
        if !dir.try_exists()? {fs::create_dir(&dir)?;}
        guards.push(guard(&dir)?);
    }
    let tmp=dir.join(format!(".vsfs-digest-{}",std::process::id()));
    let mut f=File::create_new(&tmp)?;
    let result=(||{
        f.write_all(&digest)?;
        f.sync_all()?;
        drop(f);
        fs::rename(&tmp,dir.join(rel.file_name().unwrap()))
    })();
    if result.is_err(){let _=fs::remove_file(tmp);}
    result
}
