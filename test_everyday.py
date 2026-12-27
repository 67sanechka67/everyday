import csv
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path


PROGRAM = Path(__file__).with_name("everyday.py")


class CategoryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "журнал.sqlite3"

    def cli(self, *args, check=True, answer=None):
        return subprocess.run(
            [sys.executable, str(PROGRAM), "--db", str(self.db), *args],
            check=check, capture_output=True, text=True, input=answer,
        )

    def test_total_is_zero_for_an_empty_ledger(self):
        self.assertEqual(self.cli("total").stdout.strip(), "Всего 0,00 ₽")

    def test_week_groups_purchases_and_includes_both_ends_at_new_year(self):
        for day, amount in (("2027-01-03", "10"), ("2026-12-27", "99"),
                            ("2026-12-28", "0,01"), ("2027-01-04", "88"),
                            ("2026-12-28", "3,50")):
            self.cli("add", amount, "Проезд", "--date", day)
        expected = [
            "Неделя с 2026-12-28 по 2027-01-03", "2026-12-28  3,51 ₽", "2027-01-03  10,00 ₽",
            "Покупок за неделю — 3", "Всего 13,51 ₽",
        ]
        for day in ("2026-12-28", "2027-01-01", "2027-01-03"):
            with self.subTest(day=day):
                self.assertEqual(self.cli("week", "--date", day).stdout.splitlines(), expected)

    def test_week_defaults_to_today_and_handles_an_empty_ledger(self):
        today = date.today().isoformat()
        summary = self.cli("week").stdout
        self.assertEqual(summary, self.cli("week", "--date", today).stdout)
        self.assertEqual(summary.splitlines()[1:], ["Покупок за неделю — 0", "Всего 0,00 ₽"])
        self.cli("add", "0,01", "Пакет")
        self.assertIn(f"{today}  0,01 ₽", self.cli("week").stdout)

    def test_html_report_filters_month_and_escapes_text(self):
        for day, amount, note, category in (
            ("2026-11-30", "99", "Вне периода 1", "Еда"),
            ("2026-12-01", "10,01", "<script>alert(1)</script>", "Книги & <учеба>"),
            ("2026-12-31", "2,02", "Кофе", "Еда"),
            ("2027-01-01", "99", "Вне периода 2", "Еда"),
        ):
            self.cli("add", amount, note, "--category", category, "--date", day)
        self.cli("budget", "10", "--month", "2026-12")
        report = self.db.with_name("декабрь.html")
        self.assertIn("Покупок: 2", self.cli("report", str(report), "--month", "2026-12").stdout)
        document = report.read_text(encoding="utf-8")
        self.assertIn("12,03 ₽", document)
        self.assertIn("Перерасход: 2,03 ₽", document)
        self.assertIn("Книги &amp; &lt;учеба&gt;", document)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", document)
        self.assertNotIn("<script>", document)
        self.assertNotIn("Вне периода", document)
        self.assertNotIn("https://", document)
        original = report.read_bytes()
        failed = self.cli("report", str(report), check=False)
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual(report.read_bytes(), original)

    def test_html_report_reads_legacy_ledger_without_migrating(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TABLE expenses (id INTEGER PRIMARY KEY, spent_on TEXT NOT NULL, "
                       "kopecks INTEGER NOT NULL, note TEXT NOT NULL)")
            db.execute("INSERT INTO expenses VALUES (1, '2026-12-11', 101, 'Старая покупка')")
        original = self.db.read_bytes()
        report = self.db.with_name("старый.html")
        self.cli("report", str(report), "--month", "2026-12")
        document = report.read_text(encoding="utf-8")
        self.assertIn("Старая покупка", document)
        self.assertIn("Без категории", document)
        self.assertIn("1,01 ₽", document)
        self.assertIn("Бюджет не задан", document)
        self.assertEqual(self.db.read_bytes(), original)

    def test_html_report_empty_month_defaults_and_rejects_bad_path(self):
        report = self.db.with_name("пустой.html")
        self.cli("report", str(report))
        document = report.read_text(encoding="utf-8")
        self.assertIn(date.today().isoformat()[:7], document)
        self.assertIn("0,00 ₽", document)
        self.assertIn("Покупок нет", document)
        self.assertNotEqual(self.cli("report", str(report), "--month", "2026-13", check=False).returncode, 0)
        original = self.db.read_bytes()
        self.assertNotEqual(self.cli("report", str(self.db), check=False).returncode, 0)
        sidecar = self.db.with_name(self.db.name + "-wal")
        self.assertNotEqual(self.cli("report", str(sidecar), check=False).returncode, 0)
        self.assertFalse(sidecar.exists())
        self.assertEqual(self.db.read_bytes(), original)

    def test_overview_matches_html_report_after_recording_purchases(self):
        month = ("--month", "2026-12")
        for day, amount, note, category in (
            ("2026-11-30", "99", "Вне периода 1", "Еда"),
            ("2026-12-01", "10,01", "Хлеб", "Еда"),
            ("2026-12-31", "2,02", "Чай", "Еда"),
            ("2026-12-15", "4", "Билет", "Транспорт"),
            ("2026-12-15", "1", "Пакет", None),
            ("2027-01-01", "99", "Вне периода 2", "Еда"),
        ):
            args = ["add", amount, note, "--date", day]
            if category is not None:
                args.extend(["--category", category])
            self.cli(*args)
        self.cli("budget", "20", *month)
        original = self.db.read_bytes()
        self.assertEqual(self.cli("overview", *month).stdout.splitlines(), [
            "Обзор за 2026-12", "Покупок за месяц — 4", "Всего 17,03 ₽", "Бюджет 20,00 ₽",
            "Остаток 2,97 ₽", "Крупнейшие категории (до 3):", "Еда — 12,03 ₽",
            "Транспорт — 4,00 ₽", "Без категории — 1,00 ₽",
        ])
        report = self.db.with_suffix(".html")
        self.cli("report", str(report), *month)
        html = report.read_text(encoding="utf-8")
        for fragment in ("Покупок: 4", "Всего: <strong>17,03 ₽", "Бюджет: 20,00 ₽",
                         "Остаток: 2,97 ₽", "Еда</td><td>12,03 ₽",
                         "Транспорт</td><td>4,00 ₽", "Без категории</td><td>1,00 ₽"):
            self.assertIn(fragment, html)
        self.assertNotIn("Вне периода", html)
        self.assertEqual(self.db.read_bytes(), original)

    def test_overview_top_three_and_stable_order_with_ties(self):
        for category, amount in (("Я", "3"), ("А", "3"), ("Б", "3"), ("В", "1")):
            self.cli("add", amount, "Покупка", "--category", category)
        self.assertEqual(self.cli("overview").stdout.splitlines()[-3:], [
            "А — 3,00 ₽", "Б — 3,00 ₽", "Я — 3,00 ₽",
        ])
        self.assertIn("Всего 10,00 ₽", self.cli("overview").stdout)

    def test_overview_empty_month_unset_and_zero_budget(self):
        month = date.today().isoformat()[:7]
        expected = [f"Обзор за {month}", "Покупок за месяц — 0", "Всего 0,00 ₽",
                    "Бюджет не задан.", "Крупнейшие категории (до 3):", "Расходов нет."]
        self.assertEqual(self.cli("overview").stdout.splitlines(), expected)
        self.assertEqual(self.cli("overview", "--month", month).stdout.splitlines(), expected)
        self.cli("budget", "0")
        self.assertIn("Остаток 0,00 ₽", self.cli("overview").stdout)
        self.cli("add", "0,01", "Пакет")
        output = self.cli("overview").stdout
        self.assertIn("Бюджет 0,00 ₽", output)
        self.assertIn("Перерасход 0,01 ₽", output)
        self.assertIn("Без категории — 0,01 ₽", output)

    def test_overview_reads_legacy_without_migration(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TABLE expenses (id INTEGER PRIMARY KEY, spent_on TEXT NOT NULL, "
                       "kopecks INTEGER NOT NULL, note TEXT NOT NULL)")
            db.execute("INSERT INTO expenses VALUES (1, '2026-12-11', 101, 'Старая покупка')")
        original = self.db.read_bytes()
        self.assertEqual(self.cli("overview", "--month", "2026-12").stdout.splitlines(), [
            "Обзор за 2026-12", "Покупок за месяц — 1", "Всего 1,01 ₽",
            "Бюджет не задан.", "Крупнейшие категории (до 3):", "Без категории — 1,01 ₽",
        ])
        self.assertEqual(self.db.read_bytes(), original)

    def test_overview_invalid_month_does_not_create_ledger(self):
        for month in ("0000-01", "2026-13", "2026-1", "2026-00"):
            self.assertEqual(self.cli("overview", "--month", month, check=False).returncode, 2)
        self.assertFalse(self.db.exists())

    def test_budget_is_saved_and_updated_per_month(self):
        december = ("--month", "2026-12")
        january = ("--month", "2027-01")
        self.assertIn("ещё не задан", self.cli("budget", *december).stdout)
        self.cli("budget", "25000,50", *december)
        self.cli("budget", "0", *january)
        self.assertEqual(self.cli("budget", *december).stdout.strip(), "Бюджет на 2026-12 — 25000,50 ₽.")
        self.cli("budget", "123.45", *december)
        self.assertEqual(self.cli("budget", *december).stdout.strip(), "Бюджет на 2026-12 — 123,45 ₽.")
        self.assertEqual(self.cli("budget", *january).stdout.strip(), "Бюджет на 2027-01 — 0,00 ₽.")
        self.assertEqual(self.cli("total").stdout.strip(), "Всего 0,00 ₽")

    def test_budget_defaults_to_current_month(self):
        month = date.today().isoformat()[:7]
        self.cli("budget", "0,01")
        self.assertEqual(self.cli("budget", "--month", month).stdout.strip(), f"Бюджет на {month} — 0,01 ₽.")

    def test_remaining_budget_uses_purchase_dates_and_exact_kopecks(self):
        month = ("--month", "2024-02")
        self.cli("budget", "100", *month)
        for day, amount in (("2024-01-31", "40"), ("2024-02-01", "20.50"),
                            ("2024-02-29", "10,01"), ("2024-03-01", "70")):
            self.cli("add", amount, "Проезд", "--date", day)
        self.assertEqual(self.cli("budget", "--remaining", *month).stdout.splitlines(), [
            "Бюджет на 2024-02 — 100,00 ₽.", "Потрачено 30,51 ₽", "Остаток 69,49 ₽",
        ])
        self.cli("budget", "30,51", *month)
        self.assertIn("Остаток 0,00 ₽", self.cli("budget", "--remaining", *month).stdout)
        self.cli("add", "0,01", "Пакет", "--date", "2024-02-29")
        self.assertIn("Перерасход 0,01 ₽", self.cli("budget", "--remaining", *month).stdout)

    def test_remaining_budget_distinguishes_unset_and_zero(self):
        self.assertIn("ещё не задан", self.cli("budget", "--remaining").stdout)
        self.cli("budget", "0")
        self.assertIn("Остаток 0,00 ₽", self.cli("budget", "--remaining").stdout)
        self.cli("add", "0,50", "Пакет")
        self.assertIn("Перерасход 0,50 ₽", self.cli("budget", "--remaining").stdout)
        self.assertEqual(self.cli("budget", "10", "--remaining", check=False).returncode, 2)
        self.assertIn("Перерасход 0,50 ₽", self.cli("budget", "--remaining").stdout)

    def test_budget_rejects_invalid_input_before_opening_journal(self):
        for args in (("1", "--month", "2026-00"), ("1", "--month", "0000-01"),
                     ("1", "--month", "2026-1"), ("1", "--month", "2026-13"),
                     ("-1",), ("5,001",)):
            with self.subTest(args=args):
                result = self.cli("budget", *args, check=False)
                self.assertEqual(result.returncode, 2)
                self.assertFalse(self.db.exists())

    def test_restore_preserves_current_journal_before_replacing_it(self):
        snapshot = self.db.with_name("снимок.sqlite3")
        safety = self.db.with_name("до-замены.sqlite3")
        self.cli("add", "12,34", "Хлеб", "--category", "Еда")
        self.cli("backup", str(snapshot))
        with closing(sqlite3.connect(self.db)) as current:
            old_size = current.execute("PRAGMA page_size").fetchone()[0]
            current.execute(f"PRAGMA page_size={8192 if old_size == 4096 else 4096}")
            current.execute("VACUUM")
            current.execute("PRAGMA journal_mode=WAL")
        self.cli("add", "42", "Билет")
        blocked = self.cli("restore", str(snapshot), check=False)
        self.assertEqual(blocked.returncode, 1)
        self.assertIn("--save-current", blocked.stderr)
        self.assertEqual(self.cli("total").stdout.strip(), "Всего 54,34 ₽")
        self.cli("restore", str(snapshot), "--save-current", str(safety))
        self.assertEqual(self.cli("total").stdout.strip(), "Всего 12,34 ₽")
        with closing(sqlite3.connect(self.db)) as current:
            self.assertEqual(current.execute("PRAGMA journal_mode").fetchone(), ("wal",))
        self.db = safety
        self.assertEqual(self.cli("total").stdout.strip(), "Всего 54,34 ₽")
        self.assertIn("Билет", self.cli("list").stdout)

    def test_restore_to_new_path_and_reject_same_or_existing_safety_file(self):
        snapshot = self.db.with_name("снимок.sqlite3")
        self.cli("add", "5", "Чай")
        self.cli("backup", str(snapshot))
        self.db = self.db.parent / "новая папка" / "журнал.sqlite3"
        self.cli("restore", str(snapshot))
        self.cli("add", "1", "Пакет")
        old_snapshot = snapshot.read_bytes()
        for source, safety in ((snapshot, self.db), (snapshot, snapshot), (self.db, self.db.with_suffix(".old"))):
            result = self.cli("restore", str(source), "--save-current", str(safety), check=False)
            self.assertEqual(result.returncode, 1)
        self.assertEqual(self.cli("total").stdout.strip(), "Всего 6,00 ₽")
        self.assertEqual(snapshot.read_bytes(), old_snapshot)

    def test_restore_invalid_snapshot_preserves_current_data(self):
        snapshot = self.db.with_name("чужая.sqlite3")
        safety = self.db.with_name("до-замены.sqlite3")
        self.cli("add", "17", "Молоко")
        with closing(sqlite3.connect(snapshot)) as other:
            other.execute("CREATE VIEW expenses AS SELECT 1 AS id, '' AS spent_on, 1 AS kopecks, '' AS note")
        for kind in ("view", "broken"):
            with self.subTest(kind=kind):
                if kind == "broken":
                    snapshot.write_bytes(b"not a database")
                self.assertEqual(self.cli("restore", str(snapshot), "--save-current", str(safety),
                                          check=False).returncode, 1)
                self.assertEqual(self.cli("total").stdout.strip(), "Всего 17,00 ₽")
                self.assertFalse(safety.exists())

    def test_backup_includes_committed_wal_rows_and_is_independent(self):
        self.cli("add", "12,34", "Хлеб", "--category", "Еда")
        snapshot = self.db.with_name("копия.sqlite3")
        with closing(sqlite3.connect(self.db)) as journal:
            journal.execute("PRAGMA journal_mode=WAL")
            journal.execute("PRAGMA wal_autocheckpoint=0")
            journal.execute("CREATE TABLE labels (name TEXT)")
            journal.execute("INSERT INTO labels VALUES ('поездка')")
            journal.execute("UPDATE expenses SET kopecks = 1235")
            journal.commit()
            journal.execute("UPDATE expenses SET kopecks = 1")
            self.cli("backup", str(snapshot))
            journal.commit()
        self.assertEqual(self.cli("total").stdout.strip(), "Всего 0,01 ₽")
        with closing(sqlite3.connect(snapshot)) as copy:
            self.assertEqual(copy.execute("SELECT kopecks, category FROM expenses").fetchall(), [(1235, "Еда")])
            self.assertEqual(copy.execute("SELECT name FROM labels").fetchall(), [("поездка",)])
            self.assertEqual(copy.execute("PRAGMA quick_check").fetchone(), ("ok",))
            self.assertEqual(copy.execute("PRAGMA journal_mode").fetchone(), ("delete",))

    def test_backup_preserves_existing_files_and_requires_a_source(self):
        snapshot = self.db.with_name("копия.sqlite3")
        self.assertEqual(self.cli("backup", str(snapshot), check=False).returncode, 1)
        self.assertFalse(self.db.exists())
        self.assertFalse(snapshot.exists())
        self.cli("add", "7", "Билет")
        snapshot.write_bytes(b"previous backup")
        result = self.cli("backup", str(snapshot), check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("уже существует", result.stderr)
        self.assertEqual(snapshot.read_bytes(), b"previous backup")
        for destination in (self.db, Path(str(self.db) + "-wal")):
            self.assertEqual(self.cli("backup", str(destination), check=False).returncode, 1)
        self.assertEqual(self.cli("total").stdout.strip(), "Всего 7,00 ₽")

    def test_export_preserves_fields_order_and_exact_rubles(self):
        note = 'Чай; "Иван-чай"\nс мятой'
        self.cli("add", "0,01", note, "--category", "Еда; напитки", "--date", "2026-12-10")
        self.cli("add", "999999999999.99", "Билет", "--date", "2026-12-09")
        self.cli("add", "5", "Вода", "--date", "2026-12-10")
        destination = self.db.with_suffix(".csv")
        self.cli("export", str(destination))
        with destination.open(encoding="utf-8-sig", newline="") as stream:
            self.assertEqual(list(csv.reader(stream, delimiter=";")), [
                ["Номер", "Дата", "Сумма", "Описание", "Категория"],
                ["3", "2026-12-10", "5,00", "Вода", ""],
                ["1", "2026-12-10", "0,01", note, "Еда; напитки"],
                ["2", "2026-12-09", "999999999999,99", "Билет", ""],
            ])

    def test_export_empty_ledger_and_existing_destination(self):
        destination = self.db.with_suffix(".csv")
        self.cli("export", str(destination))
        self.assertEqual(destination.read_text(encoding="utf-8-sig").splitlines(),
                         ["Номер;Дата;Сумма;Описание;Категория"])
        self.cli("add", "4", "Чай")
        original = destination.read_bytes()
        blocked = self.cli("export", str(destination), check=False)
        self.assertEqual(blocked.returncode, 1)
        self.assertIn("уже существует", blocked.stderr)
        self.assertEqual(destination.read_bytes(), original)
        self.assertEqual(self.cli("export", str(self.db), check=False).returncode, 1)
        self.assertEqual(self.cli("total").stdout.strip(), "Всего 4,00 ₽")

    def test_import_round_trip_and_repeat(self):
        note = 'Чай; "Иван-чай"\r\nс мятой'
        self.cli("add", "0,01", note, "--category", "Еда; напитки", "--date", "2024-02-29")
        self.cli("add", "999999999999.99", "Билет", "--date", "2024-02-29")
        exported = self.db.with_suffix(".csv")
        self.cli("export", str(exported))
        self.db = self.db.with_name("копия.sqlite3")
        self.assertIn("Добавлено покупок: 2", self.cli("import", str(exported)).stdout)
        self.assertIn("Уже в журнале: 2", self.cli("import", str(exported)).stdout)
        repeated = self.db.with_suffix(".csv")
        self.cli("export", str(repeated))
        self.assertEqual(repeated.read_bytes(), exported.read_bytes())

    def test_import_rejects_invalid_rows_before_writing(self):
        source = self.db.with_suffix(".csv")
        prefix = "Номер;Дата;Сумма;Описание;Категория\n1;2026-12-08;1,01;Хлеб;\n"
        for row in (
            "0;2026-12-09;2;Чай;", "2;2026-02-29;2;Чай;", "2;2026-12-09;0;Чай;",
            "2;2026-12-09;2;   ;", "2;2026-12-09;2;Чай", '2;2026-12-09;2;"Чай;',
        ):
            with self.subTest(row=row):
                source.write_text(prefix + row + "\n", encoding="utf-8")
                result = self.cli("import", str(source), check=False)
                self.assertEqual(result.returncode, 1)
                self.assertIn("Строка 3", result.stderr)
                self.assertFalse(self.db.exists())

    def test_import_rolls_back_conflict_in_legacy_ledger(self):
        with sqlite3.connect(self.db) as db:
            db.execute("""CREATE TABLE expenses (
                id INTEGER PRIMARY KEY, spent_on TEXT NOT NULL,
                kopecks INTEGER NOT NULL CHECK (kopecks > 0), note TEXT NOT NULL
            )""")
            db.execute("INSERT INTO expenses VALUES (7, '2026-12-08', 1234, 'Хлеб')")
        source = self.db.with_suffix(".csv")
        source.write_text("Номер;Дата;Сумма;Описание;Категория\n"
                          "8;2026-12-09;2;Чай;Еда\n7;2026-12-08;1;Хлеб;\n", encoding="utf-8")
        result = self.cli("import", str(source), check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("Строка 3", result.stderr)
        self.assertIn("Номер 7", result.stderr)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute("SELECT * FROM expenses").fetchall(),
                             [(7, "2026-12-08", 1234, "Хлеб")])

    def test_delete_shows_the_purchase_and_removes_only_the_confirmed_row(self):
        self.cli("add", "19,50", "Чай", "--date", "2026-12-17", "--category", "Кафе")
        self.cli("add", "42", "Билет", "--date", "2026-12-16")
        result = self.cli("delete", "1", answer=" Да \n")
        self.assertIn("Покупка №1  2026-12-17  19,50 ₽  Чай  [Кафе]", result.stdout)
        self.assertIn("Покупка №1 удалена.", result.stdout)
        self.assertEqual(self.cli("list").stdout.strip(), "2  2026-12-16  42,00 ₽  Билет  [Без категории]")
        self.assertEqual(self.cli("total").stdout.strip(), "Всего 42,00 ₽")
        missing = self.cli("delete", "1", check=False, answer="да\n")
        self.assertEqual(missing.returncode, 1)
        self.assertIn("Покупка №1 не найдена", missing.stderr)

    def test_delete_requires_an_explicit_confirmation(self):
        self.cli("add", "19,50", "Чай")
        for answer in ("нет\n", "\n", "давай\n", ""):
            with self.subTest(answer=answer):
                result = self.cli("delete", "1", answer=answer)
                self.assertIn("Удаление отменено.", result.stdout)
                self.assertEqual(self.cli("total").stdout.strip(), "Всего 19,50 ₽")
        self.assertEqual(self.cli("delete", "0", check=False, answer="да\n").returncode, 2)

    def test_edit_updates_selected_fields_of_one_purchase(self):
        self.cli("add", "12", "Хлеб", "--date", "2026-12-08", "--category", "Еда")
        self.cli("add", "42", "Билет", "--date", "2026-12-10", "--category", "Транспорт")
        result = self.cli("edit", "1", "--amount", "12,34", "--note", "  Хлеб с семечками  ")
        self.assertEqual(result.stdout.strip(), "Покупка №1 обновлена.")
        self.assertEqual(self.cli("list").stdout.splitlines(), [
            "2  2026-12-10  42,00 ₽  Билет  [Транспорт]",
            "1  2026-12-08  12,34 ₽  Хлеб с семечками  [Еда]",
        ])
        self.assertEqual(self.cli("total").stdout.strip(), "Всего 54,34 ₽")
        self.cli("edit", "1", "--date", "2026-12-11", "--category", "Пекарня")
        self.assertIn("[Пекарня]", self.cli("list").stdout.splitlines()[0])
        self.cli("edit", "1", "--clear-category")
        self.assertEqual(self.cli("list", "--category", "Без категории").stdout.strip(),
                         "1  2026-12-11  12,34 ₽  Хлеб с семечками  [Без категории]")

    def test_edit_errors_preserve_the_purchase(self):
        self.cli("add", "42", "Билет", "--date", "2026-12-10")
        for args in [
            ["1"], ["0", "--note", "Чай"], ["9223372036854775808", "--amount", "1"],
            ["1", "--note", "  "], ["1", "--date", "2026-02-29", "--amount", "5"],
            ["1", "--amount", "0"], ["1", "--category", "Еда", "--clear-category"],
        ]:
            with self.subTest(args=args):
                self.assertEqual(self.cli("edit", *args, check=False).returncode, 2)
        missing = self.cli("edit", "99", "--amount", "1", check=False)
        self.assertEqual(missing.returncode, 1)
        self.assertIn("Покупка №99 не найдена", missing.stderr)
        self.assertEqual(self.cli("list").stdout.strip(),
                         "1  2026-12-10  42,00 ₽  Билет  [Без категории]")

    def test_edit_opens_a_legacy_ledger_directly(self):
        with sqlite3.connect(self.db) as db:
            db.execute("""CREATE TABLE expenses (
                id INTEGER PRIMARY KEY, spent_on TEXT NOT NULL,
                kopecks INTEGER NOT NULL CHECK (kopecks > 0), note TEXT NOT NULL
            )""")
            db.execute("INSERT INTO expenses VALUES (7, '2026-12-08', 1234, 'Хлеб')")
        self.cli("edit", "7", "--category", "Еда")
        self.assertEqual(self.cli("list").stdout.strip(), "7  2026-12-08  12,34 ₽  Хлеб  [Еда]")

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

    def test_list_category_matches_the_whole_name_and_preserves_order(self):
        category = "Кафе '100%'"
        self.cli("add", "30", "Кофе", "--category", category, "--date", "2024-05-01")
        self.cli("add", "10", "Чай", "--category", "Кафе '1000'", "--date", "2024-05-02")
        self.cli("add", "20", "Булочка", "--category", category, "--date", "2024-05-03")
        self.cli("add", "5", "Вода", "--category", category.lower(), "--date", "2024-05-01")
        self.assertEqual(self.cli("list", "--category", f"  {category}  ").stdout.splitlines(), [
            f"3  2024-05-03  20,00 ₽  Булочка  [{category}]",
            f"1  2024-05-01  30,00 ₽  Кофе  [{category}]",
        ])
        self.assertEqual(len(self.cli("list").stdout.splitlines()), 4)

    def test_list_category_handles_absent_and_blank_names(self):
        self.cli("add", "1", "Вода")
        self.assertEqual(self.cli("list", "--category", "Еда").stdout.strip(),
                         "В категории «Еда» расходов нет.")
        self.assertEqual(self.cli("list", "--category", "  ", check=False).returncode, 2)

    def test_search_matches_part_of_the_note_and_combines_with_category(self):
        self.cli("add", "10", "Кофе с собой", "--date", "2025-01-02", "--category", "Еда")
        self.cli("add", "20", "Зёрна КОФЕ", "--date", "2025-01-03", "--category", "Магазин")
        self.cli("add", "5", "Чай", "--category", "Кофе")
        matches = self.cli("list", "--search", "  оФе  ").stdout.splitlines()
        self.assertEqual([line.split()[0] for line in matches], ["2", "1"])
        selected = self.cli("list", "--search", "КОФЕ", "--category", "Еда")
        self.assertEqual(selected.stdout.strip(), "1  2025-01-02  10,00 ₽  Кофе с собой  [Еда]")

    def test_search_treats_punctuation_literally_and_rejects_blank_text(self):
        invalid = self.cli("list", "--search", "   ", check=False)
        self.assertEqual(invalid.returncode, 2)
        self.assertIn("Введи текст для поиска", invalid.stderr)
        self.assertFalse(self.db.exists())
        self.cli("add", "10", "Скидка 5%_А")
        self.cli("add", "20", "Скидка 50 А")
        rows = self.cli("list", "--search", "%_а").stdout.splitlines()
        self.assertEqual(len(rows), 1)
        self.assertIn("Скидка 5%_А", rows[0])
        self.assertEqual(self.cli("list", "--search", "билет").stdout.strip(),
                         "Покупок с таким описанием не найдено.")

    def test_existing_ledger_keeps_rows_and_accepts_categories(self):
        with sqlite3.connect(self.db) as db:
            db.execute("""CREATE TABLE expenses (
                id INTEGER PRIMARY KEY, spent_on TEXT NOT NULL,
                kopecks INTEGER NOT NULL CHECK (kopecks > 0), note TEXT NOT NULL
            )""")
            db.execute("INSERT INTO expenses VALUES (7, '2026-12-08', 1234, 'Хлеб')")
        destination = self.db.with_suffix(".csv")
        self.cli("export", str(destination))
        with destination.open(encoding="utf-8-sig", newline="") as stream:
            self.assertEqual(list(csv.reader(stream, delimiter=";"))[1:],
                             [["7", "2026-12-08", "12,34", "Хлеб", ""]])
        self.assertEqual(self.cli("total").stdout.strip(), "Всего 12,34 ₽")
        old_purchase = "7  2026-12-08  12,34 ₽  Хлеб  [Без категории]"
        self.assertEqual(self.cli("list", "--search", "ХЛЕБ").stdout.strip(), old_purchase)
        self.assertEqual(self.cli("list", "--category", "Без категории").stdout.strip(), old_purchase)
        self.cli("add", "2", "Чай", "--category", "Еда")
        self.assertEqual(self.cli("list", "--category", "Без категории").stdout.strip(), old_purchase)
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
