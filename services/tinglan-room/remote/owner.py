"""Install exactly one credential over the owner's already pinned SSH connection."""
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

BASE=Path('/opt/tinglan-remote')
sys.path.insert(0,str(BASE))
from credentials import valid_record

STORE=Path('/etc/tinglan-remote')
ACCOUNT=STORE/'account.json'
SERVICE='tinglan-room-web.service'

def update():
    os.umask(0o077)
    if (os.getuid()!=0 or STORE.resolve()!=STORE or STORE.stat().st_mode&0o077
            or ACCOUNT.resolve()!=ACCOUNT or ACCOUNT.stat().st_uid!=0 or ACCOUNT.stat().st_mode&0o077):
        raise PermissionError
    buf=sys.stdin.buffer.read(512)
    if len(buf)>=512:raise ValueError
    record=json.loads(buf)
    if not valid_record(record):raise ValueError
    with (STORE/'configure.lock').open('a')as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        old=json.loads(ACCOUNT.read_bytes())
        if old!={'pending':True} and old!=record:
            return 'already'
        if old!=record:
            with tempfile.NamedTemporaryFile(dir=STORE,delete=False) as f:
                tmp=Path(f.name)
                f.write(json.dumps(record,separators=(',',':')).encode())
                f.flush()
                os.fsync(f.fileno())
            tmp.replace(ACCOUNT)
            fd=os.open(STORE,os.O_RDONLY|os.O_DIRECTORY)
            try:os.fsync(fd)
            finally:os.close(fd)
        subprocess.run(['/usr/bin/systemctl','restart',SERVICE],capture_output=True,timeout=18,check=True)
        subprocess.run(['/usr/bin/systemctl','is-active','--quiet',SERVICE],capture_output=True,timeout=6,check=True)
        return 'created'

if __name__=='__main__':
    try:print(update())
    except Exception:
        print('unavailable')
        raise SystemExit(1)
