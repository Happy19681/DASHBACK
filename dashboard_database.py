import os
from pathlib import Path

from dotenv import load_dotenv
from pymongo import MongoClient

load_dotenv(Path(__file__).with_name(".env"))

mongo_uri = os.getenv("MONGO_URI")
if not mongo_uri:
    raise RuntimeError("MONGO_URI is required. Add it to Api/.env before starting the API.")

client = MongoClient(mongo_uri, serverSelectionTimeoutMS=3000)
db = client[os.getenv("MONGO_DATABASE", "Dashboard-DB")]
collection = db[os.getenv("MONGO_COLLECTION", "Transactions")]
page_records = db[os.getenv("PAGE_RECORDS_COLLECTION", "DashboardPageRecords")]
auth_users = db[os.getenv("AUTH_USERS_COLLECTION", "DashboardUsers")]
messages = db[os.getenv("MESSAGES_COLLECTION", "DashboardMessages")]
system_settings = db[os.getenv("SYSTEM_SETTINGS_COLLECTION", "DashboardSettings")]


def initialize_dashboard_data() -> None:
    """Add indexes used by the dashboard's most common reads and relationships."""
    collection.create_index([("date", -1)])
    collection.create_index([("productId", 1)])
    collection.create_index([("customerId", 1)])
    page_records.create_index([("resource", 1), ("updatedAt", -1)])
    page_records.create_index([("resource", 1), ("productId", 1)])
    page_records.create_index([("resource", 1), ("customerId", 1)])
    messages.create_index([("customerId", 1), ("createdAt", 1)])
