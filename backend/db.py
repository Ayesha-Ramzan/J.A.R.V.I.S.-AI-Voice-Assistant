import os
import re
import datetime
from typing import List, Dict, Any
from dotenv import load_dotenv

load_dotenv()

MONGODB_URI = os.getenv("MONGODB_URI", "mongodb://localhost:27017")
DB_NAME = os.getenv("DB_NAME", "jarvis_db")

mongo_client = None
db = None
conversations_col = None
reminders_col = None
is_mongo_connected = False

# Fallback in-memory store if Mongo is unavailable
in_memory_conversations: List[Dict[str, Any]] = []
in_memory_reminders: List[Dict[str, Any]] = []

def init_db():
    global mongo_client, db, conversations_col, reminders_col, is_mongo_connected
    try:
        from pymongo import MongoClient, ASCENDING
        mongo_client = MongoClient(MONGODB_URI, serverSelectionTimeoutMS=2000)
        # Test connection
        mongo_client.admin.command('ping')
        db = mongo_client[DB_NAME]
        
        conversations_col = db["conversations"]
        reminders_col = db["reminders"]
        
        # REQUIREMENT: Create TTL index on "timestamp" with expireAfterSeconds = 2592000 (30 days)
        conversations_col.create_index([("timestamp", ASCENDING)], expireAfterSeconds=2592000)
        reminders_col.create_index([("trigger_time", ASCENDING)])
        
        is_mongo_connected = True
        print("✅ Successfully connected to MongoDB & created 30-day TTL index on 'conversations'.")
    except Exception as e:
        is_mongo_connected = False
        print(f"⚠️ MongoDB connection un-established ({e}). Operating in memory fallback mode.")

def save_message(user_id: str, role: str, message: str) -> Dict[str, Any]:
    doc = {
        "user_id": user_id,
        "role": role,
        "message": message,
        "timestamp": datetime.datetime.now(datetime.timezone.utc)
    }
    if os.getenv("VERCEL"):
        return doc  # public site: never mix one visitor's chat into another's
    if is_mongo_connected and conversations_col is not None:
        conversations_col.insert_one(doc)
    else:
        in_memory_conversations.append(doc)
    return doc

def get_recent_conversation_context(user_id: str, limit: int = 10) -> List[Dict[str, Any]]:
    if is_mongo_connected and conversations_col is not None:
        cursor = conversations_col.find({"user_id": user_id}).sort("timestamp", -1).limit(limit)
        msgs = list(cursor)
        msgs.reverse()
        return [{"role": m["role"], "message": m["message"]} for m in msgs]
    else:
        user_msgs = [m for m in in_memory_conversations if m["user_id"] == user_id]
        recent = user_msgs[-limit:] if len(user_msgs) > limit else user_msgs
        return [{"role": m["role"], "message": m["message"]} for m in recent]

def get_conversation_history(user_id: str, limit: int = 200) -> List[Dict[str, Any]]:
    """Full scrollable history for the chat panel, oldest first."""
    if is_mongo_connected and conversations_col is not None:
        cursor = conversations_col.find({"user_id": user_id}).sort("timestamp", -1).limit(limit)
        msgs = list(cursor)
        msgs.reverse()
    else:
        user_msgs = [m for m in in_memory_conversations if m["user_id"] == user_id]
        msgs = user_msgs[-limit:]

    return [
        {
            "role": m["role"],
            "message": m["message"],
            "timestamp": m["timestamp"].isoformat() if m.get("timestamp") else None,
        }
        for m in msgs
    ]


def search_messages(user_id: str, query: str, limit: int = 50) -> List[Dict[str, Any]]:
    """Case-insensitive substring search across this user's saved messages."""
    query = (query or "").strip()
    if not query:
        return []

    if is_mongo_connected and conversations_col is not None:
        # re.escape keeps a query like "c++" from being read as a regex.
        cursor = (
            conversations_col.find(
                {"user_id": user_id, "message": {"$regex": re.escape(query), "$options": "i"}}
            )
            .sort("timestamp", -1)
            .limit(limit)
        )
        msgs = list(cursor)
        msgs.reverse()
    else:
        needle = query.lower()
        msgs = [
            m
            for m in in_memory_conversations
            if m["user_id"] == user_id and needle in m["message"].lower()
        ][-limit:]

    return [
        {
            "role": m["role"],
            "message": m["message"],
            "timestamp": m["timestamp"].isoformat() if m.get("timestamp") else None,
        }
        for m in msgs
    ]


def save_reminder(user_id: str, message: str, trigger_time: datetime.datetime) -> Dict[str, Any]:
    doc = {
        "user_id": user_id,
        "message": message,
        "trigger_time": trigger_time,
        "fired": False,
        "created_at": datetime.datetime.now(datetime.timezone.utc)
    }
    if is_mongo_connected and reminders_col is not None:
        result = reminders_col.insert_one(doc)
        doc["_id"] = str(result.inserted_id)
    else:
        doc["_id"] = f"rem_{len(in_memory_reminders) + 1}"
        in_memory_reminders.append(doc)
    return doc

def get_due_reminders() -> List[Dict[str, Any]]:
    now = datetime.datetime.now(datetime.timezone.utc)
    due = []
    if is_mongo_connected and reminders_col is not None:
        cursor = reminders_col.find({
            "trigger_time": {"$lte": now},
            "fired": False
        })
        for r in cursor:
            r["_id"] = str(r["_id"])
            due.append(r)
    else:
        for r in in_memory_reminders:
            # Normalize comparison
            tt = r["trigger_time"]
            if tt.tzinfo is None:
                tt = tt.replace(tzinfo=datetime.timezone.utc)
            if tt <= now and not r["fired"]:
                due.append(r)
    return due

def mark_reminder_fired(reminder_id: str):
    if is_mongo_connected and reminders_col is not None:
        from bson.objectid import ObjectId
        try:
            reminders_col.update_one({"_id": ObjectId(reminder_id)}, {"$set": {"fired": True}})
        except Exception:
            reminders_col.update_one({"_id": reminder_id}, {"$set": {"fired": True}})
    else:
        for r in in_memory_reminders:
            if r.get("_id") == reminder_id:
                r["fired"] = True

# Initialize on import/setup
init_db()
