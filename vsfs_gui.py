"""vsFS desktop configuration and isolated test-drive controller."""
import ctypes
import json
import os
from pathlib import Path
import subprocess
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import uuid
import time
from vsfs import validate

ROOT = Path(__file__).resolve().parent
PROFILE = ROOT / 'config' / 'desktop.json'


def definition(hot, cold, letter, name='vsFS'):
    if (not isinstance(name, str) or not name.strip() or len(name.strip().encode('utf-16-le')) > 64
            or any(c in '\\/:*?"<>|' or ord(c)<32 or 127<=ord(c)<=159 for c in name)):
        raise ValueError('Enter a drive name of up to 32 UTF-16 units without control characters or \\/:*?"<>|')
    if letter not in [chr(n) + ':' for n in range(68, 91)]:
        raise ValueError('Select a drive letter from D: through Z:')
    drive = dict(schemaVersion=1, id='vsfs-library', name=name.strip(), mode='local-staging',
                 hotPath=hot.strip(), coldPath=cold.strip(), mountPath=letter + '\\')
    validate(drive, desktop=True)
    return drive


def occupied(letter):
    return bool(ctypes.windll.kernel32.GetLogicalDrives() & (1 << (ord(letter[0]) - 65)))


import re
import ipaddress
import threading
import queue
import ntpath

TTL={'Until unmount':0,'1 minute':60,'15 minutes':900,'1 hour':3600,'6 hours':21600,'1 day':86400,'7 days':604800,'30 days':2592000}
BACKEND=ROOT/'target/bonjour/release/vsfs-library.exe'


def discover(host):
    address=ipaddress.ip_address(host.strip())
    server=f'[{address}]' if address.version==6 else str(address)
    result=subprocess.run([BACKEND,'--discover',server],capture_output=True,timeout=25,
                          encoding='utf8',errors='replace',creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode: raise ValueError(result.stderr.strip()[-180:] or 'NFS server unavailable')
    return [f'nfs://{server}/{name}' for name in result.stdout.splitlines() if name]


class App:
    def __init__(self,window,drive_icons=None,*,isolated=False):
        self.window=window
        self.isolated=isolated
        self.inbox=None
        self.drive_icons=drive_icons
        if drive_icons:
            window.bind('<Destroy>',lambda event: drive_icons.close() if event.widget is window else None,add='+')
        self.closing=False
        self.installing=False
        self.profile_error=False
        self.update_roots=set()
        self.drives=[]
        self.selected=None
        self.tray=None
        from gui_design import shell
        shell(self,window)
        try:
            if not isolated and PROFILE.exists():
                data=json.loads(PROFILE.read_text())
                for item in [data,*data.get('additional',[])]:
                    self.add(item)
        except (OSError,ValueError,TypeError,KeyError,AttributeError) as e:
            self.profile_error=True
            messagebox.showerror('Cannot load profiles',str(e))
        if not self.drives: self.add()
        self.select(self.drives[0])
        self.hidden=False
        try:
            from vsfs_tray import Tray
            if not isolated: self.tray=Tray(self)
        except (AttributeError,OSError):
            self.tray=None
        if not self.tray or not self.tray.available:
            self.hide_button.configure(text='Minimize')
        window.protocol('WM_DELETE_WINDOW',self.close)
        from vsfs_update_ui import Updates
        self.updates=Updates(self)
        if not isolated and __name__=='__main__':
            window.after(1200,self.updates.startup)

    def add(self,data=None):
        drive=Drive(self,data)
        self.drives.append(drive)
        self.select(drive)
        return drive

    def select(self,drive):
        if self.selected: self.selected.frame.pack_forget()
        self.selected=drive
        drive.frame.pack(fill='both',expand=True)
        self.refresh()

    def running(self):
        return [d for d in self.drives if d.process]

    def refresh(self):
        for d in self.drives:
            state='Mounted' if d.ready else 'Starting' if d.process else 'Offline'
            if d.stopping and d.process: state='Stopping'
            if d.badge.get()!=state: d.badge.set(state)
            d.row.configure(text=('●  ' if d.ready else '○  ')+(d.active_letter if d.process else d.letter.get())+'   '+(d.active_name if d.process and d.library else d.name.get())[:17],
                            background='#392e50' if d is self.selected else '#15151e',
                            foreground='#d3bdff' if d is self.selected else '#bbbaca')
        active=self.running()
        self.summary.set(f'{len(active)} active   /   {len(self.drives)} drives')
        if self.tray and self.tray.available:
            self.tray.update_tip('vsFS  '+'   '.join(d.active_letter+' '+(d.sync_status.get() or d.badge.get()) for d in active))

    def check(self,current,data,mounting=False):
        for d in self.drives:
            if d is current: continue
            for other in [d.active if d.process and d.library else None, None if mounting else d.saved]:
                if not other: continue
                if data['mountPath']==other['mountPath']: raise ValueError('Choose a different drive letter.')
                for key in ('hotPath','coldPath','mountPath'):
                    for key2 in ('hotPath','coldPath','mountPath'):
                        a,b=data[key],other[key2]
                        if a.startswith('nfs://') or b.startswith('nfs://'): continue
                        a,b=map(lambda x:ntpath.normcase(ntpath.normpath(x)),(a,b))
                        if ntpath.splitdrive(a)[0]==ntpath.splitdrive(b)[0] and ntpath.commonpath([a,b]) in (a,b):
                            raise ValueError('Use separate storage and mount paths for each drive.')

    def persist(self,drive,new):
        if self.isolated:
            raise ValueError('Isolated volumes cannot modify saved profiles.')
        items=[new if d is drive else d.saved for d in self.drives]
        items=[item for item in items if item]
        if items:
            data=dict(items[0],additional=items[1:])
            PROFILE.parent.mkdir(exist_ok=True)
            temp=PROFILE.with_suffix('.'+uuid.uuid4().hex+'.tmp')
            try:
                with temp.open('x') as f:
                    json.dump(data,f,indent=2); f.flush(); os.fsync(f.fileno())
                os.replace(temp,PROFILE)
            finally:
                temp.unlink(missing_ok=True)
        else:
            PROFILE.unlink(missing_ok=True)
        drive.saved=new
        drive.saved_editor=drive.editor()
        if new: self.update_roots.add(new['hotPath'])

    def remove(self,d):
        if d.process:
            d.notice.set('Unmount this drive before removing it.')
            return
        if not messagebox.askyesno('Remove drive','Remove this profile? Storage files will stay in place.'): return
        try: self.persist(d,None)
        except OSError as e:
            d.notice.set(str(e))
            return
        self.window.after_cancel(d.timer)
        self.drives.remove(d)
        self.selected=None
        self.window.unbind('<MouseWheel>',d.frame.wheel_id)
        d.row.destroy()
        d.frame.destroy()
        if self.drives: self.select(self.drives[0])
        else: self.add()

    def hide(self):
        if self.tray and self.tray.available:
            self.hidden=True
            self.window.withdraw()
        else:
            self.window.iconify()

    def restore(self):
        self.hidden=False
        self.window.deiconify()
        self.window.lift()
        self.window.focus_force()

    def close(self):
        if self.running(): self.hide()
        else: self.exit()

    def exit(self):
        if self.installing: return
        if self.inbox: self.inbox.closing()
        self.closing=True
        if not self.running(): self.window.destroy()
        else:
            for d in self.running(): d.stop()


class Drive:
    def __init__(self,owner,data):
        self.owner=owner
        self.window=owner.window
        self.publisher=self.process=self.log=self.log_path=None
        self.stopping=self.ready=False
        self.icon_active=False
        self.pending_link=None
        self.saved=None
        self.events=queue.Queue()
        self.identity_events=queue.Queue()
        from gui_design import panel
        panel(self,owner,TTL)
        if data:
            self.saved=definition(data['hotPath'],data['coldPath'],data['mountPath'][:2],data.get('name','vsFS'))
            self.hot.set(data['hotPath'])
            self.cold.set(data['coldPath'])
            self.letter.set(data['mountPath'][:2])
            self.name.set(self.saved['name'])
            self.ttl.set(next((k for k,v in TTL.items() if v==data.get('idleSeconds')), 'Until unmount'))
            self.saved['idleSeconds']=TTL[self.ttl.get()]
            pin=data.get('peerID','')
            if isinstance(pin,str) and re.fullmatch('[0-9a-fA-F]{64}',pin):
                self.pin.set(pin)
                self.sharing.set(data.get('bonjour') is True)
                self.saved.update(peerID=pin,bonjour=self.sharing.get())
        elif owner.drives:
            self.name.set('New drive')
            self.hot.set('')
            self.cold.set('')
            self.letter.set(next((x for x in self.letters if not occupied(x) and all(d.letter.get()!=x for d in owner.drives)), 'V:'))
        self.timer=self.window.after(200,self.poll)
        self.name.trace_add('write',lambda *_: self.owner.refresh())
        self.letter.trace_add('write',lambda *_: self.owner.refresh())

        for path in (self.hot,self.cold):
            path.trace_add('write',self.reset_pair)
        self.saved_editor=self.editor()
        if data: owner.update_roots.add(data['hotPath'])

    def editor(self):
        return tuple(v.get() for v in (self.name,self.hot,self.cold,self.letter,self.ttl,self.pin,self.sharing))

    def reset_pair(self,*_):
        self.local_id.set('')
        self.unpair()

    def unpair(self):
        if self.pin.get() or self.sharing.get():
            self.notice.set('Pairing cleared in editor. Save to keep changes. Unmount to stop any live sharing.')
        self.sharing.set(False)
        self.pin.set('')

    def show_id(self):
        roots=self.hot.get().strip(),self.cold.get().strip()
        if not all(roots) or roots[1].startswith('nfs://'):
            self.notice.set('Choose local HOT and Windows SMB COLD paths first.')
            return
        self.id_button.configure(state='disabled')
        self.notice.set('Getting public ID…')
        def work():
            try:
                result=subprocess.run([BACKEND,'--peer-id',*roots],timeout=15,capture_output=True,
                    encoding='utf8',errors='replace',creationflags=subprocess.CREATE_NO_WINDOW)
                value=result.stdout.strip()
                if result.returncode or not re.fullmatch('[0-9a-f]{64}',value):
                    raise ValueError(result.stderr.strip()[-200:] or 'Pairing ID unavailable')
                self.identity_events.put((roots,value,''))
            except Exception as exc:
                self.identity_events.put((roots,'',str(exc)))
        threading.Thread(target=work,daemon=True).start()

    def peer_updates(self):
        with self.log_path.open('rb') as log:
            log.seek(self.peer_offset)
            for raw in log:
                if not raw.endswith(b'\n'): break
                self.peer_offset+=len(raw)
                line=raw.decode('utf8','replace').strip()
                if line.startswith('PEER '): self.peer_status.set(line[5:])
                if re.fullmatch(r'PEERSTAT(?: \d+){6}',line):
                    _,ready,got,sent,miss,skip,fail=line.split()
                    self.peer_status.set(f'{ready} TLS connections · {int(got)/1048576:.1f} MiB received · {int(sent)/1048576:.1f} MiB served · {miss} misses · {skip} skips · {fail} failures')

    def settings(self):
        data=definition(self.hot.get(),self.cold.get(),self.letter.get(),self.name.get())
        data['idleSeconds']=TTL[self.ttl.get()]
        data['id']='vsfs-'+self.letter.get()[0].lower()
        pin=self.pin.get().strip().lower()
        if pin or self.sharing.get():
            if data['coldPath'].startswith('nfs://') or not re.fullmatch('[0-9a-f]{64}',pin) or pin==self.local_id.get():
                raise ValueError('Enter the other device’s 64-character public ID for SMB sharing.')
            data.update(peerID=pin,bonjour=self.sharing.get())
        return data

    def save(self):
        try:
            data=self.settings()
            self.owner.check(self,data)
            self.owner.persist(self,data)
            self.notice.set('Saved. Changes apply on the next mount.')
            self.owner.refresh()
        except (ValueError,OSError) as e:
            messagebox.showerror('Cannot save drive',str(e),parent=self.window)

    def find(self):
        host=self.server.get()
        self.search.configure(state='disabled')
        self.shares.configure(values=[])
        self.notice.set('Checking NFSv4.1 access…')
        def work():
            try: self.events.put((host,discover(host),''))
            except Exception as e: self.events.put((host,[],str(e)))
        threading.Thread(target=work,daemon=True).start()

    def browse(self, variable):
        path=filedialog.askdirectory(parent=self.window,title='Choose storage folder')
        if path: variable.set(path.replace('/', '\\'))

    def mount(self, library=False):
        if self.process or self.owner.closing or self.owner.installing: return
        try:
            letter=self.letter.get()
            if any(d.process and d.active_letter==letter for d in self.owner.drives) or occupied(letter): raise ValueError(f'{letter} is already in use. Choose another letter.')
            self.active_letter=letter
            self.library=library
            run=ROOT/'.tools'/('gui-'+uuid.uuid4().hex)
            run.parent.mkdir(exist_ok=True)
            if library:
                drive=self.settings()
                self.owner.check(self,drive,True)
                self.active=drive
                self.owner.update_roots.add(drive['hotPath'])
                self.transport='NFSv4.1' if drive['coldPath'].startswith('nfs://') else 'Windows'
                command=[str(BACKEND),drive['coldPath'],drive['hotPath'],letter,drive['name']]
                self.active_name=drive['name']
            else:
                command=[str(ROOT/'target/debug/vsfs-drive.exe'),str(run),letter]
            self.log_path=run.with_suffix('.log')
            self.log=self.log_path.open('w')
            env=dict(os.environ,VSFS_PROGRESS="1",VSFS_SYNC="1",VSFS_IDLE_SECONDS=str(TTL[self.ttl.get()]))
            if self.owner.isolated: env.pop('VSFS_SYNC',None)
            env.pop('VSFS_PEER_PIN',None)
            self.peer_offset=0
            if library and drive.get('bonjour'):
                env['VSFS_PEER_PIN']=drive['peerID']
                self.peer_status.set('Starting Bonjour…')
            self.process=subprocess.Popen(command,env=env,
                stdin=subprocess.PIPE,stdout=self.log,stderr=self.log,creationflags=subprocess.CREATE_NO_WINDOW)
            self.started=time.monotonic()
            self.ready=False
            self.stopping=False
            self.owner.refresh()
            self.status.set(f'Checking storage and mounting {letter}…' if library else f'Starting test drive on {letter}…')
            self.library_button.configure(state='disabled')
            self.mount_button.configure(state='disabled'); self.stop_button.configure(state='normal',text='Cancel mount')
        except (OSError,ValueError) as e:
            if self.log: self.log.close(); self.log=None
            if self.owner.isolated: raise
            messagebox.showerror('Cannot mount',str(e),parent=self.window)

    def sync_now(self):
        if self.publisher and not self.stopping:
            self.publisher.request()
            self.sync_status.set('Sync requested')

    def sync_display(self, message):
        if message != self.sync_status.get():
            self.sync_status.set(message)

    def stop(self):
        if self.process and self.process.poll() is None and not self.stopping:
            self.stopping=True
            self.sync_button.configure(state='disabled')
            if self.publisher:
                self.publisher.stop()
                self.sync_display('Stopping sync \u00b7 Pending files remain in HOT')
            self.status.set('Unmounting... Close applications using this drive if this takes a while.')
            self.finish_stop()

    def finish_stop(self):
        if self.publisher and self.publisher.is_alive():
            self.window.after(150,self.finish_stop)
            return
        if self.process and self.stopping:
            try: self.process.stdin.write(b'\n'); self.process.stdin.flush()
            except (OSError,ValueError): pass

    def poll(self):
        if not self.identity_events.empty():
            roots,value,error=self.identity_events.get()
            self.id_button.configure(state='normal')
            if roots==(self.hot.get().strip(),self.cold.get().strip()):
                self.local_id.set(value)
                self.notice.set(error or 'Copy this public ID to the other device and enter its ID here.')
        if self.process and self.library and self.active.get('bonjour'):
            self.peer_updates()
        if not self.events.empty():
            host,paths,error=self.events.get()
            self.search.configure(state='normal')
            if host==self.server.get():
                self.shares.configure(values=paths)
                self.notice.set(error or (f'{len(paths)} readable roots. Choose one from COLD.' if paths else 'No readable roots listed. Enter the full NFS URL in COLD.'))
                if paths: self.shares.focus_set()

        if self.process:
            code=self.process.poll()
            if code is not None:
                self.pending_link=None
                if self.icon_active:
                    self.owner.drive_icons.eject(self.active_letter)
                    self.icon_active=False
                if self.publisher:
                    self.publisher.stop()
                    if self.publisher.is_alive():
                        self.timer=self.window.after(200,self.poll)
                        return
                    self.publisher=None
                self.peer_status.set('')
                self.sync_display('')
                self.sync_button.configure(state='disabled')
                self.log.close(); self.log=None
                output=self.log_path.read_text(encoding='utf-8',errors='replace')
                stopped='Library unmounted' if self.library else 'Test drive unmounted'
                errors=[line for line in output.splitlines() if not line.startswith(('STEP ','READY ','fills=','ROOTS\t'))]
                step=next((line[5:] for line in reversed(output.splitlines()) if line.startswith('STEP ')), 'Drive')
                reason=' '.join(errors)[-400:] or f'Worker exited ({code})'
                if self.ready: step='Drive'
                if self.stopping and not self.ready: stopped='Mount canceled'
                self.status.set(stopped if code==0 else f'{step} failed: {reason}')
                self.stopping=False
                self.ready=False
                if self.owner.hidden and not self.owner.closing: self.owner.restore()
                self.library_button.configure(state='normal')
                self.process.stdin.close(); self.process=None
                self.mount_button.configure(state='normal'); self.stop_button.configure(state='disabled')
                if self.owner.closing and not self.owner.running(): self.window.destroy(); return
            elif not self.stopping and not self.ready:
                with self.log_path.open(encoding='utf-8',errors='replace') as log:
                    lines=log.read().split('\n')
                if any(line.startswith('READY ') for line in lines):
                    self.ready=True
                    if self.owner.drive_icons and self.process.poll() is None and occupied(self.active_letter):
                        self.owner.drive_icons.mount(self.active_letter)
                        self.icon_active=True
                    if self.library and self.owner.isolated:
                        self.sync_display('Isolated volume · Uploads disabled')
                    elif self.library and self.transport=='Windows':
                        from vsfs_sync import Publisher
                        roots=next((line.split('\t') for line in lines if line.startswith('ROOTS\t')),[])
                        if len(roots)==3:
                            self.publisher=Publisher(*roots[1:])
                            self.publisher.start()
                            self.sync_button.configure(state='normal')
                            self.sync_display(self.publisher.message)
                        else:
                            self.sync_display('Sync unavailable \u00b7 Missing storage paths')
                    elif self.library:
                        self.sync_display('NFS writes stay in HOT \u00b7 Uploads unavailable')
                    self.stop_button.configure(text='Unmount')
                    self.status.set(f'Library mounted on {self.active_letter} ({self.active_name}) · {self.transport} · HOT staging' if self.library else f'Test drive mounted on {self.active_letter} — fixture.bin only')
                    if self.pending_link:
                        from vsfs_links import open_link
                        url,self.pending_link=self.pending_link,None
                        self.window.after_idle(open_link,self.owner,url)
                else:
                    step=next((line[5:] for line in reversed(lines) if line.startswith('STEP ')), 'Starting')
                    self.status.set(f'{step} on {self.active_letter} ({int(time.monotonic()-self.started)}s)')
            elif self.publisher and not self.stopping:
                self.sync_display(self.publisher.message)
        if self.process or self.badge.get()!='Offline': self.owner.refresh()
        self.timer=self.window.after(200 if self.process and not self.ready else 750,self.poll)


def main(args):
    from vsfs_instance import desktop
    link=args[1] if len(args)==2 and args[0]=='--link' else None
    with desktop(link) as inbox:
        if inbox is None:
            return
        run_window(inbox,link)


def run_window(inbox,link):
    from vsfs_links import open_link
    from vsfs_drive_icon import DriveIcons
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('Vainsoft.vsFS')
    window=tk.Tk()
    app=App(window,DriveIcons())
    app.inbox=inbox

    def dispatch():
        nonlocal link
        if app.closing: return
        try:
            if app.installing or window.grab_current(): return
            if link is not None:
                request,link=link,None
            else:
                request=inbox.take()
            if request == '':
                app.restore()
            elif request is not None:
                open_link(app,request)
        finally:
            # Schedule after dialogs return, never reenter link handling.
            if not app.closing: window.after(100,dispatch)

    window.after_idle(dispatch)
    window.mainloop()


if __name__ == '__main__':
    import sys
    try:
        main(sys.argv[1:])
    except (OSError,ValueError) as exc:
        ctypes.windll.user32.MessageBoxW(None,str(exc),'Cannot start vsFS',0x10)
        sys.exit(1)
