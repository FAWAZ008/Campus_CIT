# CampusOS — Smart Campus Management System

A modular prototype for Cambridge Institute of Technology. This repository contains **demonstration data**, not real institutional records.

## Run locally

1. Install Python 3.10+.
2. Create and activate a virtual environment.
3. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
4. Copy `.env.example` to `.env` and change `SECRET_KEY`.
5. Start:
   ```bash
   python run.py
   ```
6. Open http://127.0.0.1:5000

## Demo accounts

| Role | Email | Password |
|---|---|---|
| Administrator | admin@campusos.demo | CampusOS@123 |
| Faculty | faculty@campusos.demo | CampusOS@123 |
| Student | student@campusos.demo | CampusOS@123 |

Change these credentials before any public deployment.

## Current prototype scope

- Role-aware dashboards
- DKM and SMV block / department / semester / section hierarchy
- Live venue board and timetable
- Targeted announcements
- Faculty-created QR attendance sessions
- Student attendance submission with browser location check when venue coordinates are configured

## Important limitations

- Demo venue coordinates are intentionally not populated. Configure real, authorized classroom coordinates before testing geofencing. For a local prototype, use the Flask shell or a controlled database update to set `Venue.latitude` and `Venue.longitude`; never guess or publish private classroom coordinates.
- Browser GPS indoors can be inaccurate; a 10 m radius is not a reliable sole proof of presence.
- QR + location is not tamper-proof. Use short-lived tokens, authentication and server-side checks.
- Facial recognition is **not implemented** in this prototype. Do not collect biometric data without a clear legal basis, informed consent, secure handling and an alternative attendance route.
- This is a prototype, not a production-ready institutional system. Before deployment, add HTTPS, rate limiting, CSRF protection, secure secret management, backups, audit logging, privacy notices and institution-approved identity verification.

## Module 3 concepts represented

- **General-purpose modules:** reusable campus configuration and announcement targeting.
- **Generality / information hiding:** services expose focused operations while hiding persistence and validation details.
- **Pass-through methods:** avoid forwarding-only wrappers; route handlers call the service that owns the operation.
- **Interface duplication:** shared navigation and shared service contracts reduce duplicate interfaces.
- **Decorators:** Flask-Login's `login_required` and the local `roles_required` decorator guard routes.
- **Interface vs implementation:** routes call service functions rather than embedding database workflows.
- **Configuration parameters:** campus hierarchy and venue details are stored as data, not hard-coded into business logic.
- **Separate general-purpose and special-purpose code:** common authorization/configuration is separate from attendance-specific rules.
- **Abstract / interface / implementation:** Python service contracts and focused service implementations are illustrated in `campus/services.py`.
- **Shallow vs deep model:** the README and code comments identify a thin wrapper as shallow and the attendance service as a deeper abstraction. The garbage collector is an explanatory analogy, not a feature implemented by CampusOS.
- **Modular design:** models, services, routes and templates are separated.
- **Change amplification:** adding a department or venue is a data/configuration change rather than a code rewrite.
- **Cognitive load:** each role sees a focused navigation and dashboard.

The implementation should be reviewed against the instructor's exact slide definitions before claiming full syllabus compliance.

## Updated campus venue directory

The venue seed is idempotent: on startup it adds any newly configured spaces without deleting the prototype's other existing venues. The DKM directory now includes Basic Science rooms 201–205, 301–305 and 401–405 (Basic Science is restricted to 1st semester in the attendance form), the basement laboratories, MBA/MCA classrooms and Chanakya Seminar Hall. The SMV directory includes the specified ground through fifth-floor classrooms, labs and library.

Two repeated room labels in the supplied list were interpreted to avoid duplicate records: the repeated DKM `PHY1 LAB` was treated as `PHY2 LAB`, and the repeated MBA/MCA room `103` was interpreted as room `102`, producing rooms 101, 102 and 103. Review these two assumptions against the actual building signage before production use.
