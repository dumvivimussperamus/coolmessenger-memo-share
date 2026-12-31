import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from coolmemo_app import config


class OptionTests(unittest.TestCase):
    def load(self, text):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "options.json"
            path.write_text(text, encoding="utf-8")
            with mock.patch.object(config, "OPTIONS_FILE", path):
                return config._load_options()

    def test_good_values_are_used(self):
        chosen = {"theme": "sky", "text_size": "large", "start_date": "2025-03-02", "files_start_date": "2027-03-02", "folder_name": "내 업무", "list_time": "", "alert_time": "16:10", "weekends": True, "period": "2025-01-01"}
        self.assertEqual(chosen, self.load(json.dumps(chosen)))

    def test_bad_values_fall_back(self):
        basic = self.load("{")
        self.assertEqual("12:20", basic["alert_time"])
        self.assertEqual(basic, self.load(json.dumps(
            {"theme": "x", "start_date": "3월", "files_start_date": 3, "folder_name": " ", "list_time": "24:00", "alert_time": 5, "weekends": "yes", "text_size": None, "period": "2년"})))
        self.assertEqual(basic, self.load("[]"))


if __name__ == "__main__":
    unittest.main()
