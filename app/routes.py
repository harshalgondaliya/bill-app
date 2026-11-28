from datetime import datetime, timedelta
from collections import defaultdict
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import threading
import uuid
import math
import re
import unicodedata
from flask import current_app, render_template, request, redirect, url_for, flash, jsonify, send_file, session, abort
from app.database import get_connection
import secrets
import os
from zoneinfo import ZoneInfo

BASE_DIR = Path(__file__).resolve().parent.parent
TEMP_DIR = BASE_DIR / "temp"
TEMP_DIR.mkdir(exist_ok=True)

# Serialize bill-PDF work through one worker. Chromium startup/rendering is
# expensive, so it should not block saving an order or spawn many browsers
# when several orders are saved quickly.
_PDF_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="bill-pdf")
_PDF_JOBS = {}
_PDF_JOBS_LOCK = threading.Lock()


def _schedule_bill_pdf(bill_id, bill_url):
    future = _PDF_EXECUTOR.submit(
        generate_whatsapp_pdf, bill_id, True, bill_url
    )
    with _PDF_JOBS_LOCK:
        _PDF_JOBS[bill_id] = future

    def forget_successful_job(completed):
        # Keep failed jobs available so a later share request can observe the
        # failure and retry generation synchronously.
        if completed.exception() is None:
            with _PDF_JOBS_LOCK:
                if _PDF_JOBS.get(bill_id) is completed:
                    _PDF_JOBS.pop(bill_id, None)

    future.add_done_callback(forget_successful_job)
    return future


def _bill_pdf_for_request(bill_id, bill_url=None):
    # If this order's PDF is being generated in the background, wait for that
    # exact job rather than returning an older cached PDF for the same date.
    with _PDF_JOBS_LOCK:
        future = _PDF_JOBS.get(bill_id)
    if future is not None:
        try:
            return future.result()
        except Exception as error:
            print("Background bill PDF generation failed; retrying:", error)
            with _PDF_JOBS_LOCK:
                if _PDF_JOBS.get(bill_id) is future:
                    _PDF_JOBS.pop(bill_id, None)
    return generate_whatsapp_pdf(
        bill_id,
        bill_url=bill_url,
    )



def safe_pdf_filename_part(value):
    """Keep Unicode names (including Gujarati) while removing Windows-invalid filename characters."""
    value = unicodedata.normalize("NFC", (value or "Distributor").strip())
    value = re.sub(r'[<>:"/\\\\|?*\x00-\x1F]', "-", value)
    value = re.sub(r"\s+", " ", value).strip(" .")
    return value or "Distributor"

BUSINESS_TZ = ZoneInfo(os.getenv("BUSINESS_TIMEZONE", "Asia/Kolkata"))

def business_now():
    return datetime.now(BUSINESS_TZ)

def today_iso():
    return business_now().strftime("%Y-%m-%d")

def now_timestamp():
    """Return the business-local time for permanent bill timestamps."""
    return business_now().strftime("%Y-%m-%d %H:%M:%S")

def date_ind(v):
    try:
        return datetime.strptime(v, "%Y-%m-%d").strftime("%d/%m/%Y")
    except Exception:
        return v or ""

def money(v):
    try:
        return max(0.0, float(v or 0))
    except Exception:
        return 0.0

def qty(v):
    try:
        return max(0, int(v or 0))
    except Exception:
        return 0

def requested_pdf_date_range():
    """Return an optional inclusive (start_date, end_date) PDF filter.

    Dates are expected in YYYY-MM-DD format because they come directly from
    HTML <input type="date"> controls and match the database bill_date format.
    """
    start_date = (request.args.get("start_date") or "").strip()
    end_date = (request.args.get("end_date") or "").strip()

    if not start_date and not end_date:
        return None

    if not start_date or not end_date:
        raise ValueError("Both start date and end date are required.")

    try:
        start = datetime.strptime(start_date, "%Y-%m-%d")
        end = datetime.strptime(end_date, "%Y-%m-%d")
    except ValueError:
        raise ValueError("Invalid date. Please use a valid start and end date.")

    if start > end:
        raise ValueError("Start date cannot be after end date.")

    return start_date, end_date

def settings_row(con):
    return con.execute("SELECT * FROM settings WHERE id=1").fetchone()

def share_percent(v, default=40.0):
    raw = ("" if v is None else str(v)).strip()
    if raw == "":
        return float(default)
    try:
        pct = float(raw)
    except ValueError as exc:
        raise ValueError("Enter a valid distributor percentage between 0 and 100.") from exc
    if not math.isfinite(pct) or pct < 0.0 or pct > 100.0:
        raise ValueError("Distributor percentage must be between 0 and 100.")
    return pct

def format_percent(v, default=40.0):
    try:
        pct = float(default if v is None else v)
    except Exception:
        pct = float(default)
    if pct.is_integer():
        return str(int(pct))
    return f"{pct:.2f}".rstrip("0").rstrip(".")

def bill_calc(con, outgoing, returns, distributor_percent=40.0):
    groups = {"out": defaultdict(int), "ret": defaultdict(int)}
    for typ, rows in (("out", outgoing), ("ret", returns)):
        for pid, q in rows:
            if q <= 0:
                continue
            p = con.execute("SELECT price FROM products WHERE id=? AND active=1", (pid,)).fetchone()
            if p:
                groups[typ][float(p["price"])] += q
    out = sum(rate * q for rate, q in groups["out"].items())
    ret = sum(rate * q for rate, q in groups["ret"].items())
    net = out - ret
    dist_pct = float(distributor_percent)
    our_pct = 100.0 - dist_pct
    dist = net * (dist_pct / 100.0)
    ours = net * (our_pct / 100.0)
    return dict(
        out=out, ret=ret, net=net, dist=dist, ours=ours,
        dist_pct=dist_pct, our_pct=our_pct,
        dist_pct_str=format_percent(dist_pct),
        our_pct_str=format_percent(our_pct),
        out_groups=sorted(groups["out"].items()),
        ret_groups=sorted(groups["ret"].items())
    )

def parse_rows(form, idname, qtyname):
    ids = form.getlist(idname)
    qs = form.getlist(qtyname)
    rows = []
    for pid, q in zip(ids, qs):
        if pid and qty(q) > 0:
            rows.append((int(pid), qty(q)))
    return rows

def grouped_rates(items):
    groups = defaultdict(lambda: {"rate": 0, "qty": 0, "amount": 0})
    for i in items:
        rate = float(i["rate"])
        groups[rate]["rate"] = rate
        groups[rate]["qty"] += int(i["quantity"])
        groups[rate]["amount"] += float(i["amount"])
    return sorted(groups.values(), key=lambda x: x["rate"])

def grouped_products(items):
    groups = {}
    for i in items:
        name = i["product_name"]
        key = (name, float(i["rate"]))
        if key not in groups:
            groups[key] = {"name": name, "rate": float(i["rate"]), "qty": 0, "amount": 0}
        groups[key]["qty"] += int(i["quantity"])
        groups[key]["amount"] += float(i["amount"])
    return sorted(groups.values(), key=lambda x: (x["rate"], x["name"]))

def next_bill_number(con, bill_date):
    """Return a monthly bill number such as SEP260004."""
    try:
        dt = datetime.strptime(bill_date, "%Y-%m-%d")
    except Exception:
        dt = business_now()
    prefix = dt.strftime("%b%y").upper()
    rows = con.execute("SELECT bill_number FROM bills WHERE bill_number LIKE ?", (prefix + "%",)).fetchall()
    nums = []
    for row in rows:
        value = row["bill_number"] or ""
        suffix = value[len(prefix):]
        if len(suffix) == 4 and suffix.isdigit():
            nums.append(int(suffix))
    return f"{prefix}{(max(nums) + 1 if nums else 1):04d}"

def render_a4_pdf(template_name, context, pdf_name):
    """Render a dedicated print template into a polished A4 PDF."""
    from playwright.sync_api import sync_playwright

    html = render_template(template_name, **context)
    pdf_path = TEMP_DIR / f"{uuid.uuid4().hex}_{safe_pdf_filename_part(pdf_name)}"
    if not pdf_path.name.lower().endswith(".pdf"):
        pdf_path = pdf_path.with_suffix(".pdf")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1240, "height": 1754}, device_scale_factor=1)
        page.set_content(html, wait_until="load")
        page.evaluate("document.fonts.ready")
        page.wait_for_timeout(120)
        page.pdf(
            path=str(pdf_path), format="A4", print_background=True,
            display_header_footer=False, prefer_css_page_size=True,
            margin={"top":"0","right":"0","bottom":"0","left":"0"}
        )
        browser.close()

    return pdf_path

def compress_bill_images(page):
    """Compress bill images before PDF generation to keep WhatsApp PDFs small."""
    page.evaluate("""
    async () => {
        const images = document.querySelectorAll(
            '#printable-bill img.bill-logo, #printable-bill .ganesh-divider img'
        );

        for (const img of images) {
            if (!img.complete || !img.naturalWidth) {
                try {
                    await img.decode();
                } catch (_) {}
            }

            if (!img.naturalWidth || !img.naturalHeight) {
                continue;
            }

            // The artwork is displayed at about 14–15 mm on the printed bill.
            // 160 px is sufficient for clear print output while reducing the
            // embedded image payload in generated PDFs.
            const maxSide = 160;
            const scale = Math.min(
                1,
                maxSide / Math.max(img.naturalWidth, img.naturalHeight)
            );

            const width = Math.max(1, Math.round(img.naturalWidth * scale));
            const height = Math.max(1, Math.round(img.naturalHeight * scale));

            const canvas = document.createElement("canvas");
            canvas.width = width;
            canvas.height = height;

            const ctx = canvas.getContext("2d", { alpha: false });
            if (!ctx) {
                continue;
            }

            ctx.fillStyle = "#ffffff";
            ctx.fillRect(0, 0, width, height);

            ctx.imageSmoothingEnabled = true;
            ctx.imageSmoothingQuality = "high";
            ctx.drawImage(img, 0, 0, width, height);

            // These are small decorative images on a white bill background;
            // moderate JPEG quality keeps them legible and limits PDF size.
            const compressed = canvas.toDataURL("image/jpeg", 0.58);

            if (compressed && compressed.startsWith("data:image/jpeg")) {
                img.src = compressed;
                img.removeAttribute("srcset");

                try {
                    await img.decode();
                } catch (_) {}
            }
        }
    }
    """)




def generate_whatsapp_pdf(bid, force=False, bill_url=None):
    """
    Generate the WhatsApp PDF only if it does not already exist.

    The PDF is always stored directly inside TEMP_DIR.
    The visible filename is exactly:
        Distributor Name_Date.pdf

    This function is intentionally safe to call from the bill page:
    existing PDFs are returned immediately without starting Playwright.
    """
    c = get_connection()
    bill = c.execute(
        """
        SELECT b.bill_date, b.bill_number, d.name distributor_name
        FROM bills b
        JOIN distributors d ON d.id=b.distributor_id
        WHERE b.id=?
        """,
        (bid,),
    ).fetchone()
    c.close()

    if not bill:
        raise ValueError("Order not found")

    distributor = (bill["distributor_name"] or "Distributor").strip()
    bill_date = bill["bill_date"] or today_iso()
    safe_distributor = safe_pdf_filename_part(distributor)

    try:
        safe_date = datetime.strptime(
            bill_date, "%Y-%m-%d"
        ).strftime("%d-%m-%Y")
    except ValueError:
        safe_date = bill_date.replace("/", "-").replace("\\", "-")

    # Keep the WhatsApp PDF filename exactly distributor + date.
    pdf_name = f"{safe_distributor}_{safe_date}.pdf"
    pdf_path = TEMP_DIR / pdf_name

    # FAST PATH:
    # Reuse a cached PDF for ordinary share/download requests. Save Order
    # passes force=True so a same-distributor/same-date order cannot leave a
    # stale PDF from the previous order.
    if not force and pdf_path.exists() and pdf_path.stat().st_size > 0:
        return pdf_path

    # Only the first visit to a bill without a cached PDF reaches here.
    from playwright.sync_api import sync_playwright

    # skip_pdf=1 prevents bill_detail() from trying to generate the same PDF
    # again while Playwright loads the bill page.
    if bill_url is None:
        bill_url = url_for(
            "bill_detail",
            bid=bid,
            skip_pdf=1,
            _external=True,
        )

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            viewport={"width": 1240, "height": 1754},
            device_scale_factor=1,
        )
        page = context.new_page()

        page.goto(bill_url, wait_until="domcontentloaded")
        page.wait_for_selector(".invoice-card")
        page.evaluate("document.fonts.ready")
        compress_bill_images(page)
        

        page.pdf(
            path=str(pdf_path),
            format="A4",
            print_background=True,
            prefer_css_page_size=True,
            margin={
                "top": "0",
                "right": "0",
                "bottom": "0",
                "left": "0",
            },
        )

        context.close()
        browser.close()

    return pdf_path


def register_routes(app):
    app.jinja_env.filters["date_ind"] = date_ind
    app.jinja_env.filters["fmt_pct"] = format_percent

    def csrf_value():
        if "_csrf_token" not in session:
            session["_csrf_token"] = secrets.token_urlsafe(32)
        return session["_csrf_token"]

    @app.before_request
    def enforce_csrf():
        app_environment = (
            app.config.get("APP_ENV")
            or os.getenv("APP_ENV", "production")
        ).strip().lower()

        if request.method == "POST" and app_environment != "development":
            token = session.get("_csrf_token", "")
            supplied = request.form.get("csrf_token", "") or request.headers.get("X-CSRFToken", "")
            if not token or not supplied or not secrets.compare_digest(token, supplied):
                abort(400, description="Security token expired. Refresh the page and try again.")
        return None

    @app.context_processor
    def common():
        c = get_connection()
        s = settings_row(c)
        c.close()
        return {
            "app_settings": s,
            "csrf_token": csrf_value,
        }

    @app.get("/health")
    def health():
        return jsonify({"status": "ok", "service": "bhumi-ice-cream"})

    @app.route("/")
    def home():
        c = get_connection()

        # Dashboard can be viewed for any business date.
        # If no date is supplied, keep the existing behaviour: today.
        d = request.args.get("date", "").strip() or today_iso()
        try:
            datetime.strptime(d, "%Y-%m-%d")
        except ValueError:
            d = today_iso()

        out_today = c.execute("""SELECT COALESCE(SUM(amount),0) v
                                 FROM bill_items bi JOIN bills b ON b.id=bi.bill_id
                                 WHERE bi.item_type='outgoing' AND b.bill_date=?""", (d,)).fetchone()["v"]
        ret_today = c.execute("""SELECT COALESCE(SUM(amount),0) v
                                 FROM bill_items bi JOIN bills b ON b.id=bi.bill_id
                                 WHERE bi.item_type='return' AND b.bill_date=?""", (d,)).fetchone()["v"]

        stats = {
            "orders": c.execute("SELECT COUNT(*) c FROM bills WHERE bill_date=?", (d,)).fetchone()["c"],
            "out": out_today,
            "ret": ret_today,
            "net": out_today - ret_today,
            "ours": c.execute("SELECT COALESCE(SUM(our_share),0) v FROM bills WHERE bill_date=?", (d,)).fetchone()["v"],
            "products": c.execute("SELECT COUNT(*) c FROM products WHERE active=1").fetchone()["c"],
            "distributors": c.execute("SELECT COUNT(*) c FROM distributors WHERE active=1").fetchone()["c"],
        }

        # Only show orders belonging to the selected dashboard date.
        recent = c.execute("""SELECT b.*, d.name distributor_name
                              FROM bills b JOIN distributors d ON d.id=b.distributor_id
                              WHERE b.bill_date=?
                              ORDER BY b.id DESC LIMIT 8""", (d,)).fetchall()

        # Bill count by date for the dashboard business calendar.
        # This is display-only and does not alter any business calculations.
        dashboard_dates = {
            row["bill_date"]: row["bill_count"]
            for row in c.execute("""
                SELECT bill_date, COUNT(*) AS bill_count
                FROM bills
                GROUP BY bill_date
            """).fetchall()
        }

        # Seven calendar days ending on the selected date. Keep zero-order
        # days visible so the snapshot always represents seven days.
        week_start = (datetime.strptime(d, "%Y-%m-%d").date() - timedelta(days=6)).isoformat()
        week_rows = c.execute("""SELECT bill_date, COUNT(*) orders,
                                       COALESCE(SUM(our_share),0) business_share,
                                       COALESCE(SUM(online_payment),0) online_received
                                FROM bills
                                WHERE bill_date BETWEEN ? AND ?
                                GROUP BY bill_date""", (week_start, d)).fetchall()
        week_map = {row["bill_date"]: row for row in week_rows}
        selected_dt = datetime.strptime(d, "%Y-%m-%d")
        week = []
        for offset in range(7):
            day = (selected_dt.date() - timedelta(days=6-offset)).isoformat()
            week.append(week_map.get(day, {
                "bill_date": day,
                "orders": 0,
                "business_share": 0,
                "online_received": 0,
            }))

        c.close()
        return render_template(
            "home.html",
            stats=stats,
            recent=recent,
            week=week,
            now=today_iso(),
            selected_date=d,
            dashboard_dates=dashboard_dates,
        )

    # Products CRUD
    @app.route("/products")
    def products():
        c = get_connection()
        rows = c.execute("SELECT * FROM products ORDER BY active DESC, price, name").fetchall()
        c.close()
        return render_template("products.html", products=rows)

    @app.post("/products/add")
    def add_product():
        name = request.form.get("name", "").strip()
        price = money(request.form.get("price"))
        if not name or price <= 0:
            flash("Enter a product name and valid rate.", "error")
            return redirect(url_for("products"))
        c = get_connection()
        c.execute("INSERT INTO products(name,price,hsn_code,unit) VALUES(?,?,?,?)",
                  (name, price, request.form.get("hsn_code", "").strip(),
                   request.form.get("unit", "PCS").strip() or "PCS"))
        c.commit()
        c.close()
        flash("Product added.", "success")
        return redirect(url_for("products"))

    @app.post("/products/edit/<int:pid>")
    def edit_product(pid):
        c = get_connection()
        c.execute("""UPDATE products SET name=?,price=?,hsn_code=?,unit=?,active=1 WHERE id=?""",
                  (request.form.get("name", "").strip(), money(request.form.get("price")),
                   request.form.get("hsn_code", "").strip(),
                   request.form.get("unit", "PCS").strip() or "PCS", pid))
        c.commit()
        c.close()
        flash("Product updated.", "success")
        return redirect(url_for("products"))

    @app.post("/products/delete/<int:pid>")
    def delete_product(pid):
        c = get_connection()
        used = c.execute("SELECT COUNT(*) c FROM bill_items WHERE product_id=?", (pid,)).fetchone()["c"]
        if used:
            c.execute("UPDATE products SET active=0 WHERE id=?", (pid,))
            flash("Product archived because it is used by an existing order.", "success")
        else:
            c.execute("DELETE FROM products WHERE id=?", (pid,))
            flash("Product deleted.", "success")
        c.commit()
        c.close()
        return redirect(url_for("products"))

    # Distributors CRUD
    @app.route("/distributors")
    def distributors():
        c = get_connection()
        rows = c.execute("SELECT * FROM distributors ORDER BY active DESC,name").fetchall()
        c.close()
        return render_template("distributors.html", distributors=rows)

    @app.post("/distributors/add")
    def add_distributor():
        name = request.form.get("name", "").strip()
        phone = request.form.get("phone", "").strip()
        address = request.form.get("address", "").strip()
        aadhaar = request.form.get("aadhaar", "").strip()

        if not name:
            flash("Distributor name is required.", "error")
            return redirect(url_for("distributors"))

        if aadhaar and (not aadhaar.isdigit() or len(aadhaar) != 12):
            flash("Aadhaar number must contain exactly 12 digits.", "error")
            return redirect(url_for("distributors"))

        c = get_connection()
        c.execute(
            """INSERT INTO distributors(name,phone,address,aadhaar)
               VALUES(?,?,?,?)""",
            (name, phone, address, aadhaar)
        )
        c.commit()
        c.close()

        flash("Distributor added.", "success")
        return redirect(url_for("distributors"))

    @app.post("/distributors/edit/<int:did>")
    def edit_distributor(did):
        name = request.form.get("name", "").strip()
        phone = request.form.get("phone", "").strip()
        address = request.form.get("address", "").strip()
        aadhaar = request.form.get("aadhaar", "").strip()

        if not name:
            flash("Distributor name is required.", "error")
            return redirect(url_for("distributors"))

        if aadhaar and (not aadhaar.isdigit() or len(aadhaar) != 12):
            flash("Aadhaar number must contain exactly 12 digits.", "error")
            return redirect(url_for("distributors"))

        c = get_connection()
        c.execute(
            """UPDATE distributors
               SET name=?, phone=?, address=?, aadhaar=?, active=1
               WHERE id=?""",
            (name, phone, address, aadhaar, did)
        )
        c.commit()
        c.close()

        flash("Distributor updated.", "success")
        return redirect(url_for("distributors"))

    @app.post("/distributors/delete/<int:did>")
    def delete_distributor(did):
        c = get_connection()
        used = c.execute("SELECT COUNT(*) c FROM bills WHERE distributor_id=?", (did,)).fetchone()["c"]
        if used:
            c.execute("UPDATE distributors SET active=0 WHERE id=?", (did,))
            flash("Distributor archived because orders exist.", "success")
        else:
            c.execute("DELETE FROM distributors WHERE id=?", (did,))
            flash("Distributor deleted.", "success")
        c.commit()
        c.close()
        return redirect(url_for("distributors"))

    @app.route("/distributors/<int:did>")
    def distributor_detail(did):
        c = get_connection()
        d = c.execute("SELECT * FROM distributors WHERE id=?", (did,)).fetchone()
        bills = c.execute("""SELECT * FROM bills WHERE distributor_id=?
                             ORDER BY bill_date DESC,id DESC""", (did,)).fetchall()
        c.close()
        if not d:
            return "Distributor not found", 404
        return render_template("distributor_detail.html", distributor=d, bills=bills)

    # Orders
    @app.route("/orders/new")
    def new_order():
        c = get_connection()
        products = c.execute("SELECT * FROM products WHERE active=1 ORDER BY price,name").fetchall()
        distributors = c.execute("SELECT * FROM distributors WHERE active=1 ORDER BY name").fetchall()
        c.close()
        return render_template("new_order.html", products=products, distributors=distributors, today=today_iso())

    def save_items(c, bid, outgoing, returns):
        for typ, rows in (("outgoing", outgoing), ("return", returns)):
            for pid, q in rows:
                p = c.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
                if not p:
                    continue
                c.execute("""INSERT INTO bill_items
                    (bill_id,product_id,quantity,rate,amount,item_type)
                    VALUES(?,?,?,?,?,?)""",
                    (bid, pid, q, p["price"], q * p["price"], typ))

    @app.post("/orders/save")
    def save_order():
        did = request.form.get("distributor_id", type=int)
        dt = request.form.get("bill_date") or today_iso()
        outgoing = parse_rows(request.form, "outgoing_product", "outgoing_quantity")
        returns = parse_rows(request.form, "return_product", "return_quantity")
        if not did or not outgoing:
            flash("Select a distributor and add at least one outgoing product.", "error")
            return redirect(url_for("new_order"))
        try:
            dist_pct = share_percent(request.form.get("distributor_percent"))
        except ValueError as exc:
            flash(str(exc), "error")
            return redirect(url_for("new_order"))
        c = get_connection()
        calc = bill_calc(c, outgoing, returns, distributor_percent=dist_pct)
        online = money(request.form.get("online_payment"))
        if online > calc["ours"]:
            c.close()
            flash("Online payment cannot be greater than the business share.", "error")
            return redirect(url_for("new_order"))
        cash_due = calc["ours"] - online
        bill_number = next_bill_number(c, dt)
        cur = c.execute("""INSERT INTO bills(
            bill_number,distributor_id,bill_date,notes,online_payment,payment_method,payment_reference,
            distributor_percent,distributor_share,our_share,final_amount,created_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (bill_number, did, dt, request.form.get("notes", "").strip(), online, "Cash", "",
             dist_pct, calc["dist"], calc["ours"], cash_due, now_timestamp()))
        bid = cur.lastrowid
        save_items(c, bid, outgoing, returns)
        c.commit()
        c.close()

        # Queue PDF generation after the order is committed. The browser can
        # navigate to the bill immediately while Chromium renders in the
        # background. Share/download endpoints wait for this job if necessary.
        bill_url = url_for(
            "bill_detail", bid=bid, skip_pdf=1, _external=True
        )
        _schedule_bill_pdf(bid, bill_url)

        return redirect(url_for("bill_detail", bid=bid))

    @app.route("/orders/<int:bid>")
    def bill_detail(bid):
        c = get_connection()
        b = c.execute("""SELECT b.*,d.name distributor_name,d.phone distributor_phone,d.address distributor_address
                         FROM bills b JOIN distributors d ON d.id=b.distributor_id
                         WHERE b.id=?""", (bid,)).fetchone()
        if not b:
            c.close()
            return "Order not found", 404
        items = c.execute("""SELECT bi.*,p.name product_name,p.hsn_code,p.unit
                             FROM bill_items bi JOIN products p ON p.id=bi.product_id
                             WHERE bi.bill_id=? ORDER BY bi.item_type,bi.rate,p.name""", (bid,)).fetchall()
        s = settings_row(c)
        c.close()
        calc = {
            "out": sum(float(i["amount"]) for i in items if i["item_type"] == "outgoing"),
            "ret": sum(float(i["amount"]) for i in items if i["item_type"] == "return"),
        }
        dist_pct = float(b["distributor_percent"]) if b["distributor_percent"] is not None else 40.0
        our_pct = 100.0 - dist_pct
        calc["net"] = calc["out"] - calc["ret"]
        calc["dist_pct"] = dist_pct
        calc["our_pct"] = our_pct
        calc["dist_pct_str"] = format_percent(dist_pct)
        calc["our_pct_str"] = format_percent(our_pct)
        calc["dist"] = calc["net"] * (dist_pct / 100.0)
        calc["ours"] = calc["net"] * (our_pct / 100.0)
        out_details = [i for i in items if i["item_type"] == "outgoing"]
        ret_details = [i for i in items if i["item_type"] == "return"]

        # PDF generation is triggered by Save Order. Do not launch Playwright
        # while rendering this page; that would make bill-page navigation slow.
        # Older bills can still generate their PDF through the PDF/share routes.

        return render_template("bill_details.html", bill=b, items=items, settings=s,
                               calc=calc, out_groups=grouped_rates(out_details),
                               ret_groups=grouped_rates(ret_details),
                               out_products=grouped_products(out_details),
                               ret_products=grouped_products(ret_details),
                               out_details=out_details, ret_details=ret_details)

    @app.get("/orders/whatsapp-pdf/<int:bid>")
    def whatsapp_pdf(bid):
        """
        Return the already-generated WhatsApp PDF.

        Normally this is an instant file lookup because the PDF was created
        when the bill was saved. If it is missing, generate it as a fallback.
        """
        try:
            pdf_path = _bill_pdf_for_request(bid)

            return jsonify({
                "success": True,
                "bill_id": bid,
                "pdf_name": pdf_path.name,
                "pdf_path": str(pdf_path),
            })

        except Exception as error:
            print("WhatsApp PDF error:", error)
            return jsonify({
                "success": False,
                "error": str(error),
            }), 500

    @app.get("/orders/whatsapp-download/<int:bid>")
    def whatsapp_download(bid):
        """Return the cached bill PDF for mobile sharing."""
        try:
            pdf_path = _bill_pdf_for_request(bid)

            return send_file(
                pdf_path,
                mimetype="application/pdf",
                as_attachment=False,
                download_name=pdf_path.name,
            )

        except Exception as error:
            print("Mobile WhatsApp PDF error:", error)
            return jsonify({
                "success": False,
                "error": str(error),
            }), 500

    @app.post("/orders/whatsapp-launch/<int:bid>")
    def whatsapp_launch(bid):
        """Open WhatsApp Desktop and put the generated PDF on the Windows clipboard."""
        try:
            import os
            if os.name != "nt":
                return jsonify({"success": False, "error": "WhatsApp Desktop clipboard sharing is available only in the Windows desktop version. Use the PDF download/share option on mobile or web."}), 400
            from whatsapp_sender import prepare_pdf_for_whatsapp

            data = request.get_json(silent=True) or {}
            pdf_path = data.get("pdf_path", "")
            if not pdf_path:
                return jsonify({"success": False, "error": "PDF path is missing."}), 400

            pdf = Path(pdf_path).resolve()
            temp_root = TEMP_DIR.resolve()

            # PDF must be directly inside TEMP_DIR.
            if (
                not pdf.exists()
                or not pdf.is_file()
                or pdf.parent != temp_root
            ):
                return jsonify({"success": False, "error": "Invalid temporary PDF."}), 400

            prepare_pdf_for_whatsapp(str(pdf))

            return jsonify({
                "success": True,
                "message": "WhatsApp Desktop opened. Select the chat and press Ctrl+V."
            })
        except Exception as error:
            print("WhatsApp launch error:", error)
            return jsonify({"success": False, "error": str(error)}), 500

    @app.route("/orders/edit/<int:bid>")
    def edit_order(bid):
        c = get_connection()
        b = c.execute("SELECT * FROM bills WHERE id=?", (bid,)).fetchone()
        ps = c.execute("SELECT * FROM products WHERE active=1 ORDER BY price,name").fetchall()
        ds = c.execute("SELECT * FROM distributors WHERE active=1 ORDER BY name").fetchall()
        items = c.execute("SELECT * FROM bill_items WHERE bill_id=? ORDER BY id", (bid,)).fetchall()
        c.close()
        if not b:
            return "Order not found", 404
        return render_template("edit_order.html", bill=b, products=ps, distributors=ds, items=items)

    @app.post("/orders/update/<int:bid>")
    def update_order(bid):
        did = request.form.get("distributor_id", type=int)
        dt = request.form.get("bill_date") or today_iso()
        out = parse_rows(request.form, "outgoing_product", "outgoing_quantity")
        ret = parse_rows(request.form, "return_product", "return_quantity")
        if not did or not out:
            flash("Distributor and outgoing products are required.", "error")
            return redirect(url_for("edit_order", bid=bid))
        try:
            dist_pct = share_percent(request.form.get("distributor_percent"))
        except ValueError as exc:
            flash(str(exc), "error")
            return redirect(url_for("edit_order", bid=bid))
        c = get_connection()
        calc = bill_calc(c, out, ret, distributor_percent=dist_pct)
        online = money(request.form.get("online_payment"))
        if online > calc["ours"]:
            c.close()
            flash("Online payment cannot be greater than the business share.", "error")
            return redirect(url_for("edit_order", bid=bid))
        cash_due = calc["ours"] - online
        c.execute("""UPDATE bills SET distributor_id=?,bill_date=?,notes=?,online_payment=?,
                     payment_method='Cash',payment_reference='',distributor_percent=?,
                     distributor_share=?,our_share=?,final_amount=?,updated_at=? WHERE id=?""",
                  (did, dt, request.form.get("notes", "").strip(), online, dist_pct,
                   calc["dist"], calc["ours"], cash_due, now_timestamp(), bid))
        c.execute("DELETE FROM bill_items WHERE bill_id=?", (bid,))
        save_items(c, bid, out, ret)
        c.commit()
        c.close()
        flash("Order updated.", "success")
        return redirect(url_for("bill_detail", bid=bid))

    @app.post("/orders/delete/<int:bid>")
    def delete_order(bid):
        c = get_connection()
        try:
            # Give SQLite a short window to wait for a temporary lock.
            c.execute("PRAGMA busy_timeout=10000")
            c.execute("BEGIN IMMEDIATE")

            # Delete child rows first, then the bill itself.
            c.execute("DELETE FROM bill_items WHERE bill_id=?", (bid,))
            c.execute("DELETE FROM bills WHERE id=?", (bid,))

            c.commit()
        except Exception:
            try:
                c.rollback()
            except Exception:
                pass
            raise
        finally:
            c.close()

        flash("Order deleted.", "success")
        return redirect(url_for("history"))

    # History + distributor calendar
    @app.route("/history")
    def history():
        c = get_connection()
        rows = c.execute("""SELECT b.*,d.name distributor_name
                            FROM bills b JOIN distributors d ON d.id=b.distributor_id
                            ORDER BY b.bill_date DESC,b.id DESC""").fetchall()
        c.close()
        grouped = defaultdict(list)
        for r in rows:
            grouped[r["bill_date"]].append(r)
        return render_template("history.html", grouped=grouped)

    @app.route("/distributors/<int:did>/calendar")
    def calendar(did):
        c = get_connection()
        d = c.execute("SELECT * FROM distributors WHERE id=?", (did,)).fetchone()
        rows = c.execute("""SELECT id,bill_date FROM bills
                            WHERE distributor_id=? ORDER BY bill_date""", (did,)).fetchall()
        c.close()
        if not d:
            return "Distributor not found", 404
        return render_template("calendar.html", distributor=d,
                               dates={r["bill_date"]: r["id"] for r in rows})

    @app.route("/reports")
    def reports():
        c = get_connection()
        out = c.execute("""SELECT COALESCE(SUM(amount),0) v
                           FROM bill_items WHERE item_type='outgoing'""").fetchone()["v"]
        ret = c.execute("""SELECT COALESCE(SUM(amount),0) v
                           FROM bill_items WHERE item_type='return'""").fetchone()["v"]
        data = {
            "orders": c.execute("SELECT COUNT(*) c FROM bills").fetchone()["c"],
            "out": out,
            "ret": ret,
            "net": out - ret,
            "dist": c.execute("SELECT COALESCE(SUM(distributor_share),0) v FROM bills").fetchone()["v"],
            "ours": c.execute("SELECT COALESCE(SUM(our_share),0) v FROM bills").fetchone()["v"],
            "online_received": c.execute("SELECT COALESCE(SUM(online_payment),0) v FROM bills").fetchone()["v"],
            # Net profit in the current business model is the business share
            # remaining after the distributor's 40% share.
            "net_profit": c.execute("SELECT COALESCE(SUM(our_share),0) v FROM bills").fetchone()["v"],
        }
        top = c.execute("""SELECT p.name,SUM(bi.quantity) qty,SUM(bi.amount) amount
                           FROM bill_items bi JOIN products p ON p.id=bi.product_id
                           WHERE bi.item_type='outgoing'
                           GROUP BY p.id ORDER BY qty DESC LIMIT 10""").fetchall()
        c.close()
        return render_template("reports.html", data=data, top=top)

    @app.get("/history/pdf")
    def history_pdf():
        """Download the bill register, optionally limited to an inclusive date range."""
        try:
            date_range = requested_pdf_date_range()
        except ValueError as exc:
            return str(exc), 400

        c = get_connection()

        query = """SELECT b.*, d.name distributor_name,
                          (SELECT COALESCE(SUM(amount),0) FROM bill_items bi WHERE bi.bill_id=b.id AND bi.item_type='outgoing') -
                          (SELECT COALESCE(SUM(amount),0) FROM bill_items bi WHERE bi.bill_id=b.id AND bi.item_type='return') AS net
                   FROM bills b JOIN distributors d ON d.id=b.distributor_id"""

        if date_range:
            start_date, end_date = date_range
            query += " WHERE b.bill_date BETWEEN ? AND ?"
            query += " ORDER BY b.bill_date DESC, b.id DESC"
            rows = c.execute(query, (start_date, end_date)).fetchall()
            period_label = f"{date_ind(start_date)} - {date_ind(end_date)}"
            filename = f"Total_Bill_Register_{start_date.replace('-', '')}_to_{end_date.replace('-', '')}.pdf"
        else:
            query += " ORDER BY b.bill_date DESC, b.id DESC"
            rows = c.execute(query).fetchall()
            period_label = "All dates"
            filename = "Total_Bill_Register.pdf"

        settings = settings_row(c)
        c.close()

        bills = list(rows)
        totals = {
            "net": sum(float(b["net"] or 0) for b in bills),
            "dist": sum(float(b["distributor_share"] or 0) for b in bills),
            "ours": sum(float(b["our_share"] or 0) for b in bills),
            "online": sum(float(b["online_payment"] or 0) for b in bills),
            "cash": sum(float(b["final_amount"] or 0) for b in bills),
        }

        pdf = render_a4_pdf("pdf_history.html", {
            "settings": settings,
            "bills": bills,
            "totals": totals,
            "period_label": period_label,
            "generated_at": business_now().strftime("%d/%m/%Y %I:%M %p"),
        }, filename)

        return send_file(
            pdf,
            mimetype="application/pdf",
            as_attachment=True,
            download_name=filename,
        )

    @app.get("/distributors/<int:did>/pdf")
    def distributor_pdf(did):
        """Download a distributor statement, optionally limited to an inclusive date range."""
        try:
            date_range = requested_pdf_date_range()
        except ValueError as exc:
            return str(exc), 400

        c = get_connection()
        distributor = c.execute("SELECT * FROM distributors WHERE id=?", (did,)).fetchone()
        if not distributor:
            c.close()
            return "Distributor not found", 404

        query = """SELECT b.*,
                          (SELECT COALESCE(SUM(amount),0) FROM bill_items bi WHERE bi.bill_id=b.id AND bi.item_type='outgoing') -
                          (SELECT COALESCE(SUM(amount),0) FROM bill_items bi WHERE bi.bill_id=b.id AND bi.item_type='return') AS net
                   FROM bills b WHERE b.distributor_id=?"""

        if date_range:
            start_date, end_date = date_range
            query += " AND b.bill_date BETWEEN ? AND ?"
            query += " ORDER BY b.bill_date DESC, b.id DESC"
            rows = c.execute(query, (did, start_date, end_date)).fetchall()
            period_label = f"{date_ind(start_date)} - {date_ind(end_date)}"
            filename = (
                f"{safe_pdf_filename_part(distributor['name'])}_"
                f"{start_date.replace('-', '')}_to_{end_date.replace('-', '')}_Statement.pdf"
            )
        else:
            query += " ORDER BY b.bill_date DESC, b.id DESC"
            rows = c.execute(query, (did,)).fetchall()
            period_label = "All dates"
            filename = f"{safe_pdf_filename_part(distributor['name'])}_Statement.pdf"

        settings = settings_row(c)
        c.close()

        bills = list(rows)
        totals = {
            "net": sum(float(b["net"] or 0) for b in bills),
            "dist": sum(float(b["distributor_share"] or 0) for b in bills),
            "ours": sum(float(b["our_share"] or 0) for b in bills),
            "online": sum(float(b["online_payment"] or 0) for b in bills),
            "cash": sum(float(b["final_amount"] or 0) for b in bills),
        }

        pdf = render_a4_pdf("pdf_distributor.html", {
            "settings": settings,
            "distributor": distributor,
            "bills": bills,
            "totals": totals,
            "period_label": period_label,
            "generated_at": business_now().strftime("%d/%m/%Y %I:%M %p"),
        }, filename)

        return send_file(
            pdf,
            mimetype="application/pdf",
            as_attachment=True,
            download_name=filename,
        )

    @app.get("/reports/pdf")
    def reports_pdf():
        """Download the complete business report as a polished PDF."""
        c = get_connection()
        out = c.execute("SELECT COALESCE(SUM(amount),0) v FROM bill_items WHERE item_type='outgoing'").fetchone()["v"]
        ret = c.execute("SELECT COALESCE(SUM(amount),0) v FROM bill_items WHERE item_type='return'").fetchone()["v"]
        data = {
            "orders": c.execute("SELECT COUNT(*) c FROM bills").fetchone()["c"],
            "out": out, "ret": ret, "net": out-ret,
            "dist": c.execute("SELECT COALESCE(SUM(distributor_share),0) v FROM bills").fetchone()["v"],
            "ours": c.execute("SELECT COALESCE(SUM(our_share),0) v FROM bills").fetchone()["v"],
            "online_received": c.execute("SELECT COALESCE(SUM(online_payment),0) v FROM bills").fetchone()["v"],
            "net_profit": c.execute("SELECT COALESCE(SUM(our_share),0) v FROM bills").fetchone()["v"],
        }
        top = c.execute("""SELECT p.name,SUM(bi.quantity) qty,SUM(bi.amount) amount
                           FROM bill_items bi JOIN products p ON p.id=bi.product_id
                           WHERE bi.item_type='outgoing' GROUP BY p.id ORDER BY qty DESC LIMIT 10""").fetchall()
        settings = settings_row(c)
        c.close()
        pdf = render_a4_pdf("pdf_reports.html", {
            "settings": settings, "data": data, "top": top,
            "generated_at": business_now().strftime("%d/%m/%Y %I:%M %p"),
        }, "Business_Report.pdf")
        return send_file(pdf, mimetype="application/pdf", as_attachment=True, download_name="Business_Report.pdf")

    @app.route("/payments", methods=["GET"])
    def payments():
        c = get_connection()
        rows = c.execute("SELECT p.*,d.name distributor_name FROM payments p JOIN distributors d ON d.id=p.distributor_id ORDER BY p.payment_date DESC,p.id DESC").fetchall()
        distributors = c.execute("SELECT id,name FROM distributors WHERE active=1 ORDER BY name").fetchall()
        c.close()
        return render_template("payments.html", payments=rows, distributors=distributors, now=today_iso())

    @app.post("/payments/add")
    def add_payment():
        did = request.form.get("distributor_id", type=int)
        amount = money(request.form.get("amount"))
        payment_date = request.form.get("payment_date") or today_iso()
        if not did or amount <= 0:
            flash("Select a distributor and enter a valid payment amount.", "error")
            return redirect(url_for("payments"))
        try:
            datetime.strptime(payment_date, "%Y-%m-%d")
        except ValueError:
            flash("Enter a valid payment date.", "error")
            return redirect(url_for("payments"))
        c = get_connection()
        c.execute("INSERT INTO payments(distributor_id,payment_date,amount,payment_method,reference,notes) VALUES(?,?,?,?,?,?)",
                  (did, payment_date, amount, request.form.get("payment_method", "Cash"), request.form.get("reference", "").strip(), request.form.get("notes", "").strip()))
        c.commit(); c.close()
        flash("Distributor payment recorded.", "success")
        return redirect(url_for("payments"))

    @app.route("/expenses", methods=["GET"])
    def expenses():
        c = get_connection()
        rows = c.execute("SELECT * FROM expenses ORDER BY expense_date DESC,id DESC").fetchall()
        c.close()
        return render_template("expenses.html", expenses=rows, now=today_iso())

    @app.post("/expenses/add")
    def add_expense():
        expense_date = request.form.get("expense_date") or today_iso()
        category = request.form.get("category", "").strip()
        amount = money(request.form.get("amount"))
        if not category or amount <= 0:
            flash("Enter an expense category and valid amount.", "error")
            return redirect(url_for("expenses"))
        try:
            datetime.strptime(expense_date, "%Y-%m-%d")
        except ValueError:
            flash("Enter a valid expense date.", "error")
            return redirect(url_for("expenses"))
        c = get_connection()
        c.execute("INSERT INTO expenses(expense_date,category,description,amount,payment_method,reference) VALUES(?,?,?,?,?,?)",
                  (expense_date, category, request.form.get("description", "").strip(), amount, request.form.get("payment_method", "Cash"), request.form.get("reference", "").strip()))
        c.commit(); c.close()
        flash("Expense recorded.", "success")
        return redirect(url_for("expenses"))

    @app.route("/settings", methods=["GET", "POST"])
    def settings():
        c = get_connection()
        if request.method == "POST":
            c.execute("""UPDATE settings SET business_name=?,address=?,phone=?,email=?,gstin=?,
                         state=?,state_code=?,place_of_supply=? WHERE id=1""",
                      (request.form.get("business_name", "Bhumi Ice-Cream").strip(),
                       request.form.get("address", "").strip(),
                       request.form.get("phone", "").strip(),
                       request.form.get("email", "").strip(),
                       request.form.get("gstin", "").strip(),
                       request.form.get("state", "").strip(),
                       request.form.get("state_code", "").strip(),
                       request.form.get("place_of_supply", "").strip()))
            c.commit()
            flash("Business details saved.", "success")
        s = settings_row(c)
        c.close()
        return render_template("settings.html", settings=s)
