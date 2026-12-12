# Third-party notices

This repository contains the project's MIT-licensed source and build scripts. See [LICENSE](LICENSE) for the project license. The scripts assemble a Windows distribution from separately obtained components.

- [usbipd-win 5.3.0](https://github.com/dorssel/usbipd-win/releases/tag/v5.3.0), GPL-3.0-only. The Windows build embeds the official x64 MSI. The upstream installer contains its VirtualBox-derived driver components with their original notices. See [upstream source](https://github.com/dorssel/usbipd-win/tree/v5.3.0) and the [GPL license](licenses/usbipd-win-GPL-3.0.txt).
- [CPython](https://www.python.org/), including its bundled libraries. See [Python's license and notices](licenses/Python-LICENSE.txt) for the original Python 3.11.3 build.
- Tcl and Tk 8.6. See [Tcl's license](licenses/Tcl-license.terms) and [Tk's license](licenses/Tk-license.terms).
- PyInstaller 5.11.0 bootloader. See [PyInstaller's license and distribution exception](licenses/PyInstaller-COPYING.txt).
- Windows Universal C Runtime and Visual C++ runtime files provided by the official Python distribution retain Microsoft's redistribution terms.
- [Linux USB/IP](https://github.com/torvalds/linux/tree/master/tools/usb/usbip) runs as a separate system dependency under its upstream terms.

The build checks the upstream MSI's Authenticode signature and SHA-256 before packaging it. The MSI stays byte-for-byte identical to the upstream asset. The separate Windows Installer transform removes the installer's default firewall exception rows. The build downloads the upstream tag archive for distribution alongside the EXE in `windows/third-party-source/`.

The distribution includes software developed by the OpenSSL Project for use in the OpenSSL Toolkit (https://www.openssl.org/), cryptographic software written by Eric Young (eay@cryptsoft.com), and software written by Tim Hudson (tjh@cryptsoft.com).
