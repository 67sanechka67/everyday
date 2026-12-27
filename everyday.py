"""Личный журнал расходов в рублях. Примеры запуска — в README."""

import argparse
import csv
import os
import re
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory


UNCATEGORIZED = "Без категории"
CSV_HEADER = ("Номер", "Дата", "Сумма", "Описание", "Категория")


def parse_rubles(value):
    match = re.fullmatch(r"([0-9]{1,12})(?:[.,]([0-9]{1,2}))?", value)
    if match is None:
        raise argparse.ArgumentTypeError("Укажи сумму в рублях, например 125,50.")
    rubles, fraction = match.groups()
    return int(rubles) * 100 + int((fraction or "").ljust(2, "0"))


def parse_amount(value):
    kopecks = parse_rubles(value)
    if kopecks == 0:
        raise argparse.ArgumentTypeError("Сумма должна быть больше нуля.")
    return kopecks


def format_rubles(kopecks):
    rubles, fraction = divmod(kopecks, 100)
    return f"{rubles},{fraction:02d}"


def format_amount(kopecks):
    return f"{format_rubles(kopecks)} ₽"


def parse_category(value):
    category = value.strip()
    if not category:
        raise argparse.ArgumentTypeError("Введи название категории.")
    return category


def parse_note(value):
    note = value.strip()
    if not note:
        raise argparse.ArgumentTypeError("Введи название покупки.")
    return note


def parse_purchase_id(value):
    digits = value.lstrip("0")
    if re.fullmatch(r"[1-9][0-9]{0,18}", digits):
        purchase_id = int(digits)
        if purchase_id <= 2**63 - 1:
            return purchase_id
    raise argparse.ArgumentTypeError("Введи положительный номер покупки из списка.")


def parse_spent_on(value):
    error = "Укажи существующую дату в формате ГГГГ-ММ-ДД, например 2026-12-10."
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value) is None:
        raise argparse.ArgumentTypeError(error)
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(error) from None


def parse_month(value):
    try:
        parse_spent_on(value + "-01")
    except argparse.ArgumentTypeError:
        raise argparse.ArgumentTypeError("Укажи месяц в формате ГГГГ-ММ, например 2026-12.") from None
    return value


def weekly_summary(db, day):
    start = day - timedelta(days=day.weekday())
    end = start + min(timedelta(days=6), date.max - start)
    rows = db.execute(
        "SELECT spent_on, kopecks FROM expenses WHERE spent_on BETWEEN ? AND ?",
        (start.isoformat(), end.isoformat()),
    )
    daily_totals = {}
    purchases = 0
    for spent_on, kopecks in rows:
        daily_totals[spent_on] = daily_totals.get(spent_on, 0) + kopecks
        purchases += 1

    lines = [f"Неделя с {start} по {end}"]
    for spent_on, amount in sorted(daily_totals.items()):
        lines.append(f"{spent_on}  {format_amount(amount)}")
    lines.append(f"Покупок за неделю — {purchases}")
    lines.append(f"Всего {format_amount(sum(daily_totals.values()))}")
    return "\n".join(lines)


def read_monthly_budget(db, month):
    # В журналах ранних версий может ещё не быть таблицы бюджетов.
    table = db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'monthly_budgets'").fetchone()
    if table is None:
        return None
    row = db.execute("SELECT kopecks FROM monthly_budgets WHERE month = ?", (month,)).fetchone()
    return row[0] if row is not None else None


def monthly_budget(db, month, kopecks, remaining=False):
    if kopecks is None:
        # Бюджет и покупки должны отражать одно состояние журнала.
        db.execute("BEGIN")
        kopecks = read_monthly_budget(db, month)
        if kopecks is None:
            return f"Бюджет на {month} ещё не задан."
    else:
        db.execute("""
            CREATE TABLE IF NOT EXISTS monthly_budgets (
                month TEXT NOT NULL PRIMARY KEY,
                kopecks INTEGER NOT NULL CHECK (kopecks >= 0)
            )
        """)
        db.execute("""
            INSERT INTO monthly_budgets (month, kopecks) VALUES (?, ?)
            ON CONFLICT(month) DO UPDATE SET kopecks = excluded.kopecks
        """, (month, kopecks))
    budget = f"Бюджет на {month} — {format_amount(kopecks)}."
    if not remaining:
        return budget
    rows = db.execute("SELECT kopecks FROM expenses WHERE spent_on LIKE ?", (month + "-%",))
    spent = sum(amount for (amount,) in rows)
    balance = kopecks - spent
    label = "Перерасход" if balance < 0 else "Остаток"
    return f"{budget}\nПотрачено {format_amount(spent)}\n{label} {format_amount(abs(balance))}"


def has_category_column(db):
    return any(row[1] == "category" for row in db.execute("PRAGMA table_info(expenses)"))


def monthly_overview(db, month):
    # Покупки и бюджет читаются из одного снимка, без миграции старого журнала.
    db.execute("BEGIN")
    category_column = "category" if has_category_column(db) else "NULL"
    rows = db.execute(
        f"SELECT kopecks, {category_column} FROM expenses WHERE spent_on LIKE ?",
        (month + "-%",),
    )
    totals = {}
    count = 0
    for amount, category in rows:
        category = category or UNCATEGORIZED
        totals[category] = totals.get(category, 0) + amount
        count += 1
    spent = sum(totals.values())
    budget = read_monthly_budget(db, month)
    lines = [f"Обзор за {month}", f"Покупок за месяц — {count}", f"Всего {format_amount(spent)}"]
    if budget is None:
        lines.append("Бюджет не задан.")
    else:
        balance = budget - spent
        label = "Остаток" if balance >= 0 else "Перерасход"
        lines.extend([f"Бюджет {format_amount(budget)}", f"{label} {format_amount(abs(balance))}"])
    lines.append("Крупнейшие категории (до 3):")
    ranked = sorted(totals.items(), key=lambda item: (-item[1], item[0]))[:3]
    lines.extend(f"{category} — {format_amount(amount)}" for category, amount in ranked)
    if not ranked:
        lines.append("Расходов нет.")
    return "\n".join(lines)


def format_purchase(entry_id, day, kopecks, note, category):
    return f"{entry_id}  {day}  {format_amount(kopecks)}  {note}  [{category or UNCATEGORIZED}]"


def publish_new_file(staged, destination):
    try:
        os.link(staged, destination)
    except FileExistsError:
        raise
    except OSError:
        # Если жёсткая ссылка недоступна, резервируем свободное имя перед переносом.
        destination.touch(exist_ok=False)
        try:
            staged.replace(destination)
        except OSError:
            destination.unlink()
            raise


def check_new_database_path(source, destination):
    if os.path.lexists(destination):
        raise FileExistsError(destination)
    source = source.resolve()
    target = destination.resolve()
    suffixes = ("-wal", "-shm", "-journal")
    if target in (source.with_name(source.name + suffix) for suffix in suffixes):
        raise ValueError("Выбери для копии другое имя. Это служебный файл журнала.")
    if any(os.path.lexists(target.with_name(target.name + suffix)) for suffix in suffixes):
        raise ValueError("Выбери другое имя для копии. Рядом есть служебные файлы SQLite с таким именем.")


def save_snapshot(journal, destination):
    kind = journal.execute("SELECT type FROM sqlite_master WHERE name = 'expenses' COLLATE NOCASE").fetchone()
    columns = {row[1]: (row[2].upper(), row[5]) for row in journal.execute("PRAGMA table_info(expenses)")}
    if (
        kind != ("table",)
        or columns.get("id") != ("INTEGER", 1)
        or not {"spent_on", "kopecks", "note"}.issubset(columns)
    ):
        raise ValueError("В базе нет таблицы покупок Everyday нужного формата.")
    with TemporaryDirectory(dir=destination.parent) as directory:
        staged = Path(directory) / "backup.sqlite3"
        staged.touch(mode=0o600)
        with closing(sqlite3.connect(staged)) as copy:
            journal.backup(copy)
            copy.execute("PRAGMA journal_mode=DELETE")
            if copy.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise ValueError("Копия не прошла проверку целостности SQLite.")
        publish_new_file(staged, destination)


def backup_database(source, destination):
    check_new_database_path(source, destination)
    if not source.is_file():
        raise ValueError("Укажи существующий файл журнала.")
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as journal:
        journal.execute("BEGIN")
        save_snapshot(journal, destination)


def restore_database(source, destination, save_current):
    if not source.is_file():
        raise ValueError("Укажи существующий файл резервной копии.")
    if not os.path.lexists(destination):
        destination.parent.mkdir(parents=True, exist_ok=True)
        backup_database(source, destination)
        return
    if not destination.is_file() or source.samefile(destination):
        raise ValueError("Выбери для журнала отдельный файл, отличный от резервной копии.")
    if save_current is None:
        raise ValueError("Журнал уже существует. Укажи --save-current ФАЙЛ для сохранения текущих данных.")
    check_new_database_path(source, save_current)
    check_new_database_path(destination, save_current)

    with TemporaryDirectory(dir=destination.parent) as directory:
        staged = Path(directory) / "restore.sqlite3"
        backup_database(source, staged)
        with closing(sqlite3.connect(staged)) as snapshot:
            uri = destination.resolve().as_uri() + "?mode=rw"
            with closing(sqlite3.connect(uri, uri=True)) as current:
                # После COMMIT режим EXCLUSIVE удерживает блокировку до закрытия соединения.
                # Так запись между сохранением старой базы и восстановлением невозможна.
                current.execute("PRAGMA locking_mode=EXCLUSIVE")
                current.execute("BEGIN EXCLUSIVE")
                current.commit()
                save_snapshot(current, save_current)
                # SQLite меняет размер страницы при восстановлении только вне режима WAL.
                resize_wal = (
                    current.execute("PRAGMA journal_mode").fetchone() == ("wal",)
                    and current.execute("PRAGMA page_size").fetchone() != snapshot.execute("PRAGMA page_size").fetchone()
                )
                if resize_wal:
                    current.execute("PRAGMA journal_mode=DELETE")
                try:
                    snapshot.backup(current)
                finally:
                    if resize_wal:
                        current.execute("PRAGMA journal_mode=WAL")
    return save_current


def export_csv(db, destination):
    category_column = "category" if has_category_column(db) else "NULL"
    rows = db.execute(
        f"SELECT id, spent_on, kopecks, note, {category_column} FROM expenses "
        "ORDER BY spent_on DESC, id DESC"
    )
    count = 0
    with TemporaryDirectory(dir=destination.parent) as directory:
        staged = Path(directory) / "export.csv"
        with staged.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream, delimiter=";")
            writer.writerow(CSV_HEADER)
            for entry_id, day, kopecks, note, category in rows:
                writer.writerow((entry_id, day, format_rubles(kopecks), note, category))
                count += 1
        publish_new_file(staged, destination)
    return count


def export_html(db, month, destination):
    # Отчёт не изменяет старую схему; бюджет и покупки читаются из одного снимка.
    db.execute("BEGIN")
    category_column = "category" if has_category_column(db) else "NULL"
    rows = db.execute(
        f"SELECT spent_on, kopecks, note, {category_column} FROM expenses "
        "WHERE spent_on LIKE ? ORDER BY spent_on DESC, id DESC", (month + "-%",)
    )
    totals = {}
    purchases = []
    for day, amount, note, category in rows:
        category = category or UNCATEGORIZED
        totals[category] = totals.get(category, 0) + amount
        purchases.append(
            f"<tr><td>{escape(day)}</td><td>{escape(note)}</td>"
            f"<td>{escape(category)}</td><td>{format_amount(amount)}</td></tr>"
        )
    spent = sum(totals.values())
    budget = read_monthly_budget(db, month)
    budget_lines = "<p>Бюджет не задан.</p>"
    if budget is not None:
        balance = budget - spent
        label = "Остаток" if balance >= 0 else "Перерасход"
        budget_lines = (f"<p>Бюджет: {format_amount(budget)}</p>"
                        f"<p>{label}: {format_amount(abs(balance))}</p>")
    categories = [f"<tr><td>{escape(category)}</td><td>{format_amount(amount)}</td></tr>"
                  for category, amount in sorted(totals.items(), key=lambda item: (-item[1], item[0]))]
    title = f"Расходы за {month}"
    document = f"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
body {{ font: 16px system-ui, sans-serif; color: #172033; background: #f5f7fb; margin: 0; }}
main {{ max-width: 900px; margin: auto; padding: 24px; }}
section {{ background: white; padding: 20px; margin: 16px 0; border-radius: 12px; overflow-x: auto; }}
h1, h2 {{ margin-top: 0; }}
table {{ border-collapse: collapse; width: 100%; }}
th, td {{ text-align: left; padding: 10px 8px; border-bottom: 1px solid #dfe5ec; }}
td:last-child, th:last-child {{ text-align: right; white-space: nowrap; }}
</style>
</head>
<body><main>
<h1>{title}</h1>
<section><h2>Итоги</h2><p>Всего: <strong>{format_amount(spent)}</strong></p>
<p>Покупок: {len(purchases)}</p>{budget_lines}</section>
<section><h2>По категориям</h2>
<table><thead><tr><th>Категория</th><th>Сумма</th></tr></thead>
<tbody>{''.join(categories) or '<tr><td colspan="2">Расходов нет.</td></tr>'}</tbody></table></section>
<section><h2>Покупки</h2>
<table><thead><tr><th>Дата</th><th>Описание</th><th>Категория</th><th>Сумма</th></tr></thead>
<tbody>{''.join(purchases) or '<tr><td colspan="4">Покупок нет.</td></tr>'}</tbody></table></section>
</main></body></html>
"""
    with TemporaryDirectory(dir=destination.parent) as directory:
        staged = Path(directory) / "report.html"
        staged.write_text(document, encoding="utf-8")
        publish_new_file(staged, destination)
    return len(purchases)


def read_csv_purchases(source):
    purchases = []
    with source.open(encoding="utf-8-sig", newline="") as stream:
        # Описание из SQLite может быть длиннее стандартного предела поля CSV в 128 КиБ.
        csv.field_size_limit(2**31 - 1)
        reader = csv.reader(stream, delimiter=";", strict=True)
        line = 1
        try:
            if tuple(next(reader, ())) != CSV_HEADER:
                raise ValueError("Строка 1. Ожидается заголовок " + ";".join(CSV_HEADER))
            line = reader.line_num + 1
            for row in reader:
                if len(row) != len(CSV_HEADER):
                    raise ValueError(f"Строка {line}. Ожидается пять столбцов.")
                number, day, amount, note, category = row
                entry_id = parse_purchase_id(number)
                fields = (
                    parse_spent_on(day).isoformat(), parse_amount(amount),
                    parse_note(note), parse_category(category) if category else None,
                )
                purchases.append((line, entry_id, fields))
                line = reader.line_num + 1
        except argparse.ArgumentTypeError as exc:
            raise ValueError(f"Строка {line}. {exc}") from exc
        except csv.Error as exc:
            raise ValueError(f"Строка {line}. Ошибка формата CSV.") from exc
    return purchases


def import_purchases(db, purchases):
    added = 0
    for line, entry_id, fields in purchases:
        existing = db.execute(
            "SELECT spent_on, kopecks, note, NULLIF(category, '') FROM expenses WHERE id = ?",
            (entry_id,),
        ).fetchone()
        if existing is None:
            db.execute(
                "INSERT INTO expenses (id, spent_on, kopecks, note, category) VALUES (?, ?, ?, ?, ?)",
                (entry_id, *fields),
            )
            added += 1
        elif existing != fields:
            raise ValueError(f"Строка {line}. Номер {entry_id} уже занят другой покупкой.")
    return added


def delete_purchase(db, purchase_id, parser):
    purchase = db.execute(
        "SELECT id, spent_on, kopecks, note, category FROM expenses WHERE id = ?", (purchase_id,),
    ).fetchone()
    if purchase is None:
        parser.exit(1, f"Покупка №{purchase_id} не найдена. Проверь номер командой list.\n")
    print(f"Покупка №{format_purchase(*purchase)}")
    try:
        answer = input("Удалить эту покупку? Для подтверждения введи «да»: ")
    except (EOFError, KeyboardInterrupt):
        print()
        return "Удаление отменено."
    if answer.strip().casefold() != "да":
        return "Удаление отменено."

    # Пока пользователь отвечал, покупку могли исправить в другом процессе.
    result = db.execute("""
        DELETE FROM expenses
        WHERE id = ? AND spent_on = ? AND kopecks = ? AND note = ? AND category IS ?
    """, purchase)
    if result.rowcount == 0:
        parser.exit(1, "Покупка изменилась или уже удалена. Проверь список ещё раз.\n")
    return f"Покупка №{purchase_id} удалена."


def main():
    parser = argparse.ArgumentParser(description="Личный журнал расходов в рублях")
    parser.add_argument("--db", type=Path, help="путь к файлу SQLite")
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add", help="записать покупку")
    add.add_argument("amount", type=parse_amount, help="сумма в рублях")
    add.add_argument("note", type=parse_note, help="название покупки")
    add.add_argument("--category", type=parse_category, help="категория покупки")
    add.add_argument("--date", type=parse_spent_on, help="дата покупки (ГГГГ-ММ-ДД)")
    listing = commands.add_parser("list", help="показать покупки, начиная с последней")
    listing.add_argument("--category", type=parse_category, help="показать покупки этой категории")
    listing.add_argument(
        "--search", type=str.strip, metavar="ТЕКСТ", help="найти текст в описании без учёта регистра",
    )
    commands.add_parser("total", help="показать общую сумму расходов")
    week = commands.add_parser("week", help="показать сводку расходов за неделю")
    week.add_argument("--date", type=parse_spent_on, metavar="ГГГГ-ММ-ДД",
                      help="любой день нужной недели (по умолчанию сегодня)")
    budget = commands.add_parser("budget", help="задать или посмотреть месячный бюджет")
    budget.add_argument("amount", nargs="?", type=parse_rubles, metavar="СУММА",
                        help="бюджет в рублях (без суммы — показать сохранённый)")
    budget.add_argument("--remaining", action="store_true", help="показать расходы и остаток бюджета за месяц")
    budget.add_argument("--month", type=parse_month, metavar="ГГГГ-ММ",
                        help="месяц бюджета (по умолчанию текущий)")
    overview = commands.add_parser("overview", help="показать обзор расходов и бюджета за месяц")
    overview.add_argument("--month", type=parse_month, metavar="ГГГГ-ММ",
                          help="месяц обзора (по умолчанию текущий)")
    backup = commands.add_parser("backup", help="создать резервную копию журнала SQLite")
    backup.add_argument("file", type=Path, metavar="ФАЙЛ", help="путь для новой копии")
    restore = commands.add_parser("restore", help="восстановить журнал из резервной копии")
    restore.add_argument("file", type=Path, metavar="КОПИЯ", help="резервная копия SQLite")
    restore.add_argument("--save-current", type=Path, metavar="ФАЙЛ", help="сохранить текущий журнал перед заменой")
    export = commands.add_parser("export", help="сохранить все покупки в CSV")
    export.add_argument("file", type=Path, metavar="ФАЙЛ", help="путь для нового CSV-файла")
    report = commands.add_parser("report", help="сохранить локальный HTML-отчёт за месяц")
    report.add_argument("file", type=Path, metavar="ФАЙЛ", help="путь для нового HTML-файла")
    report.add_argument("--month", type=parse_month, metavar="ГГГГ-ММ",
                        help="месяц отчёта (по умолчанию текущий)")
    importer = commands.add_parser("import", help="загрузить покупки из CSV")
    importer.add_argument("file", type=Path, metavar="ФАЙЛ", help="CSV-файл в формате команды export")
    edit = commands.add_parser("edit", help="исправить покупку по номеру из списка")
    edit.add_argument("id", type=parse_purchase_id, metavar="НОМЕР", help="номер покупки из списка")
    edit.add_argument("--amount", type=parse_amount, metavar="СУММА", help="новая сумма в рублях")
    edit.add_argument("--note", type=parse_note, metavar="ТЕКСТ", help="новое описание покупки")
    edit.add_argument("--date", type=parse_spent_on, metavar="ДАТА", help="новая дата (ГГГГ-ММ-ДД)")
    category = edit.add_mutually_exclusive_group()
    category.add_argument("--category", type=parse_category, metavar="НАЗВАНИЕ", help="новая категория")
    category.add_argument("--clear-category", action="store_true", help="снять категорию")
    delete = commands.add_parser("delete", help="удалить покупку после подтверждения")
    delete.add_argument("id", type=parse_purchase_id, metavar="НОМЕР", help="номер покупки из списка")
    args = parser.parse_args()
    if args.command == "budget" and args.remaining and args.amount is not None:
        budget.error("Для просмотра остатка укажи --remaining без суммы.")
    if args.command == "edit" and not any(
        (args.amount, args.note, args.date, args.category, args.clear_category)
    ):
        edit.error("Укажи новую сумму, описание, дату или изменение категории.")
    if args.command == "list" and args.search == "":
        listing.error("Введи текст для поиска.")
    if args.command == "import":
        try:
            purchases = read_csv_purchases(args.file)
        except UnicodeDecodeError:
            importer.exit(1, "Не удалось прочитать CSV. Сохрани файл в кодировке UTF-8.\n")
        except (OSError, ValueError) as exc:
            importer.exit(1, f"Не удалось прочитать CSV «{args.file}». {exc}\n")

    path = args.db if args.db is not None else Path.home() / ".everyday" / "expenses.sqlite3"
    if args.command == "report":
        try:
            if path.resolve() == args.file.resolve():
                raise ValueError("Укажи для отчёта имя, отличное от имени журнала.")
            check_new_database_path(path, args.file)
        except FileExistsError:
            report.exit(1, f"Файл «{args.file}» уже существует. Выбери другое имя.\n")
        except (OSError, ValueError) as exc:
            report.exit(1, f"Не удалось сохранить отчёт «{args.file}»: {exc}\n")
    if args.command == "restore":
        try:
            saved = restore_database(args.file, path, args.save_current)
        except FileExistsError as exc:
            restore.exit(1, f"Файл уже существует. Выбери свободное имя. {exc}\n")
        except (OSError, sqlite3.Error, ValueError) as exc:
            restore.exit(1, f"Не удалось восстановить журнал «{path}». {exc}\n")
        if saved is not None:
            print(f"Прежний журнал сохранён в «{saved}».")
        print(f"Журнал восстановлен в «{path}».")
        return
    if args.command == "backup":
        try:
            backup_database(path, args.file)
        except FileExistsError:
            backup.exit(1, f"Файл «{args.file}» уже существует. Выбери другое имя.\n")
        except (OSError, sqlite3.Error, ValueError) as exc:
            backup.exit(1, f"Не удалось создать копию журнала «{path}». {exc}\n")
        print(f"Резервная копия сохранена в «{args.file}».")
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            if args.command == "import":
                # Проверка занятых номеров, обновление схемы и вставки идут в одной транзакции.
                db.execute("BEGIN IMMEDIATE")
            db.execute("""
                CREATE TABLE IF NOT EXISTS expenses (
                    id INTEGER PRIMARY KEY,
                    spent_on TEXT NOT NULL,
                    kopecks INTEGER NOT NULL CHECK (kopecks > 0),
                    note TEXT NOT NULL,
                    category TEXT
                )
            """)
            if args.command == "total":
                amounts = db.execute("SELECT kopecks FROM expenses")
                total = sum(kopecks for (kopecks,) in amounts)
                print(f"Всего {format_amount(total)}")
                return
            if args.command == "week":
                print(weekly_summary(db, args.date or date.today()))
                return
            if args.command == "overview":
                print(monthly_overview(db, args.month or date.today().isoformat()[:7]))
                return
            if args.command == "export":
                try:
                    count = export_csv(db, args.file)
                except FileExistsError:
                    export.exit(1, f"Файл «{args.file}» уже существует. Выбери другое имя.\n")
                except OSError as exc:
                    export.exit(1, f"Не удалось сохранить CSV «{args.file}»: {exc}\n")
                print(f"Экспортировано покупок: {count}. Файл: {args.file}")
                return
            if args.command == "report":
                try:
                    count = export_html(db, args.month or date.today().isoformat()[:7], args.file)
                except FileExistsError:
                    report.exit(1, f"Файл «{args.file}» уже существует. Выбери другое имя.\n")
                except OSError as exc:
                    report.exit(1, f"Не удалось сохранить отчёт «{args.file}»: {exc}\n")
                print(f"Отчёт сохранён в «{args.file}». Покупок: {count}.")
                return
            if args.command != "budget" and not has_category_column(db):
                if not db.in_transaction:
                    db.execute("BEGIN IMMEDIATE")
                # Другой процесс мог обновить журнал, пока мы ждали блокировку.
                if not has_category_column(db):
                    db.execute("ALTER TABLE expenses ADD COLUMN category TEXT")
                if args.command == "delete":
                    # Освобождаем блокировку старого журнала до запроса подтверждения.
                    db.commit()
            if args.command == "budget":
                message = monthly_budget(db, args.month or date.today().isoformat()[:7], args.amount, args.remaining)
            elif args.command == "add":
                row = db.execute(
                    "INSERT INTO expenses (spent_on, kopecks, note, category) VALUES (?, ?, ?, ?)",
                    ((args.date or date.today()).isoformat(), args.amount, args.note, args.category),
                )
                message = f"Покупка №{row.lastrowid} сохранена."
            elif args.command == "edit":
                row = db.execute("""
                    UPDATE expenses SET
                        kopecks = COALESCE(?, kopecks),
                        note = COALESCE(?, note),
                        spent_on = COALESCE(?, spent_on),
                        category = CASE WHEN ? THEN NULL ELSE COALESCE(?, category) END
                    WHERE id = ?
                """, (args.amount, args.note, args.date.isoformat() if args.date else None,
                      args.clear_category, args.category, args.id))
                if row.rowcount == 0:
                    edit.exit(1, f"Покупка №{args.id} не найдена. Проверь номер командой list.\n")
                message = f"Покупка №{args.id} обновлена."
            elif args.command == "delete":
                message = delete_purchase(db, args.id, delete)
            elif args.command == "import":
                try:
                    added = import_purchases(db, purchases)
                except ValueError as exc:
                    importer.exit(1, f"Импорт отменён. {exc}\n")
                message = f"Добавлено покупок: {added}. Уже в журнале: {len(purchases) - added}."
            else:
                query = "SELECT id, spent_on, kopecks, note, category FROM expenses"
                parameters = ()
                if args.category is not None:
                    query += " WHERE COALESCE(NULLIF(category, ''), ?) = ?"
                    parameters = (UNCATEGORIZED, args.category)
                rows = db.execute(query + " ORDER BY spent_on DESC, id DESC", parameters)
                search_text = args.search.casefold() if args.search else None
                found = False
                for entry_id, day, kopecks, note, category in rows:
                    if search_text is not None and search_text not in note.casefold():
                        continue
                    found = True
                    print(format_purchase(entry_id, day, kopecks, note, category))
                if not found:
                    if search_text is not None:
                        print("Покупок с таким описанием не найдено.")
                    elif args.category is None:
                        print("Расходов пока нет.")
                    else:
                        print(f"В категории «{args.category}» расходов нет.")
                return
        print(message)
    except (OSError, sqlite3.Error) as exc:
        parser.exit(1, f"Не удалось открыть журнал или сохранить данные: {exc}\n")


if __name__ == "__main__":
    main()
