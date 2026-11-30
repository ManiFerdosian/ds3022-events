# Badge-reader access pipeline

**Author:** Mani Ferdosian
**DS 3022 Data Project 4, Fall 2026**

## How to run

Everything runs locally against the moto emulator so you don't need an AWS account. Set it up once from a fresh clone:

```bash
git clone https://github.com/ManiFerdosian/ds3022-events.git
cd ds3022-events/project4
python3 -m venv .venv
source .venv/bin/activate
pip install boto3 "moto[server]" chalice pytest pyyaml
```

Then open four terminals. In each one go into project4 and activate the venv first, and start them in this order:

```bash
# 1. emulator terminal (leave it running)
moto_server -p 9324

# 2. work terminal: create the bucket and the two tables
python kit/stack.py create

# 3. Lambda terminal (leave it running, start it after the stack)
python kit/local_lambda.py

# 4. API terminal (leave it running)
cd access-events
chalice local --stage local --port 8000
```

Back in the work terminal, upload some reader files and then run the check and the tests:

```bash
python kit/doors.py normal          # 5 files, the Lambda terminal prints a REPORT ... 'status': 'ok' for each
python kit/check_project.py         # every live check should say OK
cd access-events && pytest -q       # 14 passed
```

You can also open http://127.0.0.1:8000/files in a browser to see the processed files. The emulator keeps everything in memory, so if it restarts you need to create the stack again and restart the Lambda terminal.

## Architecture

Reader files go into the bucket and each new file triggers the function, which writes to two tables that the API reads from. Nothing polls the bucket, the function only runs when a file shows up.

```
kit/doors.py (the badge readers)
      |  uploads/<reader>/<time>.json
      v
S3 bucket: ds3022-access-events
      |  s3:ObjectCreated, suffix .json
      |  (locally kit/local_lambda.py plays Lambda, using the queue access-file-events)
      v
on_file() in access-events/app.py
      |  validate.py: rules R1 to R6, times converted to UTC
      |  model.items_for(): 3 items per valid event
      v                                   v
DynamoDB table: access (PK, SK)     DynamoDB table: file_log (file_key)
      |                                   |
      v                                   v
chalice local API on port 8000
  /buildings/{code}/access   /buildings/{code}/after-hours
  /users/{user}/access       /events/{event_id}     /files

Error path (infrastructure problems, e.g. a wrong table name):
on_file raises -> retried about 10 s later -> after 3 attempts the event goes to access-file-dlq
  -> fix the cause, restart the Lambda terminal -> python kit/redrive.py --go -> back to on_file

Bad data (not JSON, a broken rule) does not take the error path:
  it is written to file_log as rejected or partial and on_file returns normally, no retry
```

## Data model

I'm submitting the key design from the code pack. It's one table called access with a generic partition key (PK) and sort key (SK), and every valid event is written as 3 items, one for each question. Each item also keeps the six event fields so the API can return them straight from the item.

| Pattern | Table | Partition key | Sort key | Operation |
|---|---|---|---|---|
| P1 building + day | access | `BLDG#J10#2026-11-26` | `2026-11-26T13:39:00Z#<event_id>` | Query, oldest first |
| P2 user, newest first | access | `USER#mst3k` | `2026-11-26T13:39:00Z#<event_id>` | Query, newest first with a Limit |
| P3 one event | access | `EVENT#<event_id>` | `EVENT` | GetItem |

Example items for one event (mst3k at A01 door 23, 2026-12-01 08:15:23 UTC, granted):

```
P1: PK=BLDG#A01#2026-12-01  SK=2026-12-01T08:15:23Z#A01-23-20261201081523-7f3a  + six fields
P2: PK=USER#mst3k           SK=2026-12-01T08:15:23Z#A01-23-20261201081523-7f3a  + six fields
P3: PK=EVENT#A01-23-20261201081523-7f3a  SK=EVENT                              + six fields
```

My own design from Session 1 had the same layout with different names, I used B#, U# and E# as the prefixes.

## Design decisions

1. Keys. Each question gets its own item, so P1 is one Query on the building and day, P2 is one Query on the user read newest first with a limit, and P3 is a single GetItem on the event id. That costs 3 writes per event instead of 1, but it's worth it since the security office needs answers fast and storage is cheap. The starting key never mentioned the building or the user so P1 and P2 would need a full Scan, and two swipes in the same second would overwrite each other. My Session 1 design was the same idea and only the names were different.
2. Hot partitions. At 08:30 on a Monday most of the writes go to the P1 partition of the busiest building for that day (like BLDG#A01#2026-11-30), since every swipe in that building lands there while the user and event items are spread out. With 100 times more readers that one partition could get more writes than a single DynamoDB partition can handle, so I'd split each building and day into a few shards by adding a number taken from the event id to the key (like BLDG#A01#2026-11-30#3). P1 would then query each shard and merge them by time.
3. Idempotency. Two events are the same when they have the same event id, and since every key is built only from the event itself the same event always lands on the same 3 items and just overwrites them. A re-uploaded file and a reader retry both write the same keys again, so in card C1 the D04 count stayed at 12. An event repeated inside one file is handled by the batch writer, which keeps only one copy per key.
4. Data errors vs infrastructure errors. Bad data gets recorded in the file log and the function returns, because retrying a broken file would just fail the same way every time. Infrastructure errors are allowed to raise so the file gets retried and ends up in the dead-letter queue, since it can work once the problem is fixed. For example a file that wasn't JSON was logged as rejected after one try, but in card C4 the wrong table name failed 3 times per file and the files were saved after the fix with the redrive.
5. Time. I store every time in UTC so all readers are on the same clock and "day D" means the same thing for every building. An event at 00:30+01:00 on 2 November is stored as 23:30 UTC on 1 November, so it belongs to 1 November. Late events land on the right day without any extra code because the key uses when the swipe happened, not when the file arrived.
6. Cost and limits. 1 million events a day in files of 50 is 20,000 files a day, so about 600,000 Lambda invocations a month. At $0.20 per million requests and about $0.0000167 per GB-second (128 MB, around 100 ms each) that's roughly $0.25 a month, which the free tier covers anyway ([AWS Lambda pricing](https://aws.amazon.com/lambda/pricing/)). DynamoDB costs more: 3 items per event plus one file log row per file is about 91 million writes a month, so around $57 at $0.625 per million on-demand writes ([DynamoDB pricing](https://aws.amazon.com/dynamodb/pricing/)). I'd stop using Lambda if files came in nonstop so the function was never idle, or if one file took longer than the 15 minute limit, and then something always running like the Kafka setup from Project 3 makes more sense.

## Chaos round

| Card | Prediction | What I did | Numbers before -> after | Explanation |
|---|---|---|---|---|
| C1 Same file twice | I thought the count for the building wouldn't change and the file would still only have one row in /files | I uploaded one reader file from D04, checked the count, then uploaded the exact same file again | The D04 count stayed at 12 and /files stayed at 11 rows. The only thing that changed was the time on that file's row | The keys only come from the event itself (in items_for), so the second upload wrote over the same items instead of adding new ones. The file log uses the file name as its key, so the same file just replaced its own row |
| C4 Broken config, DLQ, redrive | I expected each file to fail 3 times and then end up in the dead-letter queue, and that nothing would be lost once I fixed it | I misspelled the table name as "acess" in the config, restarted Lambda and uploaded 2 files. After they failed I fixed the name, restarted Lambda again and ran the redrive | Each file failed 3 times about 10 seconds apart and then gave up. The dead-letter queue went from 0 to 2 and back to 0, and /files went from 11 to 13 after the redrive with both files ok | The write in on_file failed because the table didn't exist, and since the function only catches bad JSON it let the error through so the file got retried. That's what should happen because the data was fine and only my setup was broken. Without the dead-letter queue I would have lost those two files after the third try |

![Lambda terminal during card C4](docs/c4_lambda.png)

## API

All five routes, called on my running API. Lists are shortened to one event.

`GET /buildings/D04/access?date=2026-11-30` (P1, oldest first):
```json
{"building_code": "D04", "date": "2026-11-30", "count": 12, "events": [{"event_id": "D04-10-20261130132150-de31", "building_code": "D04", "building_door_id": "10", "user_identity": "yfd0aq", "access_time": "2026-11-30T13:21:50Z", "result": "granted"}, ...]}
```
Without a date it returns HTTP 400: `{"Code": "BadRequestError", "Message": "date=YYYY-MM-DD is required"}`

`GET /buildings/J10/after-hours?date=2026-11-02` (granted, 22:00 to 06:00 UTC):
```json
{"building_code": "J10", "date": "2026-11-02", "count": 2, "events": [{"event_id": "J10-11-20261102013000-c000", "building_code": "J10", "building_door_id": "11", "user_identity": "chk1a", "access_time": "2026-11-02T01:30:00Z", "result": "granted"}, ...]}
```

`GET /users/chk1a/access?limit=3` (P2, newest first):
```json
{"user_identity": "chk1a", "count": 3, "events": [{"event_id": "J10-11-20261102231000-c009", "building_code": "J10", "building_door_id": "11", "user_identity": "chk1a", "access_time": "2026-11-02T23:10:00Z", "result": "granted"}, ...]}
```

`GET /events/A01-23-20261102003000-c020` (P3, sent at 00:30+01:00 and returned in UTC):
```json
{"event_id": "A01-23-20261102003000-c020", "building_code": "A01", "building_door_id": "23", "user_identity": "chk1a", "access_time": "2026-11-01T23:30:00Z", "result": "granted"}
```
An unknown id like NOPE returns HTTP 404: `{"Code": "NotFoundError", "Message": "event NOPE not found"}`

`GET /files` (13 rows, newest first):
```json
[{"file_key": "check/J10-11/f1.json", "processed_at": "2026-11-30T14:27:40+00:00", "status": "ok", "valid": 11, "rejected": 0, "reasons": []}, ...]
```

## Tests

The tests run from the access-events folder and don't need the emulator, they fake AWS in memory.

```bash
cd project4/access-events
pytest -q
```

There are 14 tests and all of them pass. They cover a good file going through and coming back in time order, the same file twice and the same event twice in one file, the user route newest first, one event and the 404, after-hours, a file that isn't JSON and a missing date. The other 7 check one bad event per rule (R5 twice, once for a future time and once for no time zone).

To show the tests can fail I commented out the two R3 lines in validate.py:

```python
    # if not door.isdigit() or not 10 <= int(door) <= 69:                     # R3
    #     return None, "R3 door not 10-69"
```

That gave 1 failed and 13 passed. The R3 rule test failed with `AttributeError: 'NoneType' object has no attribute 'startswith'` because door 7 was let through as valid and there was no reason to check. I put the two lines back and it was 14 passed again.

![check_project.py output](docs/check_output.png)

## Reflection

Before this project, I thought a pipeline had to be something always running and waiting for data. Here nothing runs until a file shows up, and the function only lives for a few milliseconds per file which makes sense when files only come every few minutes. The chaos round taught me the most, uploading the same file twice with no change in the counts showed me why keys have to come from the event itself, and watching two files sit in the dead-letter queue and then come back after the redrive showed me why some errors should raise. Project 3 was a Kafka pipeline where the producer and consumer kept running and handling a steady stream of data. I'd pick that style when data arrives constantly and in high volume or when I need windows and aggregates across alot of events. I'd pick this serverless style when data comes in small bursts with long gaps, since you don't pay for anything sitting idle all night.

## Acknowledgements

The pipeline code, the tests and the kit tools come from the classes code pack and kit, and my Session 1 handler followed Monday's example from the slides. I used Claude Code to help with writing and understanding code, run the commands for the chaos cards and draft parts of this README (making the code and api look neat, and siting the AWS pricing). I checked it by running the project check (15 of 15 live checks OK) and the tests (14 passed), comparing the chaos numbers with what my own terminals and browser showed, and reading and editing the README myself. 
