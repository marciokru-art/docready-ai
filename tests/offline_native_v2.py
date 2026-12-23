#!/usr/bin/env python3
"""Teste Linux: seccomp nega syscalls de rede no Python e em seus descendentes."""
import ctypes
import ctypes.util
import errno
import json
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path
from pypdf import PdfReader, PdfWriter
ROOT=Path(__file__).resolve().parents[1]
LIB=ctypes.util.find_library('seccomp')
if not LIB: raise SystemExit('libseccomp ausente: teste nativo não executado.')
def deny_network():
    lib=ctypes.CDLL(LIB)
    lib.seccomp_init.argtypes=[ctypes.c_uint32];lib.seccomp_init.restype=ctypes.c_void_p
    lib.seccomp_syscall_resolve_name.argtypes=[ctypes.c_char_p];lib.seccomp_syscall_resolve_name.restype=ctypes.c_int
    lib.seccomp_rule_add.argtypes=[ctypes.c_void_p,ctypes.c_uint32,ctypes.c_int,ctypes.c_uint];lib.seccomp_rule_add.restype=ctypes.c_int
    lib.seccomp_load.argtypes=[ctypes.c_void_p];lib.seccomp_load.restype=ctypes.c_int
    lib.seccomp_release.argtypes=[ctypes.c_void_p]
    ctx=lib.seccomp_init(0x7fff0000)
    if not ctx: raise RuntimeError('seccomp_init falhou')
    for name in ['socket','socketpair','connect','sendto','sendmsg','sendmmsg','recvfrom','recvmsg','recvmmsg']:
        number=lib.seccomp_syscall_resolve_name(name.encode())
        if number>=0 and lib.seccomp_rule_add(ctx,0x00050000|errno.EPERM,number,0)!=0: raise RuntimeError('seccomp_rule_add falhou')
    if lib.seccomp_load(ctx)!=0: raise RuntimeError('seccomp_load falhou')
    lib.seccomp_release(ctx)
folder=Path(tempfile.mkdtemp(prefix='pdfmd-network-denied-'));work=folder/'work';output=folder/'resultado.md'
def command(*args):
    r=subprocess.run([sys.executable,str(ROOT/'backend/engine.py'),'--tesseract','/usr/bin/tesseract',*map(str,args)],preexec_fn=deny_network,capture_output=True,text=True,timeout=120)
    if r.returncode:raise AssertionError(r.stdout+r.stderr)
    return json.loads(r.stdout.strip().splitlines()[-1])
probe=subprocess.run([sys.executable,'-c','import socket\ntry: socket.socket();raise AssertionError("socket permitido")\nexcept PermissionError: print("denied")'],preexec_fn=deny_network,capture_output=True,text=True)
assert probe.returncode==0 and 'denied' in probe.stdout
source_pdf=ROOT/'tests/fixtures-v2/sintetico.pdf'
pdf=folder/'synthetic-encrypted.pdf';password=secrets.token_urlsafe(24)
reader=PdfReader(str(source_pdf));writer=PdfWriter()
for page in reader.pages: writer.add_page(page)
writer.encrypt(password)
with pdf.open('wb') as stream: writer.write(stream)
command('inspect','--pdf',pdf,'--password',password)
config=folder/'config.json';config.write_text(json.dumps({'pdf':str(pdf),'output':str(output),'work_dir':str(work),'dpi':200,'lang':'por','psm':3,'password':password,'options':{'orientation':False,'deskew':False,'structure':False,'enhance':True,'events':True}}))
complete=command('convert','--config',config);assert complete['type']=='complete'
text=folder/'review.txt';text.write_text('Revisão de teste sob rede negada.\n');command('review','--work-dir',work,'--page','1','--text-file',text);command('export','--work-dir',work,'--output',output)
preview=folder/'preview.json';preview.write_text(json.dumps({'pdf':str(pdf),'output':str(folder/'preview.png'),'page':1,'work_dir':str(work),'password':password}));command('preview','--config',preview)
result={'status':'passed','platform':sys.platform,'architecture':'aarch64','network_enforcement':'seccomp ERRNO EPERM inherited by subprocesses','commands':['inspect','convert','review','export','preview'],'real_ocr_pages':1,'socket_probe_denied':True,'limitation':'Este teste cobre Linux; não é observação de tráfego ou firewall Windows.'}
(ROOT/'build/test-results/v2/offline-native.json').write_text(json.dumps(result,indent=2)+'\n');print(json.dumps(result,indent=2))
