from collections import defaultdict
from datetime import datetime, timezone
import re
from typing import Literal

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Query
from pymongo import ASCENDING, DESCENDING

from auth_security import require_admin
from dashboard_database import collection, page_records
from transaction_schemas import BulkDeleteRequest, TransactionCreate, TransactionUpdate

router = APIRouter(prefix="/transactions", tags=["Transactions"], dependencies=[Depends(require_admin)])
money = lambda value: f"${value:,.2f}".rstrip("0").rstrip(".")


def utc_datetime(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def serialize(document: dict) -> dict:
    transaction_id = str(document["_id"])
    return {
        "id": transaction_id,
        "displayId": document.get("display_id", f"#{transaction_id[-5:]}"),
        "customerId": str(document["customerId"]) if document.get("customerId") else None,
        "productId": str(document["productId"]) if document.get("productId") else None,
        "customer": document["customer"],
        "product": document["product"],
        "status": document["status"],
        "quantity": document["quantity"],
        "unitPrice": money(document["unit_price"]),
        "totalRevenue": money(document["quantity"] * document["unit_price"]),
        "date": document.get("date", datetime.now(timezone.utc)).isoformat(),
    }


def parse_id(value: str, label: str = "transaction") -> ObjectId:
    if not ObjectId.is_valid(value):
        raise HTTPException(status_code=422, detail=f"Choose an existing {label}")
    return ObjectId(value)


def get_related_record(record_id: str, resource: str, label: str) -> dict:
    object_id = parse_id(record_id, label)
    record = page_records.find_one({"_id": object_id, "resource": resource})
    if record is None:
        raise HTTPException(status_code=422, detail=f"Choose an existing {label}")
    return record


def adjust_stock(product_id: ObjectId, delta: int) -> None:
    """Apply a stock delta atomically; negative deltas cannot oversell."""
    if not delta:
        return
    query = {"_id": product_id, "resource": "products"}
    if delta < 0:
        query["stock"] = {"$gte": -delta}
    result = page_records.update_one(
        query,
        {"$inc": {"stock": delta}, "$set": {"updatedAt": datetime.now(timezone.utc)}},
    )
    if result.matched_count:
        return
    if page_records.find_one({"_id": product_id, "resource": "products"}) is None:
        raise HTTPException(status_code=409, detail="The linked product no longer exists")
    raise HTTPException(status_code=409, detail="There is not enough stock for this transaction")


def inventory_effect(status: str, quantity: int, product_id: ObjectId | None) -> tuple[ObjectId, int] | None:
    if status == "Success" and product_id is not None:
        return product_id, quantity
    return None


@router.get("")
def list_transactions(
    search: str | None = Query(default=None, max_length=200),
    status: Literal["Success", "Pending", "Refunded"] | None = None,
    sort_by: Literal["date", "customer", "product", "status", "quantity", "unitPrice", "totalRevenue"] = "date",
    sort_order: Literal["asc", "desc"] = "desc",
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
):
    query: dict = {}
    if status:
        query["status"] = status
    if search and search.strip():
        terms = search.strip().split()
        query["$and"] = [
            {"$or": [{field: {"$regex": re.escape(term), "$options": "i"}} for field in ("customer", "product", "status", "display_id")]}
            for term in terms
        ]

    sort_fields = {
        "date": "date", "customer": "customer", "product": "product",
        "status": "status", "quantity": "quantity", "unitPrice": "unit_price",
        "totalRevenue": "total_revenue",
    }
    direction = ASCENDING if sort_order == "asc" else DESCENDING
    total = collection.count_documents(query)
    rows = collection.find(query).sort(sort_fields[sort_by], direction).skip(skip).limit(limit)
    return {"total": total, "skip": skip, "limit": limit, "transactions": [serialize(row) for row in rows]}


@router.get("/{transaction_id}")
def get_transaction(transaction_id: str):
    row = collection.find_one({"_id": parse_id(transaction_id)})
    if row is None:
        raise HTTPException(status_code=404, detail="Transaction not found")
    return {"transaction": serialize(row)}


@router.post("", status_code=201)
def create_transaction(payload: TransactionCreate):
    customer = get_related_record(payload.customerId, "customers", "customer")
    product = get_related_record(payload.productId, "products", "product")
    if customer.get("status") != "Active":
        raise HTTPException(status_code=409, detail="Choose an active customer")
    if product.get("status") != "Active":
        raise HTTPException(status_code=409, detail="Choose an active product")

    product_id = product["_id"]
    data = {
        "customerId": customer["_id"],
        "productId": product_id,
        "customer": customer["name"],
        "product": product["name"],
        "status": payload.status,
        "quantity": payload.quantity,
        "inventoryAdjusted": payload.status == "Success",
        "unit_price": float(product["price"]),
        "total_revenue": payload.quantity * float(product["price"]),
        "date": utc_datetime(payload.date),
    }

    consumed_stock = payload.status == "Success"
    if consumed_stock:
        adjust_stock(product_id, -payload.quantity)
    try:
        result = collection.insert_one(data)
    except Exception:
        if consumed_stock:
            adjust_stock(product_id, payload.quantity)
        raise

    display_id = f"#{str(result.inserted_id)[-5:]}"
    collection.update_one({"_id": result.inserted_id}, {"$set": {"display_id": display_id}})
    row = collection.find_one({"_id": result.inserted_id})
    return {"transaction": serialize(row)}


@router.patch("/{transaction_id}")
def update_transaction(transaction_id: str, payload: TransactionUpdate):
    transaction_object_id = parse_id(transaction_id)
    existing = collection.find_one({"_id": transaction_object_id})
    if existing is None:
        raise HTTPException(status_code=404, detail="Transaction not found")
    updates = payload.model_dump(exclude_unset=True, exclude_none=True)
    if not updates:
        raise HTTPException(status_code=400, detail="Provide at least one field to update")

    old_product_id = existing.get("productId")
    old_customer_id = existing.get("customerId")
    product_id = parse_id(updates["productId"], "product") if "productId" in updates else old_product_id
    customer_id = parse_id(updates["customerId"], "customer") if "customerId" in updates else old_customer_id
    if product_id is None or customer_id is None:
        raise HTTPException(status_code=422, detail="Link this older transaction to an existing customer and product before editing it")

    product = page_records.find_one({"_id": product_id, "resource": "products"})
    customer = page_records.find_one({"_id": customer_id, "resource": "customers"})
    if product is None or customer is None:
        raise HTTPException(status_code=422, detail="Choose an existing customer and product")
    product_changed = product_id != old_product_id
    customer_changed = customer_id != old_customer_id
    if product_changed and product.get("status") != "Active":
        raise HTTPException(status_code=409, detail="Choose an active product")
    if customer_changed and customer.get("status") != "Active":
        raise HTTPException(status_code=409, detail="Choose an active customer")

    new_status = updates.get("status", existing["status"])
    new_quantity = updates.get("quantity", existing["quantity"])
    old_inventory_adjusted = bool(existing.get("inventoryAdjusted", False))
    new_inventory_adjusted = old_inventory_adjusted
    if existing["status"] != new_status:
        if new_status == "Success":
            new_inventory_adjusted = True
        elif existing["status"] == "Success":
            new_inventory_adjusted = False
    old_effect = (
        inventory_effect(existing["status"], existing["quantity"], old_product_id)
        if old_inventory_adjusted else None
    )
    new_effect = (
        inventory_effect(new_status, new_quantity, product_id)
        if new_inventory_adjusted else None
    )
    stock_changes: list[tuple[ObjectId, int]] = []
    try:
        if old_effect and new_effect and old_effect[0] == new_effect[0]:
            delta = old_effect[1] - new_effect[1]
            if delta:
                adjust_stock(product_id, delta)
                stock_changes.append((product_id, delta))
        else:
            # Reserve stock for the new linked state first, then release the old one.
            if new_effect:
                adjust_stock(new_effect[0], -new_effect[1])
                stock_changes.append((new_effect[0], -new_effect[1]))
            if old_effect:
                adjust_stock(old_effect[0], old_effect[1])
                stock_changes.append((old_effect[0], old_effect[1]))

        unit_price = float(product["price"]) if product_changed or "unit_price" not in existing else float(existing["unit_price"])
        db_updates = {
            "customerId": customer_id,
            "productId": product_id,
            "customer": customer["name"],
            "product": product["name"],
            "status": new_status,
            "quantity": new_quantity,
            "inventoryAdjusted": new_inventory_adjusted,
            "unit_price": unit_price,
            "total_revenue": new_quantity * unit_price,
            "updatedAt": datetime.now(timezone.utc),
        }
        if "date" in updates:
            db_updates["date"] = utc_datetime(updates["date"])
        result = collection.update_one({"_id": transaction_object_id}, {"$set": db_updates})
        if not result.matched_count:
            raise HTTPException(status_code=404, detail="Transaction not found")
    except Exception:
        for changed_product_id, delta in reversed(stock_changes):
            adjust_stock(changed_product_id, -delta)
        raise

    return {"transaction": serialize(collection.find_one({"_id": transaction_object_id}))}


@router.delete("/bulk")
def delete_transactions(payload: BulkDeleteRequest):
    if any(not ObjectId.is_valid(transaction_id) for transaction_id in payload.ids):
        raise HTTPException(status_code=400, detail="One or more transaction IDs are invalid")
    ids = [ObjectId(value) for value in payload.ids]
    rows = list(collection.find({"_id": {"$in": ids}}))
    restore_by_product: dict[ObjectId, int] = defaultdict(int)
    for row in rows:
        if row.get("status") == "Success" and row.get("inventoryAdjusted") and row.get("productId"):
            restore_by_product[row["productId"]] += row.get("quantity", 0)
    restored: list[tuple[ObjectId, int]] = []
    try:
        for product_id, quantity in restore_by_product.items():
            adjust_stock(product_id, quantity)
            restored.append((product_id, quantity))
        result = collection.delete_many({"_id": {"$in": ids}})
        if result.deleted_count != len(rows):
            raise HTTPException(status_code=409, detail="Transactions changed during deletion. Reload and try again.")
    except Exception:
        for product_id, quantity in reversed(restored):
            adjust_stock(product_id, -quantity)
        raise
    return {"deleted": result.deleted_count}


@router.delete("/{transaction_id}")
def delete_transaction(transaction_id: str):
    object_id = parse_id(transaction_id)
    row = collection.find_one({"_id": object_id})
    if row is None:
        raise HTTPException(status_code=404, detail="Transaction not found")
    restored_stock = (
        row.get("status") == "Success"
        and row.get("inventoryAdjusted")
        and row.get("productId") is not None
    )
    if restored_stock:
        adjust_stock(row["productId"], row["quantity"])
    try:
        result = collection.delete_one({"_id": object_id})
        if not result.deleted_count:
            raise HTTPException(status_code=404, detail="Transaction not found")
    except Exception:
        if restored_stock:
            adjust_stock(row["productId"], -row["quantity"])
        raise
    return {"deleted": True, "id": transaction_id}
