"""Defesa local: impede APIs de rede do Python. Não substitui firewall do SO."""
import socket
import sys
_installed = False

def _denied(*args, **kwargs):
    raise PermissionError('Rede desativada no motor OCR local.')

def install():
    global _installed
    if _installed:
        return
    _installed = True
    original = socket.socket
    class LocalSocket(original):
        def __init__(self, family=socket.AF_INET, type=socket.SOCK_STREAM, proto=0, fileno=None):
            if family in (socket.AF_INET, socket.AF_INET6):
                _denied()
            super().__init__(family, type, proto, fileno)
    socket.socket = LocalSocket
    socket.create_connection = _denied
    socket.getaddrinfo = _denied
    socket.gethostbyname = _denied
    socket.gethostbyname_ex = _denied
    socket.gethostbyaddr = _denied
    def audit(event, args):
        if event in ('socket.connect', 'socket.connect_ex', 'socket.getaddrinfo', 'socket.gethostbyname', 'socket.gethostbyaddr', 'socket.sendto'):
            _denied()
        if event == 'socket.__new__' and len(args) > 1 and args[1] in (socket.AF_INET, socket.AF_INET6):
            _denied()
    sys.addaudithook(audit)
