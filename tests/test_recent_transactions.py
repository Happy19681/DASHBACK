import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from bson import ObjectId
from fastapi import HTTPException

from routers import recent_transactions
from transaction_schemas import TransactionCreate, TransactionUpdate


class Cursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, key, direction):
        self.rows.sort(key=lambda row: row.get(key), reverse=direction < 0)
        return self

    def skip(self, count):
        self.rows = self.rows[count:]
        return self

    def limit(self, count):
        self.rows = self.rows[:count]
        return self

    def __iter__(self):
        return iter(self.rows)


class MemoryCollection:
    def __init__(self):
        self.rows = {}

    @staticmethod
    def matches(row, query):
        for key, expected in query.items():
            actual = row.get(key)
            if isinstance(expected, dict):
                if "$gte" in expected and (actual is None or actual < expected["$gte"]):
                    return False
                if "$in" in expected and actual not in expected["$in"]:
                    return False
            elif actual != expected:
                return False
        return True

    def find(self, query):
        return Cursor([row.copy() for row in self.rows.values() if self.matches(row, query)])

    def find_one(self, query):
        return next((row.copy() for row in self.rows.values() if self.matches(row, query)), None)

    def insert_one(self, document):
        row_id = ObjectId()
        self.rows[row_id] = {"_id": row_id, **document}
        return SimpleNamespace(inserted_id=row_id)

    def update_one(self, query, update):
        row = next((row for row in self.rows.values() if self.matches(row, query)), None)
        if row is None:
            return SimpleNamespace(matched_count=0, modified_count=0)
        row.update(update.get("$set", {}))
        for key, amount in update.get("$inc", {}).items():
            row[key] = row.get(key, 0) + amount
        return SimpleNamespace(matched_count=1, modified_count=1)

    def delete_one(self, query):
        row_id = next((row_id for row_id, row in self.rows.items() if self.matches(row, query)), None)
        if row_id is None:
            return SimpleNamespace(deleted_count=0)
        del self.rows[row_id]
        return SimpleNamespace(deleted_count=1)

    def delete_many(self, query):
        row_ids = [row_id for row_id, row in self.rows.items() if self.matches(row, query)]
        for row_id in row_ids:
            del self.rows[row_id]
        return SimpleNamespace(deleted_count=len(row_ids))


class TransactionInventoryTests(unittest.TestCase):
    def setUp(self):
        self.transactions = MemoryCollection()
        self.records = MemoryCollection()
        self.customer_id = self.records.insert_one({
            "resource": "customers", "name": "Ari Customer", "status": "Active",
        }).inserted_id
        self.product_id = self.records.insert_one({
            "resource": "products", "name": "Desk Lamp", "price": 12.5, "stock": 5, "status": "Active",
        }).inserted_id
        self.patches = (
            patch.object(recent_transactions, "collection", self.transactions),
            patch.object(recent_transactions, "page_records", self.records),
        )
        for patcher in self.patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def create(self, quantity=2, status="Success"):
        return recent_transactions.create_transaction(TransactionCreate(
            customerId=str(self.customer_id),
            productId=str(self.product_id),
            quantity=quantity,
            status=status,
        ))["transaction"]

    def product_stock(self):
        return self.records.find_one({"_id": self.product_id})["stock"]

    def test_successful_sale_uses_catalog_price_and_delete_restores_stock(self):
        transaction = self.create()

        self.assertEqual(self.product_stock(), 3)
        self.assertEqual(transaction["unitPrice"], "$12.5")
        self.assertEqual(transaction["productId"], str(self.product_id))
        self.assertTrue(self.transactions.find_one({"_id": ObjectId(transaction["id"])})["inventoryAdjusted"])

        recent_transactions.delete_transaction(transaction["id"])
        self.assertEqual(self.product_stock(), 5)

    def test_pending_success_refund_and_delete_keep_stock_consistent(self):
        transaction = self.create(status="Pending")
        self.assertEqual(self.product_stock(), 5)

        recent_transactions.update_transaction(
            transaction["id"], TransactionUpdate(status="Success"),
        )
        self.assertEqual(self.product_stock(), 3)

        recent_transactions.update_transaction(
            transaction["id"], TransactionUpdate(status="Refunded"),
        )
        self.assertEqual(self.product_stock(), 5)
        recent_transactions.delete_transaction(transaction["id"])
        self.assertEqual(self.product_stock(), 5)

    def test_insufficient_stock_rejects_sale_without_creating_transaction(self):
        with self.assertRaises(HTTPException) as error:
            self.create(quantity=6)

        self.assertEqual(error.exception.status_code, 409)
        self.assertEqual(self.product_stock(), 5)
        self.assertEqual(len(self.transactions.rows), 0)

    def test_editing_legacy_sale_does_not_deduct_historical_stock_again(self):
        legacy_id = self.transactions.insert_one({
            "customer": "Ari Customer",
            "product": "Desk Lamp",
            "status": "Success",
            "quantity": 2,
            "unit_price": 12.5,
            "total_revenue": 25,
            "date": datetime.now(timezone.utc),
        }).inserted_id

        recent_transactions.update_transaction(str(legacy_id), TransactionUpdate(
            customerId=str(self.customer_id),
            productId=str(self.product_id),
        ))

        updated = self.transactions.find_one({"_id": legacy_id})
        self.assertEqual(self.product_stock(), 5)
        self.assertFalse(updated["inventoryAdjusted"])

    def test_transaction_must_reference_existing_customer_and_product(self):
        with self.assertRaises(HTTPException) as error:
            recent_transactions.create_transaction(TransactionCreate(
                customerId=str(self.customer_id),
                productId=str(ObjectId()),
                quantity=1,
            ))

        self.assertEqual(error.exception.status_code, 422)
        self.assertEqual(self.product_stock(), 5)
