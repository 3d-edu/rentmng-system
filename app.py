import os
import re
import sqlite3
import secrets
from datetime import date, datetime
from functools import wraps
from pathlib import Path
from werkzeug.utils import secure_filename
from werkzeug.security import check_password_hash, generate_password_hash
from flask import (Flask, abort, flash, g, redirect, render_template,
                   request, session, url_for, send_from_directory)
from markupsafe import escape

BASE_DIR = Path(__file__).resolve().parent
DATABASE = BASE_DIR / "rent.db"
UPLOAD_DIR = BASE_DIR / "static" / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

TAX_RATE = 0.10
MAX_CONTENT_LENGTH = 100 * 1024 * 1024  # 100 MB total request
ALLOWED_PHOTOS = {"jpg", "jpeg", "png", "webp"}
ALLOWED_VIDEOS = {"mp4", "webm", "mov"}
MAX_PHOTOS_PER_HOUSE = 10
MAX_VIDEOS_PER_HOUSE = 3

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.environ.get("RENTFLOW_SECRET_KEY") or secrets.token_hex(32),
    MAX_CONTENT_LENGTH=MAX_CONTENT_LENGTH,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("RENTFLOW_HTTPS") == "1",
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
 id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
 email TEXT NOT NULL UNIQUE, password TEXT NOT NULL,
 role TEXT NOT NULL CHECK(role IN ('tenant','landlord')),
 phone TEXT, created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS houses (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 landlord_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 title TEXT NOT NULL, description TEXT, address TEXT, city TEXT,
 rent REAL NOT NULL CHECK(rent > 0), bedrooms INTEGER NOT NULL DEFAULT 1,
 bathrooms INTEGER NOT NULL DEFAULT 1,
 status TEXT NOT NULL DEFAULT 'available'
 CHECK(status IN ('available','booked','occupied')),
 image_url TEXT, created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS house_media (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 house_id INTEGER NOT NULL REFERENCES houses(id) ON DELETE CASCADE,
 filename TEXT NOT NULL, media_type TEXT NOT NULL CHECK(media_type IN ('photo','video')),
 created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS bookings (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 house_id INTEGER NOT NULL REFERENCES houses(id) ON DELETE CASCADE,
 tenant_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 move_in TEXT NOT NULL, months INTEGER NOT NULL DEFAULT 1,
 status TEXT NOT NULL DEFAULT 'pending'
 CHECK(status IN ('pending','approved','rejected','cancelled')),
 created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS payments (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 booking_id INTEGER NOT NULL REFERENCES bookings(id) ON DELETE CASCADE,
 tenant_id INTEGER NOT NULL REFERENCES users(id),
 house_id INTEGER NOT NULL REFERENCES houses(id) ON DELETE CASCADE,
 period TEXT NOT NULL, amount REAL NOT NULL, method TEXT NOT NULL DEFAULT 'cash',
 reference TEXT, paid_on TEXT NOT NULL DEFAULT (datetime('now')),
 UNIQUE(booking_id, period)
);
CREATE TABLE IF NOT EXISTS taxes (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 payment_id INTEGER NOT NULL REFERENCES payments(id) ON DELETE CASCADE,
 landlord_id INTEGER NOT NULL REFERENCES users(id),
 rate REAL NOT NULL, amount REAL NOT NULL,
 created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS complaints (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 tenant_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 house_id INTEGER NOT NULL REFERENCES houses(id) ON DELETE CASCADE,
 subject TEXT NOT NULL, message TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'open'
 CHECK(status IN ('open','in_progress','resolved')),
 response TEXT, created_at TEXT NOT NULL DEFAULT (datetime('now')),
 resolved_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_houses_city ON houses(city);
CREATE INDEX IF NOT EXISTS idx_bookings_house_status ON bookings(house_id,status);
CREATE INDEX IF NOT EXISTS idx_payments_tenant ON payments(tenant_id);
"""

def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DATABASE)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys=ON")
        g.db.execute("PRAGMA busy_timeout=5000")
    return g.db

@app.teardown_appcontext
def close_db(exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()

def init_db():
    with sqlite3.connect(DATABASE) as con:
        con.execute("PRAGMA foreign_keys=ON")
        con.executescript(SCHEMA)
        # Safe migration for databases created by the earlier RentFlow version.
        columns = {r[1] for r in con.execute("PRAGMA table_info(houses)")}
        if "image_url" not in columns:
            con.execute("ALTER TABLE houses ADD COLUMN image_url TEXT")

def login_required(*roles):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not g.user:
                flash("Please log in first.", "error")
                return redirect(url_for("login"))
            if roles and g.user["role"] not in roles:
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return decorator

@app.before_request
def load_user_and_check_csrf():
    uid = session.get("user_id")
    g.user = get_db().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone() if uid else None
    if request.method == "POST":
        supplied = request.form.get("csrf_token", "")
        expected = session.get("_csrf_token", "")
        if not expected or not secrets.compare_digest(supplied, expected):
            abort(400, description="Invalid or expired form token. Refresh and try again.")

@app.context_processor
def inject_template_helpers():
    if "_csrf_token" not in session:
        session["_csrf_token"] = secrets.token_urlsafe(32)
    return {"csrf_token": session["_csrf_token"]}

def save_uploads(files, house_id):
    db = get_db()
    photo_count = db.execute("SELECT COUNT(*) FROM house_media WHERE house_id=? AND media_type='photo'", (house_id,)).fetchone()[0]
    video_count = db.execute("SELECT COUNT(*) FROM house_media WHERE house_id=? AND media_type='video'", (house_id,)).fetchone()[0]
    saved = []
    for file in files:
        if not file or not file.filename:
            continue
        original = secure_filename(file.filename)
        if "." not in original:
            raise ValueError("Every uploaded file must have a valid extension.")
        ext = original.rsplit(".", 1)[1].lower()
        kind = "photo" if ext in ALLOWED_PHOTOS else "video" if ext in ALLOWED_VIDEOS else None
        if not kind:
            raise ValueError(f"Unsupported file type: {escape(original)}")
        if kind == "photo":
            photo_count += 1
            if photo_count > MAX_PHOTOS_PER_HOUSE:
                raise ValueError(f"A house can have at most {MAX_PHOTOS_PER_HOUSE} photos.")
        else:
            video_count += 1
            if video_count > MAX_VIDEOS_PER_HOUSE:
                raise ValueError(f"A house can have at most {MAX_VIDEOS_PER_HOUSE} videos.")
        name = f"{secrets.token_hex(16)}.{ext}"
        file.save(UPLOAD_DIR / name)
        saved.append((name, kind))
    try:
        for name, kind in saved:
            db.execute("INSERT INTO house_media(house_id,filename,media_type) VALUES(?,?,?)", (house_id,name,kind))
        db.commit()
    except Exception:
        for name, _ in saved:
            (UPLOAD_DIR / name).unlink(missing_ok=True)
        raise

def owned_house(house_id):
    house = get_db().execute("SELECT * FROM houses WHERE id=? AND landlord_id=?", (house_id,g.user["id"])).fetchone()
    if not house:
        abort(404)
    return house

@app.route("/")
def index():
    db=get_db()
    q=request.args.get("q","").strip()
    city=request.args.get("city","").strip()
    max_rent=request.args.get("max_rent","").strip()
    sql="""SELECT h.*,u.name AS landlord FROM houses h JOIN users u ON u.id=h.landlord_id
           WHERE h.status!='occupied'"""
    params=[]
    if q:
        like=f"%{q}%"; sql+=" AND (h.title LIKE ? OR h.description LIKE ? OR h.address LIKE ?)"
        params += [like,like,like]
    if city: sql+=" AND h.city=?"; params.append(city)
    if max_rent:
        try: sql+=" AND h.rent<=?"; params.append(float(max_rent))
        except ValueError: flash("Maximum rent must be a number.","error")
    sql+=" ORDER BY h.created_at DESC"
    houses=db.execute(sql,params).fetchall()
    media={}
    for h in houses:
        media[h["id"]]=db.execute("SELECT * FROM house_media WHERE house_id=? ORDER BY id", (h["id"],)).fetchall()
    cities=[r["city"] for r in db.execute("SELECT DISTINCT city FROM houses WHERE city IS NOT NULL AND city!=''")]
    return render_template("index.html",houses=houses,media=media,cities=cities,q=q,city=city,max_rent=max_rent)

@app.route("/house/<int:house_id>")
def house_detail(house_id):
    db=get_db()
    house=db.execute("""SELECT h.*,u.name AS landlord,u.phone AS landlord_phone,u.email AS landlord_email
                        FROM houses h JOIN users u ON u.id=h.landlord_id WHERE h.id=?""",(house_id,)).fetchone()
    if not house: abort(404)
    media=db.execute("SELECT * FROM house_media WHERE house_id=? ORDER BY id",(house_id,)).fetchall()
    return render_template("house.html",house=house,media=media)

@app.route("/register",methods=["GET","POST"])
def register():
    if request.method=="POST":
        f=request.form; name=f.get("name","").strip(); email=f.get("email","").strip().lower()
        password=f.get("password",""); role=f.get("role","tenant"); phone=f.get("phone","").strip()
        if not name or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+",email) or len(password)<8:
            flash("Enter a valid name and email; password must have at least 8 characters.","error")
        elif role not in ("tenant","landlord"): flash("Invalid account role.","error")
        else:
            try:
                get_db().execute("INSERT INTO users(name,email,password,role,phone) VALUES(?,?,?,?,?)",
                                 (name,email,generate_password_hash(password),role,phone))
                get_db().commit(); flash("Account created. Please log in.","success"); return redirect(url_for("login"))
            except sqlite3.IntegrityError: flash("That email is already registered.","error")
    return render_template("auth.html",mode="register")

@app.route("/login",methods=["GET","POST"])
def login():
    if request.method=="POST":
        email=request.form.get("email","").strip().lower(); password=request.form.get("password","")
        user=get_db().execute("SELECT * FROM users WHERE email=?",(email,)).fetchone()
        if user and check_password_hash(user["password"],password):
            session.clear(); session["user_id"]=user["id"]; session["_csrf_token"]=secrets.token_urlsafe(32)
            flash(f"Welcome back, {user['name']}!","success")
            return redirect(url_for("landlord_dashboard" if user["role"]=="landlord" else "tenant_dashboard"))
        flash("Wrong email or password.","error")
    return render_template("auth.html",mode="login")

@app.route("/logout",methods=["POST"])
@login_required()
def logout():
    session.clear(); flash("Logged out.","success"); return redirect(url_for("index"))

@app.post("/book/<int:house_id>")
@login_required("tenant")
def book(house_id):
    db=get_db(); house=db.execute("SELECT * FROM houses WHERE id=?",(house_id,)).fetchone()
    if not house: abort(404)
    if house["status"]!="available": flash("This house is not available.","error"); return redirect(url_for("house_detail",house_id=house_id))
    exists=db.execute("SELECT 1 FROM bookings WHERE house_id=? AND tenant_id=? AND status IN('pending','approved')",(house_id,g.user["id"])).fetchone()
    if exists: flash("You already have an active booking for this house.","error"); return redirect(url_for("tenant_dashboard"))
    move_in=request.form.get("move_in") or date.today().isoformat()
    try:
        date.fromisoformat(move_in); months=max(1,min(24,int(request.form.get("months",1))))
    except ValueError:
        flash("Enter a valid move-in date and duration.","error"); return redirect(url_for("house_detail",house_id=house_id))
    db.execute("INSERT INTO bookings(house_id,tenant_id,move_in,months) VALUES(?,?,?,?)",(house_id,g.user["id"],move_in,months))
    db.commit(); flash("Booking request sent to the landlord.","success"); return redirect(url_for("tenant_dashboard"))

@app.post("/bookings/<int:booking_id>/cancel")
@login_required("tenant")
def cancel_booking(booking_id):
    db=get_db(); b=db.execute("SELECT * FROM bookings WHERE id=? AND tenant_id=?",(booking_id,g.user["id"])).fetchone()
    if not b: abort(404)
    if b["status"] not in ("pending","approved"): flash("This booking can no longer be cancelled.","error")
    else:
        db.execute("UPDATE bookings SET status='cancelled' WHERE id=?",(booking_id,))
        if b["status"]=="approved": db.execute("UPDATE houses SET status='available' WHERE id=?",(b["house_id"],))
        db.commit(); flash("Booking cancelled.","success")
    return redirect(url_for("tenant_dashboard"))

@app.post("/pay/<int:booking_id>")
@login_required("tenant")
def pay(booking_id):
    db=get_db(); b=db.execute("""SELECT b.*,h.rent,h.landlord_id FROM bookings b JOIN houses h ON h.id=b.house_id
                                WHERE b.id=? AND b.tenant_id=?""",(booking_id,g.user["id"])).fetchone()
    if not b: abort(404)
    if b["status"]!="approved": flash("You can only pay for an approved booking.","error"); return redirect(url_for("tenant_dashboard"))
    period=request.form.get("period","")
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])",period): flash("Rent period must be YYYY-MM.","error"); return redirect(url_for("tenant_dashboard"))
    method=request.form.get("method","cash")
    if method not in ("cash","bank","mobile"): method="cash"
    try:
        cur=db.execute("INSERT INTO payments(booking_id,tenant_id,house_id,period,amount,method) VALUES(?,?,?,?,?,?)",
                       (booking_id,g.user["id"],b["house_id"],period,b["rent"],method))
        db.execute("INSERT INTO taxes(payment_id,landlord_id,rate,amount) VALUES(?,?,?,?)",
                   (cur.lastrowid,b["landlord_id"],TAX_RATE,round(b["rent"]*TAX_RATE,2)))
        db.execute("UPDATE houses SET status='occupied' WHERE id=?",(b["house_id"],))
        db.commit(); flash(f"Payment of {b['rent']:.2f} recorded. Tax: {b['rent']*TAX_RATE:.2f}.","success")
    except sqlite3.IntegrityError:
        db.rollback(); flash("A payment for this booking and period has already been recorded.","error")
    return redirect(url_for("tenant_dashboard"))

@app.post("/complaints")
@login_required("tenant")
def add_complaint():
    try: house_id=int(request.form["house_id"])
    except (KeyError,ValueError): abort(400)
    allowed=get_db().execute("SELECT 1 FROM bookings WHERE house_id=? AND tenant_id=? AND status='approved'",(house_id,g.user["id"])).fetchone()
    if not allowed: abort(403)
    subject=request.form.get("subject","").strip(); message=request.form.get("message","").strip()
    if not subject or not message or len(subject)>120 or len(message)>3000: flash("Subject and message are required (maximum 120 and 3000 characters).","error")
    else:
        get_db().execute("INSERT INTO complaints(tenant_id,house_id,subject,message) VALUES(?,?,?,?)",(g.user["id"],house_id,subject,message))
        get_db().commit(); flash("Complaint submitted.","success")
    return redirect(url_for("tenant_dashboard"))

@app.route("/tenant")
@login_required("tenant")
def tenant_dashboard():
    db=get_db(); uid=g.user["id"]
    bookings=db.execute("""SELECT b.*,h.title,h.city,h.rent,u.name AS landlord_name,u.phone AS landlord_phone
                           FROM bookings b JOIN houses h ON h.id=b.house_id JOIN users u ON u.id=h.landlord_id
                           WHERE b.tenant_id=? ORDER BY b.created_at DESC""",(uid,)).fetchall()
    payments=db.execute("SELECT p.*,h.title FROM payments p JOIN houses h ON h.id=p.house_id WHERE p.tenant_id=? ORDER BY p.paid_on DESC",(uid,)).fetchall()
    complaints=db.execute("SELECT c.*,h.title FROM complaints c JOIN houses h ON h.id=c.house_id WHERE c.tenant_id=? ORDER BY c.created_at DESC",(uid,)).fetchall()
    rented=db.execute("SELECT DISTINCT h.id,h.title FROM bookings b JOIN houses h ON h.id=b.house_id WHERE b.tenant_id=? AND b.status='approved'",(uid,)).fetchall()
    return render_template("tenant.html",bookings=bookings,payments=payments,complaints=complaints,rented=rented,today=date.today().strftime("%Y-%m"))

@app.route("/landlord")
@login_required("landlord")
def landlord_dashboard():
    db=get_db(); uid=g.user["id"]
    houses=db.execute("SELECT * FROM houses WHERE landlord_id=? ORDER BY id DESC",(uid,)).fetchall()
    house_media={h["id"]:db.execute("SELECT * FROM house_media WHERE house_id=? ORDER BY id",(h["id"],)).fetchall() for h in houses}
    bookings=db.execute("""SELECT b.*,h.title,h.rent,u.name AS tenant_name,u.phone AS tenant_phone
                           FROM bookings b JOIN houses h ON h.id=b.house_id JOIN users u ON u.id=b.tenant_id
                           WHERE h.landlord_id=? ORDER BY b.created_at DESC""",(uid,)).fetchall()
    payments=db.execute("""SELECT p.*,h.title,u.name AS tenant_name FROM payments p JOIN houses h ON h.id=p.house_id
                           JOIN users u ON u.id=p.tenant_id WHERE h.landlord_id=? ORDER BY p.paid_on DESC""",(uid,)).fetchall()
    taxes=db.execute("""SELECT t.*,p.period,h.title FROM taxes t JOIN payments p ON p.id=t.payment_id
                        JOIN houses h ON h.id=p.house_id WHERE t.landlord_id=? ORDER BY t.id DESC""",(uid,)).fetchall()
    complaints=db.execute("""SELECT c.*,h.title,u.name AS tenant_name FROM complaints c JOIN houses h ON h.id=c.house_id
                             JOIN users u ON u.id=c.tenant_id WHERE h.landlord_id=? ORDER BY c.created_at DESC""",(uid,)).fetchall()
    stats={"houses":len(houses),"occupied":sum(h["status"]!="available" for h in houses),
           "income":sum(p["amount"] for p in payments),"tax":sum(t["amount"] for t in taxes),
           "open_complaints":sum(c["status"]!="resolved" for c in complaints)}
    return render_template("landlord.html",houses=houses,house_media=house_media,bookings=bookings,payments=payments,taxes=taxes,complaints=complaints,stats=stats,today=date.today().strftime("%Y-%m"))

@app.post("/houses")
@login_required("landlord")
def add_house():
    f=request.form
    try:
        rent=float(f.get("rent","")); bedrooms=int(f.get("bedrooms") or 1); bathrooms=int(f.get("bathrooms") or 1)
    except ValueError: flash("Rent, bedrooms and bathrooms must be valid numbers.","error"); return redirect(url_for("landlord_dashboard"))
    title=f.get("title","").strip()
    if not title or rent<=0 or bedrooms<1 or bathrooms<1: flash("Enter a title, positive rent and valid room counts.","error"); return redirect(url_for("landlord_dashboard"))
    db=get_db()
    cur=db.execute("""INSERT INTO houses(landlord_id,title,description,address,city,rent,bedrooms,bathrooms)
                      VALUES(?,?,?,?,?,?,?,?)""",(g.user["id"],title,f.get("description","").strip(),f.get("address","").strip(),f.get("city","").strip(),rent,bedrooms,bathrooms))
    house_id=cur.lastrowid; db.commit()
    try:
        save_uploads(request.files.getlist("photos")+request.files.getlist("videos"),house_id)
    except (ValueError,OSError) as e:
        flash(f"House was created, but media upload failed: {e}","error")
    else: flash("House and media saved successfully.","success")
    return redirect(url_for("landlord_dashboard"))

@app.post("/houses/<int:house_id>/media")
@login_required("landlord")
def upload_house_media(house_id):
    owned_house(house_id)
    try:
        save_uploads(request.files.getlist("photos")+request.files.getlist("videos"),house_id)
        flash("Media uploaded successfully.","success")
    except (ValueError,OSError) as e: flash(str(e),"error")
    return redirect(url_for("landlord_dashboard"))

@app.post("/media/<int:media_id>/delete")
@login_required("landlord")
def delete_media(media_id):
    db=get_db()
    row=db.execute("""SELECT m.*,h.landlord_id FROM house_media m JOIN houses h ON h.id=m.house_id WHERE m.id=?""",(media_id,)).fetchone()
    if not row: abort(404)
    if row["landlord_id"]!=g.user["id"]: abort(403)
    db.execute("DELETE FROM house_media WHERE id=?",(media_id,)); db.commit()
    (UPLOAD_DIR/row["filename"]).unlink(missing_ok=True)
    flash("Media deleted.","success"); return redirect(url_for("landlord_dashboard"))

@app.post("/houses/<int:house_id>/delete")
@login_required("landlord")
def delete_house(house_id):
    db=get_db(); house=owned_house(house_id)
    active=db.execute("SELECT 1 FROM bookings WHERE house_id=? AND status IN('pending','approved')",(house_id,)).fetchone()
    if active: flash("Cannot delete a house with pending or approved bookings.","error"); return redirect(url_for("landlord_dashboard"))
    names=[r["filename"] for r in db.execute("SELECT filename FROM house_media WHERE house_id=?",(house_id,))]
    db.execute("DELETE FROM houses WHERE id=?",(house_id,)); db.commit()
    for name in names: (UPLOAD_DIR/name).unlink(missing_ok=True)
    flash("House deleted.","success"); return redirect(url_for("landlord_dashboard"))

@app.post("/bookings/<int:booking_id>/<action>")
@login_required("landlord")
def booking_action(booking_id,action):
    if action not in ("approve","reject"): abort(404)
    db=get_db()
    b=db.execute("""SELECT b.*,h.landlord_id,h.status AS house_status FROM bookings b JOIN houses h ON h.id=b.house_id WHERE b.id=?""",(booking_id,)).fetchone()
    if not b: abort(404)
    if b["landlord_id"]!=g.user["id"]: abort(403)
    if b["status"]!="pending": flash("Only pending bookings can be changed.","error"); return redirect(url_for("landlord_dashboard"))
    if action=="approve":
        if b["house_status"]!="available": flash("That house is already booked or occupied.","error"); return redirect(url_for("landlord_dashboard"))
        db.execute("UPDATE bookings SET status='approved' WHERE id=?",(booking_id,))
        db.execute("UPDATE houses SET status='booked' WHERE id=?",(b["house_id"],))
        db.execute("UPDATE bookings SET status='rejected' WHERE house_id=? AND id!=? AND status='pending'",(b["house_id"],booking_id))
        flash("Booking approved; other pending requests rejected.","success")
    else: db.execute("UPDATE bookings SET status='rejected' WHERE id=?",(booking_id,)); flash("Booking rejected.","success")
    db.commit(); return redirect(url_for("landlord_dashboard"))

@app.post("/complaints/<int:complaint_id>/respond")
@login_required("landlord")
def respond_complaint(complaint_id):
    db=get_db()
    c=db.execute("SELECT c.*,h.landlord_id FROM complaints c JOIN houses h ON h.id=c.house_id WHERE c.id=?",(complaint_id,)).fetchone()
    if not c: abort(404)
    if c["landlord_id"]!=g.user["id"]: abort(403)
    response=request.form.get("response","").strip(); status=request.form.get("status","in_progress")
    if status not in ("open","in_progress","resolved"): status="in_progress"
    resolved=datetime.now().isoformat(timespec="seconds") if status=="resolved" else None
    db.execute("UPDATE complaints SET response=?,status=?,resolved_at=? WHERE id=?",(response,status,resolved,complaint_id))
    db.commit(); flash("Complaint updated.","success"); return redirect(url_for("landlord_dashboard"))

@app.errorhandler(403)
def forbidden(e): return render_template("base.html",error="403 — You are not allowed to do that."),403
@app.errorhandler(404)
def not_found(e): return render_template("base.html",error="404 — Page not found."),404
@app.errorhandler(400)
def bad_request(e): return render_template("base.html",error="400 — Invalid request. Refresh the page and try again."),400
@app.errorhandler(413)
def too_large(e): return render_template("base.html",error="Upload too large. Maximum request size is 100 MB."),413

def seed():
    with sqlite3.connect(DATABASE) as con:
        if con.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
            print("Users already exist — skipping demo seed."); return
        cur=con.execute("INSERT INTO users(name,email,password,role,phone) VALUES(?,?,?,?,?)",
            ("Demo Landlord","landlord@demo.com",generate_password_hash("demo12345"),"landlord","0700000001"))
        landlord_id=cur.lastrowid
        con.execute("INSERT INTO users(name,email,password,role,phone) VALUES(?,?,?,?,?)",
            ("Demo Tenant","tenant@demo.com",generate_password_hash("demo12345"),"tenant","0700000002"))
        con.execute("""INSERT INTO houses(landlord_id,title,description,address,city,rent,bedrooms,bathrooms)
                       VALUES(?,?,?,?,?,?,?,?)""",(landlord_id,"2-Bedroom Apartment","Spacious flat with parking.","12 Riverside Drive","Nairobi",25000,2,1))
        con.execute("""INSERT INTO houses(landlord_id,title,description,address,city,rent,bedrooms,bathrooms)
                       VALUES(?,?,?,?,?,?,?,?)""",(landlord_id,"Bedsitter near Campus","Water and Wi-Fi included.","5 College Road","Nairobi",9000,1,1))
    print("Demo accounts: landlord@demo.com / tenant@demo.com — password: demo12345")

init_db()
if __name__=="__main__":
    import sys
    if "--seed" in sys.argv: seed()
    app.run(debug=os.environ.get("FLASK_DEBUG")=="1")
