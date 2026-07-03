"""Zoho datacenter helpers — shared by automation and account checker scripts."""

from urllib.parse import urlparse

ZOHO_ACCOUNT_SERVERS = [
    ("US", "https://accounts.zoho.com"),
    ("IN", "https://accounts.zoho.in"),
    ("EU", "https://accounts.zoho.eu"),
    ("AU", "https://accounts.zoho.com.au"),
    ("JP", "https://accounts.zoho.jp"),
    ("CA", "https://accounts.zohocloud.ca"),
    ("UK", "https://accounts.zoho.uk"),
    ("SA", "https://accounts.zoho.sa"),
    ("SG", "https://accounts.zoho.sg"),
    ("INEC", "https://accounts.zohohq.in"),
]

ZOHO_LOCATION_TO_ACCOUNTS = {label.lower(): url for label, url in ZOHO_ACCOUNT_SERVERS}
ZOHO_LOCATION_TO_ACCOUNTS["cn"] = "https://accounts.zoho.com.cn"

ZOHO_DEFAULT_ACCOUNTS_BASE = "https://accounts.zoho.com"
ZOHO_DEFAULT_SIGN_BASE = "https://sign.zoho.com"

FATAL_TOKEN_ERRORS = frozenset({"inactive_client"})


def normalize_accounts_base(value):
    value = (value or "").strip().rstrip("/")
    if not value:
        return None
    if not value.startswith("http"):
        value = f"https://{value}"
    return value


def dc_from_row(row):
    """Read datacenter hint from CSV row (`dc` or `location` column)."""
    for key in ("dc", "location"):
        value = (row.get(key) or "").strip().lower()
        if value:
            return value
    return ""


def location_label_for_accounts_base(accounts_base):
    accounts_base = normalize_accounts_base(accounts_base)
    for label, url in ZOHO_ACCOUNT_SERVERS:
        if url == accounts_base:
            return label
    if accounts_base == "https://accounts.zoho.com.cn":
        return "CN"
    host = urlparse(accounts_base).netloc
    return host.replace("accounts.", "").upper() if host else "?"


def sign_api_base_from_api_domain(api_domain):
    if not api_domain:
        return None
    host = urlparse(api_domain.strip()).netloc
    if not host or "zohoapis" not in host:
        return None
    if host.startswith("www.zohoapis."):
        sign_host = "sign.zoho." + host.split("www.zohoapis.", 1)[1]
    elif host.startswith("zohoapis."):
        sign_host = "sign." + host.split("zohoapis.", 1)[1]
    else:
        sign_host = host.replace("zohoapis", "sign")
    return f"https://{sign_host}"


def sign_api_base_from_accounts(accounts_base):
    accounts_base = normalize_accounts_base(accounts_base)
    if not accounts_base:
        return "https://sign.zoho.com"
    return accounts_base.replace("https://accounts.", "https://sign.", 1)


def account_has_dc_hint(account_data):
    if account_data.get("accounts_domain"):
        return True
    location = (account_data.get("location") or account_data.get("dc") or "").strip().lower()
    return location in ZOHO_LOCATION_TO_ACCOUNTS


def build_accounts_try_order(account_data):
    """
    Token endpoint order:
    - dc/location/accounts_domain set -> only that region
    - otherwise -> US (.com) only
    """
    order = []
    seen = set()

    def add(label, base):
        base = normalize_accounts_base(base)
        if base and base not in seen:
            order.append((label, base))
            seen.add(base)

    custom = account_data.get("accounts_domain")
    if custom:
        add(location_label_for_accounts_base(custom), custom)
        return order

    location = (account_data.get("location") or account_data.get("dc") or "").strip().lower()
    if location in ZOHO_LOCATION_TO_ACCOUNTS:
        add(location.upper(), ZOHO_LOCATION_TO_ACCOUNTS[location])
        return order

    add("US", ZOHO_DEFAULT_ACCOUNTS_BASE)
    return order
