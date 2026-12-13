import json
import os
import sqlite3
from datetime import datetime
from typing import Dict, List, Optional

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

try:
    from pymongo import DESCENDING, MongoClient
    from bson.objectid import ObjectId
    from bson.errors import InvalidId
    PYMONGO_AVAILABLE = True
except ImportError:
    PYMONGO_AVAILABLE = False
    MongoClient = None
    ObjectId = None
    InvalidId = Exception

DB_FILE = os.environ.get("DB_PATH") or os.path.join(os.path.dirname(__file__), "rank_tracker.db")
DEFAULT_MONGO_DB = "georank_seo"
DEFAULT_MONGO_COLLECTION = "rank_checks"

_mongo_client = None


def get_mongodb_uri() -> str:
    """Returns configured MongoDB Atlas connection string if set."""
    return (os.environ.get("MONGODB_URI") or os.environ.get("MONGO_URI") or "").strip()


def get_db_backend() -> str:
    """Returns active database backend ('mongodb' or 'sqlite')."""
    if get_mongodb_uri():
        return "mongodb"
    return "sqlite"


def _get_mongo_collection():
    """Returns singleton PyMongo collection for rank checks."""
    global _mongo_client
    uri = get_mongodb_uri()
    if not uri:
        raise RuntimeError("MONGODB_URI is not configured")
    if not PYMONGO_AVAILABLE:
        raise RuntimeError("pymongo is not installed. Run: pip install pymongo dnspython")

    if _mongo_client is None:
        _mongo_client = MongoClient(uri, serverSelectionTimeoutMS=5000)

    db_name = (os.environ.get("MONGODB_DB") or DEFAULT_MONGO_DB).strip()
    col_name = (os.environ.get("MONGODB_COLLECTION") or DEFAULT_MONGO_COLLECTION).strip()
    return _mongo_client[db_name][col_name]


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn


def get_db_status() -> Dict:
    """Checks connectivity for the active database backend."""
    backend = get_db_backend()
    if backend == "mongodb":
        db_name = (os.environ.get("MONGODB_DB") or DEFAULT_MONGO_DB).strip()
        try:
            col = _get_mongo_collection()
            col.database.client.admin.command("ping")
            return {"backend": "mongodb", "connected": True, "database": db_name}
        except Exception as exc:
            return {"backend": "mongodb", "connected": False, "database": db_name, "error": str(exc)}

    try:
        conn = get_connection()
        conn.execute("SELECT 1")
        conn.close()
        return {"backend": "sqlite", "connected": True, "database": os.path.basename(DB_FILE)}
    except Exception as exc:
        return {"backend": "sqlite", "connected": False, "database": os.path.basename(DB_FILE), "error": str(exc)}


def init_db():
    """Initializes MongoDB indexes or SQLite schema."""
    if get_db_backend() == "mongodb":
        try:
            col = _get_mongo_collection()
            col.create_index([("created_at", DESCENDING)])
        except Exception as exc:
            print(f"[DB Warning] MongoDB Atlas initialization deferred: {exc}")
        return

    conn = get_connection()
    with conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS rank_checks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TIMESTAMP NOT NULL,
                keyword TEXT NOT NULL,
                location TEXT NOT NULL,
                country_code TEXT,
                target_website TEXT NOT NULL,
                target_found BOOLEAN NOT NULL,
                rank INTEGER,
                page INTEGER,
                appearances_count INTEGER DEFAULT 0,
                all_appearances_json TEXT,
                matched_url TEXT,
                matched_title TEXT,
                total_extracted INTEGER,
                duration_seconds REAL,
                engine TEXT DEFAULT 'browser',
                serp_warning TEXT DEFAULT '',
                results_json TEXT
            )
        """)

        cursor = conn.cursor()
        cursor.execute("PRAGMA table_info(rank_checks)")
        columns = [row["name"] for row in cursor.fetchall()]

        if "appearances_count" not in columns:
            cursor.execute("ALTER TABLE rank_checks ADD COLUMN appearances_count INTEGER DEFAULT 0")
        if "all_appearances_json" not in columns:
            cursor.execute("ALTER TABLE rank_checks ADD COLUMN all_appearances_json TEXT")
        if "engine" not in columns:
            cursor.execute("ALTER TABLE rank_checks ADD COLUMN engine TEXT DEFAULT 'browser'")
        if "serp_warning" not in columns:
            cursor.execute("ALTER TABLE rank_checks ADD COLUMN serp_warning TEXT DEFAULT ''")

    conn.close()


def _format_mongo_doc(doc: Optional[Dict]) -> Optional[Dict]:
    """Normalizes MongoDB document `_id` to string `id`."""
    if not doc:
        return None
    out = dict(doc)
    raw_id = out.pop("_id", None)
    out["id"] = str(raw_id) if raw_id is not None else ""
    out.setdefault("all_appearances", [])
    out.setdefault("results", [])
    return out


def save_check_result(data: Dict) -> str:
    """Saves a check result to MongoDB Atlas (if configured) or SQLite and returns the record ID."""
    matched = data.get("matched_item") or {}
    created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    if get_db_backend() == "mongodb":
        col = _get_mongo_collection()
        doc = {
            "created_at": created_at,
            "keyword": data.get("keyword"),
            "location": data.get("location"),
            "country_code": data.get("country_code"),
            "target_website": data.get("target_website"),
            "target_found": bool(data.get("target_found")),
            "rank": data.get("rank"),
            "page": data.get("page"),
            "appearances_count": data.get("appearances_count", 0),
            "all_appearances": data.get("all_appearances", []),
            "matched_url": matched.get("url") or "",
            "matched_title": matched.get("title") or "",
            "total_extracted": data.get("total_extracted", 0),
            "duration_seconds": data.get("duration_seconds", 0.0),
            "engine": data.get("engine") or "browser",
            "serp_warning": data.get("serp_warning") or "",
            "results": data.get("results", []),
        }
        res = col.insert_one(doc)
        return str(res.inserted_id)

    conn = get_connection()
    with conn:
        cursor = conn.execute(
            """
            INSERT INTO rank_checks (
                created_at, keyword, location, country_code, target_website,
                target_found, rank, page, appearances_count, all_appearances_json,
                matched_url, matched_title, total_extracted, duration_seconds,
                engine, serp_warning, results_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                created_at,
                data.get("keyword"),
                data.get("location"),
                data.get("country_code"),
                data.get("target_website"),
                1 if data.get("target_found") else 0,
                data.get("rank"),
                data.get("page"),
                data.get("appearances_count", 0),
                json.dumps(data.get("all_appearances", [])),
                matched.get("url") or "",
                matched.get("title") or "",
                data.get("total_extracted", 0),
                data.get("duration_seconds", 0.0),
                data.get("engine") or "browser",
                data.get("serp_warning") or "",
                json.dumps(data.get("results", [])),
            ),
        )
        record_id = cursor.lastrowid
    conn.close()
    return str(record_id)


def get_recent_checks(limit: int = 50) -> List[Dict]:
    """Retrieves recent rank checks sorted newest first."""
    if get_db_backend() == "mongodb":
        col = _get_mongo_collection()
        cursor = col.find({}, {"results": 0}).sort("_id", DESCENDING).limit(limit)
        return [_format_mongo_doc(doc) for doc in cursor]

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT id, created_at, keyword, location, country_code, target_website,
               target_found, rank, page, appearances_count, all_appearances_json,
               matched_url, matched_title, total_extracted, duration_seconds,
               engine, serp_warning
        FROM rank_checks
        ORDER BY id DESC
        LIMIT ?
        """,
        (limit,),
    )
    rows = cursor.fetchall()
    checks = []
    for row in rows:
        d = dict(row)
        d["id"] = str(d["id"])
        if d.get("all_appearances_json"):
            try:
                d["all_appearances"] = json.loads(d["all_appearances_json"])
            except Exception:
                d["all_appearances"] = []
        else:
            d["all_appearances"] = []
        checks.append(d)
    conn.close()
    return checks


def get_check_by_id(record_id: str) -> Optional[Dict]:
    """Retrieves a single check result including full SERP results."""
    if get_db_backend() == "mongodb":
        try:
            oid = ObjectId(str(record_id))
        except Exception:
            return None
        col = _get_mongo_collection()
        doc = col.find_one({"_id": oid})
        return _format_mongo_doc(doc)

    try:
        numeric_id = int(record_id)
    except (TypeError, ValueError):
        return None

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM rank_checks WHERE id = ?", (numeric_id,))
    row = cursor.fetchone()
    conn.close()
    if not row:
        return None

    data = dict(row)
    data["id"] = str(data["id"])
    if data.get("results_json"):
        data["results"] = json.loads(data["results_json"])
    else:
        data["results"] = []

    if data.get("all_appearances_json"):
        try:
            data["all_appearances"] = json.loads(data["all_appearances_json"])
        except Exception:
            data["all_appearances"] = []
    else:
        data["all_appearances"] = []

    return data


def delete_check_by_id(record_id: str) -> bool:
    """Deletes a check record by ID."""
    if get_db_backend() == "mongodb":
        try:
            oid = ObjectId(str(record_id))
        except Exception:
            return False
        col = _get_mongo_collection()
        res = col.delete_one({"_id": oid})
        return res.deleted_count > 0

    try:
        numeric_id = int(record_id)
    except (TypeError, ValueError):
        return False

    conn = get_connection()
    with conn:
        cursor = conn.execute("DELETE FROM rank_checks WHERE id = ?", (numeric_id,))
        deleted = cursor.rowcount > 0
    conn.close()
    return deleted
