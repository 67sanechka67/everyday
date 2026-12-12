"""Личный журнал расходов в рублях. Примеры запуска — в README."""

import argparse
import re
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path


def parse_amount(value):
    match = re.fullmatch(r"([0-9]{1,12})(?:[.,]([0-9]{1,2}))?", value)
    if match is None:
        raise argparse.ArgumentTypeError("Укажи сумму в рублях, например 125,50.")
    rubles, fraction = match.groups()
    kopecks = int(rubles) * 100 + int((fraction or "").ljust(2, "0"))
    if kopecks == 0:
        raise argparse.ArgumentTypeError("Сумма должна быть больше нуля.")
    return kopecks


def format_amount(kopecks):
    rubles, fraction = divmod(kopecks, 100)
    return f"{rubles},{fraction:02d} ₽"


def parse_category(value):
    category = value.strip()
    if not category:
        raise argparse.ArgumentTypeError("Введи название категории.")
    return category


def parse_spent_on(value):
    error = "Укажи существующую дату в формате ГГГГ-ММ-ДД, например 2026-12-10."
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value) is None:
        raise argparse.ArgumentTypeError(error)
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(error) from None


def has_category_column(db):
    return any(row[1] == "category" for row in db.execute("PRAGMA table_info(expenses)"))


def list_expenses(db, start, end):
    query = "SELECT id, spent_on, kopecks, note, category FROM expenses"
    conditions = []
    parameters = []
    if start is not None:
        conditions.append("spent_on >= ?")
        parameters.append(start.isoformat())
    if end is not None:
        conditions.append("spent_on <= ?")
        parameters.append(end.isoformat())
    if conditions:
        query += " WHERE " + " AND ".join(conditions)
    return db.execute(query + " ORDER BY spent_on DESC, id DESC", parameters)


def main():
    parser = argparse.ArgumentParser(description="Личный журнал расходов в рублях")
    parser.add_argument("--db", type=Path, help="путь к файлу SQLite")
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add", help="записать покупку")
    add.add_argument("amount", type=parse_amount, help="сумма в рублях")
    add.add_argument("note", help="название покупки")
    add.add_argument("--category", type=parse_category, help="категория покупки")
    add.add_argument("--date", type=parse_spent_on, help="дата покупки (ГГГГ-ММ-ДД)")
    listing = commands.add_parser("list", help="показать покупки, начиная с последней")
    listing.add_argument("--from", dest="start", type=parse_spent_on, metavar="ГГГГ-ММ-ДД",
                         help="начальная дата включительно")
    listing.add_argument("--to", dest="end", type=parse_spent_on, metavar="ГГГГ-ММ-ДД",
                         help="конечная дата включительно")
    commands.add_parser("total", help="показать общую сумму расходов")
    args = parser.parse_args()
    if args.command == "add" and not args.note.strip():
        parser.error("Введи название покупки.")
    if args.command == "list" and args.start and args.end and args.start > args.end:
        listing.error("Начальная дата должна быть не позже конечной.")

    path = args.db if args.db is not None else Path.home() / ".everyday" / "expenses.sqlite3"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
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
            if not has_category_column(db):
                db.execute("BEGIN IMMEDIATE")
                # Другой процесс мог обновить журнал, пока мы ждали блокировку.
                if not has_category_column(db):
                    db.execute("ALTER TABLE expenses ADD COLUMN category TEXT")
            if args.command == "add":
                row = db.execute(
                    "INSERT INTO expenses (spent_on, kopecks, note, category) VALUES (?, ?, ?, ?)",
                    ((args.date or date.today()).isoformat(), args.amount, args.note.strip(), args.category),
                )
                message = f"Покупка №{row.lastrowid} сохранена."
            else:
                rows = list_expenses(db, args.start, args.end)
                found = False
                for entry_id, day, kopecks, note, category in rows:
                    found = True
                    label = category or "Без категории"
                    print(f"{entry_id}  {day}  {format_amount(kopecks)}  {note}  [{label}]")
                if not found:
                    print("За этот период расходов нет." if args.start or args.end else "Расходов пока нет.")
                return
        print(message)
    except (OSError, sqlite3.Error) as exc:
        parser.exit(1, f"Не удалось открыть журнал или сохранить данные: {exc}\n")


if __name__ == "__main__":
    main()
