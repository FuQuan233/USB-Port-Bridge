"""Offline usbipd prerequisite installation for the elevated Windows executable."""
import hashlib
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading

MSI_NAME = 'usbipd-win_5.3.0_x64.msi'
MSI_SHA256 = '1c984914aec944de19b64eff232421439629699f8138e3ddc29301175bc6d938'

def resource_root():
    return Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parents[1]))

def find_usbipd():
    candidates = [shutil.which('usbipd')]
    if os.name == 'nt':
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\usbipd-win', 0,
                                winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
                folder, _ = winreg.QueryValueEx(key, 'APPLICATIONFOLDER')
                candidates.append(str(Path(folder) / 'usbipd.exe'))
        except OSError:
            pass
    candidates.append(str(Path(os.environ.get('ProgramFiles', r'C:\Program Files')) / 'usbipd-win' / 'usbipd.exe'))
    return next((str(Path(p)) for p in candidates if p and Path(p).is_file()), None)

def verify_payload(root):
    vendor = Path(root) / 'vendor'
    manifest = json.loads((vendor / 'manifest.json').read_text(encoding='utf-8'))
    msi, transform = vendor / MSI_NAME, vendor / 'no-firewall.mst'
    if hashlib.sha256(msi.read_bytes()).hexdigest() != MSI_SHA256:
        raise RuntimeError('内置 usbipd 安装包校验失败，请重新获取完整发布包')
    if hashlib.sha256(transform.read_bytes()).hexdigest() != manifest['no_firewall_transform_sha256']:
        raise RuntimeError('内置安装配置校验失败，请重新获取完整发布包')
    return msi, transform

def install_payload(root, log_path, run=subprocess.run):
    msi, transform = verify_payload(root)
    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    # Windows Installer's system service must be able to reopen both payload
    # and logs. Do not install directly from the one-file per-user extraction dir.
    cache = log_path.parent / 'prerequisites' / '5.3.0'
    cache.mkdir(parents=True, exist_ok=True)
    staged_msi, staged_transform = cache / msi.name, cache / transform.name
    for source, target in ((msi, staged_msi), (transform, staged_transform)):
        shutil.copyfile(source, target)
        if hashlib.sha256(target.read_bytes()).digest() != hashlib.sha256(source.read_bytes()).digest():
            raise RuntimeError('系统安装目录中的文件校验失败')
    executable = str(Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32' / 'msiexec.exe')
    # Keep the signed upstream MSI intact. A narrowly scoped MST removes only
    # its firewall table rows; no firewall or VPN rule is added by this bootstrap.
    args = [executable, '/i', str(staged_msi), '/qn', '/norestart', 'ADDLOCAL=Server,Drivers',
            'TRANSFORMS=' + str(staged_transform), '/L*v', str(log_path)]
    result = run(args, shell=False, check=False, creationflags=0x08000000 if os.name == 'nt' else 0)
    if result.returncode == 1622:
        # Some machines restrict service access to profile/ProgramData logs.
        # Retry the log in Windows' system temp, without changing system policy.
        log_path = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'Temp' / 'USBPortBridge-usbipd-install.log'
        args[-1] = str(log_path)
        result = run(args, shell=False, check=False, creationflags=0x08000000 if os.name == 'nt' else 0)
    if result.returncode not in (0, 3010):
        if result.returncode == 1618:
            raise RuntimeError('另一项 Windows 安装正在运行，请稍后重试。日志：' + str(log_path))
        raise RuntimeError(f'usbipd-win 安装失败（{result.returncode}）。日志：{log_path}')
    return result.returncode == 3010

def ensure_dependency():
    if find_usbipd():
        return True
    import ctypes
    import tkinter as tk
    from tkinter import ttk, messagebox
    root = tk.Tk()
    root.title('USB Port Bridge · 首次运行')
    root.geometry('580x245')
    root.resizable(False, False)
    root.configure(bg='#eef2f6')
    frame = ttk.Frame(root, padding=24)
    frame.pack(fill='both', expand=True)
    ttk.Label(frame, text='正在准备 USB 转发组件', font=('Microsoft YaHei UI', 16, 'bold')).pack(anchor='w')
    status = tk.StringVar(value='安装内置的官方 usbipd-win 服务和驱动，完成后自动打开客户端。')
    ttk.Label(frame, textvariable=status, wraplength=520, font=('Microsoft YaHei UI', 10)).pack(anchor='w', pady=16)
    progress = ttk.Progressbar(frame, mode='indeterminate')
    progress.pack(fill='x')
    actions = ttk.Frame(frame)
    actions.pack(fill='x', pady=15)
    results = queue.Queue()
    success, busy = [False], [False]
    log_path = Path(os.environ.get('ProgramData', r'C:\ProgramData')) / 'USBPortBridge' / 'install-usbipd.log'

    def start():
        if busy[0]:
            return
        if not ctypes.windll.shell32.IsUserAnAdmin():
            status.set('需要管理员权限。请使用发布的 EXE，或以管理员身份运行 Python 源码。')
            return
        busy[0] = True
        retry.pack_forget()
        progress.start(12)
        status.set('正在安装官方 usbipd-win 5.3.0。请等待安装完成…')
        def worker():
            try:
                reboot = install_payload(resource_root(), log_path)
                if not find_usbipd():
                    raise RuntimeError('安装已结束，但未找到 usbipd.exe。请查看日志：' + str(log_path))
                results.put(('ok', reboot))
            except Exception as exc:
                results.put(('error', str(exc)))
        threading.Thread(target=worker, daemon=True).start()

    retry = ttk.Button(actions, text='重试安装', command=start)
    def poll():
        try:
            kind, value = results.get_nowait()
        except queue.Empty:
            root.after(200, poll)
            return
        busy[0] = False
        progress.stop()
        if kind == 'ok':
            success[0] = True
            if value:
                messagebox.showinfo('需要重启 Windows', 'USB 组件已安装。Windows 报告需要重启，重启后再共享设备。', parent=root)
            root.destroy()
            return
        status.set(value)
        retry.pack(side='left')
        root.after(200, poll)
    def close():
        if busy[0]:
            status.set('Windows 安装正在进行，请等待完成后再关闭。')
        else:
            root.destroy()
    ttk.Button(actions, text='关闭', command=close).pack(side='right')
    root.protocol('WM_DELETE_WINDOW', close)
    root.after(100, start)
    root.after(200, poll)
    root.mainloop()
    return success[0]
