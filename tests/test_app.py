import os
import tempfile
import unittest
from datetime import date


_test_dir = tempfile.TemporaryDirectory()
os.environ["SMARTLIFE_DATABASE"] = os.path.join(_test_dir.name, "test.db")
os.environ["SMARTLIFE_SECRET"] = "test-secret-key-not-for-production"
os.environ["SMARTLIFE_ADMIN_PASSWORD"] = "test-admin-password-123"
os.environ.pop("DATABASE_URL", None)

from app import PostgresConnection, app, avg_monthly_expense, connect, monthly_series, snapshot_net_worth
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
                "net_worth_history", "emergency_fund", "account_transfers", "debt_payments",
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

    def test_monthly_series_query_uses_postgres_safe_alias(self):
        class RecordingConnection:
            def __init__(self):
                self.statement = None

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc_value, traceback):
                return False

            def execute(self, statement, params=()):
                self.statement = statement

                class Result:
                    @staticmethod
                    def fetchall():
                        return []

                return Result()

        connection = PostgresConnection.__new__(PostgresConnection)
        connection.connection = RecordingConnection()
        from unittest.mock import patch
        with patch("app.connect", return_value=connection):
            monthly_series(self.uid)
        self.assertIn("AS month_key", connection.connection.statement)

    def test_average_monthly_expense_uses_current_and_previous_months(self):
        with connect() as db:
            db.execute(
                """INSERT INTO transactions(user_id,title,category,amount,kind,tx_date)
                   VALUES(?,?,?,?,?,?)""",
                (self.uid, "current", "test", 300, "expense", date.today().isoformat()),
            )
        self.assertEqual(avg_monthly_expense(self.uid), 100)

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

        budgets_page = self.client.get("/budgets")
        self.assertIn("مصرف‌شده 60 از 55 تومان", budgets_page.get_data(as_text=True))
        reports_page = self.client.get("/reports")
        reports_html = reports_page.get_data(as_text=True)
        self.assertIn("<h2>6</h2>", reports_html)
        self.assertIn('<h2 class="red-text">60 تومان</h2>', reports_html)

    def test_transactions_are_paginated_and_keep_filters(self):
        with connect() as db:
            db.executemany(
                """INSERT INTO transactions(user_id,title,category,amount,kind,tx_date)
                   VALUES(?,?,?,?,?,?)""",
                [
                    (self.uid, f"expense-{index}", "food", 10, "expense", date.today().isoformat())
                    for index in range(103)
                ],
            )

        first_page = self.client.get("/transactions?kind=expense")
        self.assertEqual(first_page.status_code, 200)
        first_html = first_page.get_data(as_text=True)
        self.assertIn("expense-102", first_html)
        self.assertNotIn("expense-0", first_html)
        self.assertIn("kind=expense&amp;page=2", first_html)

        last_page = self.client.get("/transactions?kind=expense&page=3")
        self.assertEqual(last_page.status_code, 200)
        self.assertIn("expense-0", last_page.get_data(as_text=True))

        out_of_range = self.client.get("/transactions?kind=expense&page=999999999999")
        self.assertEqual(out_of_range.status_code, 200)
        self.assertIn("expense-0", out_of_range.get_data(as_text=True))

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

    def test_partial_debt_payment_updates_balance_and_remaining_liability(self):
        with connect() as db:
            account_id = db.execute(
                "INSERT INTO accounts(user_id,name,balance) VALUES(?,?,?)",
                (self.uid, "wallet", 1000),
            ).lastrowid
            debt_id = db.execute(
                "INSERT INTO debts(user_id,person,title,amount,kind) VALUES(?,?,?,?,?)",
                (self.uid, "دوست", "قرض", 500, "i_owe"),
            ).lastrowid
        response = self.client.post(f"/debts/{debt_id}/pay", data={
            "amount": "200",
            "payment_date": date.today().isoformat(),
            "account_id": str(account_id),
        })
        self.assertEqual(response.status_code, 302)
        with connect() as db:
            balance = db.execute(
                "SELECT balance FROM accounts WHERE id=?", (account_id,)
            ).fetchone()["balance"]
            payment = db.execute(
                "SELECT SUM(amount) paid FROM debt_payments WHERE debt_id=?", (debt_id,)
            ).fetchone()["paid"]
            liability = db.execute(
                "SELECT liabilities FROM net_worth_history WHERE user_id=?", (self.uid,)
            ).fetchone()["liabilities"]
        self.assertEqual((balance, payment, liability), (800, 200, 300))

    def test_net_worth_does_not_double_count_goal_and_emergency_allocations(self):
        with connect() as db:
            db.execute(
                "INSERT INTO accounts(user_id,name,balance) VALUES(?,?,?)",
                (self.uid, "wallet", 1000),
            )
            db.execute(
                "INSERT INTO goals(user_id,title,target,saved) VALUES(?,?,?,?)",
                (self.uid, "laptop", 500, 300),
            )
            db.execute(
                "INSERT INTO emergency_fund(user_id,current_amount) VALUES(?,?)",
                (self.uid, 200),
            )
        snapshot_net_worth(self.uid)
        with connect() as db:
            assets = db.execute(
                "SELECT assets FROM net_worth_history WHERE user_id=?", (self.uid,)
            ).fetchone()["assets"]
        self.assertEqual(assets, 1000)

    def test_reports_can_filter_transactions_by_account_and_date(self):
        with connect() as db:
            first = db.execute(
                "INSERT INTO accounts(user_id,name,balance) VALUES(?,?,?)",
                (self.uid, "first", 0),
            ).lastrowid
            second = db.execute(
                "INSERT INTO accounts(user_id,name,balance) VALUES(?,?,?)",
                (self.uid, "second", 0),
            ).lastrowid
            db.executemany(
                """INSERT INTO transactions(user_id,title,category,amount,kind,tx_date,account_id)
                   VALUES(?,?,?,?,?,?,?)""",
                [
                    (self.uid, "first income", "salary", 100, "income", date.today().isoformat(), first),
                    (self.uid, "second income", "salary", 200, "income", date.today().isoformat(), second),
                ],
            )
        response = self.client.get(
            f"/reports?account_id={first}&from={date.today().isoformat()}&to={date.today().isoformat()}"
        )
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("100 تومان", html)
        self.assertNotIn("second income", html)

    def test_editing_transaction_switches_to_a_category_valid_for_new_kind(self):
        with connect() as db:
            db.execute(
                "INSERT INTO categories(user_id,name,kind) VALUES(?,?,?)",
                (self.uid, "خوراک", "expense"),
            )
            db.execute(
                "INSERT INTO categories(user_id,name,kind) VALUES(?,?,?)",
                (self.uid, "حقوق", "income"),
            )
            transaction_id = db.execute(
                """INSERT INTO transactions(user_id,title,category,amount,kind,tx_date)
                   VALUES(?,?,?,?,?,?)""",
                (self.uid, "خرید", "خوراک", 100, "expense", date.today().isoformat()),
            ).lastrowid
        self.client.post(f"/transactions/{transaction_id}/edit", data={
            "title": "دریافتی", "category": "خوراک", "amount": "100",
            "kind": "income", "tx_date": date.today().isoformat(),
        })
        with connect() as db:
            transaction = db.execute(
                "SELECT category,kind FROM transactions WHERE id=?", (transaction_id,)
            ).fetchone()
        self.assertEqual(transaction["kind"], "income")
        self.assertEqual(transaction["category"], "حقوق")

    def test_internal_transfer_preserves_total_assets_and_is_not_income_or_expense(self):
        with connect() as db:
            first = db.execute(
                "INSERT INTO accounts(user_id,name,balance) VALUES(?,?,?)",
                (self.uid, "cash", 1000),
            ).lastrowid
            second = db.execute(
                "INSERT INTO accounts(user_id,name,balance) VALUES(?,?,?)",
                (self.uid, "bank", 500),
            ).lastrowid

        response = self.client.post("/accounts/transfer", data={
            "from_account_id": str(first),
            "to_account_id": str(second),
            "amount": "300",
            "transfer_date": date.today().isoformat(),
            "note": "test",
        })
        self.assertEqual(response.status_code, 302)
        with connect() as db:
            balances = db.execute(
                "SELECT SUM(balance) total FROM accounts WHERE user_id=?", (self.uid,)
            ).fetchone()["total"]
            first_balance = db.execute(
                "SELECT balance FROM accounts WHERE id=?", (first,)
            ).fetchone()["balance"]
            second_balance = db.execute(
                "SELECT balance FROM accounts WHERE id=?", (second,)
            ).fetchone()["balance"]
            transfer_count = db.execute(
                "SELECT COUNT(*) n FROM account_transfers WHERE user_id=?", (self.uid,)
            ).fetchone()["n"]
            tx_count = db.execute(
                "SELECT COUNT(*) n FROM transactions WHERE user_id=?", (self.uid,)
            ).fetchone()["n"]
        self.assertEqual((first_balance, second_balance, balances), (700, 800, 1500))
        self.assertEqual(transfer_count, 1)
        self.assertEqual(tx_count, 0)

    def test_edit_transaction_can_move_it_to_another_owned_account(self):
        with connect() as db:
            first = db.execute(
                "INSERT INTO accounts(user_id,name,balance) VALUES(?,?,?)",
                (self.uid, "first", 90),
            ).lastrowid
            second = db.execute(
                "INSERT INTO accounts(user_id,name,balance) VALUES(?,?,?)",
                (self.uid, "second", 100),
            ).lastrowid
            transaction_id = db.execute(
                """INSERT INTO transactions(user_id,title,category,amount,kind,tx_date,account_id)
                   VALUES(?,?,?,?,?,?,?)""",
                (self.uid, "old", "test", 10, "expense", date.today().isoformat(), first),
            ).lastrowid

        response = self.client.post(f"/transactions/{transaction_id}/edit", data={
            "title": "updated", "category": "test", "amount": "25",
            "kind": "income", "tx_date": date.today().isoformat(),
            "account_id": str(second),
        })
        self.assertEqual(response.status_code, 302)
        with connect() as db:
            balances = db.execute(
                "SELECT id,balance FROM accounts WHERE user_id=? ORDER BY id", (self.uid,)
            ).fetchall()
        self.assertEqual([row["balance"] for row in balances], [100, 125])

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
