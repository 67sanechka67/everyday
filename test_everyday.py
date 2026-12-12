import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import date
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

    def test_list_filters_by_inclusive_dates_and_preserves_order(self):
        for note, day in (("До", "2024-02-28"), ("Первая", "2024-02-29"),
                          ("Вторая", "2024-02-29"), ("Март", "2024-03-01"),
                          ("После", "2024-03-02")):
            self.cli("add", "1", note, "--date", day)

        cases = [
            (("--from", "2024-02-29", "--to", "2024-03-01"), [4, 3, 2]),
            (("--from", "2024-02-29", "--to", "2024-02-29"), [3, 2]),
            (("--from", "2024-03-01"), [5, 4]),
            (("--to", "2024-02-29"), [3, 2, 1]),
            ((), [5, 4, 3, 2, 1]),
        ]
        for options, expected_ids in cases:
            with self.subTest(options=options):
                rows = self.cli("list", *options).stdout.splitlines()
                self.assertEqual([int(row.split()[0]) for row in rows], expected_ids)
        self.assertEqual(self.cli("list", "--to", "2023-01-01").stdout.strip(),
                         "За этот период расходов нет.")

    def test_invalid_list_dates_are_rejected_before_opening_the_ledger(self):
        for options in (("--from", "2025-02-29"), ("--to", "31.12.2026"),
                        ("--from", "2026-12-07", "--to", "2026-12-01")):
            with self.subTest(options=options):
                result = self.cli("list", *options, check=False)
                self.assertEqual(result.returncode, 2)
                self.assertFalse(self.db.exists())

    def test_total_is_zero_for_an_empty_ledger(self):
        self.assertEqual(self.cli("total").stdout.strip(), "Всего 0,00 ₽")

    def test_total_includes_all_dates_and_categories_to_the_kopeck(self):
        self.cli("add", "149,90", "Кофе", "--date", "2024-02-29", "--category", "Еда")
        self.cli("add", "42", "Билет", "--date", "2025-01-01", "--category", "Транспорт")
        self.cli("add", "0.11", "Пакет")
        self.assertEqual(self.cli("total").stdout.strip(), "Всего 192,01 ₽")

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
        self.assertEqual(self.cli("total").stdout.strip(), "Всего 12,34 ₽")
        old_purchase = "7  2026-12-08  12,34 ₽  Хлеб  [Без категории]"
        self.assertEqual(self.cli("list", "--from", "2026-12-08", "--to", "2026-12-08").stdout.strip(),
                         old_purchase)
        self.assertEqual(self.cli("list").stdout.strip(), old_purchase)
        self.cli("add", "2", "Чай", "--category", "Еда")
        with sqlite3.connect(self.db) as db:
            self.assertEqual(
                db.execute("SELECT id, kopecks, category FROM expenses ORDER BY id").fetchall(),
                [(7, 1234, None), (8, 200, "Еда")],
            )


    def test_explicit_date_is_saved_and_sorted_by_purchase_date(self):
        self.cli("add", "42", "Билет", "--date", "2024-02-29", "--category", "Транспорт")
        self.cli("add", "10", "Чай", "--date", "2024-01-15")
        self.assertEqual(
            [line.split()[1] for line in self.cli("list").stdout.splitlines()],
            ["2024-02-29", "2024-01-15"],
        )

    def test_omitted_date_uses_today(self):
        self.cli("add", "42", "Билет")
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute("SELECT spent_on FROM expenses").fetchall(),
                             [(date.today().isoformat(),)])

    def test_invalid_date_does_not_add_a_purchase(self):
        for day in ("2026-02-29", "20261210", "2026-1-01"):
            with self.subTest(day=day):
                result = self.cli("add", "42", "Билет", "--date", day, check=False)
                self.assertEqual(result.returncode, 2)
                self.assertIn("ГГГГ-ММ-ДД", result.stderr)
        self.assertEqual(self.cli("list").stdout.strip(), "Расходов пока нет.")
