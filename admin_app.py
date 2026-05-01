from __future__ import annotations

import hmac
import os
from html import escape
from pathlib import Path

from fastapi import Depends, FastAPI, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from db import DB


APP_NAME = "api2anthropic-admin"
security = HTTPBasic()
app = FastAPI(title=APP_NAME, version="1.0.0")
db = DB(Path(os.getenv("API_MANAGER_DB_PATH", "./data/apimanager.sqlite3")))


def _admin_auth(credentials: HTTPBasicCredentials = Depends(security)) -> str:
    expected_user = os.getenv("ADMIN_BASIC_USERNAME", "admin")
    expected_pass = os.getenv("ADMIN_BASIC_PASSWORD", "")
    ok_user = hmac.compare_digest(credentials.username, expected_user)
    ok_pass = hmac.compare_digest(credentials.password, expected_pass) if expected_pass else False
    if not (ok_user and ok_pass):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid admin credentials",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username


def _html_page(title: str, body: str) -> HTMLResponse:
    return HTMLResponse(
        f"""
        <html>
        <head>
          <meta charset="utf-8" />
          <title>{escape(title)}</title>
          <style>
            body {{
              margin: 0;
              font-family: "IBM Plex Sans", "Noto Sans", sans-serif;
              background: linear-gradient(135deg, #f7f9fc 0%, #eef3f9 100%);
              color: #1f2a37;
            }}
            .wrap {{ max-width: 1200px; margin: 24px auto; padding: 0 16px; }}
            .card {{
              background: #ffffff;
              border: 1px solid #d9e2ef;
              border-radius: 12px;
              padding: 18px;
              margin-bottom: 16px;
              box-shadow: 0 2px 8px rgba(28, 44, 64, 0.06);
            }}
            h1, h2 {{ margin-top: 0; }}
            nav a {{ margin-right: 14px; color: #0d63c7; text-decoration: none; font-weight: 600; }}
            table {{ border-collapse: collapse; width: 100%; font-size: 14px; }}
            th, td {{ border: 1px solid #e2e8f0; padding: 8px; text-align: left; }}
            th {{ background: #f3f7fb; }}
            .row {{ display: flex; gap: 12px; flex-wrap: wrap; }}
            input, button {{
              border: 1px solid #cbd5e1;
              border-radius: 8px;
              padding: 8px 10px;
              font-size: 14px;
            }}
            button {{ background: #1259b2; color: #fff; border-color: #1259b2; cursor: pointer; }}
          </style>
        </head>
        <body>
          <div class="wrap">
            <nav class="card">
              <a href="/admin">Overview</a>
              <a href="/admin/upstream-keys">Upstream Keys</a>
              <a href="/admin/users">Users</a>
              <a href="/admin/ip-usage">IP Usage</a>
            </nav>
            {body}
          </div>
        </body>
        </html>
        """
    )


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"ok": "true", "service": APP_NAME}


@app.get("/", response_class=RedirectResponse)
async def root() -> RedirectResponse:
    return RedirectResponse(url="/admin", status_code=302)


@app.get("/admin", response_class=HTMLResponse)
async def admin_home(_: str = Depends(_admin_auth)) -> HTMLResponse:
    week_users = db.aggregate_user_period("week")
    month_users = db.aggregate_user_period("month")
    week_total = sum(float(row["total_cost_usd"] or 0.0) for row in week_users)
    month_total = sum(float(row["total_cost_usd"] or 0.0) for row in month_users)
    body = f"""
    <div class="card">
      <h1>API Manager Overview</h1>
      <p>Weekly cost: <b>${week_total:.6f}</b> | Monthly cost: <b>${month_total:.6f}</b></p>
      <p>Weekly active users: <b>{len(week_users)}</b> | Monthly active users: <b>{len(month_users)}</b></p>
    </div>
    """
    return _html_page("API Manager", body)


@app.get("/admin/upstream-keys", response_class=HTMLResponse)
async def upstream_keys(_: str = Depends(_admin_auth)) -> HTMLResponse:
    rows = db.list_upstream_keys()
    prices = db.list_model_prices()
    key_rows = "".join(
        f"<tr><td>{r['id']}</td><td>{escape(r['provider_name'])}</td><td>{escape((r['api_key'][:6] + '...' + r['api_key'][-4:]) if r['api_key'] else '')}</td>"
        f"<td>{escape(r['label'] or '')}</td><td>{r['disabled']}</td><td>{r['total_input_tokens'] + r['total_output_tokens']}</td>"
        f"<td>{float(r['total_cost_usd']):.6f}</td><td>{escape(r['last_used_at'] or '')}</td></tr>"
        for r in rows
    )
    price_rows = "".join(
        f"<tr><td>{escape(r['model'])}</td><td>{float(r['input_usd_per_1m']):.6f}</td><td>{float(r['output_usd_per_1m']):.6f}</td><td>{escape(r['updated_at'])}</td></tr>"
        for r in prices
    )
    body = f"""
    <div class="card">
      <h2>Add Upstream Key</h2>
      <form method="post" action="/admin/upstream-keys/add" class="row">
        <input name="provider" placeholder="provider name" required />
        <input name="api_key" placeholder="upstream api key" required />
        <input name="label" placeholder="label" />
        <button type="submit">Add</button>
      </form>
    </div>
    <div class="card">
      <h2>Disable Upstream Key</h2>
      <form method="post" action="/admin/upstream-keys/disable" class="row">
        <input name="key_id" placeholder="key id" required />
        <button type="submit">Disable</button>
      </form>
    </div>
    <div class="card">
      <h2>Set Model Pricing</h2>
      <form method="post" action="/admin/pricing/set" class="row">
        <input name="model" placeholder="model" required />
        <input name="input_usd_per_1m" placeholder="input usd/1m" required />
        <input name="output_usd_per_1m" placeholder="output usd/1m" required />
        <button type="submit">Set</button>
      </form>
    </div>
    <div class="card">
      <h2>Upstream Keys</h2>
      <table>
        <tr><th>ID</th><th>Provider</th><th>Key</th><th>Label</th><th>Disabled</th><th>Total Tokens</th><th>Total USD</th><th>Last Used</th></tr>
        {key_rows}
      </table>
    </div>
    <div class="card">
      <h2>Model Pricing</h2>
      <table>
        <tr><th>Model</th><th>Input USD / 1M</th><th>Output USD / 1M</th><th>Updated</th></tr>
        {price_rows}
      </table>
    </div>
    """
    return _html_page("Upstream Keys", body)


@app.post("/admin/upstream-keys/add")
async def upstream_keys_add(
    provider: str = Form(...),
    api_key: str = Form(...),
    label: str = Form(""),
    _: str = Depends(_admin_auth),
) -> RedirectResponse:
    db.add_upstream_key(provider.strip(), api_key.strip(), label.strip())
    return RedirectResponse("/admin/upstream-keys", status_code=303)


@app.post("/admin/upstream-keys/disable")
async def upstream_keys_disable(
    key_id: str = Form(...),
    _: str = Depends(_admin_auth),
) -> RedirectResponse:
    db.set_upstream_key_disabled(int(key_id), True)
    return RedirectResponse("/admin/upstream-keys", status_code=303)


@app.post("/admin/pricing/set")
async def pricing_set(
    model: str = Form(...),
    input_usd_per_1m: str = Form(...),
    output_usd_per_1m: str = Form(...),
    _: str = Depends(_admin_auth),
) -> RedirectResponse:
    db.set_model_price(model.strip(), float(input_usd_per_1m), float(output_usd_per_1m))
    return RedirectResponse("/admin/upstream-keys", status_code=303)


@app.get("/admin/users", response_class=HTMLResponse)
async def users(_: str = Depends(_admin_auth)) -> HTMLResponse:
    week_rows = db.aggregate_user_period("week")
    month_rows = db.aggregate_user_period("month")
    users_rows = db.list_users()
    user_table = "".join(
        f"<tr><td>{r['id']}</td><td>{escape(r['name'])}</td><td>{r['disabled']}</td><td>{escape(r['created_at'])}</td></tr>"
        for r in users_rows
    )
    week_table = "".join(
        f"<tr><td>{escape(r['user_name'])}</td><td>{int(r['total_tokens'] or 0)}</td><td>{float(r['total_cost_usd'] or 0.0):.6f}</td><td>{int(r['request_count'] or 0)}</td></tr>"
        for r in week_rows
    )
    month_table = "".join(
        f"<tr><td>{escape(r['user_name'])}</td><td>{int(r['total_tokens'] or 0)}</td><td>{float(r['total_cost_usd'] or 0.0):.6f}</td><td>{int(r['request_count'] or 0)}</td></tr>"
        for r in month_rows
    )
    body = f"""
    <div class="card">
      <h2>Create User</h2>
      <form method="post" action="/admin/users/create" class="row">
        <input name="name" placeholder="user name" required />
        <button type="submit">Create</button>
      </form>
    </div>
    <div class="card">
      <h2>Create User API Key</h2>
      <form method="post" action="/admin/users/create-key" class="row">
        <input name="user_name" placeholder="user name" required />
        <input name="label" placeholder="label" />
        <button type="submit">Create Key</button>
      </form>
    </div>
    <div class="card">
      <h2>Disable User API Key by Prefix</h2>
      <form method="post" action="/admin/users/disable-key" class="row">
        <input name="key_prefix" placeholder="key prefix" required />
        <button type="submit">Disable</button>
      </form>
    </div>
    <div class="card">
      <h2>Users</h2>
      <table>
        <tr><th>ID</th><th>Name</th><th>Disabled</th><th>Created At</th></tr>
        {user_table}
      </table>
    </div>
    <div class="card">
      <h2>User Weekly Usage</h2>
      <table>
        <tr><th>User</th><th>Total Tokens</th><th>Total USD</th><th>Request Count</th></tr>
        {week_table}
      </table>
    </div>
    <div class="card">
      <h2>User Monthly Usage</h2>
      <table>
        <tr><th>User</th><th>Total Tokens</th><th>Total USD</th><th>Request Count</th></tr>
        {month_table}
      </table>
    </div>
    """
    return _html_page("Users", body)


@app.post("/admin/users/create")
async def users_create(name: str = Form(...), _: str = Depends(_admin_auth)) -> RedirectResponse:
    db.create_user(name.strip())
    return RedirectResponse("/admin/users", status_code=303)


@app.post("/admin/users/create-key", response_class=HTMLResponse)
async def users_create_key(
    user_name: str = Form(...),
    label: str = Form(""),
    _: str = Depends(_admin_auth),
) -> HTMLResponse:
    raw_key, row = db.create_proxy_key(user_name.strip(), label.strip())
    body = f"""
    <div class="card">
      <h2>Created Key</h2>
      <p>User: <b>{escape(row['user_name'])}</b></p>
      <p>Key Prefix: <b>{escape(row['key_prefix'])}</b></p>
      <p>Raw Key (show once): <code>{escape(raw_key)}</code></p>
      <p><a href="/admin/users">Back to users</a></p>
    </div>
    """
    return _html_page("Created Key", body)


@app.post("/admin/users/disable-key")
async def users_disable_key(key_prefix: str = Form(...), _: str = Depends(_admin_auth)) -> RedirectResponse:
    db.disable_proxy_key_by_prefix(key_prefix.strip())
    return RedirectResponse("/admin/users", status_code=303)


@app.get("/admin/ip-usage", response_class=HTMLResponse)
async def ip_usage(_: str = Depends(_admin_auth)) -> HTMLResponse:
    week = db.aggregate_ip_period("week")
    month = db.aggregate_ip_period("month")
    key_map = db.recent_ip_key_map(limit=5000)
    banned = db.list_banned_ips()
    week_rows = "".join(
        f"<tr><td>{escape(r['ip'])}</td><td>{int(r['request_count'] or 0)}</td><td>{int(r['total_tokens'] or 0)}</td><td>{float(r['total_cost_usd'] or 0.0):.6f}</td></tr>"
        for r in week
    )
    month_rows = "".join(
        f"<tr><td>{escape(r['ip'])}</td><td>{int(r['request_count'] or 0)}</td><td>{int(r['total_tokens'] or 0)}</td><td>{float(r['total_cost_usd'] or 0.0):.6f}</td></tr>"
        for r in month
    )
    map_rows = "".join(
        f"<tr><td>{escape(r['ip'])}</td><td>{escape(r['user_name'])}</td><td>{escape(r['proxy_key_prefix'])}</td><td>{int(r['request_count'] or 0)}</td><td>{float(r['total_cost_usd'] or 0.0):.6f}</td></tr>"
        for r in key_map
    )
    banned_rows = "".join(
        f"<tr><td>{escape(r['ip'])}</td><td>{escape(r['reason'])}</td><td>{escape(r['created_at'])}</td></tr>"
        for r in banned
    )
    body = f"""
    <div class="card">
      <h2>Ban IP</h2>
      <form method="post" action="/admin/ip-usage/ban" class="row">
        <input name="ip" placeholder="ip" required />
        <input name="reason" placeholder="reason" />
        <button type="submit">Ban</button>
      </form>
    </div>
    <div class="card">
      <h2>Unban IP</h2>
      <form method="post" action="/admin/ip-usage/unban" class="row">
        <input name="ip" placeholder="ip" required />
        <button type="submit">Unban</button>
      </form>
    </div>
    <div class="card">
      <h2>Weekly IP Usage</h2>
      <table>
        <tr><th>IP</th><th>Requests</th><th>Total Tokens</th><th>Total USD</th></tr>
        {week_rows}
      </table>
    </div>
    <div class="card">
      <h2>Monthly IP Usage</h2>
      <table>
        <tr><th>IP</th><th>Requests</th><th>Total Tokens</th><th>Total USD</th></tr>
        {month_rows}
      </table>
    </div>
    <div class="card">
      <h2>IP -> API Key Mapping (Recent)</h2>
      <table>
        <tr><th>IP</th><th>User</th><th>Key Prefix</th><th>Requests</th><th>Total USD</th></tr>
        {map_rows}
      </table>
    </div>
    <div class="card">
      <h2>Banned IPs</h2>
      <table>
        <tr><th>IP</th><th>Reason</th><th>Created At</th></tr>
        {banned_rows}
      </table>
    </div>
    """
    return _html_page("IP Usage", body)


@app.post("/admin/ip-usage/ban")
async def ip_ban(ip: str = Form(...), reason: str = Form(""), _: str = Depends(_admin_auth)) -> RedirectResponse:
    db.ban_ip(ip.strip(), reason.strip())
    return RedirectResponse("/admin/ip-usage", status_code=303)


@app.post("/admin/ip-usage/unban")
async def ip_unban(ip: str = Form(...), _: str = Depends(_admin_auth)) -> RedirectResponse:
    db.unban_ip(ip.strip())
    return RedirectResponse("/admin/ip-usage", status_code=303)

