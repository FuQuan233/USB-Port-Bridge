import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch
from bridge.bootstrap import MSI_NAME, verify_payload, install_payload

class BootstrapTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        vendor = self.root / 'vendor'
        vendor.mkdir()
        self.msi, self.transform = vendor / MSI_NAME, vendor / 'no-firewall.mst'
        self.msi.write_bytes(b'fixture MSI')
        self.transform.write_bytes(b'fixture transform')
        self.digest = hashlib.sha256(self.msi.read_bytes()).hexdigest()
        (vendor / 'manifest.json').write_text(json.dumps({'no_firewall_transform_sha256':
                hashlib.sha256(self.transform.read_bytes()).hexdigest()}))
        self.patcher = patch('bridge.bootstrap.MSI_SHA256', self.digest)
        self.patcher.start()
    def tearDown(self):
        self.patcher.stop()
        self.temp.cleanup()
    def test_verified_payload_paths(self):
        self.assertEqual(verify_payload(self.root), (self.msi, self.transform))
    def test_tampered_msi_is_not_installed(self):
        self.msi.write_bytes(b'changed')
        with self.assertRaisesRegex(RuntimeError, '校验失败'):
            verify_payload(self.root)
    def test_tampered_transform_is_not_installed(self):
        self.transform.write_bytes(b'changed')
        with self.assertRaisesRegex(RuntimeError, '校验失败'):
            verify_payload(self.root)
    def test_offline_no_firewall_no_reboot_install_command(self):
        calls = []
        def run(args, **kwargs):
            calls.append((args, kwargs))
            return SimpleNamespace(returncode=0)
        self.assertFalse(install_payload(self.root, self.root / 'log.txt', run=run))
        args, kwargs = calls[0]
        staged_transform = self.root / 'prerequisites' / '5.3.0' / 'no-firewall.mst'
        self.assertIn('TRANSFORMS=' + str(staged_transform), args)
        self.assertEqual(staged_transform.read_bytes(), self.transform.read_bytes())
        self.assertEqual((staged_transform.parent / MSI_NAME).read_bytes(), self.msi.read_bytes())
        self.assertIn('ADDLOCAL=Server,Drivers', args)
        self.assertIn('/norestart', args)
        self.assertFalse(kwargs['shell'])
    def test_reboot_required_is_reported_not_executed(self):
        self.assertTrue(install_payload(self.root, self.root / 'log.txt', run=lambda *a, **k: SimpleNamespace(returncode=3010)))
    def test_installer_failure_has_log_location(self):
        with self.assertRaisesRegex(RuntimeError, '1603'):
            install_payload(self.root, self.root / 'log.txt', run=lambda *a, **k: SimpleNamespace(returncode=1603))
    def test_other_installer_busy_is_retryable(self):
        with self.assertRaisesRegex(RuntimeError, '稍后重试'):
            install_payload(self.root, self.root / 'log.txt', run=lambda *a, **k: SimpleNamespace(returncode=1618))
    def test_error_1622_retries_system_temp_log(self):
        calls = []
        def run(args, **kwargs):
            calls.append(list(args))
            return SimpleNamespace(returncode=1622 if len(calls) == 1 else 0)
        self.assertFalse(install_payload(self.root, self.root / 'log.txt', run=run))
        self.assertEqual(len(calls), 2)
        self.assertNotEqual(calls[0][-1], calls[1][-1])
        self.assertTrue(calls[1][-1].endswith('USBPortBridge-usbipd-install.log'))

if __name__ == '__main__':
    unittest.main()
