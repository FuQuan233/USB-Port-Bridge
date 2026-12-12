import argparse
import ctypes
import hashlib
import os
from pathlib import Path
import queue
import sys
import threading
import tkinter as tk
from tkinter import ttk, messagebox
from . import __version__
from .client import Controller, DemoAdapter, DemoTransport

class ServerDialog(tk.Toplevel):
    def __init__(self, parent, controller, sid=None, value=None):
        super().__init__(parent)
        self.title('编辑 Linux 服务器' if sid else '添加 Linux 服务器')
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()
        value = value or {}
        frame = ttk.Frame(self, padding=22)
        frame.pack(fill='both', expand=True)
        ttk.Label(frame, text='客户端主动建立一条 Socket 连接，传输控制与 USB 数据。', font=('Microsoft YaHei UI', 10)).grid(columnspan=2, sticky='w', pady=(0, 14))
        self.vars = {}
        for i, (key, label, default) in enumerate([
            ('name', '服务器名称', 'Linux Server'), ('host', 'Linux IPv4 地址', ''),
            ('port', 'Socket 端口', '8787')]):
            var = tk.StringVar(value=str(value.get(key, default)))
            self.vars[key] = var
            ttk.Label(frame, text=label).grid(row=i+1, column=0, sticky='w', padx=(0, 18), pady=7)
            ttk.Entry(frame, textvariable=var, width=48).grid(row=i+1, column=1, sticky='ew')
        ttk.Label(frame, text='不需要 Token 或客户端 IP；连接标识由程序自动管理。', foreground='#64748b').grid(row=6, columnspan=2, sticky='w', pady=10)
        def save():
            from .common import address
            try:
                fields = {k: v.get().strip() for k, v in self.vars.items()}
                address(fields['host'])
                if not 1 <= int(fields['port']) <= 65535 or not fields['name']:
                    raise ValueError('请填写名称、有效地址和端口')
                controller.submit('server', id=sid, **fields)
                self.destroy()
            except Exception as exc:
                messagebox.showerror('配置无效', str(exc), parent=self)
        ttk.Button(frame, text='保存服务器', command=save).grid(row=7, column=1, sticky='e', pady=(8, 0))
        self.bind('<Return>', lambda _: save())
        self.bind('<Escape>', lambda _: self.destroy())

class App(tk.Tk):
    def __init__(self, controller, demo=False, mac=False):
        super().__init__()
        self.controller, self.demo, self.mac = controller, demo, mac
        self.title(f'USB Port Bridge {__version__}' + (' — 模拟演示' if demo else ''))
        self.geometry('1220x790')
        self.minsize(1020, 680)
        self.configure(bg='#eef2f6')
        style = ttk.Style(self)
        style.theme_use('clam')
        style.configure('.', font=('Microsoft YaHei UI', 10))
        style.configure('TFrame', background='#eef2f6')
        style.configure('TLabel', background='#eef2f6', foreground='#0f172a')
        style.configure('Card.TFrame', background='white', relief='solid', borderwidth=1)
        style.configure('Card.TLabel', background='white', foreground='#0f172a')
        style.configure('Treeview', rowheight=36, font=('Microsoft YaHei UI', 10))
        style.configure('Treeview.Heading', font=('Microsoft YaHei UI', 10, 'bold'), padding=7)
        style.configure('TButton', padding=(12, 7))
        header = tk.Frame(self, bg='#102a43', padx=24, pady=17)
        header.pack(fill='x')
        tk.Label(header, text='USB Port Bridge', bg='#102a43', fg='white', font=('Segoe UI', 23, 'bold')).pack(side='left')
        tk.Label(header, text='固定插口 · 持续映射 · Socket', bg='#102a43', fg='#b8d9ed', font=('Microsoft YaHei UI', 11)).pack(side='right')
        bar = ttk.Frame(self, padding=(22, 12))
        bar.pack(fill='x')
        ttk.Label(bar, text='把设备拖到服务器卡片，即可映射其物理 USB 插口。', font=('Microsoft YaHei UI', 11, 'bold')).pack(side='left')
        ttk.Button(bar, text='添加服务器', command=lambda: ServerDialog(self, controller)).pack(side='right')
        ttk.Button(bar, text='立即重试', command=lambda: controller.submit('retry')).pack(side='right', padx=8)
        body = ttk.Panedwindow(self, orient='horizontal')
        body.pack(fill='both', expand=True, padx=22)
        left = ttk.Frame(body)
        right = ttk.Frame(body)
        body.add(left, weight=3); body.add(right, weight=2)
        ttk.Label(left, text='本机 USB 设备', font=('Microsoft YaHei UI', 12, 'bold')).pack(anchor='w', pady=(0, 8))
        self.devices = ttk.Treeview(left, columns=('bus', 'name', 'connector'), show='headings', height=6, selectmode='browse')
        for key, label, width in [('bus', 'Bus ID（当前）', 110), ('name', '设备', 210), ('connector', '物理插口 / 诊断', 275)]:
            self.devices.heading(key, text=label); self.devices.column(key, width=width, minwidth=65)
        self.devices.pack(fill='both', expand=True)
        self.device_scroll = ttk.Scrollbar(left, orient='horizontal', command=self.devices.xview)
        self.device_scroll.pack(fill='x'); self.devices.configure(xscrollcommand=self.device_scroll.set)
        device_bar = ttk.Frame(left)
        device_bar.pack(fill='x', pady=(8, 0))
        if mac:
            ttk.Label(device_bar, text='按 macOS USB 端口路径映射 · 支持设备取决于可用的 USB 接口',
                      foreground='#64748b').pack(side='left')
        else:
            self.force_button = ttk.Button(device_bar, text='强制绑定', command=self.force_selected)
            self.force_button.pack(side='left')
            ttk.Label(device_bar, text='映射插口持续强制绑定 · 断开保留 · 设备通知唤醒重连', foreground='#64748b').pack(side='left', padx=10)
        ttk.Label(left, text='持续映射规则（空插口也会保留）', font=('Microsoft YaHei UI', 12, 'bold')).pack(anchor='w', pady=(18, 8))
        self.rules = ttk.Treeview(left, columns=('port', 'server', 'state'), show='headings', height=5, selectmode='browse')
        for key, label, width in [('port', '插口', 120), ('server', '目标服务器', 155), ('state', '当前状态', 320)]:
            self.rules.heading(key, text=label); self.rules.column(key, width=width, minwidth=65)
        self.rules.pack(fill='both', expand=True)
        scroll = ttk.Scrollbar(left, orient='horizontal', command=self.rules.xview)
        scroll.pack(fill='x'); self.rules.configure(xscrollcommand=scroll.set)
        rule_bar = ttk.Frame(left)
        rule_bar.pack(fill='x', pady=8)
        ttk.Button(rule_bar, text='移除所选映射', command=self.remove_rule).pack(side='left')
        ttk.Button(rule_bar, text='查看插口诊断', command=self.details).pack(side='left', padx=7)
        ttk.Label(left, text='关闭窗口保留规则；远端在租约到期后解除。再次启动会恢复。', foreground='#64748b').pack(anchor='w', pady=(0, 10))
        ttk.Label(right, text='Linux 服务器 · 拖到卡片上', font=('Microsoft YaHei UI', 12, 'bold')).pack(anchor='w', padx=(16, 0), pady=(0, 8))
        self.card_canvas = tk.Canvas(right, bg='#eef2f6', highlightthickness=0)
        self.card_canvas.pack(fill='both', expand=True, padx=(16, 0), side='left')
        server_scroll = ttk.Scrollbar(right, orient='vertical', command=self.card_canvas.yview)
        server_scroll.pack(side='right', fill='y')
        self.card_canvas.configure(yscrollcommand=server_scroll.set)
        self.cards = ttk.Frame(self.card_canvas)
        self.card_window = self.card_canvas.create_window((0, 0), window=self.cards, anchor='nw')
        self.cards.bind('<Configure>', lambda _: self.card_canvas.configure(scrollregion=self.card_canvas.bbox('all')))
        self.card_canvas.bind('<Configure>', lambda e: self.card_canvas.itemconfigure(self.card_window, width=e.width))
        self.card_widgets, self.card_labels = {}, {}
        self.hint = tk.StringVar(value='正在检查本机 USB 端口…')
        ttk.Label(self, textvariable=self.hint, wraplength=1150, foreground='#9a3412').pack(anchor='w', padx=24, pady=8)
        footer = ttk.Frame(self, padding=(22, 0, 22, 12))
        footer.pack(fill='x')
        ttk.Label(footer, text='单条出站 Socket', foreground='#475569').pack(side='left')
        if demo:
            ttk.Button(footer, text='模拟拔出 / 插入', command=lambda: controller.submit('demo_plug')).pack(side='right')
            ttk.Button(footer, text='模拟换设备 / 速度', command=lambda: controller.submit('demo_swap')).pack(side='right', padx=8)
        elif not mac:
            admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
            ttk.Label(footer, text='管理员权限 ✓' if admin else '需要以管理员身份运行以共享设备', foreground='#475569').pack(side='right')
        self.snapshot = {'cfg': controller.cfg, 'rows': [], 'states': {}, 'servers': {}, 'error': ''}
        self.row_ports, self.drag = {}, None
        for tree in (self.devices, self.rules):
            tree.bind('<ButtonPress-1>', self.drag_start)
            tree.bind('<B1-Motion>', self.drag_motion)
            tree.bind('<ButtonRelease-1>', self.drag_end)
        self.protocol('WM_DELETE_WINDOW', self.close)
        self.after(100, self.refresh)

    def copy_id(self):
        self.clipboard_clear(); self.clipboard_append(self.controller.cfg['client_id'])

    def remove_rule(self):
        selected = self.rules.selection()
        if selected:
            self.controller.submit('remove', port=selected[0])

    def force_selected(self):
        selected = self.devices.selection()
        if not selected:
            self.hint.set('请先选中要强制绑定的 USB 设备。')
            return
        key = self.row_ports.get(selected[0])
        row = next((r for r in self.snapshot['rows'] if r.get('port') == key and key), None)
        if not row or key not in self.snapshot['cfg']['rules']:
            self.hint.set('请先把此设备拖到服务器，建立可识别的物理插口映射。')
            return
        if row.get('raw', {}).get('IsForced'):
            self.hint.set('当前设备已经强制绑定，无需重复操作。')
            return
        self.controller.submit('force', port=key, instance=row['instance'])
        self.hint.set('正在解除当前挂接并切换驱动，完成后自动恢复映射。')

    def details(self):
        selected = self.rules.selection()
        if selected:
            rule = self.snapshot['cfg']['rules'][selected[0]]
            messagebox.showinfo('插口拓扑诊断', '\n'.join(rule['aliases']) + '\n\n规则不依赖 VID/PID 或设备序列号。', parent=self)

    def drag_start(self, event):
        iid = event.widget.identify_row(event.y)
        key = self.row_ports.get(iid) if event.widget == self.devices else iid
        self.drag = (key, event.x_root, event.y_root) if key else None

    def drag_motion(self, event):
        if self.drag:
            self.configure(cursor='hand2' if not self.mac else 'arrow')
            self.hint.set('松开到服务器卡片上：把此物理插口分配给目标服务器。')

    def drag_end(self, event):
        self.configure(cursor='')
        drag, self.drag = self.drag, None
        if not drag or abs(event.x_root-drag[1]) + abs(event.y_root-drag[2]) < 8:
            return
        # Use Tk's own coordinate space throughout. Native WindowFromPoint based
        # hit-testing can disagree with Tk coordinates on mixed-DPI Windows desktops.
        canvas = self.card_canvas
        if not (canvas.winfo_rootx() <= event.x_root < canvas.winfo_rootx() + canvas.winfo_width()
                and canvas.winfo_rooty() <= event.y_root < canvas.winfo_rooty() + canvas.winfo_height()):
            return
        for sid, card in self.card_widgets.items():
            if (card.winfo_rootx() <= event.x_root < card.winfo_rootx() + card.winfo_width()
                    and card.winfo_rooty() <= event.y_root < card.winfo_rooty() + card.winfo_height()):
                self.controller.submit('map', port=drag[0], target=sid)
                self.hint.set('正在更新规则；迁移会先解除旧服务器的挂接。')
                return

    def render(self, snap):
        self.snapshot = snap
        cfg = snap['cfg']
        if not self.drag:
            selection = self.devices.selection()
            self.devices.delete(*self.devices.get_children())
            self.row_ports = {}
            for i, row in enumerate(snap['rows']):
                iid = 'device_' + row['busid']
                label = row.get('error') or (row['label'] if self.mac else
                                             '插口 ' + row['port'][:8] + ' · USB2/USB3 已归并')
                self.devices.insert('', 'end', iid=iid, values=(row['busid'], row['name'], label))
                self.row_ports[iid] = row.get('port')
            if selection and self.devices.exists(selection[0]):
                self.devices.selection_set(selection[0])
            selection = self.rules.selection()
            self.rules.delete(*self.rules.get_children())
            for key, rule in cfg['rules'].items():
                server = cfg['servers'].get(rule['target'], {}).get('name', '未知服务器')
                self.rules.insert('', 'end', iid=key, values=(key[:10], server, snap['states'].get(key, '正在核对')))
            if selection and self.rules.exists(selection[0]):
                self.rules.selection_set(selection[0])
        for sid in list(self.card_widgets):
            if sid not in cfg['servers']:
                self.card_widgets.pop(sid).destroy(); self.card_labels.pop(sid)
        for sid, server in cfg['servers'].items():
            if sid not in self.card_widgets:
                card = ttk.Frame(self.cards, style='Card.TFrame', padding=16)
                card.server_id = sid
                card.pack(fill='x', pady=(0, 12))
                title = ttk.Label(card, style='Card.TLabel', font=('Microsoft YaHei UI', 13, 'bold'))
                title.pack(anchor='w')
                status = ttk.Label(card, style='Card.TLabel', wraplength=330)
                status.pack(anchor='w', pady=12)
                info = ttk.Label(card, style='Card.TLabel', foreground='#64748b', wraplength=330)
                info.pack(anchor='w')
                buttons = ttk.Frame(card, style='Card.TFrame')
                buttons.pack(anchor='w', pady=(15, 0))
                ttk.Button(buttons, text='编辑', command=lambda s=sid: ServerDialog(self, self.controller, s, self.snapshot['cfg']['servers'][s])).pack(side='left')
                ttk.Button(buttons, text='删除', command=lambda s=sid: self.controller.submit('delete_server', id=s)).pack(side='left', padx=7)
                self.card_widgets[sid] = card
                self.card_labels[sid] = (title, status, info)
            title, status, info = self.card_labels[sid]
            title.configure(text=server['name'])
            status.configure(text=snap['servers'].get(sid, '等待连接'))
            count = sum(r['target'] == sid and not r['removing'] for r in cfg['rules'].values())
            info.configure(text=f"{server['host']}:{server['port']}  ·  {count} 个插口规则\n拖动设备或已有规则到这里")
        if not self.drag:
            self.hint.set(('模拟模式：USB 与网络均为内存模拟。  ' if self.demo else '') +
                          (snap['error'] or '拔出、换设备或重启模式后，原插口规则仍会等待并恢复。'))

    def refresh(self):
        latest = None
        try:
            while True:
                latest = self.controller.updates.get_nowait()
        except queue.Empty:
            pass
        if latest:
            self.render(latest)
        self.after(200, self.refresh)

    def close(self):
        self.controller.shutdown()
        self.destroy()

def main():
    parser = argparse.ArgumentParser(description='USB Port Bridge client')
    parser.add_argument('--demo', action='store_true', help='Use in-memory USB and network simulation')
    parser.add_argument('--config', type=Path)
    parser.add_argument('--smoke-test', action='store_true', help='Run native GUI drag/drop smoke test (requires --demo)')
    args = parser.parse_args()
    if args.smoke_test and not args.demo:
        parser.error('--smoke-test requires --demo')
    mac = sys.platform == 'darwin'
    if not args.demo and os.name != 'nt' and not mac:
        parser.error('实际 USB 转发需要 Windows 或 macOS')
    base = (Path.home() / 'Library/Application Support/USB Port Bridge' if mac else
            Path(os.environ.get('LOCALAPPDATA', str(Path.cwd()))) / 'USBPortBridge')
    path = args.config or base / ('demo.json' if args.demo else 'client.json')
    # Avoid two GUIs reusing revisions or operating on the same local bind journal.
    mutex = None
    lock_file = None
    if os.name == 'nt':
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        kernel.CreateMutexW.restype = ctypes.c_void_p
        name = 'Local\\USBPortBridge-' + hashlib.sha256(str(path.resolve()).lower().encode()).hexdigest()
        mutex = kernel.CreateMutexW(None, False, name)
        if not mutex or ctypes.get_last_error() == 183:
            messagebox.showerror('USB Port Bridge', '此配置已有一个客户端正在运行，请使用已打开的窗口。')
            return
    elif mac:
        import fcntl
        path = path.resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        lock_file = path.with_name(path.name + '.lock').open('a')
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock_file.close()
            parser.error('此配置已有一个客户端正在运行')
    backend = None
    if args.demo:
        controller = Controller(path, DemoAdapter, DemoTransport())
    elif mac:
        from .mac_usbip import MacBackend, MacUsbip
        from .socket_transport import SocketTransport
        try:
            backend = MacBackend()
            backend.start()
            controller = Controller(path, lambda cfg, save: MacUsbip(backend),
                                    SocketTransport(target=backend.connect), client_prefix='mac')
        except (OSError, RuntimeError) as exc:
            if backend:
                backend.close()
            dialog = tk.Tk()
            dialog.withdraw()
            messagebox.showerror('USB Port Bridge', str(exc), parent=dialog)
            dialog.destroy()
            parser.error(str(exc))
    else:
        from .bootstrap import ensure_dependency
        if not ensure_dependency():
            return
        from .windows_usbip import WindowsUsbip
        controller = Controller(path, WindowsUsbip)
    try:
        run_gui(controller, args, path, mac)
    finally:
        controller.shutdown()
        if backend:
            backend.close()
        if lock_file:
            lock_file.close()
        if mutex:
            kernel.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel.CloseHandle(mutex)

def run_gui(controller, args, path, mac):
    if args.demo and not controller.cfg['servers']:
        controller.submit('server', id='demo_linux', name='Linux · 实验室（模拟）', host='10.20.0.2',
                          port=8787)
        controller.submit('server', id='demo_linux2', name='Linux · 构建机（模拟）', host='10.20.0.3',
                          port=8787)
    app = App(controller, args.demo, mac)
    if args.smoke_test:
        # Exercise actual Tk bindings and hit-testing; no OS input injection or USB side effects.
        def smoke():
            try:
                app.render(controller.tick()); app.update()
                tree, card = app.devices, app.card_widgets['demo_linux']
                iid = tree.get_children()[0]
                box = tree.bbox(iid)
                x, y = box[0]+20, box[1]+12
                tree.event_generate('<ButtonPress-1>', x=x, y=y)
                destx, desty = card.winfo_rootx()+25, card.winfo_rooty()+25
                tree.event_generate('<B1-Motion>', x=destx-tree.winfo_rootx(), y=desty-tree.winfo_rooty(), rootx=destx, rooty=desty)
                tree.event_generate('<ButtonRelease-1>', x=destx-tree.winfo_rootx(), y=desty-tree.winfo_rooty(), rootx=destx, rooty=desty)
                app.render(controller.tick()); app.update()
                assert controller.cfg['rules']['demo-connector']['target'] == 'demo_linux'
                assert controller.states['demo-connector'] == '已挂接'
                assert controller.adapter.force_calls == 1
                controller.submit('demo_plug'); app.render(controller.tick())
                assert '等待插入' in controller.states['demo-connector']
                controller.submit('demo_swap'); app.render(controller.tick())
                assert controller.states['demo-connector'] == '已挂接'
                assert controller.adapter.force_calls == 2
                checks = ['native-window', 'Tk drag/drop to server card', 'empty-port wait', 'device replacement']
                if not mac:
                    app.render(controller.tick())
                    app.devices.selection_set(app.devices.get_children()[0])
                    app.force_button.invoke()
                    assert '已经强制绑定' in app.hint.get()
                    controller.tick()
                    assert controller.adapter.force_calls == 2
                    controller.adapter.forced_instances.clear()
                    app.snapshot['rows'][0]['raw']['IsForced'] = False
                    controller.rows[0]['raw']['IsForced'] = False
                    app.force_button.invoke()
                    controller.tick()
                    assert controller.adapter.force_calls == 2
                    app.render(controller.tick())
                    assert controller.adapter.force_calls == 3
                    assert controller.states['demo-connector'] == '已挂接'
                    checks += ['force button', 'detach then force then reattach']
                atomic = {'result': 'PASS', 'checks': checks}
                from .common import atomic_json
                atomic_json(path.with_name('gui-smoke-result.json'), atomic)
            except Exception as exc:
                from .common import atomic_json
                atomic_json(path.with_name('gui-smoke-result.json'), {'result': 'FAIL', 'error': repr(exc)})
                app.destroy()
                raise
            app.close()
        app.after(300, smoke)
    else:
        if not args.demo and not mac:
            controller.start_notifications()
        threading.Thread(target=controller.run, daemon=True).start()
    app.mainloop()

if __name__ == '__main__':
    main()
