"""Isolate all Explorer registry and notification activity from the desktop."""
from contextlib import nullcontext
from vsfs_drive_icon import DriveIcons, DRIVES, ALTERNATE, ICO


class Registry:
    HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE = 'user', 'machine'
    KEY_READ, KEY_WRITE, REG_SZ = 1, 2, 1

    def __init__(self):
        self.keys = {}

    def OpenKey(self, hive, path, *args):
        if (hive,path) not in self.keys:
            raise FileNotFoundError()
        return nullcontext((hive,path))

    def CreateKeyEx(self, hive, path, *args):
        assert hive == 'user'
        self.keys.setdefault((hive,path),{})
        return self.OpenKey(hive,path)

    def QueryInfoKey(self, key):
        children = sum(hive == key[0] and path.startswith(key[1]+'\\') for hive,path in self.keys)
        return children,len(self.keys[key]),0

    def SetValueEx(self,key,name,_,kind,value):
        self.keys[key][name] = (value,kind)

    def QueryValueEx(self,key,name):
        if name not in self.keys[key]:
            raise FileNotFoundError()
        return self.keys[key][name]

    def DeleteValue(self,key,name):
        del self.keys[key][name]

    def DeleteKey(self,hive,path):
        assert self.QueryInfoKey((hive,path))[:2] == (0,0)
        del self.keys[hive,path]


def icon_path(letter):
    return DRIVES+'\\'+letter[0]+r'\DefaultIcon'


def check_preservation():
    r=Registry()
    events=[]
    icons=DriveIcons(r,events.append)
    for hive,base in [('user',DRIVES),('machine',DRIVES),('user',ALTERNATE),('machine',ALTERNATE)]:
        key=hive,base+r'\V\DefaultIcon'
        r.keys[key]={'':('personal.ico',1)}
        icons.mount('V:')
        icons.eject('V:')
        assert not events and r.keys.pop(key)=={'':('personal.ico',1)}
    icons.mount('V:')
    key='user',icon_path('V:')
    assert r.keys[key]['']==(f'"{ICO}",0',1)
    r.keys[key]['']=('replacement.ico',1)
    icons.close()
    assert r.keys[key]['']==('replacement.ico',1)
    assert events==['V:','V:']

