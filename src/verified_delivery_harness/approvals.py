import json


class ApprovalStore:
    def __init__(self, storage):
        self.storage = storage

        with storage.connection() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS approvals (
                    product_id TEXT NOT NULL,
                    approval_id TEXT NOT NULL,
                    decision_json TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'pending',
                    PRIMARY KEY (product_id, approval_id)
                )
            """)

    def save(self, product_id, approval_id, decision):
        with self.storage.connection() as conn:
            conn.execute("""
                INSERT INTO approvals (
                    product_id,
                    approval_id,
                    decision_json
                )
                VALUES (?, ?, ?)
                ON CONFLICT(product_id, approval_id)
                DO NOTHING
            """, (
                product_id,
                approval_id,
                json.dumps(decision),
            ))

    def get(self, product_id, approval_id):
        with self.storage.connection() as conn:
            row = conn.execute("""
                SELECT * FROM approvals
                WHERE product_id = ?
                AND approval_id = ?
            """, (
                product_id,
                approval_id,
            )).fetchone()

            if row is None:
                return None

            result = dict(row)

            result["decision"] = json.loads(
                result.pop("decision_json")
            )

            return result

    def claim(self, product_id, approval_id):
        with self.storage.connection() as conn:
            cursor = conn.execute("""
                UPDATE approvals
                SET state = 'processing'
                WHERE product_id = ?
                AND approval_id = ?
                AND state = 'pending'
            """, (
                product_id,
                approval_id,
            ))

            return cursor.rowcount == 1

    def complete(
        self,
        product_id,
        approval_id,
        approved,
    ):
        with self.storage.connection() as conn:
            conn.execute("""
                UPDATE approvals
                SET state = ?
                WHERE product_id = ?
                AND approval_id = ?
                AND state = 'processing'
            """, (
                "completed" if approved else "denied",
                product_id,
                approval_id,
            ))