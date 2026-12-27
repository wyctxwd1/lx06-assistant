"""Build private application runtimes in a disposable bookworm ARM64 container."""
from pathlib import Path as P
import shutil,subprocess,zipfile,re
base=P('pilot/assistant')
target=base/'runtime'
lib=base/'speech-arm64/lib'
notice=P('pilot/NOTICES/runtime')
for d in (target/'bin',target/'lib/python3.11/lib-dynload',lib,notice):d.mkdir(parents=True,exist_ok=True)
py=P('/usr/lib/python3.11')
libs=set()
files=[]
def take(src,dest):
    shutil.copyfile(src,dest)
    dest.chmod(0o700 if dest.parent==target/'bin' else 0o600)
    files.append(src)
    text=subprocess.check_output(['ldd',str(src)]).decode()
    if "not found" in text:raise Exception('Missing dependency')
    for dep in re.findall(r'=> (/\S+)',text):libs.add(P(dep))
take(P('/usr/bin/python3.11'),target/'bin/python3.11')
ssh=P('/tmp/sshclient/usr/bin/ssh')
assert ssh.exists()
take(ssh,target/'bin/ssh.bin')
with zipfile.ZipFile(target/'lib/python311.zip','w',compression=zipfile.ZIP_DEFLATED,compresslevel=5) as z:
    for src in sorted(py.rglob('*.py')):
        name=src.relative_to(py)
        if name.parts[0] in ('test','idlelib','tkinter','ensurepip','lib2to3','turtledemo','distutils','venv','pydoc_data','unittest','ctypes','wsgiref','xmlrpc','xml','http','sqlite3','pdb.py','asyncio','email','dbm','multiprocessing') or len(name.parts)>3 or 'test' in name.parts:continue
        z.write(src,str(name))
needed=set('_json _bz2 _lzma _hashlib termios _typing _queue resource audioop _posixshmem _multiprocessing mmap _decimal _csv _contextvars _multibytecodec _codecs_cn _codecs_hk _codecs_tw _zoneinfo _uuid grp pwd _statistics _opcode _bisect _heapq _socket _sha3 _blake2 _struct'.split())
for src in (py/'lib-dynload').glob('*.so'):
    if src.name.split('.')[0] not in needed: continue
    take(src,target/'lib/python3.11/lib-dynload'/src.name)
for dep in sorted(libs):
    if (lib/dep.name).is_file():
        assert dep.read_bytes()==(lib/dep.name).read_bytes()
    else:shutil.copyfile(dep,lib/dep.name)
files.extend(sorted(libs))
packages={'python3.11','libpython3.11-stdlib','libpython3.11-minimal'}
for f in files:
    if f==ssh:continue
    for v in [str(f.resolve()),str(f),str(f.resolve()).removeprefix('/usr')]:
        row=subprocess.run(['dpkg-query','-S',v],capture_output=True)
        if row.returncode==0:
            packages.add(row.stdout.decode().split(':')[0])
            break
    else:print('NO OWNER',f)
listing=[]
for package in sorted(packages):
    doc=P('/usr/share/doc')/package/'copyright'
    if doc.is_file():shutil.copyfile(doc,notice/(package+'.txt'))
    else:print('NO DOC',package)
    listing.append(subprocess.check_output(['dpkg-query','-W',package]).decode().strip())
shutil.copyfile('/tmp/sshclient/usr/share/doc/openssh-client/copyright',notice/'openssh-client.txt')
listing.append('openssh-client '+subprocess.check_output('dpkg-deb -f debs/openssh-client_*.deb Version',shell=True).decode().strip())
(notice/'debian-versions.txt').write_text('\n'.join(listing)+'\n')
print('system libraries',len(libs),'package records',len(listing))
print('runtime MiB',sum(f.stat().st_size for path in [target,lib] for f in path.rglob('*') if f.is_file())/1048576)
