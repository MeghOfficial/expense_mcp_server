import asyncio
import json
import os
import tempfile
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

import aiosqlite
from fastmcp import FastMCP

BASE_DIR = Path(__file__).resolve().parent
CATEGORIES_PATH = BASE_DIR / "categories.json"


def _resolve_db_path() -> Path:
    if env_path := os.getenv("DB_PATH"):
        path = Path(env_path)
    else:
        try:
            probe = BASE_DIR / ".write_test"
            probe.touch()
            probe.unlink()
            path = BASE_DIR / "expenses.db"
        except OSError:
            path = Path(tempfile.gettempdir()) / "expenses.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


DB_PATH = _resolve_db_path()

mcp = FastMCP("ExpenseTracker")
_write_lock = asyncio.Lock()
_init_lock = asyncio.Lock()
_db_initialized = False


def validate_date(date_str: str) -> str:
    try:
        datetime.strptime(date_str, "%Y-%m-%d")
        return date_str
    except ValueError as exc:
        raise ValueError(f"Invalid date '{date_str}'. Use YYYY-MM-DD format.") from exc


def validate_amount(amount: float) -> float:
    if amount <= 0:
        raise ValueError("Amount must be greater than 0.")
    return round(float(amount), 2)


async def init_db() -> None:
    """Create expenses and credits tables once if they don't exist."""
    global _db_initialized
    if _db_initialized:
        return
    async with _init_lock:
        if _db_initialized:
            return
        async with aiosqlite.connect(DB_PATH, timeout=30.0) as conn:
            await conn.execute("PRAGMA journal_mode=WAL;")
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS expenses (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    date TEXT NOT NULL,
                    amount REAL NOT NULL,
                    category TEXT NOT NULL,
                    subcategory TEXT DEFAULT '',
                    note TEXT DEFAULT ''
                )
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS credits (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    date TEXT NOT NULL,
                    amount REAL NOT NULL,
                    category TEXT NOT NULL,
                    subcategory TEXT DEFAULT '',
                    note TEXT DEFAULT ''
                )
            """)
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_expenses_date ON expenses(date)"
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_credits_date ON credits(date)"
            )
            await conn.commit()
        _db_initialized = True


@asynccontextmanager
async def get_db():
    await init_db()
    async with aiosqlite.connect(DB_PATH, timeout=30.0) as conn:
        conn.row_factory = aiosqlite.Row
        yield conn


# ---------------------------------------------------------------- expenses --

@mcp.tool()
async def add_expense(
    date: str,
    amount: float,
    category: str,
    subcategory: str = "",
    note: str = "",
) -> dict:
    """Add a new expense entry. Date must be in YYYY-MM-DD format."""
    date = validate_date(date)
    amount = validate_amount(amount)

    async with _write_lock, get_db() as conn:
        async with conn.execute(
            "INSERT INTO expenses (date, amount, category, subcategory, note) "
            "VALUES (?,?,?,?,?)",
            (date, amount, category, subcategory, note),
        ) as cur:
            row_id = cur.lastrowid
        await conn.commit()
        return {"status": "ok", "id": row_id}


@mcp.tool()
async def list_expenses(start_date: str, end_date: str) -> list[dict]:
    """List all expenses between start_date and end_date (inclusive, YYYY-MM-DD)."""
    start_date = validate_date(start_date)
    end_date = validate_date(end_date)

    async with get_db() as conn:
        async with conn.execute(
            """
            SELECT id, date, amount, category, subcategory, note
            FROM expenses
            WHERE date BETWEEN ? AND ?
            ORDER BY date ASC, id ASC
            """,
            (start_date, end_date),
        ) as cur:
            return [dict(row) for row in await cur.fetchall()]


@mcp.tool()
async def edit_expense(
    expense_id: int,
    date: str | None = None,
    amount: float | None = None,
    category: str | None = None,
    subcategory: str | None = None,
    note: str | None = None,
) -> dict:
    """Update fields of an expense. Only provided fields are updated."""
    updates, params = [], []

    if date is not None:
        updates.append("date = ?")
        params.append(validate_date(date))
    if amount is not None:
        updates.append("amount = ?")
        params.append(validate_amount(amount))
    if category is not None:
        updates.append("category = ?")
        params.append(category)
    if subcategory is not None:
        updates.append("subcategory = ?")
        params.append(subcategory)
    if note is not None:
        updates.append("note = ?")
        params.append(note)

    if not updates:
        return {"status": "error", "message": "No fields to update"}

    params.append(expense_id)

    async with _write_lock, get_db() as conn:
        async with conn.execute(
            f"UPDATE expenses SET {', '.join(updates)} WHERE id = ?",
            params,
        ) as cur:
            updated = cur.rowcount
        if updated:
            await conn.commit()
            return {"status": "ok", "id": expense_id}
        return {"status": "error", "message": f"Expense with id {expense_id} not found"}


@mcp.tool()
async def delete_expense(expense_id: int) -> dict:
    """Delete an expense by its ID."""
    async with _write_lock, get_db() as conn:
        async with conn.execute(
            "DELETE FROM expenses WHERE id = ?", (expense_id,)
        ) as cur:
            deleted = cur.rowcount
        if deleted:
            await conn.commit()
            return {"status": "ok", "id": expense_id}
        return {"status": "error", "message": f"Expense with id {expense_id} not found"}


# ----------------------------------------------------------------- credits --

@mcp.tool()
async def add_credit(
    date: str,
    amount: float,
    category: str,
    subcategory: str = "",
    note: str = "",
) -> dict:
    """Add a new credit (income) entry. Date must be in YYYY-MM-DD format."""
    date = validate_date(date)
    amount = validate_amount(amount)

    async with _write_lock, get_db() as conn:
        async with conn.execute(
            "INSERT INTO credits (date, amount, category, subcategory, note) "
            "VALUES (?,?,?,?,?)",
            (date, amount, category, subcategory, note),
        ) as cur:
            row_id = cur.lastrowid
        await conn.commit()
        return {"status": "ok", "id": row_id}


@mcp.tool()
async def list_credits(start_date: str, end_date: str) -> list[dict]:
    """List all credits (income) between start_date and end_date (inclusive)."""
    start_date = validate_date(start_date)
    end_date = validate_date(end_date)

    async with get_db() as conn:
        async with conn.execute(
            """
            SELECT id, date, amount, category, subcategory, note
            FROM credits
            WHERE date BETWEEN ? AND ?
            ORDER BY date ASC, id ASC
            """,
            (start_date, end_date),
        ) as cur:
            return [dict(row) for row in await cur.fetchall()]


@mcp.tool()
async def edit_credit(
    credit_id: int,
    date: str | None = None,
    amount: float | None = None,
    category: str | None = None,
    subcategory: str | None = None,
    note: str | None = None,
) -> dict:
    """Update fields of a credit entry. Only provided fields are updated."""
    updates, params = [], []

    if date is not None:
        updates.append("date = ?")
        params.append(validate_date(date))
    if amount is not None:
        updates.append("amount = ?")
        params.append(validate_amount(amount))
    if category is not None:
        updates.append("category = ?")
        params.append(category)
    if subcategory is not None:
        updates.append("subcategory = ?")
        params.append(subcategory)
    if note is not None:
        updates.append("note = ?")
        params.append(note)

    if not updates:
        return {"status": "error", "message": "No fields to update"}

    params.append(credit_id)

    async with _write_lock, get_db() as conn:
        async with conn.execute(
            f"UPDATE credits SET {', '.join(updates)} WHERE id = ?",
            params,
        ) as cur:
            updated = cur.rowcount
        if updated:
            await conn.commit()
            return {"status": "ok", "id": credit_id}
        return {"status": "error", "message": f"Credit with id {credit_id} not found"}


@mcp.tool()
async def delete_credit(credit_id: int) -> dict:
    """Delete a credit by its ID."""
    async with _write_lock, get_db() as conn:
        async with conn.execute(
            "DELETE FROM credits WHERE id = ?", (credit_id,)
        ) as cur:
            deleted = cur.rowcount
        if deleted:
            await conn.commit()
            return {"status": "ok", "id": credit_id}
        return {"status": "error", "message": f"Credit with id {credit_id} not found"}


# --------------------------------------------------------------- summarise --

@mcp.tool()
async def summarize(
    start_date: str,
    end_date: str,
    category: str | None = None,
) -> dict:
    """Summarise expenses by category and overall net balance between two dates."""
    start_date = validate_date(start_date)
    end_date = validate_date(end_date)

    async with get_db() as conn:
        query = """
            SELECT category, ROUND(SUM(amount), 2) AS total_amount
            FROM expenses
            WHERE date BETWEEN ? AND ?
        """
        params: list = [start_date, end_date]
        if category:
            query += " AND category = ?"
            params.append(category)
        query += " GROUP BY category ORDER BY total_amount DESC"

        async with conn.execute(query, params) as cur:
            by_category = [dict(row) for row in await cur.fetchall()]

        total_expenses = round(sum(item["total_amount"] for item in by_category), 2)

        async with conn.execute(
            "SELECT COALESCE(ROUND(SUM(amount), 2), 0.0) "
            "FROM credits WHERE date BETWEEN ? AND ?",
            (start_date, end_date),
        ) as cur:
            row = await cur.fetchone()
            total_credits = row[0] if row else 0.0

        return {
            "expenses_by_category": by_category,
            "total_expenses": total_expenses,
            "total_credits": total_credits,
            "net_balance": round(total_credits - total_expenses, 2),
        }


# --------------------------------------------------------------- resource --

@mcp.resource("expense://categories", mime_type="application/json")
async def categories() -> str:
    """Return the contents of categories.json."""
    def _read():
        if not CATEGORIES_PATH.exists():
            return json.dumps({"categories": [], "note": "categories.json not found"})
        return CATEGORIES_PATH.read_text(encoding="utf-8")

    return await asyncio.to_thread(_read)


if __name__ == "__main__":
    # mcp.run()
    mcp.run(transport="http", host="0.0.0.0", port=8000)