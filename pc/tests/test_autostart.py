import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from coolmemo_app import autostart, config, server


class AutostartTests(unittest.TestCase):
    """진짜 시작프로그램 폴더 대신 임시 폴더를 쓴다."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        patcher = mock.patch.object(autostart, "startup_folder", lambda: self.folder)
        patcher.start()
        self.addCleanup(patcher.stop)

    def names(self):
        return [path.name for path in self.folder.iterdir()]

    def test_on_twice_then_off(self):
        self.assertFalse(autostart.is_on())
        self.assertTrue(autostart.set_on(True))
        self.assertTrue(autostart.set_on(True))
        self.assertEqual([autostart.NAME], self.names())
        content = (self.folder / autostart.NAME).read_bytes()
        self.assertIn("pythonw.exe".encode("utf-16-le"), content)
        self.assertIn("--background".encode("utf-16-le"), content)
        self.assertFalse(autostart.set_on(False))
        self.assertEqual([], self.names())
        self.assertFalse(autostart.set_on(False))

    def test_other_file_is_left_alone(self):
        other = self.folder / autostart.NAME
        other.write_bytes(b"other")
        for on in (True, False):
            with self.subTest(on=on), self.assertRaises(ValueError):
                autostart.set_on(on)
        self.assertEqual(b"other", other.read_bytes())
        self.assertFalse(autostart.is_on())


class StartDateTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        for name, value in (("AUTOSTART_FILE", self.folder / "autostart.json"), ("SETTINGS_FILE", self.folder / "settings.json"),
                            ("ensure_directories", lambda: None)):
            patcher = mock.patch.object(config, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def starts(self, argv, today):
        """run()이 서버를 켜는 데까지 가면 True."""
        clock = mock.Mock(wraps=date)
        clock.today.return_value = today
        with mock.patch.object(autostart, "date", clock), mock.patch.object(server, "setup_logging"), \
                mock.patch.object(server, "ensure_directories"), mock.patch.object(server, "open_browser"), \
                mock.patch.object(server, "_bind_server", return_value=(None, "http://127.0.0.1:1")) as bind:
            server.run(argv)
        return bind.called

    def test_only_automatic_start_waits_for_the_date(self):
        config.set_autostart_from("2027-02-01")
        for argv, today, expected in ((["--background"], date(2027, 1, 31), False), (["--background"], date(2027, 2, 1), True),
                                      (["--background"], date(2027, 6, 1), True), ([], date(2027, 1, 31), True)):
            with self.subTest(argv=argv, today=today):
                self.assertEqual(expected, self.starts(argv, today))

    def test_no_date_or_broken_file_starts_at_once(self):
        self.assertTrue(self.starts(["--background"], date(2026, 12, 31)))
        config.AUTOSTART_FILE.write_text("{", encoding="utf-8")
        self.assertTrue(self.starts(["--background"], date(2026, 12, 31)))
        config.set_autostart_from("2027-02-01")
        config.set_autostart_from("")
        self.assertTrue(self.starts(["--background"], date(2026, 12, 31)))

    def test_wrong_date_keeps_the_old_one(self):
        config.set_autostart_from("2027-02-01")
        with self.assertRaises(ValueError):
            config.set_autostart_from("2월 1일")
        self.assertEqual(date(2027, 2, 1), config.get_autostart_from())

    def test_rewriting_settings_does_not_remove_the_date(self):
        config.set_autostart_from("2027-02-01")
        config.SETTINGS_FILE.write_text(json.dumps({"theme": "sky"}), encoding="utf-8")  # 옛 버전이 통째로 쓴 것
        config.set_theme("dark")
        self.assertEqual(date(2027, 2, 1), config.get_autostart_from())
        self.assertEqual(["autostart.json", "settings.json"], sorted(path.name for path in self.folder.iterdir()))


if __name__ == "__main__":
    unittest.main()
