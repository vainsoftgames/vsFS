"""Tk presentation. Workers never access Tk or drive objects."""
from concurrent.futures import Future
import threading
import tkinter as tk
from tkinter import messagebox
from tkinter.scrolledtext import ScrolledText

from gui_design import BG, PANEL, TEXT, ACCENT, button, text, row
import vsfs_updates as store
import vsfs_install as setup


class Updates:
    def __init__(self, app):
        self.app = app
        self.window = None
        self.busy = False
        self.release = self.path = None
        self.status = tk.StringVar(app.window, 'Check the VainSoft App Store for a Windows release.')
        self.auto = tk.BooleanVar(app.window)

    def startup(self):
        if not self.busy and not self.app.closing:
            try:
                if store.preference('startup'):
                    self.check(startup=True)
            except Exception as exc:
                self.status.set(f'Startup check skipped. {exc}')

    def toggle(self):
        try:
            store.preference('enable' if self.auto.get() else 'disable')
        except Exception as exc:
            self.auto.set(not self.auto.get())
            self.status.set(f'Could not save preference. {exc}')

    def show(self):
        if self.window:
            self.window.deiconify()
            self.window.lift()
            return
        win = self.window = tk.Toplevel(self.app.window, bg=BG, padx=26, pady=22)
        win.title('vsFS · Updates')
        win.transient(self.app.window)
        win.protocol('WM_DELETE_WINDOW', self.hide)
        text(win, 'VAINSOFT APP STORE', 9, ACCENT).pack(anchor='w')
        try:
            current = store.installed()
            self.auto.set(store.preference())
        except Exception as exc:
            current = 'unavailable'
            self.status.set(str(exc))
        text(win, f'vsFS  {current}   ·   Windows x64', 17, TEXT).pack(anchor='w', pady=(3, 14))
        tk.Checkbutton(win, text='Check on startup, at most once every 24 hours',
                       variable=self.auto, command=self.toggle, bg=BG, fg=TEXT, selectcolor=PANEL,
                       activebackground=BG, activeforeground=TEXT, font=('Segoe UI', 10)).pack(anchor='w')
        text(win, var=self.status, size=10, color=ACCENT, wraplength=530).pack(anchor='w', pady=14)
        self.title = text(win, 'Release notes', 11, TEXT)
        self.title.pack(anchor='w', pady=(0, 6))
        self.notes = ScrolledText(win, height=9, width=60, wrap='word', bg=PANEL, fg=TEXT,
                                  relief='flat', padx=12, pady=10, font=('Segoe UI', 10))
        self.notes.pack(fill='both', expand=True)
        bar = row(win, (18, 0))
        self.actions = [
            button(bar, 'Check now', self.check),
            button(bar, 'Get update', self.download, True),
            button(bar, 'Full download', lambda: self.download(True)),
            button(bar, 'Run setup…', self.install)]
        for action in self.actions:
            action.pack(side='left', padx=4)
        self.paint()

    def hide(self):
        if not self.app.installing:
            self.window.withdraw()

    def paint(self):
        item = self.release
        self.app.update_button.configure(text='Updates' + ('  •  ' + item['version'] if item else ''))
        if not self.window:
            return
        self.title.configure(text=f"vsFS {item['version']}   ·   {item['size']/1048576:.1f} MB" if item else 'Release notes')
        self.notes.configure(state='normal')
        self.notes.delete('1.0', 'end')
        self.notes.insert('1.0', item['release_notes'] if item else 'No new release selected.')
        self.notes.configure(state='disabled')
        for action, enabled in zip(self.actions, (True, item, item, self.path)):
            action.configure(state='normal' if enabled and not self.busy else 'disabled')

    def work(self, label, task, done):
        if self.busy:
            return
        self.busy = True
        self.status.set(label)
        self.paint()
        future = Future()

        def worker():
            try:
                future.set_result(task())
            except Exception as exc:
                future.set_exception(exc)

        def poll():
            if not future.done():
                self.app.window.after(100, poll)
                return
            self.busy = self.app.installing = False
            try:
                done(future.result())
            except Exception as exc:
                self.status.set(str(exc) if isinstance(exc, (store.UpdateError, OSError))
                                else 'Could not verify update information. Check again later.')
            if not self.app.closing:
                self.paint()

        threading.Thread(target=worker, daemon=True).start()
        self.app.window.after(100, poll)

    def check(self, startup=False):
        if self.busy:
            return
        self.release = self.path = None

        def request():
            if not startup:
                store.preference('manual')
            return store.check()

        def done(item):
            self.release = item
            self.status.set('Update available. Get update tries a matching patch first.'
                            if item else 'vsFS is up to date.')

        self.work('Checking for updates…', request, done)

    def download(self, full=False):
        item = self.release
        self.path = None

        def done(result):
            self.path, method = result
            self.status.set(f'{method} · Size and SHA-256 verified. Publisher checked before launch.\n{self.path}')

        self.work('Downloading and checking package…', lambda: store.download(item, full), done)

    def install(self):
        if not messagebox.askyesno('Run vsFS setup?',
                'Verify the publisher and open interactive setup? vsFS will close if setup starts. '
                'Your current files will remain in place until you proceed in setup.',
                parent=self.window, default='no'):
            return
        try:
            setup.idle(self.app)
        except store.UpdateError as exc:
            self.status.set(str(exc))
            return
        roots = tuple(self.app.update_roots)
        item, path = self.release, self.path
        self.app.installing = True
        self.window.grab_set()

        def handoff():
            setup.launch(item, path, roots)

        self.work('Checking files, Windows publisher and pending saves…', handoff, lambda _: self.app.exit())
        self.release_grab()

    def release_grab(self):
        if self.app.installing:
            self.app.window.after(150, self.release_grab)
        else:
            self.window.grab_release()
