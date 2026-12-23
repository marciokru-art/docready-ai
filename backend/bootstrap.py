#!/usr/bin/env python3
"""Inicialização controlada, compatível com Python Windows embeddable/_pth."""
import json
import sys
import traceback
from pathlib import Path

def main():
    directory=str(Path(__file__).resolve().parent)
    if directory not in sys.path:
        sys.path.insert(0,directory)
    try:
        import engine
        return engine.main()
    except Exception as error:
        # No PDF, password or OCR text is read by this initializer. Failures
        # before the engine handles its protocol remain visible to Electron.
        message=f"Falha na inicialização do motor local ({type(error).__name__}): {error}"
        sys.stdout.write(json.dumps({'type':'error','message':message},ensure_ascii=False)+'\n')
        sys.stdout.flush()
        traceback.print_exc(file=sys.stderr)
        return 1
if __name__=='__main__':
    raise SystemExit(main())
