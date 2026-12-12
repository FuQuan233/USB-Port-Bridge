"""Read-only native topology probe; never binds, detaches or changes firewall/driver settings."""
import json
import shutil
from .topology import WindowsTopology

def main():
    topology = WindowsTopology()
    ports = topology.scan()
    report = {'usbipd_on_path': bool(shutil.which('usbipd')),
              'connectors': len(ports), 'supported_connectors': sum(p.supported for p in ports),
              'ports': [{'key': p.key, 'aliases': p.aliases, 'supported': p.supported, 'reason': p.reason} for p in ports]}
    print(json.dumps(report, ensure_ascii=False, indent=2))

if __name__ == '__main__':
    main()
