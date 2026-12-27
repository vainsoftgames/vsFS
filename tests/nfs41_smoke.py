"""Loopback NFSv4.1 wire fixture. Does not contact an external share."""
import ctypes, io, struct, socket, subprocess, tempfile, threading, shutil
from pathlib import Path

def words(*values):
    return struct.pack('>'+str(len(values))+'I', *values)

def blob(data):
    return words(len(data))+data+b'\0'*(-len(data)%4)

def hyper(value):
    return struct.pack('>Q',value)

def number(f):
    return struct.unpack('>I',f.read(4))[0]

def opaque(f):
    n=number(f)
    data=f.read(n)
    f.read(-n%4)
    return data

content=bytes(range(256))*5000
sid=b'session-12345678'
handles={b'root':{b'export':b'share'},b'share':{b'file.bin':b'file'}}
reads=[]
errors=[]
def attrs(fh):
    return words(2,0x10001a,0x200000)+blob(words(1 if fh==b'file' else 2)+hyper(9)+
        hyper(len(content) if fh==b'file' else 0)+hyper(17)+hyper(1700000000)+words(0))

def serve(listener,deny=False):
    sequence=1
    try:
        conn,peer=listener.accept()
        assert 700<=peer[1]<1024, 'Expected a reserved NFS client port'
        with conn,conn.makefile('rb') as stream:
            while header:=stream.read(4):
                length=struct.unpack('>I',header)[0]^0x80000000
                f=io.BytesIO(stream.read(length))
                xid=number(f)
                assert f.read(24)==words(0,2,100003,4,1,1)
                cred=io.BytesIO(opaque(f))
                number(cred); opaque(cred)
                assert cred.read()==words(65534,65534,0)
                assert f.read(16)==words(0,0,0,1)
                count=number(f)
                output=b''
                fh=None
                status=0
                for i in range(count):
                    op=number(f)
                    body=b''
                    if op==42:
                        f.read(8);opaque(f)
                        assert f.read(12)==words(0,0,0)
                        body=hyper(13)+words(1,0x10000,0)+hyper(0)+blob(b'test')+blob(b'scope')+words(0)
                    elif op==43:
                        assert f.read(16)==hyper(13)+words(1,0)
                        channels=f.read(56)
                        assert f.read(12)==words(0,1,0)
                        body=sid+words(1,0)+channels
                    elif op==53:
                        assert f.read(32)==sid+words(sequence,0,0,0)
                        body=sid+words(sequence,0,0,0,0)
                        sequence+=1
                    elif op==24: fh=b'root'
                    elif op==22:
                        fh=opaque(f)
                        if deny: status=1
                    elif op==15:
                        fh=handles[fh].get(opaque(f))
                        if fh is None: status=2
                    elif op==10: body=blob(fh)
                    elif op==9:
                        mask=f.read(12)
                        if mask==words(2,0,0x1400):
                            body=mask+blob(hyper(5<<40)+hyper(12<<40))
                        else:
                            body=attrs(fh)
                            assert body[:12]==mask
                    elif op==26:
                        assert f.read(16)==bytes(16)
                        f.read(8)
                        assert f.read(12)==attrs(fh)[:12]
                        entry,child=next(iter(handles[fh].items()))
                        body=hyper(0)+words(1)+hyper(5)+blob(entry)+attrs(child)+words(0,1)
                    elif op==25:
                        assert fh==b'file' and f.read(16)==bytes(16)
                        offset=struct.unpack('>Q',f.read(8))[0]
                        n=number(f)
                        chunk=content[offset:offset+n]
                        reads.append(len(chunk))
                        body=words(int(offset+len(chunk)==len(content)))+blob(chunk)
                    else: raise AssertionError(op)
                    output+=words(op,status)+body
                    if status: break
                if not status: assert not f.read()
                response=words(xid,1,0,0,0,0,status,0,i+1)+output
                conn.sendall(words(0x80000000|len(response))+response)
    except Exception as e:
        errors.append(e)
        raise

root=Path(__file__).resolve().parents[1]
letter=next(chr(i)+':' for i in range(90,75,-1) if not ctypes.windll.kernel32.GetLogicalDrives()&(1<<(i-65)))
drive=Path(letter+'/')
with tempfile.TemporaryDirectory(dir=root/'.tools') as hot,socket.socket() as listener:
    listener.bind(('127.0.0.1',0));listener.listen()
    server=threading.Thread(target=serve,args=(listener,),daemon=True)
    server.start()
    uri=f'nfs://127.0.0.1:{listener.getsockname()[1]}/export'
    exe=root/'target/bonjour/release/vsfs-library.exe'
    discovered=subprocess.check_output([exe,'--discover',uri.split('/')[2]],timeout=10)
    assert discovered.splitlines()==[b'export'],discovered
    server.join(5)
    assert not errors and not server.is_alive()
    denied=threading.Thread(target=serve,args=(listener,True),daemon=True)
    denied.start()
    failure=subprocess.run([exe,'--discover',uri.split('/')[2]],capture_output=True,timeout=10)
    denied.join(5)
    assert not errors and failure.returncode and b'PUTFH denied (NFS4ERR_PERM, 1)' in failure.stderr, failure
    server=threading.Thread(target=serve,args=(listener,),daemon=True)
    server.start()
    proc=subprocess.Popen([root/'target/bonjour/release/vsfs-library.exe',uri,hot,letter],
                          stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
    try:
        line=proc.stdout.readline()
        assert line.startswith(b'READY'),line
        assert [p.name for p in drive.iterdir()]==['file.bin']
        assert shutil.disk_usage(drive).total==12<<40
        assert not reads
        for _ in range(2): assert (drive/'file.bin').read_bytes()==content
        assert sum(reads)==len(content),reads
        (drive/'local.txt').write_bytes(b'private')
        assert (drive/'local.txt').read_bytes()==b'private'
    finally:
        print(proc.communicate(b'\n',timeout=15))
    server.join(5)
    assert not server.is_alive() and not errors and not proc.returncode
    print('PASS NFSv4.1 loopback',reads)

