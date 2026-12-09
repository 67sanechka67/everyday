import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


PROGRAM = Path(__file__).with_name("everyday.py")


class CategoryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "журнал.sqlite3"

    def cli(self, *args, check=True):
        return subprocess.run(
            [sys.executable, str(PROGRAM), "--db", str(self.db), *args],
            check=check, capture_output=True, text=True,
        )

    def test_category_is_optional_and_survives_reopen(self):
        self.cli("add", "42", "Билет", "--category", "  Транспорт  ")
        self.cli("add", "10,50", "Чай")
        rows = self.cli("list").stdout.splitlines()
        self.assertTrue(rows[0].endswith("10,50 ₽  Чай  [Без категории]"))
        self.assertTrue(rows[1].endswith("42,00 ₽  Билет  [Транспорт]"))

    def test_blank_category_does_not_add_a_purchase(self):
        result = self.cli("add", "42", "Билет", "--category", "   ", check=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn("Введи название категории", result.stderr)
        self.assertEqual(self.cli("list").stdout.strip(), "Расходов пока нет.")

    def test_existing_ledger_keeps_rows_and_accepts_categories(self):
        with sqlite3.connect(self.db) as db:
            db.execute("""CREATE TABLE expenses (
                id INTEGER PRIMARY KEY, spent_on TEXT NOT NULL,
                kopecks INTEGER NOT NULL CHECK (kopecks > 0), note TEXT NOT NULL
            )""")
            db.execute("INSERT INTO expenses VALUES (7, '2026-12-08', 1234, 'Хлеб')")
        self.assertEqual(self.cli("list").stdout.strip(), "7  2026-12-08  12,34 ₽  Хлеб  [Без категории]")
        self.cli("add", "2", "Чай", "--category", "Еда")
        with sqlite3.connect(self.db) as db:
            self.assertEqual(
                db.execute("SELECT id, kopecks, category FROM expenses ORDER BY id").fetchall(),
                [(7, 1234, None), (8, 200, "Еда")],
            )
