from datetime import datetime
from functools import wraps
from io import BytesIO
import qrcode
from flask import Blueprint, render_template, request, redirect, url_for, flash, send_file, abort, Response
from flask_login import login_user, logout_user, login_required, current_user
from sqlalchemy import text
from campus import db
from campus.models import User, Venue, TimetableEntry, Announcement, AttendanceSession, Attendance
from campus.seed import DEPARTMENTS, DEPARTMENT_SEMESTERS
from campus.services import (
    create_attendance_session,
    mark_attendance,
    create_announcement,
    announcement_matches,
    schedule_weekly_slot,
    import_cit_timetable,
)

main_bp = Blueprint("main", __name__)
auth_bp = Blueprint("auth", __name__)

ALLOWED_EMAIL_DOMAIN = "@cambridge.edu.in"
_schema_checked = False


@main_bp.before_app_request
def _ensure_schema_columns():
    global _schema_checked
    if _schema_checked:
        return
    try:
        db.session.execute(text("ALTER TABLE user ADD COLUMN approved BOOLEAN NOT NULL DEFAULT 1"))
        db.session.commit()
    except Exception:
        db.session.rollback()
    _schema_checked = True


def roles_required(*roles):
    def decorate(fn):
        @wraps(fn)
        @login_required
        def wrapped(*args, **kwargs):
            if current_user.role not in roles:
                abort(403)
            return fn(*args, **kwargs)
        return wrapped
    return decorate


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").lower().strip()
        user = User.query.filter_by(email=email).first()
        if user and user.check_password(request.form.get("password", "")):
            if not user.approved:
                flash("Your account is awaiting administrator approval before you can access CampusCIT.", "error")
                return render_template("login.html")
            login_user(user)
            next_page = request.args.get("next")
            if next_page and next_page.startswith("/"):
                return redirect(next_page)
            return redirect(url_for("main.dashboard"))
        flash("Email or password is incorrect.", "error")
    return render_template("login.html")


@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").lower().strip()
        password = request.form.get("password", "")
        role = request.form.get("role", "").strip()
        department = request.form.get("department", "").strip()
        semester = request.form.get("semester", "").strip() if role == "student" else None
        section = request.form.get("section", "").strip().upper() if role == "student" else None

        if not all([name, email, password, role, department]):
            flash("Please fill in all required fields.", "error")
        elif not email.endswith(ALLOWED_EMAIL_DOMAIN):
            flash(f"Only official college email IDs ending with {ALLOWED_EMAIL_DOMAIN} are allowed.", "error")
        elif role not in ("student", "faculty", "hod", "hod_assistant"):
            flash("Invalid institutional role selected.", "error")
        elif role == "student" and (not semester or not section):
            flash("Students must select their semester and section.", "error")
        elif User.query.filter_by(email=email).first():
            flash("An account with this college email ID already exists.", "error")
        else:
            new_user = User(
                name=name,
                email=email,
                role=role,
                department=department,
                semester=semester,
                section=section,
                approved=False,
            )
            new_user.set_password(password)
            db.session.add(new_user)
            db.session.commit()
            flash("Registration submitted. You can sign in once the Campus Administrator approves your college ID.", "success")
            return redirect(url_for("auth.login"))

    return render_template("register.html", departments=DEPARTMENTS, department_semesters=DEPARTMENT_SEMESTERS)


@auth_bp.route("/logout")
@login_required
def logout():
    logout_user()
    return redirect(url_for("auth.login"))


@main_bp.route("/")
def home():
    if current_user.is_authenticated:
        return redirect(url_for("main.dashboard"))
    return redirect(url_for("auth.login"))


@main_bp.route("/users", methods=["GET"])
@roles_required("admin")
def manage_users():
    pending_users = User.query.filter_by(approved=False).order_by(User.id.desc()).all()
    active_users = User.query.filter_by(approved=True).order_by(User.role, User.name).all()
    return render_template("users_manage.html", pending_users=pending_users, active_users=active_users)


@main_bp.route("/users/approve/<int:user_id>", methods=["POST"])
@roles_required("admin")
def approve_user(user_id):
    user = User.query.get_or_404(user_id)
    user.approved = True
    db.session.commit()
    flash(f"Approved {user.name} ({user.email}) for {user.role.replace('_', ' ').title()} access.", "success")
    return redirect(url_for("main.manage_users"))


@main_bp.route("/users/reject/<int:user_id>", methods=["POST"])
@roles_required("admin")
def reject_user(user_id):
    user = User.query.get_or_404(user_id)
    if user.id == current_user.id:
        flash("You cannot remove your own active administrator account.", "error")
        return redirect(url_for("main.manage_users"))
    db.session.delete(user)
    db.session.commit()
    flash(f"Removed account for {user.email}.", "success")
    return redirect(url_for("main.manage_users"))


@main_bp.route("/dashboard")
@login_required
def dashboard():
    now = datetime.now()
    base_query = TimetableEntry.query
    active_sessions = []

    if current_user.role == "faculty":
        clean_name = current_user.name.replace("Dr.", "").replace("Prof.", "").replace("Mr.", "").replace("Ms.", "").strip()
        base_query = base_query.filter(
            (TimetableEntry.faculty_name.contains(current_user.name)) |
            (TimetableEntry.faculty_name.contains(clean_name))
        )

    elif current_user.role == "student":
        base_query = base_query.filter(
            TimetableEntry.department == current_user.department,
            TimetableEntry.semester == current_user.semester,
            TimetableEntry.section == current_user.section,
        )
        active_sessions = AttendanceSession.query.filter(
            AttendanceSession.active == True,
            AttendanceSession.expires_at > datetime.utcnow(),
            AttendanceSession.department == current_user.department,
            AttendanceSession.semester == current_user.semester,
            AttendanceSession.section == current_user.section,
        ).order_by(AttendanceSession.id.desc()).all()
    elif current_user.role in ("hod", "hod_assistant") and current_user.department:
        base_query = base_query.filter(TimetableEntry.department == current_user.department)

    weekly_entries = base_query.order_by(TimetableEntry.day_of_week, TimetableEntry.start_time).all()
    live = [e for e in weekly_entries if e.is_live_at(now)]
    today_entries = [e for e in weekly_entries if e.day_of_week == now.weekday()]

    venues = Venue.query.filter_by(active=True).order_by(Venue.block, Venue.name).all()
    announcements = [a for a in Announcement.query.order_by(Announcement.created_at.desc()).all()
                     if announcement_matches(a, current_user)][:5]
    if current_user.role == "student":
        attendance_count = Attendance.query.filter_by(student_id=current_user.id).count()
    else:
        attendance_count = Attendance.query.count()

    return render_template("dashboard.html", now=now, weekly_entries=weekly_entries,
                           today_entries=today_entries, live=live,
                           active_sessions=active_sessions, venues=venues,
                           announcements=announcements, attendance_count=attendance_count,
                           departments=DEPARTMENTS)


@main_bp.route("/timetable-manage", methods=["GET", "POST"])
@roles_required("hod", "hod_assistant", "admin")
def timetable_manage():
    scoped_dept = None if current_user.role == "admin" else current_user.department

    if request.method == "POST":
        action = request.form.get("action")

        if action == "upload_csv":
            tt_file = request.files.get("timetable_csv")
            if not tt_file or not tt_file.filename:
                flash("Please select your CIT timetable (.pdf, image, .xlsx, or .csv) file.", "error")
            else:
                dept_target = scoped_dept or request.form.get("upload_department", "CSE")
                created, errors = import_cit_timetable(
                    tt_file.filename, tt_file.read(), dept_target, author_name=current_user.name
                )
                if created:
                    flash(f"Timetable extracted ({created} weekly slots) and live circular published to students.", "success")
                for err in errors[:5]:
                    flash(err, "error")
            return redirect(url_for("main.timetable_manage"))


        dept = scoped_dept or request.form.get("department", "").strip()
        semester = request.form.get("semester", "").strip()
        section = request.form.get("section", "").strip()
        day_of_week = request.form.get("day_of_week", "").strip()
        start_time = request.form.get("start_time", "").strip()
        end_time = request.form.get("end_time", "").strip()
        course_code = request.form.get("course_code", "").strip()
        subject = request.form.get("subject", "").strip()
        faculty_name = request.form.get("faculty_name", "").strip()
        venue_id = request.form.get("venue_id", "").strip()

        if not all([dept, semester, section, day_of_week, start_time, end_time, subject, faculty_name, venue_id]):
            flash("Please fill in all weekly slot fields.", "error")
        else:
            ok, msg = schedule_weekly_slot(
                dept, semester, section, int(day_of_week), start_time, end_time,
                subject, faculty_name, int(venue_id), course_code=course_code
            )
            flash(msg, "success" if ok else "error")
        return redirect(url_for("main.timetable_manage"))

    venues = Venue.query.filter_by(active=True).order_by(Venue.block, Venue.floor, Venue.name).all()
    faculty_q = User.query.filter_by(role="faculty", approved=True)
    if scoped_dept:
        faculty_q = faculty_q.filter_by(department=scoped_dept)
    faculty_list = faculty_q.order_by(User.name).all()

    sched_q = TimetableEntry.query
    if scoped_dept:
        sched_q = sched_q.filter_by(department=scoped_dept)
    weekly_entries = sched_q.order_by(TimetableEntry.semester, TimetableEntry.section, TimetableEntry.day_of_week, TimetableEntry.start_time).all()

    return render_template(
        "timetable_manage.html",
        venues=venues,
        faculty_list=faculty_list,
        weekly_entries=weekly_entries,
        departments=DEPARTMENTS,
        department_semesters=DEPARTMENT_SEMESTERS,
        scoped_dept=scoped_dept,
    )


@main_bp.route("/timetable-manage/sample-csv")
@roles_required("hod", "hod_assistant", "admin")
def timetable_sample_csv():
    dept = current_user.department or "CSE"
    sem = "I" if dept == "Basic Science" else "V"
    room = "201" if dept == "Basic Science" else ("101" if dept in ("MCA", "MBA") else "202")
    today_str = datetime.now().strftime("%d-%m-%Y")

    sample = (
        f"Wef: {today_str},Semester: {sem},Section: B,Room No: {room},Class Teacher: Mr. Sunil Kumar K N\n"
        "Timings / Day,8.30- 9.25 AM,9.25-10.20 AM,10.20-10.40 AM,10.40-11.35 AM,11.35-12.30 PM,12.30-1.10 PM,1.10-2.05 PM,2.05-3.00 PM,3.00-3.55 PM\n"
        "Monday,CS303: SM,CS301: KVR,Tea Break,CS304: SK,CS304: SK,Lunch Break,CS304: SK,RM306: PD,CV307: MKH\n"
        "Tuesday,CS315: JN,RM306: PD,Tea Break,CS301: KVR,CS305A: AHA,Lunch Break,CS303: SM,CS305A: AHA,LIBRARY\n"
        "Wednesday,CV324: VKS,CS315: JN,Tea Break,CS303: SM,CS304: SK,Lunch Break,CS301: KVR,CS302: KVR,CS302: KVR\n"
        "Thursday,CS304: SK,CV324: VKS,Tea Break,CS315: JN,RM306: PD,Lunch Break,CS301: KVR,NS308: RS,NS308: RS\n"
        "Friday,Training and Placement,Training and Placement,Tea Break,CS303: SM,CS303: SM,Lunch Break,CV324: VKS,CS305A: AHA,COUNSELLING\n"
        "\n"
        "Course code,Course Name,Faculty Name,Course code,Course Name,Faculty Name\n"
        "CS301,Machine Learning,Ms. Kavya V R (KVR),CS315,Data Science with Visualization,Ms. Jayashree N (JN)\n"
        "CS302,Machine Learning Laboratory,Ms. Kavya V R (KVR),CV324,Environmental Protection,Mr. Vinay Kumar S (VKS)\n"
        "CS303,Computer Networks,Mr. Santosh M (SM),RM306,Research Methodology and IPR,Dr. Priyanka Desai (PD)\n"
        "CS304,Database Management Systems,Mr. Sunil Kumar K N (SK),CV307,Environmental Studies,Ms. Meghana K H (MKH)\n"
        "CS305A,Software Design Studio,Ms. Asma Taj H A (AHA),NS308,National Service Scheme,Dr. Ravishankar (RS)\n"
    )
    return Response(
        sample,
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=cit_timetable_template.csv"},
    )


@main_bp.route("/timetable-manage/delete/<int:entry_id>", methods=["POST"])
@roles_required("hod", "hod_assistant", "admin")
def timetable_delete(entry_id):
    entry = TimetableEntry.query.get_or_404(entry_id)
    if current_user.role != "admin" and entry.department != current_user.department:
        abort(403)
    db.session.delete(entry)
    db.session.commit()
    flash("Weekly slot removed.", "success")
    return redirect(url_for("main.timetable_manage"))


@main_bp.route("/venues", methods=["GET", "POST"])
@login_required
def venues():
    if request.method == "POST":
        if current_user.role not in ("faculty", "hod", "hod_assistant", "admin"):
            abort(403)
        venue_id = int(request.form.get("venue_id", 0))
        department = request.form.get("department", current_user.department or "ISE").strip()
        semester = request.form.get("semester", "5th").strip()
        section = request.form.get("section", "A").strip().upper()
        day_of_week = int(request.form.get("day_of_week", 0))
        start_time = request.form.get("start_time", "").strip()
        end_time = request.form.get("end_time", "").strip()
        subject = request.form.get("subject", "").strip()

        if not all([venue_id, department, semester, section, start_time, end_time, subject]):
            flash("Please complete all venue booking fields.", "error")
        else:
            ok, msg = schedule_weekly_slot(
                department=department,
                semester=semester,
                section=section,
                day_of_week=day_of_week,
                start_time=start_time,
                end_time=end_time,
                subject=f"[Booked] {subject}",
                faculty_name=current_user.name,
                venue_id=venue_id,
            )
            flash(
                "Venue booked and locked against timetable clashes." if ok else msg,
                "success" if ok else "error",
            )
        return redirect(url_for("main.venues"))

    all_venues = Venue.query.filter_by(active=True).order_by(Venue.block, Venue.floor, Venue.name).all()
    now = datetime.now()
    all_entries = TimetableEntry.query.order_by(TimetableEntry.day_of_week, TimetableEntry.start_time).all()

    live_by_venue = {}
    bookings_by_venue = {v.id: [] for v in all_venues}
    for e in all_entries:
        if e.venue_id in bookings_by_venue:
            bookings_by_venue[e.venue_id].append(e)
        if e.is_live_at(now):
            live_by_venue[e.venue_id] = e

    return render_template(
        "venues.html",
        venues=all_venues,
        live_by_venue=live_by_venue,
        bookings_by_venue=bookings_by_venue,
        departments=DEPARTMENTS,
        now=now,
    )
@main_bp.route("/venues/calibrate/<int:venue_id>", methods=["POST"])
@roles_required("faculty", "hod", "hod_assistant", "admin")
def venue_calibrate(venue_id):
    venue = Venue.query.get_or_404(venue_id)
    lat = request.form.get("latitude", "").strip()
    lon = request.form.get("longitude", "").strip()
    if not lat or not lon:
        flash("Could not read GPS coordinates from your device.", "error")
        return redirect(url_for("main.venues"))
    venue.latitude = float(lat)
    venue.longitude = float(lon)
    db.session.commit()
    flash(f"Updated GPS pin for {venue.block} – {venue.name} ({venue.latitude:.6f}, {venue.longitude:.6f}).", "success")
    return redirect(url_for("main.venues"))




@main_bp.route("/announcements", methods=["GET", "POST"])
@login_required
def announcements():
    if request.method == "POST":
        if current_user.role not in ("admin", "faculty", "hod", "hod_assistant"):
            abort(403)
        required = ["title", "body", "audience_type", "priority"]
        if not all(request.form.get(k, "").strip() for k in required):
            flash("Please complete all required fields.", "error")
        else:
            create_announcement(current_user, request.form)
            flash("Announcement published.", "success")
            return redirect(url_for("main.announcements"))
    items = [a for a in Announcement.query.order_by(Announcement.created_at.desc()).all()
             if announcement_matches(a, current_user)]
    return render_template("announcements.html", items=items)


@main_bp.route("/attendance", methods=["GET", "POST"])
@roles_required("faculty", "hod", "admin")
def attendance():
    if request.method == "POST":
        fields = ["department", "semester", "section", "subject", "venue_id"]
        if not all(request.form.get(k, "").strip() for k in fields):
            flash("Complete all session details.", "error")
        elif request.form.get("semester") not in DEPARTMENT_SEMESTERS.get(request.form.get("department"), ["3rd", "5th", "7th"]):
            flash("The selected semester is not available for this department.", "error")
        else:
            session = create_attendance_session(current_user, request.form)
            flash("Attendance session created. QR is valid for five minutes.", "success")
            return redirect(url_for("main.session_detail", session_id=session.id))

    venues = Venue.query.filter_by(active=True).all()
    my_slots = TimetableEntry.query.filter(
        TimetableEntry.faculty_name.contains(current_user.name)
    ).order_by(TimetableEntry.day_of_week, TimetableEntry.start_time).all()
    return render_template("attendance_create.html", venues=venues, my_slots=my_slots,
                           departments=DEPARTMENTS, department_semesters=DEPARTMENT_SEMESTERS)


@main_bp.route("/attendance/session/<int:session_id>")
@roles_required("faculty", "hod", "admin")
def session_detail(session_id):
    session = AttendanceSession.query.get_or_404(session_id)
    if current_user.role != "admin" and session.faculty_id != current_user.id:
        abort(403)
    count = Attendance.query.filter_by(session_id=session.id).count()
    return render_template("session_detail.html", session=session, count=count)


@main_bp.route("/attendance/qr/<int:session_id>")
@roles_required("faculty", "hod", "admin")
def attendance_qr(session_id):
    session = AttendanceSession.query.get_or_404(session_id)
    if current_user.role != "admin" and session.faculty_id != current_user.id:
        abort(403)
    url = request.host_url.rstrip("/") + url_for("main.attendance_mark", token=session.token)
    img = qrcode.make(url)
    buffer = BytesIO()
    img.save(buffer, format="PNG")
    buffer.seek(0)
    return send_file(buffer, mimetype="image/png")


@main_bp.route("/attendance/mark/<token>", methods=["GET", "POST"])
@roles_required("student")
def attendance_mark(token):
    session = AttendanceSession.query.filter_by(token=token, active=True).first_or_404()
    if request.method == "POST":
        ok, message = mark_attendance(
            current_user,
            token,
            request.form.get("latitude"),
            request.form.get("longitude"),
            request.form.get("accuracy"),
        )
        flash(message, "success" if ok else "error")
        if ok:
            return redirect(url_for("main.dashboard"))
    return render_template("attendance_mark.html", session=session)



@main_bp.route("/my-attendance")
@roles_required("student")
def my_attendance():
    records = Attendance.query.filter_by(student_id=current_user.id).order_by(Attendance.marked_at.desc()).all()
    return render_template("my_attendance.html", records=records)
