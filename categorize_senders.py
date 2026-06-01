#!/usr/bin/env python3
"""Categorize email senders as JUNK, KEEP, or UNSURE using Claude API."""

import json
import pathlib
from collections import Counter

import os

import anthropic
from dotenv import load_dotenv

load_dotenv(pathlib.Path.home() / ".env")

SENDERS_FILE = pathlib.Path.home() / "email-agent" / "senders.json"
CHECKPOINT_FILE = pathlib.Path.home() / "email-agent" / "categories_checkpoint.json"
OUTPUT_FILE = pathlib.Path.home() / "email-agent" / "categories.json"

BATCH_SIZE = 50
MODEL = "claude-opus-4-8"

SYSTEM_PROMPT = """You are an email categorization assistant. For each sender provided, \
classify them into exactly one of three categories:

JUNK — bulk mail, newsletters, promotions, deals, marketing, subscription content, \
automated campaigns, anything you'd unsubscribe from
KEEP — personal emails, transactional emails, orders, receipts, shipping updates, \
account alerts, security notices, billing statements, anything potentially important
UNSURE — anything genuinely ambiguous that requires human review

Respond with ONLY a JSON array. Each element must have exactly these fields:
  {"email": "...", "category": "JUNK" | "KEEP" | "UNSURE"}

Return one entry per sender, in the same order as provided. No other text."""


def load_checkpoint():
    if not CHECKPOINT_FILE.exists():
        return {}
    try:
        return json.loads(CHECKPOINT_FILE.read_text())
    except (json.JSONDecodeError, IOError):
        return {}


def save_checkpoint(results):
    CHECKPOINT_FILE.write_text(json.dumps(results, indent=2))


def save_output(senders, results):
    order = {"KEEP": 0, "UNSURE": 1, "JUNK": 2}
    output = sorted(
        [
            {
                "email": s["email"],
                "count": s["count"],
                "sample_subjects": s["sample_subjects"],
                "category": results.get(s["email"], "UNSURE"),
            }
            for s in senders
        ],
        key=lambda x: (order.get(x["category"], 1), -x["count"]),
    )
    OUTPUT_FILE.write_text(json.dumps(output, indent=2))
    counts = Counter(entry["category"] for entry in output)
    print(f"\nSaved {len(output)} senders to {OUTPUT_FILE}")
    print(f"  KEEP: {counts['KEEP']}  JUNK: {counts['JUNK']}  UNSURE: {counts['UNSURE']}")


def format_batch(batch):
    lines = []
    for i, s in enumerate(batch, 1):
        subjects = ", ".join(f'"{sub}"' for sub in s.get("sample_subjects", []))
        lines.append(
            f"{i}. Email: {s['email']}\n"
            f"   Count: {s['count']}\n"
            f"   Subjects: {subjects or '(none)'}"
        )
    return "\n\n".join(lines)


def parse_response(raw):
    """Strip markdown fences if present and parse JSON."""
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw[raw.index("\n") + 1:]
        if "```" in raw:
            raw = raw[: raw.rindex("```")]
    return json.loads(raw.strip())


def categorize_batch(client, batch):
    print("  → calling API...", end=" ", flush=True)
    response = client.messages.create(
        model=MODEL,
        max_tokens=4096,
        system=[
            {
                "type": "text",
                "text": SYSTEM_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }
        ],
        messages=[{"role": "user", "content": format_batch(batch)}],
    )
    print("API responded.", end=" ", flush=True)
    parsed = parse_response(response.content[0].text)
    return {item["email"]: item["category"] for item in parsed}


def print_summary(results, total):
    counts = Counter(results.values())
    done = len(results)
    filled = int(30 * done / total) if total else 0
    bar = "#" * filled + "-" * (30 - filled)
    print(
        f"  [{bar}] {done}/{total} ({done / total * 100:.0f}%) — "
        f"KEEP: {counts.get('KEEP', 0)}  "
        f"JUNK: {counts.get('JUNK', 0)}  "
        f"UNSURE: {counts.get('UNSURE', 0)}"
    )


def main():
    key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not key:
        print("ERROR: ANTHROPIC_API_KEY not found in environment or ~/.env")
        return
    print(f"API key loaded: {key[:8]}...{key[-4:]} ({len(key)} chars)")

    senders = json.loads(SENDERS_FILE.read_text())
    total = len(senders)
    print(f"Loaded {total} senders from {SENDERS_FILE}")

    results = load_checkpoint()
    if results:
        done = len(results)
        print(f"Checkpoint found: {done}/{total} already categorized.")
        answer = input("Resume from checkpoint, or start fresh? [resume/fresh]: ").strip().lower()
        if answer in ("resume", "r", ""):
            print(f"Resuming from {done} categorized senders...")
        else:
            results = {}
            print("Starting fresh.")

    client = anthropic.Anthropic(timeout=30.0, max_retries=1)
    remaining = [s for s in senders if s["email"] not in results]
    total_batches = (len(remaining) + BATCH_SIZE - 1) // BATCH_SIZE

    try:
        for batch_num, i in enumerate(range(0, len(remaining), BATCH_SIZE), 1):
            batch = remaining[i : i + BATCH_SIZE]
            print(f"\nBatch {batch_num}/{total_batches} ({len(batch)} senders)...", end=" ", flush=True)

            try:
                batch_results = categorize_batch(client, batch)
            except anthropic.APITimeoutError:
                print("TIMEOUT — marking batch UNSURE.")
                batch_results = {s["email"]: "UNSURE" for s in batch}
            except anthropic.APIError as e:
                print(f"API error ({e.status_code}: {e.message}) — marking batch UNSURE.")
                batch_results = {s["email"]: "UNSURE" for s in batch}
            except (json.JSONDecodeError, KeyError, IndexError) as e:
                print(f"parse error ({e}) — marking batch UNSURE.")
                batch_results = {s["email"]: "UNSURE" for s in batch}

            results.update(batch_results)
            save_checkpoint(results)
            print("done.")
            print_summary(results, total)

    except KeyboardInterrupt:
        print(f"\nInterrupted. Progress saved ({len(results)}/{total} categorized).")

    save_output(senders, results)

    if CHECKPOINT_FILE.exists() and len(results) == total:
        CHECKPOINT_FILE.unlink()
        print("Checkpoint removed (run complete).")


if __name__ == "__main__":
    main()
