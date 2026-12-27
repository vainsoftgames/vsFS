"""Vainsoft-inspired desktop presentation; application behavior lives in vsfs_gui."""
from pathlib import Path
import tkinter as tk
from tkinter import ttk

BG='#101116'
SIDE='#13141b'
PANEL='#1a1b24'
BORDER='#30303e'
TEXT='#efede8'
MUTED='#a3a1b3'
ACCENT='#bda7f5'


def shell(app, window):
    window.title('vsFS · Storage workspace')
    window.geometry('1140x820')
    window.minsize(960,640)
    window.configure(bg=BG)
    style=ttk.Style(window)
    style.theme_use('clam')
    style.configure('TButton',font=('Segoe UI',10),padding=(16,10),background='#272735',foreground=TEXT,borderwidth=1,bordercolor=BORDER,focuscolor=ACCENT)
    style.map('TButton',background=[('active','#363348'),('disabled','#20212a')],foreground=[('disabled','#777587')])
    style.configure('Accent.TButton',background=ACCENT,foreground='#191420',bordercolor=ACCENT)
    style.map('Accent.TButton',background=[('active','#cbb9ff'),('disabled','#363044')],foreground=[('disabled','#8e839f')])
    style.configure('TEntry',fieldbackground='#111219',foreground=TEXT,insertcolor=ACCENT,bordercolor=BORDER,lightcolor=BORDER,darkcolor=BORDER,padding=10)
    style.map('TEntry',bordercolor=[('focus',ACCENT)])
    style.configure('TCombobox',fieldbackground='#111219',background='#272735',foreground=TEXT,arrowcolor=ACCENT,bordercolor=BORDER,padding=8)
    style.map('TCombobox',fieldbackground=[('readonly','#111219')],foreground=[('readonly',TEXT)])
    window.option_add('*TCombobox*Listbox.background','#20212b')
    window.option_add('*TCombobox*Listbox.foreground',TEXT)
    window.option_add('*TCombobox*Listbox.selectBackground','#423956')

    assets=Path(__file__).resolve().parent/'assets'
    from vsfs_tray import install_window_icons
    install_window_icons(window)
    app.logo=tk.PhotoImage(master=window,file=str(assets/'vsFS-32.png'))
    side=tk.Frame(window,bg=SIDE,width=230)
    side.pack(side='left',fill='y')
    side.pack_propagate(False)
    tk.Label(side,image=app.logo,text='   vsFS',compound='left',bg=SIDE,fg=TEXT,font=('Segoe UI Semibold',19)).pack(anchor='w',padx=22,pady=(28,4))
    app.summary=tk.StringVar()
    text(side,var=app.summary).pack(anchor='w',padx=22,pady=(0,30))
    button(side,'＋   Add drive',app.add).pack(fill='x',padx=16)
    app.hide_button=button(side,'Hide to tray',app.hide)
    button(side,'Exit vsFS',app.exit).pack(side='bottom',fill='x',padx=16,pady=(8,20))
    app.hide_button.pack(side='bottom',fill='x',padx=16)
    app.update_button=button(side,'Updates',lambda:app.updates.show())
    app.update_button.pack(side='bottom',fill='x',padx=16,pady=8)
    from vsfs_links import link_dialog
    button(side,'vsFS Links',lambda:link_dialog(app)).pack(side='bottom',fill='x',padx=16)
    text(side,'MY DRIVES',8,ACCENT).pack(anchor='w',padx=22,pady=(25,8))
    app.rows=viewport(side,12)
    tk.Frame(window,width=1,bg=BORDER).pack(side='left',fill='y')
    app.main=tk.Frame(window,bg=BG)
    app.main.pack(fill='both',expand=True)


def viewport(parent,pad):
    canvas=tk.Canvas(parent,bg=parent['bg'],highlightthickness=0,width=1)
    scroll=ttk.Scrollbar(parent,orient='vertical',command=canvas.yview)
    canvas.pack(side='left',fill='both',expand=True)
    def scrollrange(a,b):
        scroll.set(a,b)
        if float(a)>0 or float(b)<1: scroll.pack(side='right',fill='y')
        else: scroll.pack_forget()
    canvas.configure(yscrollcommand=scrollrange)
    body=tk.Frame(canvas,bg=parent['bg'])
    item=canvas.create_window(pad,0,window=body,anchor='nw')
    canvas.bind('<Configure>',lambda e:canvas.itemconfigure(item,width=max(1,e.width-2*pad)))
    body.bind('<Configure>',lambda e:canvas.configure(scrollregion=(0,0,1,e.height+20)))
    def wheel(e):
        if str(e.widget).startswith(str(canvas)) and not isinstance(e.widget,ttk.Combobox):
            canvas.yview_scroll(-int(e.delta/120),'units')
    parent.wheel_id=parent.winfo_toplevel().bind('<MouseWheel>',wheel,add='+')
    return body


def text(parent,value='',size=10,color=MUTED,var=None,**kw):
    return tk.Label(parent,text=value,textvariable=var,font=('Segoe UI',size),anchor='w',justify='left',
                    bg=parent['bg'],fg=color,**kw)


def button(parent,name,cmd,accent=False):
    return ttk.Button(parent,text=name,command=cmd,style='Accent.TButton' if accent else 'TButton')


def row(parent,pady=0):
    r=tk.Frame(parent,bg=parent['bg'])
    r.pack(fill='x',pady=pady)
    return r


def panel(d,app,ttl):
    import random
    d.name=tk.StringVar(value='vsFS')
    d.letter=tk.StringVar(value='V:')
    d.letters=[chr(i)+':' for i in range(86,91)]+[chr(i)+':' for i in range(68,86)]
    d.hot=tk.StringVar()
    d.cold=tk.StringVar()
    d.server=tk.StringVar()
    d.ttl=tk.StringVar(value='Until unmount')
    d.status=tk.StringVar(value='Ready to configure')
    d.sync_status=tk.StringVar()
    d.notice=tk.StringVar(value='Mount uses the current fields. Save to keep them for next time.')
    d.badge=tk.StringVar()
    d.row=tk.Button(app.rows,anchor='w',command=lambda:app.select(d),relief='flat',borderwidth=0,
                    font=('Segoe UI Semibold',11),padx=12,pady=12,activebackground='#463b5e',activeforeground=TEXT)
    d.row.pack(fill='x',pady=3)
    d.frame=tk.Frame(app.main,bg=BG)
    hero=tk.Canvas(d.frame,height=112,bg='#11111c',highlightthickness=0)
    hero.pack(fill='x')
    rng=random.Random(18)
    for i in range(260):
        x,y=rng.randrange(220,1500),rng.randrange(112)
        hero.create_oval(x,y,x+rng.choice([1,2]),y+1,outline='',fill=rng.choice(['#544e6b','#877ba1','#dad6ef']))
    hero.create_text(32,28,text='STORAGE   /   DRIVE MANAGER',anchor='w',fill=ACCENT,font=('Segoe UI Semibold',9))
    title=hero.create_text(30,71,anchor='w',fill=TEXT,font=('Segoe UI',24))
    state=hero.create_text(0,70,anchor='e',fill=ACCENT,font=('Segoe UI Semibold',11))
    def redraw(*_):
        width=max(12,(hero.winfo_width()-230)//22)
        name=d.name.get() or 'New drive'
        hero.itemconfigure(title,text=(name[:width]+'…' if len(name)>width else name)+'   '+d.letter.get())
        hero.coords(state,hero.winfo_width()-32,70)
        hero.itemconfigure(state,text='●   '+d.badge.get(),fill='#89dfc5' if d.ready else ACCENT)
    for v in (d.name,d.letter,d.badge): v.trace_add('write',redraw)
    hero.bind('<Configure>',redraw)
    actions=row(d.frame,(16,6))
    d.library_button=button(actions,'Mount drive',lambda:d.mount(True),True)
    d.library_button.pack(side='left',padx=(30,9))
    d.stop_button=button(actions,'Unmount',d.stop)
    d.sync_button=button(actions,'Sync now',d.sync_now)
    for b in (d.stop_button,d.sync_button):
        b.configure(state='disabled')
        b.pack(side='left',padx=(0,9))
    button(actions,'Save drive',d.save).pack(side='right',padx=30)
    text(d.frame,var=d.status,color=TEXT,wraplength=640).pack(fill='x',padx=30)
    text(d.frame,var=d.sync_status,color=ACCENT,wraplength=640).pack(fill='x',padx=30,pady=(0,8))
    body=viewport(d.frame,30)
    card=tk.Frame(body,bg=PANEL,highlightbackground=BORDER,highlightthickness=1)
    card.pack(fill='x')
    box=tk.Frame(card,bg=PANEL)
    box.pack(fill='x',padx=20,pady=16)
    def field(title,var,combo=None):
        r=row(box,5)
        text(r,title,10,TEXT,width=15).pack(side='left')
        widget=ttk.Entry(r,textvariable=var) if combo is None else ttk.Combobox(r,textvariable=var,values=combo)
        widget.configure(font=('Segoe UI',11),width=12)
        widget.pack(side='left',fill='x',expand=True)
        return r,widget
    r,_=field('Drive name',d.name)
    ttk.Combobox(r,textvariable=d.letter,values=d.letters,state='readonly',width=5,font=('Segoe UI',11)).pack(side='right',padx=(10,0))
    text(box,'STORAGE TIERS',8,ACCENT).pack(anchor='w',pady=(18,4))
    r,_=field('HOT  /  Local',d.hot)
    button(r,'Browse',lambda:d.browse(d.hot)).pack(side='right',padx=(10,0))
    r,d.shares=field('COLD  /  Library',d.cold,[])
    button(r,'Browse',lambda:d.browse(d.cold)).pack(side='right',padx=(10,0))
    r,_=field('NFS server IP',d.server)
    d.server.trace_add('write',lambda *_:d.shares.configure(values=[]))
    d.search=button(r,'Find shares',d.find)
    d.search.pack(side='right',padx=(10,0))
    text(box,'NFSv4.1 uses anonymous access on trusted networks. Writes stay local.',9,wraplength=560).pack(anchor='w')
    r,expiry=field('Expire idle HOT',d.ttl,list(ttl))
    expiry.configure(state='readonly')
    text(box,'Clean read cache only. Staged files stay in HOT. Unmount clears the cache.',9,wraplength=560).pack(anchor='w')
    d.pin=tk.StringVar()
    d.local_id=tk.StringVar()
    d.sharing=tk.BooleanVar()
    d.peer_status=tk.StringVar()
    text(box,'BONJOUR  /  SMB ONLY',8,ACCENT).pack(anchor='w',pady=(18,4))
    text(box,'Exchange public IDs only with a trusted device using this same SMB library.',9,wraplength=570).pack(anchor='w')
    r,local=field('My public ID',d.local_id)
    local.configure(state='readonly')
    d.id_button=button(r,'Get my ID',d.show_id)
    d.id_button.pack(side='right',padx=(10,0))
    r,_=field('Peer public ID',d.pin)
    button(r,'Clear',d.unpair).pack(side='right',padx=(10,0))
    tk.Checkbutton(box,text='Share clean cache with this peer on next mount',variable=d.sharing,
                   bg=PANEL,fg=TEXT,activebackground=PANEL,activeforeground=ACCENT,
                   selectcolor=BG,font=('Segoe UI',10)).pack(anchor='w')
    text(box,var=d.peer_status,color=ACCENT,wraplength=570).pack(anchor='w')
    text(body,var=d.notice,color=ACCENT,wraplength=620).pack(fill='x',pady=12)
    from vsfs_links import copy_link
    links=row(body,(0,10))
    for title,kind in [('Copy vsFS Link','root'),('Copy file link','file'),('Copy folder link','folder')]:
        button(links,title,lambda k=kind:copy_link(d,k)).pack(side='left',padx=(0,6))
    foot=row(body)
    d.mount_button=button(foot,'Mount test drive',d.mount)
    d.mount_button.pack(side='left')
    button(foot,'Remove profile',lambda:app.remove(d)).pack(side='right')
