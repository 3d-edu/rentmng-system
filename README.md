# RentFlow — upgraded rent management system

RentFlow is a Flask + SQLite rental management demo for landlords and tenants.

## Features
- Tenant and landlord registration/login with hashed passwords
- House listings, search and city/rent filters
- Multiple photo and video uploads per listing
- Tenant-facing photo galleries and HTML5 video playback
- Booking requests, landlord approval/rejection and cancellation
- Simulated rent-payment records with a 10% demo tax record
- Tenant complaints and landlord responses
- Responsive interface and loading screens:
  - Home page: 5 seconds
  - Landlord dashboard: 2 seconds
  - Tenant dashboard: 1 second
- CSRF checks on POST forms, role checks, secure filenames and upload limits

## Requirements
Python 3.10 or newer.

## Install and run
```bash
python -m venv venv
# Windows:
venv\Scripts\activate
# macOS/Linux:
source venv/bin/activate

pip install -r requirements.txt
python app.py --seed
```
Open `http://127.0.0.1:5000`.

## Demo accounts
- Landlord: `landlord@demo.com`
- Tenant: `tenant@demo.com`
- Password for both: `demo12345`

The demo seed runs only when the users table is empty.

## Upload rules
- Photos: JPG, JPEG, PNG, WEBP; up to 10 per house.
- Videos: MP4, WEBM, MOV; up to 3 per house.
- Maximum combined request size: 100 MB.
- Files are stored in `static/uploads/`; database rows store generated filenames.
- Keep backups of both `rent.db` and `static/uploads/`.

## Important security notes before deployment
1. Set a long random `RENTFLOW_SECRET_KEY` environment variable. The fallback key is generated at process start and is not suitable for a multi-worker production deployment.
2. Serve the site over HTTPS and set `RENTFLOW_HTTPS=1` to enable secure session cookies.
3. Set `FLASK_DEBUG` only for local development. Debug mode is off by default.
4. Run behind a production WSGI server such as Waitress or Gunicorn; do not use Flask's development server in production.
5. Add malware scanning, stricter MIME/content inspection, rate limiting, backups and a proper payment gateway before public deployment.
6. The rent payment function only records a demo payment; it does not transfer money.
7. The 10% tax rate is a project demonstration setting, not tax advice or a statement of current legal tax obligations.

## Existing RentFlow database
The app creates the `house_media` table and indexes automatically. Existing `houses` tables are retained. Back up your old `rent.db` before upgrading.

## Project structure
```text
rentflow_upgrade/
  app.py
  requirements.txt
  README.md
  rent.db                 # created on first run
  templates/
    base.html
    index.html
    house.html
    auth.html
    tenant.html
    landlord.html
  static/
    app.js
    style.css
    uploads/              # uploaded house photos/videos
```
