from datetime import datetime
from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash
from campus import db


class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(160), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False)
    department = db.Column(db.String(80))
    semester = db.Column(db.String(20))
    section = db.Column(db.String(20))
    approved = db.Column(db.Boolean, default=True, nullable=False)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)


class Venue(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    block = db.Column(db.String(20), nullable=False)
    floor = db.Column(db.String(30), default="")
    capacity = db.Column(db.Integer, default=0)
    latitude = db.Column(db.Float, nullable=True)
    longitude = db.Column(db.Float, nullable=True)
    active = db.Column(db.Boolean, default=True)


class TimetableEntry(db.Model):
    """Persistent recurring weekly schedule slot (Monday=0 .. Saturday=5)."""
    id = db.Column(db.Integer, primary_key=True)
    department = db.Column(db.String(80), nullable=False, index=True)
    semester = db.Column(db.String(20), nullable=False, index=True)
    section = db.Column(db.String(20), nullable=False, index=True)
    day_of_week = db.Column(db.Integer, nullable=False, default=0)  # 0=Mon .. 5=Sat
    start_time = db.Column(db.String(5), nullable=False)            # "08:30" (24h HH:MM)
    end_time = db.Column(db.String(5), nullable=False)              # "09:25" (24h HH:MM)
    course_code = db.Column(db.String(40), default="")
    subject = db.Column(db.String(120), nullable=False)
    faculty_name = db.Column(db.String(200), nullable=False)
    venue_id = db.Column(db.Integer, db.ForeignKey("venue.id"), nullable=False)
    effective_from = db.Column(db.String(20), default="")
    venue = db.relationship("Venue")

    DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

    @property
    def day_name(self):
        return self.DAY_NAMES[self.day_of_week] if 0 <= self.day_of_week < 7 else "Monday"

    def is_live_at(self, dt):
        if dt.weekday() != self.day_of_week:
            return False
        now_hhmm = dt.strftime("%H:%M")
        return self.start_time <= now_hhmm <= self.end_time


class Announcement(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(160), nullable=False)
    body = db.Column(db.Text, nullable=False)
    audience_type = db.Column(db.String(30), default="Institute")
    audience_value = db.Column(db.String(100), default="")
    priority = db.Column(db.String(20), default="Normal")
    created_by = db.Column(db.String(100), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class AttendanceSession(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    token = db.Column(db.String(64), unique=True, nullable=False)
    faculty_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    department = db.Column(db.String(80), nullable=False)
    semester = db.Column(db.String(20), nullable=False)
    section = db.Column(db.String(20), nullable=False)
    subject = db.Column(db.String(100), nullable=False)
    venue_id = db.Column(db.Integer, db.ForeignKey("venue.id"), nullable=False)
    starts_at = db.Column(db.DateTime, default=datetime.utcnow)
    expires_at = db.Column(db.DateTime, nullable=False)
    radius_m = db.Column(db.Integer, default=15)
    active = db.Column(db.Boolean, default=True)
    venue = db.relationship("Venue")
    faculty = db.relationship("User")


class Attendance(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    session_id = db.Column(db.Integer, db.ForeignKey("attendance_session.id"), nullable=False)
    student_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    marked_at = db.Column(db.DateTime, default=datetime.utcnow)
    distance_m = db.Column(db.Float, nullable=True)
    session = db.relationship("AttendanceSession")
    student = db.relationship("User")
    __table_args__ = (db.UniqueConstraint("session_id", "student_id", name="unique_student_session"),)
