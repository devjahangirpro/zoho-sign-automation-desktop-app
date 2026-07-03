"""
Read all_account.csv, test each row, save two files:
  - active_accounts.csv  (token OK)
  - dead_accounts.csv    (inactive_client or other failure)

Usage:
  python split_accounts.py
  python split_accounts.py all_account.csv
  python split_accounts.py all_account.csv --delay 0.5
"""

import argparse
import csv
import os
import sys
import time

from check_accounts import check_account
from zoho_dc import dc_from_row

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

DEFAULT_INPUT = "all_account.csv"
ACTIVE_OUTPUT = "active_accounts.csv"
DEAD_OUTPUT = "dead_accounts.csv"


def load_rows(path):
    with open(path, encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames:
            raise ValueError("CSV has no header row")
        required = {"account_name", "client_id", "client_secret", "refresh_token"}
        headers = {h.strip() for h in reader.fieldnames if h}
        if not required.issubset(headers):
            raise ValueError(f"CSV must contain: {', '.join(sorted(required))}")
        fieldnames = list(reader.fieldnames)
        rows = []
        for row in reader:
            if not row.get("account_name", "").strip():
                continue
            rows.append(row)
        return fieldnames, rows


def row_to_acc(row):
    acc = {
        "name": row["account_name"].strip(),
        "client_id": row["client_id"].strip(),
        "client_secret": row["client_secret"].strip(),
        "refresh_token": row["refresh_token"].strip(),
    }
    dc = dc_from_row(row)
    if dc:
        acc["dc"] = dc
        acc["location"] = dc
    if row.get("accounts_domain", "").strip():
        acc["accounts_domain"] = row["accounts_domain"].strip()
    return acc


def write_csv(path, fieldnames, rows):
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(
        description="Split Zoho accounts CSV into active and dead files."
    )
    parser.add_argument(
        "input",
        nargs="?",
        default=DEFAULT_INPUT,
        help=f"Input CSV (default: {DEFAULT_INPUT})",
    )
    parser.add_argument("--delay", type=float, default=0.3, help="Seconds between checks")
    parser.add_argument("--active-out", default=ACTIVE_OUTPUT, help="Output for OK accounts")
    parser.add_argument("--dead-out", default=DEAD_OUTPUT, help="Output for failed accounts")
    args = parser.parse_args()

    if not os.path.isfile(args.input):
        print(f"Error: file not found: {args.input}")
        sys.exit(1)

    fieldnames, rows = load_rows(args.input)
    active_rows = []
    dead_rows = []

    print(f"Checking {len(rows)} account(s) from {args.input}\n")

    for i, row in enumerate(rows, 1):
        name = row["account_name"].strip()
        result = check_account(row_to_acc(row))
        is_active = result["status"] == "OK"

        if is_active:
            active_rows.append(row)
            print(f"[{i}/{len(rows)}] + ACTIVE  {name}  ({result['region']})")
        else:
            dead_rows.append(row)
            err = result.get("error") or result.get("status", "FAIL")
            print(f"[{i}/{len(rows)}] X DEAD    {name}  ({err})")

        if args.delay and i < len(rows):
            time.sleep(args.delay)

    write_csv(args.active_out, fieldnames, active_rows)
    write_csv(args.dead_out, fieldnames, dead_rows)

    print("\n--- Done ---")
    print(f"Active: {len(active_rows)} -> {args.active_out}")
    print(f"Dead:   {len(dead_rows)} -> {args.dead_out}")


if __name__ == "__main__":
    main()
