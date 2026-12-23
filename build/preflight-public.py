#!/usr/bin/env python3
"""Inspect only tracked files (or source candidates before Git initialization).

Never prints matched sensitive content. Upstream license contacts and synthetic
fixtures are not classified as private documents or production credentials.
"""
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IGNORED = {'.git', 'node_modules', '__pycache__', '.pytest_cache', 'dist'}
PRIVATE_PARTS = {'real-work', 'recovered-v1', 'installer-extracted', 'test-results'}
TEXT_EXTENSIONS = {'.py', '.js', '.cjs', '.json', '.md', '.txt', '.nsi', '.yml', '.yaml', '.html', '.css'}
PATTERNS = {
    'private_key': re.compile(r'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----'),
    'github_token': re.compile(r'\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})\b'),
    'court_case': re.compile(r'\b\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4}\b'),
}


def candidates():
    if (ROOT / '.git').exists():
        data = subprocess.check_output(['git', 'ls-files', '-z'], cwd=ROOT)
        return [ROOT / p.decode('utf-8') for p in data.split(b'\0') if p]
    return [p for p in ROOT.rglob('*') if p.is_file() and not set(p.relative_to(ROOT).parts) & IGNORED]


def main():
    findings = []
    files = candidates()
    for file in files:
        relative = file.relative_to(ROOT)
        if set(relative.parts) & PRIVATE_PARTS or relative.name.startswith('real-4'):
            findings.append({'path': relative.as_posix(), 'type': 'private_or_generated_path'})
        if file.is_symlink():
            findings.append({'path': relative.as_posix(), 'type': 'symlink_not_allowed'})
            continue
        if file.stat().st_size > 95 * 1024 * 1024:
            findings.append({'path': relative.as_posix(), 'type': 'oversize_source_file'})
        if file.suffix.lower() not in TEXT_EXTENSIONS:
            continue
        # This scanner's detection expressions are not actual sensitive values.
        if file == Path(__file__).resolve():
            continue
        text = file.read_text(encoding='utf-8', errors='replace')
        for label, pattern in PATTERNS.items():
            if pattern.search(text):
                findings.append({'path': relative.as_posix(), 'type': label})
    print(json.dumps({'status': 'passed' if not findings else 'blocked',
                      'files_checked': len(files), 'findings': findings}, ensure_ascii=False, indent=2))
    raise SystemExit(1 if findings else 0)


if __name__ == '__main__':
    main()
