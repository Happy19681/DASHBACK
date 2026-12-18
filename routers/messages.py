from datetime import datetime, timezone

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from auth_security import require_admin
from dashboard_database import messages, page_records

router = APIRouter(prefix="/messages", tags=["Messages"], dependencies=[Depends(require_admin)])


class MessageBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body: str = Field(min_length=1, max_length=4000)

    @field_validator("body")
    @classmethod
    def trim_body(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Message cannot be blank")
        return value


def parse_customer_id(customer_id: str) -> ObjectId:
    if not ObjectId.is_valid(customer_id):
        raise HTTPException(status_code=400, detail="Invalid customer ID")
    return ObjectId(customer_id)


def get_customer(customer_id: str) -> dict:
    customer = page_records.find_one({
        "_id": parse_customer_id(customer_id),
        "resource": "customers",
    })
    if customer is None:
        raise HTTPException(status_code=404, detail="Customer profile not found")
    return customer


def serialize_message(document: dict) -> dict:
    return {
        "id": str(document["_id"]),
        "customerId": str(document["customerId"]),
        "sender": document["sender"],
        "body": document["body"],
        "read": document.get("read", True),
        "createdAt": document["createdAt"].isoformat(),
        "updatedAt": document.get("updatedAt", document["createdAt"]).isoformat(),
    }


@router.get("/conversations")
def list_conversations():
    customers = list(
        page_records.find({"resource": "customers"}).sort("name", 1).limit(500)
    )
    latest_by_customer = {
        str(row["_id"]): row
        for row in messages.aggregate([
            {"$sort": {"createdAt": -1}},
            {"$group": {
                "_id": "$customerId",
                "body": {"$first": "$body"},
                "sender": {"$first": "$sender"},
                "createdAt": {"$first": "$createdAt"},
                "unreadCount": {"$sum": {"$cond": [
                    {"$and": [
                        {"$eq": ["$sender", "customer"]},
                        {"$eq": [{"$ifNull": ["$read", False]}, False]},
                    ]},
                    1,
                    0,
                ]}},
            }},
        ])
    }
    conversations = []
    for customer in customers:
        customer_id = str(customer["_id"])
        latest = latest_by_customer.get(customer_id)
        conversations.append({
            "customerId": customer_id,
            "name": customer["name"],
            "email": customer.get("email", ""),
            "status": customer.get("status", "Active"),
            "lastMessage": latest.get("body", "") if latest else "Start a conversation",
            "lastSender": latest.get("sender") if latest else None,
            "updatedAt": latest["createdAt"].isoformat() if latest else customer.get("updatedAt", customer["createdAt"]).isoformat(),
            "unreadCount": latest.get("unreadCount", 0) if latest else 0,
        })
    conversations.sort(key=lambda row: row["updatedAt"], reverse=True)
    return {"conversations": conversations}


@router.get("/{customer_id}")
def get_conversation(customer_id: str):
    customer_object_id = parse_customer_id(customer_id)
    customer = get_customer(customer_id)
    messages.update_many(
        {"customerId": customer_object_id, "sender": "customer", "read": False},
        {"$set": {"read": True}},
    )
    rows = list(messages.find({"customerId": customer_object_id}).sort("createdAt", -1).limit(500))
    rows.reverse()
    return {
        "customer": {
            "id": str(customer["_id"]),
            "name": customer["name"],
            "email": customer.get("email", ""),
            "phone": customer.get("phone", ""),
            "status": customer.get("status", "Active"),
        },
        "messages": [serialize_message(row) for row in rows],
    }


@router.post("/{customer_id}", status_code=201)
def send_message(customer_id: str, payload: MessageBody):
    customer = get_customer(customer_id)
    if customer.get("status") != "Active":
        raise HTTPException(status_code=409, detail="Messages can only be sent to active customers")
    now = datetime.now(timezone.utc)
    document = {
        "customerId": customer["_id"],
        "sender": "admin",
        "body": payload.body,
        "read": True,
        "createdAt": now,
        "updatedAt": now,
    }
    result = messages.insert_one(document)
    return {"message": serialize_message(messages.find_one({"_id": result.inserted_id}))}


@router.patch("/{customer_id}/{message_id}")
def edit_message(customer_id: str, message_id: str, payload: MessageBody):
    customer_object_id = parse_customer_id(customer_id)
    if not ObjectId.is_valid(message_id):
        raise HTTPException(status_code=400, detail="Invalid message ID")
    message_object_id = ObjectId(message_id)
    result = messages.update_one(
        {"_id": message_object_id, "customerId": customer_object_id, "sender": "admin"},
        {"$set": {"body": payload.body, "updatedAt": datetime.now(timezone.utc)}},
    )
    if not result.matched_count:
        raise HTTPException(status_code=404, detail="Your message was not found")
    return {"message": serialize_message(messages.find_one({"_id": message_object_id}))}


@router.delete("/{customer_id}/{message_id}")
def delete_message(customer_id: str, message_id: str):
    customer_object_id = parse_customer_id(customer_id)
    if not ObjectId.is_valid(message_id):
        raise HTTPException(status_code=400, detail="Invalid message ID")
    result = messages.delete_one({
        "_id": ObjectId(message_id),
        "customerId": customer_object_id,
        "sender": "admin",
    })
    if not result.deleted_count:
        raise HTTPException(status_code=404, detail="Your message was not found")
    return {"deleted": True, "id": message_id}
