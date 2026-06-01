#!/usr/bin/env python3
"""Fetch unique senders from Gmail using the Gmail API.

Fetches only message headers (From, Subject), saves a checkpoint every 500
emails, and writes a structured senders.json when complete or interrupted.
"""

import json
import pathlib
import sys
import time
from datetime import datetime, timedelta
from email.utils import parseaddr

from dotenv import load_dotenv
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

load_dotenv(pathlib.Path.home() / ".env")

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
TOKEN_PATH = pathlib.Path.home() / "gmail_token.json"
CREDS_PATH = pathlib.Path.home() / "gmail_credentials.json"
CHECKPOINT_FILE = pathlib.Path.home() / ".email_agent_checkpoint.json"
OUTPUT_FILE = pathlib.Path.home() / "email-agent" / "senders.json"

CHECKPOINT_INTERVAL = 500
BATCH_SIZE = 100  # Gmail batch API supports up to 100 requests per call
SEARCH_QUERY = ""  # Empty = all mail; e.g. "is:unread" or "in:inbox" to narrow


def get_credentials():
    creds = None
    if TOKEN_PATH.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN_PATH), SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(str(CREDS_PATH), SCOPES)
            creds = flow.run_local_server(port=8080, open_browser=True, timeout_seconds=60)
        TOKEN_PATH.write_text(creds.to_json())
    return creds


def load_checkpoint():
    if not CHECKPOINT_FILE.exists():
        return None
    try:
        return json.loads(CHECKPOINT_FILE.read_text())
    except (json.JSONDecodeError, IOError):
        return None


def save_checkpoint(processed_count, all_ids, senders):
    CHECKPOINT_FILE.write_text(
        json.dumps({
            "processed_count": processed_count,
            "total": len(all_ids),
            "all_ids": all_ids,
            "senders": senders,
            "timestamp": datetime.now().isoformat(),
        })
    )


def save_output(senders):
    OUTPUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    output = [
        {
            "email": addr,
            "count": info["count"],
            "sample_subjects": info["subjects"],
        }
        for addr, info in sorted(senders.items(), key=lambda x: -x[1]["count"])
    ]
    OUTPUT_FILE.write_text(json.dumps(output, indent=2))
    print(f"\nSaved {len(output)} unique senders to {OUTPUT_FILE}")


RETRYABLE_STATUS = {429, 500, 502, 503, 504}


def execute_with_retry(request_fn, max_attempts=5):
    """Call request_fn() and retry on transient HTTP errors with backoff."""
    for attempt in range(max_attempts):
        try:
            return request_fn()
        except HttpError as e:
            if e.resp.status not in RETRYABLE_STATUS or attempt == max_attempts - 1:
                raise
            delay = 2 ** attempt
            print(f"\n  API error {e.resp.status}, retrying in {delay}s...", flush=True)
            time.sleep(delay)


def collect_all_ids(service):
    """Paginate through the Gmail list API to gather every message ID."""
    all_ids = []
    page_token = None
    print("Collecting message IDs (may take a moment for large mailboxes)...")
    while True:
        kwargs = {
            "userId": "me",
            "maxResults": 500,
            "fields": "nextPageToken,messages(id)",
        }
        if SEARCH_QUERY:
            kwargs["q"] = SEARCH_QUERY
        if page_token:
            kwargs["pageToken"] = page_token

        result = service.users().messages().list(**kwargs).execute()
        all_ids.extend(msg["id"] for msg in result.get("messages", []))
        page_token = result.get("nextPageToken")
        if not page_token:
            break
        print(f"  Collected {len(all_ids)} IDs...", end="\r", flush=True)

    print(f"  Found {len(all_ids)} messages total.        ")
    return all_ids


def process_messages(service, all_ids, start_index, senders):
    """Batch-fetch From + Subject headers and accumulate sender stats."""
    total = len(all_ids)
    start_time = time.time()
    processed = start_index
    last_checkpoint_at = start_index

    def make_callback(results, msg_id):
        def callback(request_id, response, exception):
            if exception or not response:
                return
            results[msg_id] = {
                h["name"]: h["value"]
                for h in response.get("payload", {}).get("headers", [])
            }
        return callback

    try:
        i = start_index
        while i < total:
            batch_ids = all_ids[i : i + BATCH_SIZE]
            batch_results = {}

            batch = service.new_batch_http_request()
            for msg_id in batch_ids:
                batch.add(
                    service.users().messages().get(
                        userId="me",
                        id=msg_id,
                        format="metadata",
                        metadataHeaders=["From", "Subject"],
                    ),
                    callback=make_callback(batch_results, msg_id),
                )
            execute_with_retry(batch.execute)

            for headers in batch_results.values():
                from_raw = headers.get("From", "")
                subject = headers.get("Subject", "").strip() or "(no subject)"
                _, addr = parseaddr(from_raw)
                addr = (addr or from_raw).lower().strip()
                if not addr:
                    continue
                if addr not in senders:
                    senders[addr] = {"count": 0, "subjects": []}
                senders[addr]["count"] += 1
                if len(senders[addr]["subjects"]) < 3:
                    senders[addr]["subjects"].append(subject)

            processed += len(batch_ids)
            i += BATCH_SIZE

            if processed - last_checkpoint_at >= CHECKPOINT_INTERVAL:
                save_checkpoint(processed, all_ids, senders)
                last_checkpoint_at = processed

                elapsed = time.time() - start_time
                rate = (processed - start_index) / elapsed if elapsed > 0 else 1
                eta = str(timedelta(seconds=int((total - processed) / rate)))
                print(
                    f"Progress: {processed}/{total} "
                    f"({processed / total * 100:.1f}%) — ETA: {eta}"
                )

    except KeyboardInterrupt:
        print(f"\nInterrupted at {processed}/{total}. Progress saved.")
        save_checkpoint(processed, all_ids, senders)

    return senders


def main():
    checkpoint = load_checkpoint()
    start_index = 0
    senders = {}
    all_ids = None

    if checkpoint:
        fetched = checkpoint["processed_count"]
        total = checkpoint["total"]
        ts = checkpoint["timestamp"]
        print(f"Checkpoint found: {fetched}/{total} emails processed (saved {ts})")
        answer = input("Resume from checkpoint, or start fresh? [resume/fresh]: ").strip().lower()
        if answer in ("resume", "r", ""):
            start_index = fetched
            senders = checkpoint["senders"]
            all_ids = checkpoint["all_ids"]
            print(f"Resuming from email {start_index + 1}...")
        else:
            print("Starting fresh.")

    creds = get_credentials()
    service = build("gmail", "v1", credentials=creds)

    if all_ids is None:
        all_ids = collect_all_ids(service)

    senders = process_messages(service, all_ids, start_index, senders)
    save_output(senders)

    if CHECKPOINT_FILE.exists():
        CHECKPOINT_FILE.unlink()
        print("Checkpoint removed (run complete).")


if __name__ == "__main__":
    main()
