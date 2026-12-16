import os
import sys
import types
import unittest
from unittest.mock import patch
from glimp_goaffpro.secrets import api_key

class SecretTests(unittest.TestCase):
    def test_environment_secret(self):
        with patch.dict(os.environ, {'GOAFFPRO_API_KEY':' mock-key '}, clear=True):
            self.assertEqual(api_key(), 'mock-key')
    def test_os_store(self):
        with patch.dict(os.environ, {}, clear=True), patch.dict(sys.modules, {'keyring':types.SimpleNamespace(get_password=lambda *a:'mock-key')}):
            self.assertEqual(api_key(), 'mock-key')
    def test_missing_secret(self):
        with patch.dict(os.environ, {}, clear=True), patch.dict(sys.modules, {'keyring':types.SimpleNamespace(get_password=lambda *a:None)}):
            with self.assertRaises(RuntimeError):
                api_key()
