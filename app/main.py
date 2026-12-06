"""MTG Exchange: share and search Magic collections with friends."""
import logging
import re
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlencode

from fastapi import Depends, FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from . import auth, config, db, exchange, manabox, scryfall, search, wants

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

BASE = Path(__file__).parent


@asynccontextmanager
async def lifespan(_app):
    db.init()
    if config.SCRYFALL_SYNC_ENABLED:
        scryfall.start_scheduler()
    yield


app = FastAPI(title="MTG Exchange", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.add_middleware(
    SessionMiddleware,
    secret_key=config.SECRET_KEY,
    session_cookie="mtgx_session",
    max_age=60 * 60 * 24 * 30,
    same_site="lax",
    https_only=config.COOKIE_SECURE,
)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
templates = Jinja2Templates(directory=BASE / "templates")

USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{2,32}$")
MAX_UPLOAD_BYTES = 30 * 1024 * 1024
WANT_STATUSES = {"open": "Open", "accepted": "Accepted", "declined": "Declined", "done": "Done"}
CONDITION_LABELS = {
    "mint": "M", "near_mint": "NM", "excellent": "EX", "good": "GD",
    "light_played": "LP", "played": "PL", "poor": "PO",
}


def money(value):
    if value is None:
        return "–"
    return f"{config.CURRENCY_SYMBOL}{value:,.2f}"


def asset(name: str) -> str:
    """Static URL that changes with the file, so browsers never mix new pages with old styles."""
    return f"/static/{name}?v={int((BASE / 'static' / name).stat().st_mtime)}"


templates.env.globals["asset"] = asset
templates.env.filters["money"] = money
templates.env.filters["cond"] = lambda v: CONDITION_LABELS.get(v or "", (v or "").replace("_", " "))
templates.env.globals["currency"] = config.PRICE_CURRENCY
templates.env.globals["want_statuses"] = WANT_STATUSES


# --- helpers ---------------------------------------------------------------


class LoginRequired(Exception):
    pass


@app.exception_handler(LoginRequired)
def _login_required(request: Request, exc: LoginRequired):
    with db.session() as conn:
        has_users = conn.execute("SELECT 1 FROM users LIMIT 1").fetchone()
    target = "/login" if has_users else "/setup"
    if request.headers.get("HX-Request"):
        return Response(status_code=204, headers={"HX-Redirect": target})
    return RedirectResponse(target, status_code=303)


def get_conn():
    conn = db.connect()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def current_user(request: Request, conn=Depends(get_conn)):
    uid = request.session.get("uid")
    user = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone() if uid else None
    if not user:
        request.session.clear()
        raise LoginRequired()
    request.state.user = user
    request.state.inbox = conn.execute(
        "SELECT COUNT(*) FROM want_lists WHERE to_user_id = ? AND seen_by_recipient = 0", (user["id"],)
    ).fetchone()[0]
    request.state.exchange_new = exchange.unseen_count(conn, user["id"])
    return user


def admin_user(user=Depends(current_user)):
    if not user["is_admin"]:
        raise LoginRequired()
    return user


def flash(request: Request, message: str, kind: str = "ok"):
    request.session.setdefault("flash", []).append([kind, message])


def render(request: Request, name: str, **ctx):
    ctx.setdefault("user", getattr(request.state, "user", None))
    ctx.setdefault("inbox", getattr(request.state, "inbox", 0))
    ctx.setdefault("exchange_new", getattr(request.state, "exchange_new", 0))
    ctx["flashes"] = request.session.pop("flash", [])
    return templates.TemplateResponse(request, name, ctx)


def redirect(url: str):
    return RedirectResponse(url, status_code=303)


def client_id(request: Request) -> str:
    # Uvicorn already resolves X-Forwarded-For, but only from trusted proxies (FORWARDED_ALLOW_IPS).
    # Reading the header here would let any client pick its own address and dodge the login throttle.
    return request.client.host if request.client else "unknown"


def friends(conn):
    price = search.price_expr(config.PRICE_CURRENCY)
    return conn.execute(
        f"""SELECT u.id, u.username, u.is_admin, u.collection_updated_at,
                   COUNT(ci.id) AS entries, COALESCE(SUM(ci.quantity), 0) AS cards,
                   SUM({price} * ci.quantity) AS value
            FROM users u
            LEFT JOIN collection_items ci ON ci.user_id = u.id
            LEFT JOIN cards c ON c.id = ci.scryfall_id
            GROUP BY u.id ORDER BY u.username COLLATE NOCASE"""
    ).fetchall()


# --- setup and login -------------------------------------------------------


@app.get("/setup", response_class=HTMLResponse)
def setup_form(request: Request, conn=Depends(get_conn)):
    if conn.execute("SELECT 1 FROM users LIMIT 1").fetchone():
        return redirect("/login")
    return render(request, "setup.html")


@app.post("/setup")
def setup(request: Request, username: str = Form(...), password: str = Form(...), conn=Depends(get_conn)):
    if conn.execute("SELECT 1 FROM users LIMIT 1").fetchone():
        return redirect("/login")
    error = validate_new_user(conn, username, password)
    if error:
        return render(request, "setup.html", error=error, username=username)
    cur = conn.execute(
        "INSERT INTO users(username, password_hash, is_admin) VALUES (?, ?, 1)",
        (username.strip(), auth.hash_password(password)),
    )
    request.session["uid"] = cur.lastrowid
    flash(request, "Admin account created. Upload your ManaBox CSV, then add your friends under Admin.")
    return redirect("/upload")


@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request, conn=Depends(get_conn)):
    if not conn.execute("SELECT 1 FROM users LIMIT 1").fetchone():
        return redirect("/setup")
    return render(request, "login.html")


@app.post("/login")
def login(request: Request, username: str = Form(...), password: str = Form(...), conn=Depends(get_conn)):
    client = client_id(request)
    if auth.login_blocked(client):
        return render(request, "login.html", error="Too many failed attempts. Try again in 15 minutes.")
    user = conn.execute("SELECT * FROM users WHERE username = ?", (username.strip(),)).fetchone()
    if not user or not auth.verify_password(password, user["password_hash"]):
        auth.record_failure(client)
        return render(request, "login.html", error="Wrong username or password.", username=username)
    auth.clear_failures(client)
    request.session.clear()
    request.session["uid"] = user["id"]
    return redirect("/")


@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return redirect("/login")


def validate_new_user(conn, username: str, password: str):
    if not USERNAME_RE.match(username.strip()):
        return "Usernames are 2–32 letters, digits, dots, dashes or underscores."
    if len(password) < auth.MIN_PASSWORD_LENGTH:
        return f"Passwords need at least {auth.MIN_PASSWORD_LENGTH} characters."
    if conn.execute("SELECT 1 FROM users WHERE username = ?", (username.strip(),)).fetchone():
        return "That username is taken."
    return None


# --- search ----------------------------------------------------------------


def search_context(conn, user, q: str, scope: str, sort: str, page: int, view: str):
    extra = None
    # An explicit owner: in the query wins over the default "friends only" scope.
    if scope == "friends" and "owner:" not in q.lower():
        extra = search.Clause("ci.user_id != ?", [user["id"]])
    elif scope == "mine":
        extra = search.Clause("ci.user_id = ?", [user["id"]])
    ctx = {"q": q, "scope": scope, "sort": sort, "page": page, "view": view, "error": None,
           "rows": [], "marked": {}, "total": 0, "total_cards": 0, "per_page": 60}
    if not q.strip() and scope in ("all", "friends"):
        return ctx
    try:
        rows, total, total_cards = search.run(conn, q, me=user["username"], sort=sort, page=page, extra=extra)
    except search.SearchError as exc:
        ctx["error"] = str(exc)
        return ctx
    except Exception as exc:  # malformed SQL from an odd query should not 500
        logging.getLogger("search").warning("Query failed: %r: %s", q, exc)
        ctx["error"] = "Couldn't run that search."
        return ctx
    params = {"q": q, "scope": scope, "sort": sort, "view": view}
    ctx.update(rows=rows, marked=exchange.marked_for(conn, user["id"], rows), total=total, total_cards=total_cards,
               prev_url="/?" + urlencode({**params, "page": page - 1}) if page > 1 else None,
               next_url="/?" + urlencode({**params, "page": page + 1}) if page * 60 < total else None)
    return ctx


@app.get("/", response_class=HTMLResponse)
def home(request: Request, q: str = "", scope: str = "friends", sort: str = "name", page: int = 1,
         view: str = "grid", user=Depends(current_user), conn=Depends(get_conn)):
    ctx = search_context(conn, user, q, scope, sort, max(page, 1), view)
    if request.headers.get("HX-Request") and request.headers.get("HX-Target") == "results":
        return render(request, "_results.html", **ctx)
    with_sync = db.get_meta(conn, "last_sync_at")
    return render(request, "home.html", friends=friends(conn), synced=with_sync, **ctx)


@app.get("/u/{username}")
def user_collection(username: str, user=Depends(current_user)):
    return redirect("/?" + urlencode({"q": f"owner:{username}", "sort": "name"}))


@app.get("/help", response_class=HTMLResponse)
def help_page(request: Request, user=Depends(current_user)):
    return render(request, "help.html")


# --- upload ----------------------------------------------------------------


@app.get("/upload", response_class=HTMLResponse)
def upload_form(request: Request, user=Depends(current_user), conn=Depends(get_conn)):
    count = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(quantity), 0) FROM collection_items WHERE user_id = ?", (user["id"],)
    ).fetchone()
    return render(request, "upload.html", entries=count[0], cards=count[1])


@app.post("/upload")
async def upload(request: Request, file: UploadFile = File(...), mode: str = Form(""),
                 user=Depends(current_user), conn=Depends(get_conn)):
    if mode not in ("add", "replace"):
        flash(request, "Choose whether to add to your collection or replace it.", "error")
        return redirect("/upload")
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        flash(request, "That file is too big (limit 30 MB).", "error")
        return redirect("/upload")
    try:
        parsed = manabox.parse(data)
    except manabox.CsvError as exc:
        flash(request, str(exc), "error")
        return redirect("/upload")
    if mode == "add":
        manabox.add_to_collection(conn, user["id"], parsed)
    else:
        manabox.replace_collection(conn, user["id"], parsed)
    conn.commit()
    missing = conn.execute(
        """SELECT COUNT(*) FROM collection_items ci LEFT JOIN cards c ON c.id = ci.scryfall_id
           WHERE ci.user_id = ? AND c.id IS NULL""", (user["id"],)
    ).fetchone()[0]
    if missing and config.SCRYFALL_SYNC_ENABLED:
        scryfall.run_in_background(scryfall.fetch_missing)
    msg = f"Collection replaced: {len(parsed.items):,} entries, {parsed.total_cards:,} cards."
    if mode == "add":
        total = conn.execute("SELECT SUM(quantity) FROM collection_items WHERE user_id = ?",
                             (user["id"],)).fetchone()[0]
        msg = f"Added {parsed.total_cards:,} cards. Your collection now has {total:,}."
    if parsed.skipped:
        msg += f" Skipped {len(parsed.skipped)} unreadable line(s): " + "; ".join(parsed.skipped[:5])
    flash(request, msg)
    return redirect("/?" + urlencode({"q": "owner:me"}))


# --- exchange (cards marked from search) -----------------------------------


@app.post("/marks/{item_id}", response_class=HTMLResponse)
def mark_card(request: Request, item_id: int, quantity: int = Form(1), user=Depends(current_user),
              conn=Depends(get_conn)):
    result = exchange.set_mark(conn, user["id"], item_id, quantity)
    if not request.headers.get("HX-Request"):
        return redirect(request.headers.get("referer") or "/exchange")
    if not result:
        return HTMLResponse("")
    item, qty = result
    return render(request, "_mark.html", r=item, mark_qty=qty)


@app.get("/exchange", response_class=HTMLResponse)
def exchange_page(request: Request, user=Depends(current_user), conn=Depends(get_conn)):
    from_me, i_want = exchange.overview(conn, user["id"])
    conn.execute("UPDATE marks SET seen_by_owner = 1 WHERE owner_id = ? AND seen_by_owner = 0", (user["id"],))
    request.state.exchange_new = 0
    return render(request, "exchange.html", from_me=from_me, i_want=i_want)


@app.post("/exchange/{mark_id}/remove")
def exchange_remove(request: Request, mark_id: int, user=Depends(current_user), conn=Depends(get_conn)):
    conn.execute("DELETE FROM marks WHERE id = ? AND (wanter_id = ? OR owner_id = ?)",
                 (mark_id, user["id"], user["id"]))
    return redirect("/exchange")


@app.post("/exchange/clear/{other_id}")
def exchange_clear(request: Request, other_id: int, side: str = Form(...), user=Depends(current_user),
                   conn=Depends(get_conn)):
    if side == "from_me":
        conn.execute("DELETE FROM marks WHERE owner_id = ? AND wanter_id = ?", (user["id"], other_id))
    else:
        conn.execute("DELETE FROM marks WHERE wanter_id = ? AND owner_id = ?", (user["id"], other_id))
    flash(request, "Cleared.")
    return redirect("/exchange")


# --- want lists (pasted card lists) ----------------------------------------


def load_want(conn, want_id: int, user):
    want = conn.execute(
        """SELECT w.*, f.username AS from_name, t.username AS to_name
           FROM want_lists w JOIN users f ON f.id = w.from_user_id JOIN users t ON t.id = w.to_user_id
           WHERE w.id = ?""", (want_id,)
    ).fetchone()
    if not want or user["id"] not in (want["from_user_id"], want["to_user_id"]):
        return None
    return want


@app.get("/wants", response_class=HTMLResponse)
def want_lists(request: Request, user=Depends(current_user), conn=Depends(get_conn)):
    query = """SELECT w.*, f.username AS from_name, t.username AS to_name,
                      (SELECT COUNT(*) FROM want_list_items i WHERE i.want_list_id = w.id) AS item_count,
                      (SELECT COALESCE(SUM(quantity), 0) FROM want_list_items i WHERE i.want_list_id = w.id) AS card_count
               FROM want_lists w JOIN users f ON f.id = w.from_user_id JOIN users t ON t.id = w.to_user_id
               WHERE {} ORDER BY w.updated_at DESC"""
    received = conn.execute(query.format("w.to_user_id = ?"), (user["id"],)).fetchall()
    sent = conn.execute(query.format("w.from_user_id = ?"), (user["id"],)).fetchall()
    return render(request, "wants.html", received=received, sent=sent)


@app.get("/wants/new", response_class=HTMLResponse)
def want_new(request: Request, to: str = "", cards: str = "", user=Depends(current_user), conn=Depends(get_conn)):
    others = conn.execute(
        "SELECT id, username FROM users WHERE id != ? ORDER BY username COLLATE NOCASE", (user["id"],)
    ).fetchall()
    return render(request, "want_new.html", others=others, to=to, cards=cards)


@app.post("/wants/preview", response_class=HTMLResponse)
def want_preview(request: Request, to_user: str = Form(""), cards: str = Form(""),
                 user=Depends(current_user), conn=Depends(get_conn)):
    items, bad = wants.parse_list(cards)
    target = conn.execute("SELECT * FROM users WHERE id = ?", (to_user,)).fetchone() if to_user else None
    matched = wants.match_items(conn, target["id"], items) if target else [dict(i, rows=[], have=0) for i in items]
    return render(request, "_want_preview.html", items=matched, bad=bad, target=target)


@app.post("/wants")
def want_create(request: Request, to_user: int = Form(...), title: str = Form(""), note: str = Form(""),
                cards: str = Form(...), user=Depends(current_user), conn=Depends(get_conn)):
    target = conn.execute("SELECT * FROM users WHERE id = ?", (to_user,)).fetchone()
    items, bad = wants.parse_list(cards)
    if not target or target["id"] == user["id"]:
        flash(request, "Pick a friend to send the list to.", "error")
        return redirect("/wants/new?" + urlencode({"cards": cards}))
    if not items:
        flash(request, "The list has no cards I could read.", "error")
        return redirect("/wants/new?" + urlencode({"to": to_user, "cards": cards}))
    cur = conn.execute(
        "INSERT INTO want_lists(from_user_id, to_user_id, title, note) VALUES (?, ?, ?, ?)",
        (user["id"], target["id"], title.strip() or f"Wants from {user['username']}", note.strip() or None),
    )
    conn.executemany(
        "INSERT INTO want_list_items(want_list_id, card_name, quantity, set_code) VALUES (?, ?, ?, ?)",
        [(cur.lastrowid, i["card_name"], i["quantity"], i["set_code"]) for i in items],
    )
    flash(request, f"Want list sent to {target['username']}."
          + (f" Ignored {len(bad)} unreadable line(s)." if bad else ""))
    return redirect(f"/wants/{cur.lastrowid}")


@app.get("/wants/{want_id}", response_class=HTMLResponse)
def want_detail(request: Request, want_id: int, user=Depends(current_user), conn=Depends(get_conn)):
    want = load_want(conn, want_id, user)
    if not want:
        flash(request, "That want list doesn't exist.", "error")
        return redirect("/wants")
    if user["id"] == want["to_user_id"] and not want["seen_by_recipient"]:
        conn.execute("UPDATE want_lists SET seen_by_recipient = 1 WHERE id = ?", (want_id,))
        request.state.inbox = max(0, request.state.inbox - 1)
    items = [dict(r) for r in conn.execute(
        "SELECT * FROM want_list_items WHERE want_list_id = ? ORDER BY card_name COLLATE NOCASE", (want_id,)
    )]
    matched = wants.match_items(conn, want["to_user_id"], items)
    for m in matched:
        if not m["image"]:
            m["image"] = wants.card_image(conn, m["card_name"])
        m["price"] = next((r[config.PRICE_CURRENCY] for r in m["rows"] if r[config.PRICE_CURRENCY] is not None), None)
    as_text = "\n".join(f"{i['quantity']} {i['card_name']}" for i in items)
    available = sum(min(m["have"], m["quantity"]) for m in matched)
    wanted = sum(m["quantity"] for m in matched)
    offered = sum(m["offered"] for m in matched)
    offered_value = sum((m["price"] or 0) * m["offered"] for m in matched)
    return render(request, "want_detail.html", want=want, items=matched, as_text=as_text,
                  available=available, wanted=wanted, offered=offered, offered_value=offered_value,
                  is_recipient=user["id"] == want["to_user_id"])


@app.post("/wants/{want_id}/reply")
async def want_reply(request: Request, want_id: int, user=Depends(current_user), conn=Depends(get_conn)):
    want = load_want(conn, want_id, user)
    if not want or user["id"] != want["to_user_id"]:
        return redirect("/wants")
    form = await request.form()
    status = form.get("status", want["status"])
    if status not in WANT_STATUSES:
        status = want["status"]
    for item in conn.execute("SELECT id, quantity FROM want_list_items WHERE want_list_id = ?", (want_id,)).fetchall():
        raw = form.get(f"offer_{item['id']}")
        if raw is None:
            continue
        try:
            offered = max(0, min(int(raw or 0), item["quantity"]))
        except ValueError:
            continue
        conn.execute("UPDATE want_list_items SET offered = ? WHERE id = ?", (offered, item["id"]))
    conn.execute(
        "UPDATE want_lists SET status = ?, reply = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (status, (form.get("reply") or "").strip() or None, want_id),
    )
    flash(request, "Reply saved.")
    return redirect(f"/wants/{want_id}")


@app.post("/wants/{want_id}/delete")
def want_delete(request: Request, want_id: int, user=Depends(current_user), conn=Depends(get_conn)):
    want = load_want(conn, want_id, user)
    if want and user["id"] == want["from_user_id"]:
        conn.execute("DELETE FROM want_lists WHERE id = ?", (want_id,))
        flash(request, "Want list deleted.")
    return redirect("/wants")


# --- account ---------------------------------------------------------------


@app.get("/account", response_class=HTMLResponse)
def account(request: Request, user=Depends(current_user)):
    return render(request, "account.html")


@app.post("/account/password")
def change_password(request: Request, current: str = Form(...), new: str = Form(...),
                    user=Depends(current_user), conn=Depends(get_conn)):
    if not auth.verify_password(current, user["password_hash"]):
        flash(request, "Your current password is wrong.", "error")
    elif len(new) < auth.MIN_PASSWORD_LENGTH:
        flash(request, f"Passwords need at least {auth.MIN_PASSWORD_LENGTH} characters.", "error")
    else:
        conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (auth.hash_password(new), user["id"]))
        flash(request, "Password changed.")
    return redirect("/account")


# --- admin -----------------------------------------------------------------


@app.get("/admin", response_class=HTMLResponse)
def admin(request: Request, user=Depends(admin_user), conn=Depends(get_conn)):
    meta = {k: db.get_meta(conn, k) for k in ("sync_state", "sync_message", "last_sync_at")}
    card_count = conn.execute("SELECT COUNT(*) FROM cards").fetchone()[0]
    unknown = conn.execute(
        """SELECT COUNT(*) FROM collection_items ci LEFT JOIN cards c ON c.id = ci.scryfall_id
           WHERE c.id IS NULL"""
    ).fetchone()[0]
    return render(request, "admin.html", users=friends(conn), meta=meta, card_count=card_count,
                  unknown=unknown, sync_enabled=config.SCRYFALL_SYNC_ENABLED)


@app.post("/admin/users")
def admin_create_user(request: Request, username: str = Form(...), password: str = Form(...),
                      is_admin: str = Form(""), user=Depends(admin_user), conn=Depends(get_conn)):
    error = validate_new_user(conn, username, password)
    if error:
        flash(request, error, "error")
    else:
        conn.execute(
            "INSERT INTO users(username, password_hash, is_admin) VALUES (?, ?, ?)",
            (username.strip(), auth.hash_password(password), 1 if is_admin else 0),
        )
        flash(request, f"Created {username.strip()}. Send them the password; they can change it in the menu under their name.")
    return redirect("/admin")


@app.post("/admin/users/{user_id}/password")
def admin_reset_password(request: Request, user_id: int, password: str = Form(...),
                         user=Depends(admin_user), conn=Depends(get_conn)):
    if len(password) < auth.MIN_PASSWORD_LENGTH:
        flash(request, f"Passwords need at least {auth.MIN_PASSWORD_LENGTH} characters.", "error")
    else:
        conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (auth.hash_password(password), user_id))
        flash(request, "Password reset.")
    return redirect("/admin")


@app.post("/admin/users/{user_id}/delete")
def admin_delete_user(request: Request, user_id: int, user=Depends(admin_user), conn=Depends(get_conn)):
    if user_id == user["id"]:
        flash(request, "You can't delete your own account.", "error")
    else:
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        flash(request, "User deleted, along with their collection and want lists.")
    return redirect("/admin")


@app.post("/admin/sync")
def admin_sync(request: Request, user=Depends(admin_user)):
    if not config.SCRYFALL_SYNC_ENABLED:
        flash(request, "Scryfall sync is turned off (SCRYFALL_SYNC_ENABLED=0).", "error")
    else:
        scryfall.run_in_background(scryfall.sync_bulk)
        flash(request, "Scryfall sync started. It takes a few minutes; refresh this page to follow it.")
    return redirect("/admin")


@app.get("/healthz")
def healthz():
    return {"ok": True}
