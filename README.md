# USB Port Bridge

把 Windows 上的**物理 USB 插口**映射到 Linux。插口规则会保留，拔插同一设备后自动尝试恢复；同一物理插口的 USB 2.0 / USB 3.x 通道在拓扑可识别时共用规则。另有 [macOS 客户端预览版](MACOS.md)，复用同一个拖拽界面。

Windows 客户端主动连接 Linux 的 TCP 8787（可修改），控制和 USB/IP 数据共用一条长连接。USB/IP 的 3240 连接由程序在两端各自的回环接口内建立。Socket v3 不提供身份验证或加密，请部署在可信局域网或 VPN 内。

## 部署 Linux 服务端

需要 Python 3.10+、systemd、可运行的 `usbip` 和支持 `vhci-hcd` 的内核。以下命令适用于使用发行版标准内核的 Ubuntu。

```sh
sudo apt-get install python3 usbutils linux-tools-common "linux-tools-$(uname -r)"
sudo modprobe vhci-hcd
usbip version
sudo sh deploy/install-linux.sh
sudoedit /etc/usb-port-bridge/server.json
```

把 `listen` 从默认回环地址改为 Windows 可访问的 Linux IPv4 地址。根据需要修改 `port`，并将 `usbip` 指向实际可运行的二进制。完整字段见 [示例配置](deploy/server.example.json)。

```sh
sudo systemctl start usb-port-bridge
systemctl status usb-port-bridge
```

需要开机启动时运行 `sudo systemctl enable usb-port-bridge`。升级已有 0.3 服务时，重新运行安装脚本并执行 `sudo systemctl restart usb-port-bridge`。安装脚本保留已有配置、运行状态文件和开机启动设置。0.3 之前的 HTTP 客户端需要一起升级到 Socket v3。

WSL2 作为接收端时，同样需要 systemd、`vhci-hcd` 和 Windows 能访问的监听地址。若 Ubuntu 的 `/usr/bin/usbip` 提示缺少当前 WSL 内核对应的工具，先用 `/path/to/usbip version` 验证已安装的实际二进制，再把它的绝对路径填入配置。可参考 [Microsoft 的 WSL USB/IP 文档](https://learn.microsoft.com/en-us/windows/wsl/connect-usb)。

## 使用 Windows 客户端

1. 从下文构建 `windows/USBPortBridge.exe`，双击运行并确认管理员权限。缺少 usbipd-win 时，打包程序会安装内置的官方 x64 驱动和服务。不改防火墙或 VPN。
2. 点击「添加服务器」，输入 Linux IPv4 地址和监听端口。把设备拖到对应服务器卡片。客户端显示「已挂接」后，可在 Linux 上用 `lsusb` 或 `sudo usbip port` 核对。
3. 把现有规则拖到另一台服务器可迁移。点击「移除所选映射」后，客户端等待远端确认解除，再清理自己管理的绑定。

映射会强制绑定该插口上的设备，换设备或协议模式也适用。强制绑定期间 Windows 本地应用无法使用该设备。关闭窗口会保留规则和强制绑定。若 Windows 无法识别实际设备，应用会等待重新枚举；对新设备身份首次接管时仍可能发生驱动切换。

## 构建与测试

使用 Python 3.11 x64（含 Tk）。在 Windows PowerShell 中执行下列命令。构建脚本会检查 MSI 的签名和 SHA-256，再生成不添加默认防火墙例外的 MSI 转换文件。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\prepare-vendor.ps1
.\build-windows.ps1 -Python .\.venv\Scripts\python.exe
```

`windows/` 包含可执行文件、许可说明和随附的上游源码。分发打包版时保留目录中的这些材料。源码运行可在管理员终端执行 `python windows_client.py`。如果只想预览界面，执行 `python windows_client.py --demo`，模拟模式不会连接服务端或操作 USB。

```sh
python -m unittest discover -s tests -v
python -m compileall -q bridge linux_server.py windows_client.py
```

Windows 和 Linux 使用同一套测试。Windows 原生设备通知测试仅在 Windows 执行。

## 排查与开发

| 现象 | 检查 |
| --- | --- |
| 服务端离线 | 核对监听地址和端口，查看 `journalctl -u usb-port-bridge -n 50` |
| 缺少虚拟 USB 控制器 | 运行 `sudo modprobe vhci-hcd` 并确认配置中的 `usbip` 可执行 |
| 设备描述符读取失败 | 先在 Windows 确认设备能正常枚举，必要时拔插原插口 |
| 插口无法建立规则 | 在客户端查看拓扑诊断。某些内部端口、虚拟 USB Hub 或驱动无法提供完整的物理插口信息 |
| Windows 安装失败 | 查看 `%ProgramData%\USBPortBridge\install-usbipd.log`，备用日志位于 `%SystemRoot%\Temp\USBPortBridge-usbipd-install.log` |
| Windows 客户端状态 | 在 `%LOCALAPPDATA%\USBPortBridge\` 下查看 `client-status.json`，规则保存在同目录的 `client.json` |

[版本记录](CHANGELOG.md) · [Socket 协议与状态恢复](PROTOCOL.md) · [第三方许可](THIRD_PARTY.md) · [MIT 许可证](LICENSE)
