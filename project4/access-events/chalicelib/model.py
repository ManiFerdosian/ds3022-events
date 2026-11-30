"""Your key design: how one event becomes DynamoDB item(s), and the keys each route queries.

The three access patterns (BRIEF.md) must each be answered by a Query or a GetItem,
never a Scan:
  P1  every access to building B on UTC day D, oldest first
  P2  the latest N accesses of user U, newest first
  P3  one event by its event_id

Write your design here first (it becomes "Data model" in your README):
  I use one table (access) with a generic key: pk is the partition key and sk is the sort key, both text.
  Every event gets written as 3 items, one for each question:
  P1  pk = "B#J10#2026-11-26"   sk = "2026-11-26T13:39:00Z#<event_id>"   Query, ascending
  P2  pk = "U#mst3k"            sk = "2026-11-26T13:39:00Z#<event_id>"   Query, descending, Limit N
  P3  pk = "E#<event_id>"       sk = "E"                                 GetItem
  Putting the event_id in sk stops two swipes in the same second from overwriting each other
  and since every key is built from the event's own fields the same event always gets the same keys.
"""
FIELDS = ["event_id", "building_code", "building_door_id", "user_identity", "access_time", "result"]


def items_for(event):
    """The item(s) to write for one valid, normalised event.
    Writing the same event again must produce exactly the same keys (idempotent)."""
    day = event["access_time"][:10]
    sk = event["access_time"] + "#" + event["event_id"]
    return [
        {"pk": "B#" + event["building_code"] + "#" + day, "sk": sk, **event},
        {"pk": "U#" + event["user_identity"], "sk": sk, **event},
        {"pk": "E#" + event["event_id"], "sk": "E", **event},
    ]


def public(item):
    """The event as the API returns it: the six FIELDS only, without your key attributes."""
    return {f: item[f] for f in FIELDS if f in item}
