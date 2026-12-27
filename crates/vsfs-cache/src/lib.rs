//! Single-instance fixture cache. Caller must verify authoritative content.
//! Not yet a production persistent cache or a hostile-path security boundary.
use std::{collections::HashMap, fs::{self, File, OpenOptions}, io::{self, Read, Write},
    path::{Path, PathBuf}, sync::{Arc, Mutex, Weak}, sync::atomic::{AtomicU64, Ordering}};

use std::{time::{Duration, Instant}, sync::Condvar, collections::HashSet};
type LastUse = Arc<Mutex<Instant>>;
pub struct Generation { file: File, idle: LastUse }
impl Drop for Generation {
    fn drop(&mut self) {
        if let Ok(mut last)=self.idle.lock(){ *last=Instant::now(); }
    }
}
impl Generation {
    #[cfg(windows)]
    pub fn read_at(&self, buffer: &mut [u8], offset: u64) -> io::Result<usize> {
        use std::os::windows::fs::FileExt;
        self.file.seek_read(buffer, offset)
    }
    #[cfg(unix)]
    pub fn read_at(&self, buffer: &mut [u8], offset: u64) -> io::Result<usize> {
        use std::os::unix::fs::FileExt;
        self.file.read_at(buffer, offset)
    }
}
struct Entry { idle: LastUse, path: PathBuf, size: u64, lease: Weak<Generation>, pinned: bool, used: u64 }
struct State { allocated:u64, loading:HashSet<String>, entries: HashMap<String, Entry>, clock: u64 }
pub struct Cache { ready:Condvar, root: PathBuf, capacity: u64, state: Mutex<State>, fills: AtomicU64 }
// A miss reserves capacity before releasing the state lock. Wake waiters
// even when the source read, verification or rename fails.
struct Fill<'a>{cache:&'a Cache,key:&'a str,len:u64}
impl Drop for Fill<'_>{
    fn drop(&mut self){
        if let Ok(mut state)=self.cache.state.lock(){
            state.loading.remove(self.key);
            state.allocated-=self.len;
            self.cache.ready.notify_all();
        }
    }
}
struct Partial(PathBuf);
impl Drop for Partial { fn drop(&mut self) { let _ = fs::remove_file(&self.0); } }
fn error(message: &str) -> io::Error { io::Error::other(message) }
impl Cache {
    /// A new empty dedicated directory is required; unknown existing data is preserved.
    pub fn create(root: &Path, capacity: u64) -> io::Result<Self> {
        if capacity == 0 { return Err(error("capacity must be positive")); }
        fs::create_dir(root)?;
        Ok(Self { ready:Condvar::new(), root: root.to_owned(), capacity,
            state: Mutex::new(State { allocated:0, loading:HashSet::new(), entries: HashMap::new(), clock: 0 }), fills: AtomicU64::new(0) })
    }
    pub fn expire(&self, ttl:Duration) -> io::Result<()> {
        let mut state=self.state.lock().map_err(|_|error("cache lock poisoned"))?;
        let mut freed=0;
        state.entries.retain(|_,e|{
            if !e.pinned && Arc::strong_count(&e.idle)==1 && e.lease.strong_count()==0 &&
               e.idle.lock().is_ok_and(|t|t.elapsed()>=ttl) &&
               fs::remove_file(&e.path).is_ok() {
                freed+=e.size;
                return false;
            }
            true
        });
        state.allocated-=freed;
        Ok(())
    }
    pub fn fills(&self) -> u64 { self.fills.load(Ordering::Relaxed) }
    /// key must identify one immutable published generation. verify must reject incorrect bytes.
    pub fn acquire(&self, key: &str, source: &Path,
        verify: impl Fn(&Path) -> io::Result<()>) -> io::Result<Arc<Generation>> {
        let before=fs::metadata(source)?;
        if !before.is_file(){return Err(error("source is not a file"));}
        self.acquire_stream(key,before.len(),|output|{
            let mut options = OpenOptions::new();
            options.read(true);
            #[cfg(windows)]
            {
                use std::os::windows::fs::OpenOptionsExt;
                options.share_mode(1);
            }
            let mut input = options.open(source)?;
            let mut buffer = vec![0; 1024 * 1024];
            let mut size = 0u64;
            loop {
                let n = input.read(&mut buffer)?;
                if n == 0 { break; }
                size += n as u64;
                if size > before.len() { return Err(error("source grew")); }
                output.write_all(&buffer[..n])?;
            }
            if size != before.len() { return Err(error("source truncated")); }
            let after=fs::metadata(source)?;
            if before.len()!=after.len() || before.modified()?!=after.modified()? {
                return Err(error("source changed"));
            }
            Ok(())
        },verify)
    }
    pub fn acquire_stream(&self,key:&str,len:u64,fill:impl FnOnce(&mut File)->io::Result<()>,
        verify:impl Fn(&Path)->io::Result<()>)->io::Result<Arc<Generation>> {
        if key.is_empty() || key.len() > 128 || !key.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-') {
            return Err(error("invalid generation key"));
        }
        let mut state = self.state.lock().map_err(|_| error("cache lock poisoned"))?;
        while state.loading.contains(key) {
            state=self.ready.wait(state).map_err(|_|error("cache lock poisoned"))?;
        }
        state.clock += 1;
        let now = state.clock;
        if let Some(entry) = state.entries.get_mut(key) {
            entry.used = now;
            if let Some(lease) = entry.lease.upgrade() { return Ok(lease); }
            verify(&entry.path)?;
            let lease = Arc::new(Generation { file: File::open(&entry.path)?,idle:entry.idle.clone() });
            entry.lease = Arc::downgrade(&lease);
            return Ok(lease);
        }
        if len > self.capacity { return Err(error("object exceeds cache quota")); }
        let used = state.allocated;
        let mut needed = used.saturating_add(len).saturating_sub(self.capacity);
        if needed>0 {
        let mut victims: Vec<_> = state.entries.iter()
            .filter(|(_,e)| !e.pinned && e.lease.strong_count() == 0)
            .map(|(k,e)| (k.clone(), e.used)).collect();
        victims.sort_by_key(|(_,t)| *t);
        for (key, _) in victims {
            if needed == 0 { break; }
            let entry = &state.entries[&key];
            fs::remove_file(&entry.path)?;
            needed = needed.saturating_sub(entry.size);
            state.allocated-=state.entries.remove(&key).unwrap().size;
        }
        }
        if needed != 0 { return Err(error("quota protected by active or pinned objects")); }
        state.loading.insert(key.to_owned());
        state.allocated+=len;
        drop(state);
        let mut reservation=Fill{cache:self,key,len};
        let partial = self.root.join(format!("{key}.partial"));
        let file = OpenOptions::new().write(true).create_new(true).open(&partial)?;
        let temp = Partial(partial);
        {
            let mut output = file;
            fill(&mut output)?;
            if output.metadata()?.len()!=len{return Err(error("incomplete fill"))}
            // These are ephemeral clean copies. A restarted session never
            // trusts them. Keep durable flushes on staged writes and uploads.
            output.flush()?;
        }
        verify(&temp.0)?;
        let path = self.root.join(key);
        fs::rename(&temp.0, &path)?;
        // Account for the completed object even if reopening it fails.
        let mut state=self.state.lock().map_err(|_|error("cache lock poisoned"))?;
        reservation.len=0;
        let idle=Arc::new(Mutex::new(Instant::now()));
        state.entries.insert(key.into(), Entry { idle:idle.clone(), path: path.clone(), size: len, lease: Weak::new(), pinned: false, used: now });
        let lease = Arc::new(Generation { file: File::open(&path)?,idle });
        state.entries.get_mut(key).unwrap().lease = Arc::downgrade(&lease);
        self.fills.fetch_add(1, Ordering::Relaxed);
        Ok(lease)
    }
    /// Consume the sole cache owner after the dispatcher and mount are gone.
    /// Windows can defer Close callbacks. Existing handles retain file bytes
    /// until the OS releases them even after the directory entry is removed.
    pub fn finish_session(self) -> io::Result<()> {
        let mut state = self.state.lock().map_err(|_| error("cache lock poisoned"))?;
        if state.entries.values().any(|e| e.pinned) {
            return Err(error("cache still in use"));
        }
        for entry in state.entries.values() { fs::remove_file(&entry.path)?; }
        state.entries.clear();
        fs::remove_dir(&self.root)
    }
    pub fn pin(&self, key: &str, enabled: bool) -> io::Result<()> {
        let mut state = self.state.lock().map_err(|_| error("cache lock poisoned"))?;
        let entry = state.entries.get_mut(key).ok_or_else(|| error("unknown generation"))?;
        entry.pinned = enabled;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    static NEXT: AtomicU64 = AtomicU64::new(0);
    struct Fixture(PathBuf);
    impl Fixture {
        fn new() -> Self {
            let root = std::env::temp_dir().join(format!("vsfs-{}-{}", std::process::id(), NEXT.fetch_add(1, Ordering::Relaxed)));
            fs::create_dir(&root).unwrap(); Self(root)
        }
    }
    impl Drop for Fixture { fn drop(&mut self) { let _ = fs::remove_dir_all(&self.0); } }
    fn verify(path: &Path) -> io::Result<()> {
        if fs::read(path)? == b"fixture" { Ok(()) } else { Err(error("integrity mismatch")) }
    }
    #[test]
    fn concurrent_single_fill_and_offset_reads() {
        let f = Fixture::new(); let source = f.0.join("cold"); fs::write(&source, b"fixture").unwrap();
        let cache = Arc::new(Cache::create(&f.0.join("hot"), 7).unwrap());
        std::thread::scope(|s| {
            for _ in 0..8 { let cache = cache.clone(); let source = &source;
                s.spawn(move || { let lease = cache.acquire("v1", source, verify).unwrap();
                    let mut bytes = [0; 3]; assert_eq!(lease.read_at(&mut bytes, 2).unwrap(), 3); assert_eq!(&bytes, b"xtu"); });
            }
        });
        assert_eq!(cache.fills(), 1);
    }
    #[test]
    fn leases_and_pins_protect_quota() {
        let f = Fixture::new(); let source = f.0.join("cold"); fs::write(&source, b"fixture").unwrap();
        let cache = Cache::create(&f.0.join("hot"), 7).unwrap();
        let lease = cache.acquire("v1", &source, verify).unwrap();
        assert!(cache.acquire("v2", &source, verify).is_err()); drop(lease);
        cache.pin("v1", true).unwrap(); assert!(cache.acquire("v2", &source, verify).is_err());
        cache.pin("v1", false).unwrap(); assert!(cache.acquire("v2", &source, verify).is_ok());
        assert_eq!(fs::read(source).unwrap(), b"fixture");
    }
    #[test]
    fn verification_failure_never_publishes() {
        let f = Fixture::new(); let source = f.0.join("cold"); fs::write(&source, b"bad").unwrap();
        let hot = f.0.join("hot"); let cache = Cache::create(&hot, 7).unwrap();
        assert!(cache.acquire("v1", &source, verify).is_err());
        assert_eq!(fs::read_dir(hot).unwrap().count(), 0);
    }
    #[test]
    fn idle_expiry_preserves_open_and_pinned_entries() {
        let f=Fixture::new();
        let source=f.0.join("cold");
        fs::write(&source,b"fixture").unwrap();
        let cache=Cache::create(&f.0.join("hot"),7).unwrap();
        let lease=cache.acquire("v1",&source,verify).unwrap();
        cache.expire(Duration::ZERO).unwrap();
        assert!(cache.root.join("v1").exists());
        cache.pin("v1",true).unwrap();
        drop(lease);
        cache.expire(Duration::ZERO).unwrap();
        cache.pin("v1",false).unwrap();
        cache.expire(Duration::ZERO).unwrap();
        assert!(!cache.root.join("v1").exists());
        cache.acquire("v1",&source,verify).unwrap();
        assert_eq!(cache.fills(),2);
    }
}
