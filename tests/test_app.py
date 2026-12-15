import os
import tempfile
import unittest
from datetime import date


_test_dir = tempfile.TemporaryDirectory()
os.environ["SMARTLIFE_DATABASE"] = os.path.join(_test_dir.name, "test.db")
os.environ["SMARTLIFE_SECRET"] = "test-secret-key-not-for-production"
os.environ["SMARTLIFE_ADMIN_PASSWORD"] = "test-admin-password-123"
os.environ.pop("DATABASE_URL", None)

from app import PostgresConnection, app, connect, monthly_series, snapshot_net_worth
from werkzeug.security import generate_password_hash


class SmartLifeTests(unittest.TestCase):
    def setUp(self):
        app.config.update(TESTING=True)
        with connect() as db:
            for table in (
                "users", "transactions", "goals", "budgets", "habits", "accounts",
                "recurring", "debts", "subscriptions", "notes", "challenges",
                "user_settings", "audit_logs", "support_messages", "categories",
                "notifications", "income_sources", "loans", "bills",
                "net_worth_history", "emergency_fund",
            ):
                db.execute(f"DELETE FROM {table}")
            self.uid = db.execute(
                "INSERT INTO users(username,password) VALUES(?,?)",
                ("test-user", generate_password_hash("test-password")),
            ).lastrowid
        self.client = app.test_client()
        with self.client.session_transaction() as session:
            session["uid"] = self.uid

    def test_monthly_series_includes_each_of_six_months(self):
        today = date.today()
        first_year, first_month = today.year, today.month - 5
        while first_month <= 0:
            first_month += 12
            first_year -= 1
        first_date = f"{first_year:04d}-{first_month:02d}-10"
        with connect() as db:
            db.execute(
                "INSERT INTO transactions(user_id,title,category,amount,kind,tx_date) VALUES(?,?,?,?,?,?)",
                (self.uid, "older", "test", 100, "income", first_date),
            )
            db.execute(
                "INSERT INTO transactions(user_id,title,category,amount,kind,tx_date) VALUES(?,?,?,?,?,?)",
                (self.uid, "current", "test", 300, "expense", today.isoformat()),
            )

        series = monthly_series(self.uid)
        self.assertEqual(series["income"][0], 100)
        self.assertEqual(series["expense"][-1], 300)

    def test_dashboard_budget_alert_counts_transactions_beyond_recent_five(self):
        with connect() as db:
            db.execute(
                "INSERT INTO budgets(user_id,category,limit_amount) VALUES(?,?,?)",
                (self.uid, "food", 55),
            )
            for index in range(6):
                db.execute(
                    """INSERT INTO transactions(user_id,title,category,amount,kind,tx_date)
                       VALUES(?,?,?,?,?,?)""",
                    (self.uid, f"expense-{index}", "food", 10, "expense", date.today().isoformat()),
                )

        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("از بودجه‌ی «food» عبور کرده‌ای", response.get_data(as_text=True))

    def test_daily_net_worth_snapshot_refreshes_after_changes(self):
        with connect() as db:
            db.execute(
                "INSERT INTO accounts(user_id,name,balance) VALUES(?,?,?)",
                (self.uid, "wallet", 100),
            )
        snapshot_net_worth(self.uid)
        with connect() as db:
            db.execute("UPDATE accounts SET balance=200 WHERE user_id=?", (self.uid,))
        snapshot_net_worth(self.uid)

        with connect() as db:
            snapshot = db.execute(
                "SELECT assets,net FROM net_worth_history WHERE user_id=?",
                (self.uid,),
            ).fetchone()
        self.assertEqual((snapshot["assets"], snapshot["net"]), (200, 200))

    def test_editing_transaction_reconciles_account_balance(self):
        with connect() as db:
            account_id = db.execute(
                "INSERT INTO accounts(user_id,name,balance) VALUES(?,?,?)",
                (self.uid, "wallet", 90),
            ).lastrowid
            transaction_id = db.execute(
                """INSERT INTO transactions(user_id,title,category,amount,kind,tx_date,account_id)
                   VALUES(?,?,?,?,?,?,?)""",
                (self.uid, "old", "test", 10, "expense", date.today().isoformat(), account_id),
            ).lastrowid

        response = self.client.post(
            f"/transactions/{transaction_id}/edit",
            data={
                "title": "updated",
                "category": "test",
                "amount": "25",
                "kind": "income",
                "tx_date": date.today().isoformat(),
            },
        )
        self.assertEqual(response.status_code, 302)
        with connect() as db:
            balance = db.execute(
                "SELECT balance FROM accounts WHERE id=?",
                (account_id,),
            ).fetchone()["balance"]
        self.assertEqual(balance, 125)

    def test_authenticated_pages_render_successfully(self):
        with connect() as db:
            db.execute("UPDATE users SET role='admin' WHERE id=?", (self.uid,))

        pages = (
            "/", "/transactions", "/budgets", "/goals", "/accounts", "/habits",
            "/reports", "/recurring", "/debts", "/subscriptions", "/planner",
            "/challenges", "/notes", "/categories", "/income-sources", "/loans",
            "/bills", "/emergency-fund", "/net-worth", "/notifications",
            "/assistant", "/support", "/admin", "/admin/audit",
            f"/admin/user/{self.uid}/detail",
        )
        for path in pages:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)

    def test_postgres_adapter_translates_placeholders_and_schema(self):
        class RecordingConnection:
            def __init__(self):
                self.statements = []

            def execute(self, statement, params=()):
                self.statements.append((statement, params))

        connection = PostgresConnection.__new__(PostgresConnection)
        connection.connection = RecordingConnection()
        connection.execute("SELECT * FROM users WHERE id=?", (7,))
        connection.executescript(
            "CREATE TABLE users(id INTEGER PRIMARY KEY, created TEXT DEFAULT CURRENT_DATE);"
        )

        self.assertEqual(connection.connection.statements[0], ("SELECT * FROM users WHERE id=%s", (7,)))
        schema = connection.connection.statements[1][0]
        self.assertIn("id SERIAL PRIMARY KEY", schema)
        self.assertIn("DEFAULT CURRENT_DATE::text", schema)


if __name__ == "__main__":
    unittest.main()
