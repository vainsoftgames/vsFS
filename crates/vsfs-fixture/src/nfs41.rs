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
            code @ (13|1|10016)=>{
                let op=match expected {
                    9=>"GETATTR",10=>"GETFH",15=>"LOOKUP",22=>"PUTFH",24=>"PUTROOTFH",
                    25=>"READ",26=>"READDIR",42=>"EXCHANGE_ID",43=>"CREATE_SESSION",53=>"SEQUENCE",
                    _=>"unknown"
                };
                let reason=match code {1=>"PERM",13=>"ACCESS",_=>"WRONGSEC"};
                Err(io::Error::new(io::ErrorKind::PermissionDenied,
                    format!("NFSv4.1 {op} denied (NFS4ERR_{reason}, {code})")))
            },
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
// Linux NFS exports commonly require a reserved TCP source port. Bind
// locally before connecting, without changing the AUTH_SYS identity.
fn nfs_stream(addr:std::net::SocketAddr,timeout:Duration)->R<TcpStream>{
    use std::os::windows::io::FromRawSocket;
    use windows_sys::Win32::Networking::WinSock::*;
    let std::net::SocketAddr::V4(v4)=addr else {return TcpStream::connect_timeout(&addr,timeout)};
    fn last()->io::Error {io::Error::from_raw_os_error(unsafe{WSAGetLastError()})}
    // Initialise Winsock once for this process, including numeric-only hosts.
    static START:std::sync::OnceLock<i32>=std::sync::OnceLock::new();
    let code=*START.get_or_init(||unsafe{WSAStartup(0x202,&mut WSADATA::default())});
    if code!=0{return Err(io::Error::from_raw_os_error(code))}
    let mut local=SOCKADDR_IN{sin_family:AF_INET,..Default::default()};
    let len=std::mem::size_of::<SOCKADDR_IN>() as i32;
    // Windows can report a previous connection in TIME_WAIT at connect,
    // even if bind succeeded. Use a fresh socket for the next local port.
    for port in (700u16..=1023).rev(){
        let raw=unsafe{WSASocketW(AF_INET as i32,SOCK_STREAM,IPPROTO_TCP,std::ptr::null(),0,
                                  WSA_FLAG_OVERLAPPED|WSA_FLAG_NO_HANDLE_INHERIT)};
        if raw==INVALID_SOCKET{return Err(last())}
        let stream=unsafe{TcpStream::from_raw_socket(raw as _)};
        local.sin_port=port.to_be();
        if unsafe{bind(raw,(&raw const local).cast(),len)}!=0 {
            let err=last();
            if matches!(err.kind(),io::ErrorKind::AddrInUse|io::ErrorKind::PermissionDenied) {continue}
            return Err(err)
        }
        let mut peer=SOCKADDR_IN{sin_family:AF_INET,sin_port:v4.port().to_be(),..Default::default()};
        peer.sin_addr.S_un.S_addr=u32::from_ne_bytes(v4.ip().octets());
        stream.set_nonblocking(true)?;
        if unsafe{connect(raw,(&raw const peer).cast(),len)}!=0 {
            let err=last();
            if err.kind()==io::ErrorKind::AddrInUse {continue}
            if err.kind()!=io::ErrorKind::WouldBlock{return Err(err)}
            let mut poll=WSAPOLLFD{fd:raw,events:POLLWRNORM,revents:0};
            match unsafe{WSAPoll(&mut poll,1,timeout.as_millis() as i32)}{
                0=>return Err(io::ErrorKind::TimedOut.into()),
                -1=>return Err(last()),
                _=>if let Some(err)=stream.take_error()?{
                    if err.kind()==io::ErrorKind::AddrInUse {continue}
                    return Err(err)
                }
            }
        }
        stream.set_nonblocking(false)?;
        return Ok(stream)
    }
    TcpStream::connect_timeout(&addr,timeout)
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
        let stream=nfs_stream(addr.to_socket_addrs()?.next().ok_or_else(bad)?,timeout)?;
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
    pub fn list(&mut self,path:&Path,budget:&mut super::DirectoryBudget)->R<Vec<(String,Meta)>>{
        let (fh,_)=self.lookup(path)?;
        // Only a missing lookup may be an overlay-only directory. A failure
        // after lookup must invalidate the entire enumeration.
        pages(budget, |cookie,verf| {
            let mut b=self.put(&fh);word(&mut b,&[26]);b.extend(cookie.to_be_bytes());b.extend(verf.to_be_bytes());
            let size=self.chunk.min(65536) as u32;
            word(&mut b,&[size/2,size,2,MASK,1<<21]);
            let mut x=self.request(2,&b)?;x.op(22)?;x.op(26)?;
            Ok(x)
        })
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

fn pages(budget:&mut super::DirectoryBudget, mut fetch:impl FnMut(u64,u64)->R<X>)
    ->R<Vec<(String,Meta)>> {
    let (mut cookie,mut verf)=(0,0);
    let mut items=Vec::new();
    loop {
        let mut x=fetch(cookie,verf).map_err(|e| match e.kind() {
            io::ErrorKind::NotFound=>io::Error::other("NFS directory disappeared during READDIR"),
            _=>e,
        })?;
        budget.charge(x.0.len(),0)?;
        verf=x.big()?;
        let previous=cookie;
        loop {
            match x.u()? { 0=>break, 1=>(), _=>return Err(bad()) }
            cookie=x.big()?;
            let len=x.u()? as usize;
            // Charge even filtered names before copying any variable-length field.
            budget.entry(len)?;
            let name=std::str::from_utf8(&x.take(len.next_multiple_of(4))?[..len]).map_err(|_|bad())?;
            let name=super::valid(name).then(||name.to_owned());
            let m=x.meta()?;
            if let Some(name)=name.filter(|_|matches!(m.kind,1|2)){items.push((name,m))}
        }
        match x.u()? {
            1=>return Ok(items),
            0=>check(cookie!=previous)?,
            _=>return Err(bad()),
        }
    }
}

#[cfg(test)]
mod directory_tests {
    use super::*;
    use crate::{DirectoryBudget,Limits};
    use std::sync::{Arc,Mutex};

    fn budget(bytes:usize,entries:usize)->DirectoryBudget {
        DirectoryBudget::new(Arc::new(Mutex::new(Limits{bytes,entries})))
    }

    // Real XDR READDIR payload, one regular file per page.
    fn page(name:&str,cookie:u32,last:bool)->X {
        let mut b=Vec::new();
        word(&mut b,&[0,123,1,0,cookie]);
        opaque(&mut b,name.as_bytes());
        word(&mut b,&[2,MASK,1<<21]);
        let mut attrs=Vec::new();
        word(&mut attrs,&[1,0,7,0,100,0,cookie,0,42,0]);
        opaque(&mut b,&attrs);
        word(&mut b,&[0,last as u32]);
        X(b,0)
    }

    fn two(budget:&mut DirectoryBudget,first:&str)->R<Vec<(String,Meta)>> {
        pages(budget,|cookie,verf| match (cookie,verf) {
            (0,0)=>Ok(page(first,17,false)),
            (17,123)=>Ok(page("café",21,true)),
            _=>panic!("unexpected continuation"),
        })
    }

    #[test]
    fn cumulative_pages() {
        let mut exact=budget(4096,2);
        let list=two(&mut exact,"a").unwrap();
        assert_eq!(list[0].0,"a");
        assert_eq!(list[1].0,"café");
        assert_eq!(list[1].1.id,21);
        let bytes=exact.used.bytes;
        assert_eq!(bytes,page("a",17,false).0.len()+page("café",21,true).0.len()+1024+12*6);
        assert_eq!(two(&mut budget(bytes,2),"a").unwrap().len(),2);
        for mut small in [budget(bytes-1,2),budget(bytes,1),budget(1,2)] {
            let err=two(&mut small,"a").err().unwrap();
            assert_eq!(err.kind(),io::ErrorKind::OutOfMemory);
            assert!(err.to_string().contains("budget"));
        }
    }

    #[test]
    fn filtered_and_overlay_entries_still_count() {
        assert_eq!(two(&mut budget(4096,2),"NUL").unwrap().len(),1);
        assert_eq!(two(&mut budget(4096,1),"NUL").err().unwrap().kind(),io::ErrorKind::OutOfMemory);
        let mut merged=budget(4096,2);
        merged.entry(3).unwrap();
        assert_eq!(two(&mut merged,"a").err().unwrap().kind(),io::ErrorKind::OutOfMemory);
    }

    #[test]
    fn no_partial_or_missing_on_failed_continuation() {
        let result=pages(&mut budget(4096,2),|cookie,_| {
            if cookie==0 {Ok(page("first",1,false))} else {Err(io::ErrorKind::NotFound.into())}
        });
        assert_ne!(result.err().unwrap().kind(),io::ErrorKind::NotFound);
        assert!(pages(&mut budget(4096,2),|_,_|Ok(page("first",0,false))).is_err());
    }
}

