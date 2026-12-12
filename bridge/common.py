import ipaddress
import json
import os
import re
import subprocess
from pathlib import Path

ID = re.compile(r'^[a-zA-Z0-9_-]{1,80}$')
BUS = re.compile(r'^(?:0|[1-9][0-9]{0,4})-[1-9][0-9]{0,4}(?:\.[1-9][0-9]{0,4}){0,3}$')

def identifier(value):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise ValueError('Invalid identifier')
    return value

def busid(value):
    if not isinstance(value, str) or not BUS.fullmatch(value):
        raise ValueError('Invalid USB/IP bus ID')
    return value

def address(value):
    # Numeric addresses only: no DNS rebinding, options, URL fragments or shell input.
    return str(ipaddress.ip_address(value))

def atomic_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.tmp')
    with open(temp, 'w', encoding='utf-8') as f:
        if os.name != 'nt':
            os.chmod(temp, 0o600)
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, path)

def load_json(path, default=None):
    try:
        with open(path, encoding='utf-8-sig') as f:
            return json.load(f)
    except FileNotFoundError:
        return default

def command(args, timeout=12):
    try:
        result = subprocess.run(args, capture_output=True, text=True, encoding='utf-8',
                                errors='replace', timeout=timeout, shell=False,
                                env={**os.environ, 'LC_ALL': 'C'},
                                creationflags=0x08000000 if os.name == 'nt' else 0)
    except FileNotFoundError as exc:
        raise RuntimeError(f'缺少命令 {args[0]}，请按部署说明安装依赖') from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f'{args[0]} 执行超时；下一轮将核对实际状态') from exc
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout or f'exit {result.returncode}')[-1800:].strip())
    return result.stdout
