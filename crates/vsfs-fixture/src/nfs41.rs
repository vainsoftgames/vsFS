//! Experimental NFSv4.1 read client. TCP, AUTH_SYS nobody, one forechannel slot.
//! No remote mutation operations. A transport failure invalidates the session.
use std::{io::{self,Read,Write},net::{TcpStream,ToSocketAddrs},time::Duration,path::Path};
use winfsp::filesystem::FileInfo;
type R<T>=io::Result<T>;
fn bad()->io::Error{io::Error::other("Invalid NFSv4.1 response")}
fn check(ok:bool)->R<()>{if ok{Ok(())}else{Err(bad())}}
fn word(b:&mut Vec<u8>,xs:&[u32]){for x in xs{b.extend(x.to_be_bytes())}}
fn opaque(b:&mut Vec<u8>,x:&[u8]){
    word(b,&[x.len() as u32]);b.extend(x);b.resize(b.len().next_multiple_of(4),0);
}
struct X(Vec<u8>,usize);
impl X {
    fn take(&mut self,n:usize)->R<&[u8]>{
        let bytes=self.0.get(self.1..self.1+n).ok_or_else(bad)?;
        self.1+=n;Ok(bytes)
    }
    fn u(&mut self)->R<u32>{Ok(u32::from_be_bytes(self.take(4)?.try_into().unwrap()))}
    fn big(&mut self)->R<u64>{Ok(u64::from_be_bytes(self.take(8)?.try_into().unwrap()))}
    fn bytes(&mut self)->R<Vec<u8>>{
        let n=self.u()? as usize;Ok(self.take(n.next_multiple_of(4))?[..n].to_vec())
    }
    fn op(&mut self,expected:u32)->R<()>{
        check(self.u()?==expected)?;
        match self.u()?{
            0=>Ok(()),2=>Err(io::ErrorKind::NotFound.into()),
            13|1=>Err(io::ErrorKind::PermissionDenied.into()),
            n=>Err(io::Error::other(format!("NFSv4.1 op {expected}: status {n}")))
        }
    }
    fn attrs(&mut self,mask:&[u32])->R<X>{
        let n=self.u()? as usize;
        check(n>=mask.len() && n<=4)?;
        for i in 0..n {check(self.u()?==mask.get(i).copied().unwrap_or(0))?;}
        Ok(X(self.bytes()?,0))
    }
    fn meta(&mut self)->R<Meta>{
        let mut a=self.attrs(&[MASK,1<<21])?;
        let kind=a.u()?;let change=a.big()?;let len=a.big()?;let id=a.big()?;
        let sec=a.big()? as i64;let ns=a.u()?;
        let time=((sec as i128+11644473600)*10000000+ns as i128/100).clamp(0,i64::MAX as i128) as u64;
        check(len<=i64::MAX as u64)?;
        Ok(Meta{kind,change,len,id,time})
    }
}
const MASK:u32=(1<<1)|(1<<3)|(1<<4)|(1<<20);
#[derive(Clone,PartialEq)]
pub struct Meta{pub kind:u32,pub change:u64,pub len:u64,pub id:u64,time:u64}
impl Meta{
    pub fn info(&self)->FileInfo{
        let len=if self.kind==1{self.len}else{0};
        FileInfo{file_attributes:if self.kind==2{16}else{32},file_size:len,
            allocation_size:len.div_ceil(4096)*4096,index_number:self.id,
            last_write_time:self.time,creation_time:self.time,change_time:self.time,..Default::default()}
    }
}
pub struct Client{
    stream:TcpStream,xid:u32,sid:Vec<u8>,seq:u32,root:Vec<u8>,chunk:usize,healthy:bool,
    last:std::time::Instant,
}
impl Client{
    fn rpc(&mut self,count:u32,ops:&[u8])->R<X>{
        if !self.healthy{return Err(io::Error::other("NFS connection lost. Remount the drive."))}
        self.healthy=false;
        self.xid=self.xid.wrapping_add(1);
        let mut b=vec![0;4];
        word(&mut b,&[self.xid,0,2,100003,4,1,1]);
        let mut cred=vec![0;4];opaque(&mut cred,b"vsfs");word(&mut cred,&[65534,65534,0]);
        opaque(&mut b,&cred);
        word(&mut b,&[0,0,0,1,count]);
        b.extend(ops);
        let marker=(0x80000000|(b.len()-4) as u32).to_be_bytes();
        b[..4].copy_from_slice(&marker);self.stream.write_all(&b)?;
        let mut data=Vec::new();
        for _ in 0..128{
            let mut header=[0;4];self.stream.read_exact(&mut header)?;
            let mark=u32::from_be_bytes(header);let start=data.len();
            let end=start+(mark&0x7fffffff) as usize;check(end<=2*1024*1024)?;
            data.resize(end,0);self.stream.read_exact(&mut data[start..])?;
            if mark>>31==1{
                let mut x=X(data,0);
                check(x.u()?==self.xid && x.u()?==1 && x.u()?==0)?;
                x.u()?;x.bytes()?;check(x.u()?==0)?;
                let status=x.u()?;x.bytes()?;let replies=x.u()?;
                if replies==0{return Err(io::Error::other(format!("NFSv4.1 compound status {status}")))}
                check(replies<=count && (status!=0||replies==count))?;
                self.healthy=true;return Ok(x)
            }
        }
        Err(bad())
    }
    pub fn connect(uri:&str)->R<Self>{
        let (host,path)=uri.strip_prefix("nfs://").and_then(|s|s.split_once('/')).ok_or_else(bad)?;
        let addr=if host.contains(':') && !host.ends_with(']'){host.to_owned()}else{format!("{host}:2049")};
        let timeout=Duration::from_secs(8);
        let stream=TcpStream::connect_timeout(&addr.to_socket_addrs()?.next().ok_or_else(bad)?,timeout)?;
        stream.set_read_timeout(Some(timeout))?;stream.set_write_timeout(Some(timeout))?;stream.set_nodelay(true)?;
        let mut c=Self{stream,xid:0,sid:vec![],seq:1,root:vec![],chunk:0,healthy:true,last:std::time::Instant::now()};
        let stamp=std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos();
        let mut b=vec![];word(&mut b,&[42]);b.extend((stamp as u64).to_be_bytes());
        opaque(&mut b,format!("vsfs-{stamp}").as_bytes());word(&mut b,&[0,0,0]);
        let mut x=c.rpc(1,&b)?;x.op(42)?;let client=x.big()?;let seq=x.u()?;
        b.clear();word(&mut b,&[43]);b.extend(client.to_be_bytes());word(&mut b,&[seq,0]);
        for _ in 0..2{word(&mut b,&[0,1049600,1049600,4096,16,1,0]);}
        word(&mut b,&[0,1,0]);
        let mut x=c.rpc(1,&b)?;x.op(43)?;c.sid=x.take(16)?.to_vec();
        x.take(16)?;let max=x.u()? as usize;check(max>=8192)?;
        c.chunk=(max-1024).min(1024*1024);
        let mut ops=vec![];word(&mut ops,&[24,10]);
        let mut x=c.request(2,&ops)?;x.op(24)?;x.op(10)?;c.root=x.bytes()?;
        for part in path.split('/').filter(|s|!s.is_empty()){
            check(super::valid(part))?;
            let mut ops=c.put(&c.root);word(&mut ops,&[15]);opaque(&mut ops,part.as_bytes());word(&mut ops,&[10]);
            let mut x=c.request(3,&ops)?;x.op(22)?;x.op(15)?;x.op(10)?;c.root=x.bytes()?;
        }
        Ok(c)
    }
    fn request(&mut self,n:u32,ops:&[u8])->R<X>{
        let mut b=vec![];word(&mut b,&[53]);b.extend(&self.sid);
        word(&mut b,&[self.seq,0,0,0]);b.extend(ops);
        let mut x=self.rpc(n+1,&b)?;x.op(53)?;
        check(x.take(16)?==self.sid && x.u()?==self.seq && x.u()?==0)?;
        x.take(12)?;self.seq=self.seq.wrapping_add(1);
        self.last=std::time::Instant::now();Ok(x)
    }
    pub fn keep_alive(&mut self)->R<()>{
        if self.last.elapsed()>=Duration::from_secs(10){self.request(0,&[])?;}
        Ok(())
    }
    fn put(&self,fh:&[u8])->Vec<u8>{let mut b=vec![];word(&mut b,&[22]);opaque(&mut b,fh);b}
    pub fn space(&mut self)->R<(u64,u64)>{
        let mut b=self.put(&self.root);word(&mut b,&[9,2,0,0x1400]);
        let mut x=self.request(2,&b)?;x.op(22)?;x.op(9)?;
        let mut a=x.attrs(&[0,0x1400])?;let free=a.big()?;Ok((a.big()?,free))
    }
    pub fn lookup(&mut self,path:&Path)->R<(Vec<u8>,Meta)>{
        let mut fh=self.root.clone();
        for part in path.iter(){
            let part=part.to_str().ok_or_else(bad)?;check(super::valid(part))?;
            let mut b=self.put(&fh);word(&mut b,&[15]);opaque(&mut b,part.as_bytes());word(&mut b,&[10]);
            let mut x=self.request(3,&b)?;x.op(22)?;x.op(15)?;x.op(10)?;fh=x.bytes()?;
        }
        let mut b=self.put(&fh);word(&mut b,&[9,2,MASK,1<<21]);
        let mut x=self.request(2,&b)?;x.op(22)?;x.op(9)?;
        let m=x.meta()?;check(matches!(m.kind,1|2))?;Ok((fh,m))
    }
    pub fn readable(&mut self,path:&Path)->R<()>{
        let (fh,_)=self.lookup(path)?;
        let mut b=self.put(&fh);
        word(&mut b,&[26,0,0,0,0,4096,8192,2,MASK,1<<21]);
        let mut x=self.request(2,&b)?;
        x.op(22)?;x.op(26)?;
        Ok(())
    }
    pub fn list(&mut self,path:&Path)->R<Vec<(String,Meta)>>{
        let (fh,_)=self.lookup(path)?;
        let (mut cookie,mut verf)=(0u64,0u64);
        let mut items=vec![];
        for _ in 0..65536{
            let mut b=self.put(&fh);word(&mut b,&[26]);b.extend(cookie.to_be_bytes());b.extend(verf.to_be_bytes());
            let size=self.chunk.min(65536) as u32;
            word(&mut b,&[size/2,size,2,MASK,1<<21]);
            let mut x=self.request(2,&b)?;x.op(22)?;x.op(26)?;
            verf=x.big()?;let previous=cookie;
            while x.u()?==1 {
                cookie=x.big()?;let name=String::from_utf8(x.bytes()?).map_err(|_|bad())?;
                let m=x.meta()?;
                if super::valid(&name)&&matches!(m.kind,1|2){items.push((name,m))}
                check(items.len()<=1_000_000)?;
            }
            if x.u()?==1{return Ok(items)}
            check(cookie!=previous)?;
        }
        Err(bad())
    }
    pub fn copy(&mut self,path:&Path,expected:&Meta,file:&mut std::fs::File)->R<()>{
        let (fh,m)=self.lookup(path)?;check(&m==expected)?;
        let mut offset=0u64;
        while offset<m.len{
            let mut b=self.put(&fh);word(&mut b,&[25,0,0,0,0]);b.extend(offset.to_be_bytes());
            let count=(m.len-offset).min(self.chunk as u64) as u32;
            word(&mut b,&[count]);
            let mut x=self.request(2,&b)?;x.op(22)?;x.op(25)?;
            let eof=x.u()?;let data=x.bytes()?;
            check(!data.is_empty() && data.len()<=count as usize)?;
            file.write_all(&data)?;offset+=data.len() as u64;
            check(eof==0 || offset==m.len)?;
        }
        check(self.lookup(path)?==(fh,m))
    }
}

