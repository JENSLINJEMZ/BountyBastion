#!/usr/bin/env python3
"""Interactively encode two accounts for n8n's Test Account Vault credential."""
import base64
import getpass
import json

accounts = []
for index in range(2):
    print(f"Test account {index + 1}")
    username = getpass.getpass("Username (hidden): ")
    password = getpass.getpass("Password (hidden): ")
    if not username or not password:
        raise SystemExit("Username and password are required")
    accounts.append({"username": username, "password": password})
value = base64.urlsafe_b64encode(json.dumps(accounts, separators=(",", ":")).encode()).decode().rstrip("=")
print("\nPaste this value into n8n's Test Account Vault custom-header credential:")
print(value)
print("Do not paste it into Telegram, a workflow node, or an agent prompt.")
