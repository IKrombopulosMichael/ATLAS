
import sqlite3

connection = sqlite3.connect("home/memory/atlas.db")

tables = connection.execute("""
    SELECT name
    FROM sqlite_master
    WHERE type = 'table'
    ORDER BY name
""").fetchall()

print("Tables:", [table[0] for table in tables])

conversations = connection.execute("""
    SELECT id, title
    FROM conversations
""").fetchall()

print("Conversations:", conversations)

message_count = connection.execute("""
    SELECT COUNT(*) FROM messages
""").fetchone()[0]

print("Message count:", message_count)

legacy_exists = connection.execute("""
    SELECT COUNT(*)
    FROM sqlite_master
    WHERE type = 'table'
    AND name = 'legacy_messages'
""").fetchone()[0] > 0

print("Old table exists:", legacy_exists)

connection.close()
