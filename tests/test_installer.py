#!/usr/bin/env python3
"""
Unit tests for MT5 installer
"""
import unittest
from unittest.mock import Mock, patch
from pathlib import Path
import tempfile
import shutil
from datetime import datetime

# Add src to path
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "Metatrader"))

from config import MT5Settings  # noqa: E402
import signal  # noqa: E402
import subprocess  # noqa: E402

# Mock the installer module since it's in Metatrader/start.py
try:
    from start import MT5Installer, GracefulKiller
except ImportError:
    # Create mock classes for testing
    class GracefulKiller:
        kill_now = False

    class MT5Installer:
        def __init__(self, settings):
            self.settings = settings


class TestMT5Settings(unittest.TestCase):
    """Test Pydantic settings validation"""

    def test_default_settings(self):
        """Test default settings are valid"""
        settings = MT5Settings()
        self.assertEqual(settings.wine_prefix, "/config/.wine")
        self.assertEqual(settings.mt5_port, 8001)
        self.assertEqual(settings.log_level, "INFO")

    def test_password_validation(self):
        """Test password must be at least 8 characters"""
        with self.assertRaises(ValueError):
            MT5Settings(password="short")

        settings = MT5Settings(password="validpass123")
        self.assertEqual(settings.password, "validpass123")

    def test_wine_version_validation(self):
        """Test wine version must be valid"""
        with self.assertRaises(ValueError):
            MT5Settings(wine_version="windows11")

        settings = MT5Settings(wine_version="win10")
        self.assertEqual(settings.wine_version, "win10")

    def test_log_level_validation(self):
        """Test log level validation and uppercase conversion"""
        settings = MT5Settings(log_level="debug")
        self.assertEqual(settings.log_level, "DEBUG")

        with self.assertRaises(ValueError):
            MT5Settings(log_level="invalid")

    def test_get_cache_dir(self):
        """Test cache directory path generation"""
        settings = MT5Settings(wine_prefix="/test/wine")
        self.assertEqual(settings.get_cache_dir(), Path("/test/.cache"))


class TestGracefulKiller(unittest.TestCase):
    """Test signal handling"""

    @patch("signal.signal")
    def test_signal_registration(self, mock_signal):
        """Test that signals are registered"""
        GracefulKiller()

        # Check both SIGINT and SIGTERM are registered
        calls = mock_signal.call_args_list
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][0][0], signal.SIGINT)
        self.assertEqual(calls[1][0][0], signal.SIGTERM)

    def test_signal_handling(self):
        """Test signal sets kill_now flag"""
        killer = GracefulKiller()
        self.assertFalse(killer.kill_now)

        killer._handle_signal(signal.SIGTERM, None)
        self.assertTrue(killer.kill_now)


class TestMT5Installer(unittest.TestCase):
    """Test MT5 installer functionality"""

    def setUp(self):
        """Set up test fixtures"""
        self.temp_dir = tempfile.mkdtemp()
        self.settings = MT5Settings(
            wine_prefix=f"{self.temp_dir}/.wine", cache_enabled=True, cache_ttl_days=7
        )

        # Create installer with settings
        self.installer = MT5Installer(self.settings)

    def tearDown(self):
        """Clean up test fixtures"""
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_cache_dir_creation(self):
        """Test cache directory is created"""
        self.assertTrue(self.installer.cache_dir.exists())
        self.assertEqual(
            self.installer.cache_dir, Path(f"{self.temp_dir}/.wine").parent / ".cache"
        )

    def test_calculate_checksum(self):
        """Test checksum calculation"""
        test_file = Path(self.temp_dir) / "test.txt"
        test_file.write_text("test content")

        checksum = self.installer._calculate_checksum(test_file)
        self.assertEqual(len(checksum), 64)  # SHA256 is 64 hex chars
        self.assertIsInstance(checksum, str)

    def test_verify_checksum_valid(self):
        """Test checksum verification with valid checksum"""
        test_file = Path(self.temp_dir) / "test.txt"
        test_file.write_text("test content")

        expected = self.installer._calculate_checksum(test_file)
        result = self.installer._verify_checksum(test_file, expected)
        self.assertTrue(result)

    def test_verify_checksum_invalid(self):
        """Test checksum verification with invalid checksum"""
        test_file = Path(self.temp_dir) / "test.txt"
        test_file.write_text("test content")

        result = self.installer._verify_checksum(test_file, "invalid_checksum")
        self.assertFalse(result)

    def test_verify_checksum_none(self):
        """Test checksum verification with no expected checksum"""
        test_file = Path(self.temp_dir) / "test.txt"
        test_file.write_text("test content")

        result = self.installer._verify_checksum(test_file, None)
        self.assertTrue(result)  # Should pass if no checksum provided

    def test_cache_metadata_save_load(self):
        """Test saving and loading cache metadata"""
        url = "http://test.com/file.exe"
        metadata = {
            "timestamp": datetime.now().isoformat(),
            "checksum": "test_checksum",
        }

        self.installer._save_cache_metadata(url, metadata)
        loaded = self.installer._get_cache_metadata(url)

        self.assertEqual(loaded, metadata)

    @patch("requests.Session.get")
    def test_download_file_success(self, mock_get):
        """Test successful file download"""
        # Mock response
        mock_response = Mock()
        mock_response.headers = {"content-length": "100"}
        mock_response.iter_content = Mock(return_value=[b"test data"])
        mock_response.raise_for_status = Mock()
        mock_get.return_value = mock_response

        dest = Path(self.temp_dir) / "downloaded.exe"
        result = self.installer.download_file("http://test.com/file.exe", dest)

        self.assertTrue(result)
        self.assertTrue(dest.exists())
        self.assertEqual(dest.read_bytes(), b"test data")

    @patch("requests.Session.get")
    def test_download_file_with_cache(self, mock_get):
        """Test download uses cache when available"""
        # Create cached file (the cache is keyed by destination file name)
        url = "http://test.com/file.exe"
        dest = Path(self.temp_dir) / "downloaded.exe"
        cache_file = self.installer.cache_dir / dest.name
        cache_file.write_text("cached content")

        # Save recent cache metadata
        self.installer._save_cache_metadata(
            url, {"timestamp": datetime.now().isoformat(), "checksum": "test"}
        )

        result = self.installer.download_file(url, dest)

        # Should not call get since cache is used
        mock_get.assert_not_called()
        self.assertTrue(result)
        self.assertTrue(dest.exists())

    @patch("requests.Session.get")
    def test_download_file_cache_unusable_downloads_again(self, mock_get):
        """Test a cache entry that cannot be retrieved falls back to download"""
        mock_response = Mock()
        mock_response.headers = {"content-length": "100"}
        mock_response.iter_content = Mock(return_value=[b"fresh data"])
        mock_response.raise_for_status = Mock()
        mock_get.return_value = mock_response

        url = "http://test.com/file.exe"
        dest = Path(self.temp_dir) / "downloaded.exe"
        (self.installer.cache_dir / dest.name).write_text("cached content")
        self.installer._save_cache_metadata(
            url, {"timestamp": datetime.now().isoformat(), "checksum": "test"}
        )

        with patch("shutil.move", side_effect=OSError("cross-device link")):
            result = self.installer.download_file(url, dest)

        mock_get.assert_called_once()
        self.assertTrue(result)
        self.assertEqual(dest.read_bytes(), b"fresh data")

    @patch("requests.Session.get")
    def test_download_file_failed_cache_copy_leaves_no_entry(self, mock_get):
        """Test a failed cache copy does not publish a partial cache entry"""
        mock_response = Mock()
        mock_response.headers = {"content-length": "100"}
        mock_response.iter_content = Mock(return_value=[b"test data"])
        mock_response.raise_for_status = Mock()
        mock_get.return_value = mock_response

        dest = Path(self.temp_dir) / "downloaded.exe"

        def partial_copy(src, dst):
            Path(dst).write_bytes(b"te")
            raise OSError("no space left on device")

        with patch("os.link", side_effect=OSError("cross-device link")), patch(
            "shutil.copy2", side_effect=partial_copy
        ):
            result = self.installer.download_file("http://test.com/file.exe", dest)

        self.assertTrue(result)
        self.assertEqual(dest.read_bytes(), b"test data")
        self.assertEqual(list(self.installer.cache_dir.glob("downloaded.exe*")), [])

    @patch("requests.Session.get")
    def test_download_file_unwritable_cache_still_succeeds(self, mock_get):
        """Test a cache that cannot be written or cleaned does not fail the download"""
        mock_response = Mock()
        mock_response.headers = {"content-length": "100"}
        mock_response.iter_content = Mock(return_value=[b"test data"])
        mock_response.raise_for_status = Mock()
        mock_get.return_value = mock_response

        dest = Path(self.temp_dir) / "downloaded.exe"
        real_unlink = Path.unlink

        def read_only_unlink(path, *args, **kwargs):
            if path.parent == self.installer.cache_dir:
                raise PermissionError("read-only file system")
            return real_unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", read_only_unlink):
            result = self.installer.download_file("http://test.com/file.exe", dest)

        self.assertTrue(result)
        self.assertEqual(dest.read_bytes(), b"test data")

    def test_download_file_interrupted(self):
        """Test download interruption by kill signal"""
        self.installer.killer.kill_now = True

        dest = Path(self.temp_dir) / "downloaded.exe"
        result = self.installer.download_file("http://test.com/file.exe", dest)

        self.assertFalse(result)
        self.assertFalse(dest.exists())

    @patch("subprocess.run")
    def test_run_command_success(self, mock_run):
        """Test successful command execution"""
        mock_run.return_value = Mock(stdout="output", stderr="", returncode=0)

        result = self.installer.run_command(["echo", "test"])

        self.assertIsNotNone(result)
        mock_run.assert_called_once_with(
            ["echo", "test"], check=True, capture_output=True, text=True
        )

    @patch("subprocess.Popen")
    def test_run_command_background(self, mock_popen):
        """Test background command execution"""
        mock_process = Mock()
        mock_popen.return_value = mock_process

        result = self.installer.run_command(["sleep", "10"], background=True)

        self.assertEqual(result, mock_process)
        self.assertIn(mock_process, self.installer.processes)

    def test_install_mono_already_installed(self):
        """Test mono installation skips if already installed"""
        # Create mono directory
        mono_path = Path(self.settings.wine_prefix) / "drive_c" / "windows" / "mono"
        mono_path.mkdir(parents=True)

        with patch.object(self.installer, "download_file") as mock_download:
            self.installer.install_mono()

        # Should not download if already installed
        mock_download.assert_not_called()

    @patch.object(MT5Installer, "download_file")
    @patch.object(MT5Installer, "run_command")
    def test_install_mono_fresh(self, mock_run, mock_download):
        """Test fresh mono installation"""
        mock_download.return_value = True
        mock_run.return_value = Mock(returncode=0)

        self.installer.install_mono()

        # Check download was called
        mock_download.assert_called_once()

        # Check msiexec was called
        mock_run.assert_called()
        call_args = mock_run.call_args[0][0]
        self.assertEqual(call_args[0], "wine")
        self.assertEqual(call_args[1], "msiexec")

    def test_cleanup(self):
        """Test process cleanup"""
        # Create mock processes
        proc1 = Mock()
        proc1.poll.return_value = None  # Still running
        proc1.wait.side_effect = subprocess.TimeoutExpired("cmd", 5)

        proc2 = Mock()
        proc2.poll.return_value = 0  # Already terminated

        self.installer.processes = [proc1, proc2]

        self.installer.cleanup()

        # Check running process was terminated
        proc1.terminate.assert_called_once()
        proc1.kill.assert_called_once()

        # Check terminated process was not touched
        proc2.terminate.assert_not_called()


if __name__ == "__main__":
    unittest.main()
