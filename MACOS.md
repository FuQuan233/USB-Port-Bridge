# macOS 客户端预览版

把插在 Mac 上的 USB 设备交给 Linux。拖拽窗口和 Socket v3 控制逻辑与 Windows 版共用。Mac 通过随附的 USB/IP 后端访问设备，Linux 继续用 `vhci-hcd` 接收。Mac 后端只监听 `127.0.0.1:3241`，对 Linux 仍使用一个出站连接。

## 从源码运行

建议使用 macOS 12 Monterey 或更新版本。源码运行需要带 Tk 的 Python 3.11 和 Xcode（Swift 6.1 或更新）。在 Mac 的终端中执行：

```sh
sh deploy/build-macos-backend.sh
python3.11 macos_client.py
```

只预览界面时可执行 `python3.11 macos_client.py --demo`，无需构建 USB 后端。Python 官方 macOS 安装包包含 Tk。详见 [Python 的 macOS 文档](https://docs.python.org/3/using/mac.html)。

## 构建 .app

在目标架构的 Mac 上执行：

```sh
python3.11 -m venv .venv
.venv/bin/python -m pip install 'pyinstaller==6.22.0'
sh deploy/build-macos-app.sh .venv/bin/python
open 'dist/macos/USB Port Bridge.app'
```

预览包使用临时签名，未做 Apple 公证。GitHub Actions 分别为 Apple Silicon 与 Intel 构建。

## 使用和兼容性

1. 和 Windows 版一样添加 Linux 服务器，把设备拖到服务器卡片。用 Linux 的 `lsusb` 确认挂接结果。
2. Mac 按 IOKit 控制器及 Hub 端口路径记住规则。某些端口在 USB 2 与 USB 3 下会出现不同路径，需要分别配置。移除映射后，客户端等待 Linux 解除挂接，再解除本地共享。
3. Hub 下的设备可能使用带点的 USB/IP 地址（如 `20-2.1`）。这类设备需要部署本分支的 Linux 服务端，现有 0.3.2 服务只接受形如 `1-2` 的地址。升级命令见 [Linux 部署](README.md#部署-linux-服务端)。

后端使用 IOKit。调试探针、DFU 和部分 USB 串口可尝试；如果系统或其他进程独占接口，应用会显示绑定失败。原有 Windows 强制绑定不适用于 Mac。键鼠、存储、音视频及 Android ADB 的兼容性以实际设备为准，ADB 设备能够枚举也不保证 `adb` 能完成会话。详见 [usbipd-mac 的硬件说明](https://github.com/beriberikix/usbipd-mac)。

用户配置位于 `~/Library/Application Support/USB Port Bridge/client.json`。随附的后端由客户端启动和停止，每次启动从持久规则恢复共享列表。构建脚本使用固定的 [usbipd-mac 源码版本](https://github.com/beriberikix/usbipd-mac/tree/1c2ab4594653db5859d6773bdd010303a641e98e)，并提供回环监听、独立状态目录以及传输阶段的 Hub 端口查找修正。
