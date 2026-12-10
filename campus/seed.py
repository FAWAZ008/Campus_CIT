from datetime import datetime
from campus import db
from campus.models import User, Venue, TimetableEntry, Announcement

DEPARTMENTS = {
    "DKM": ["Basic Science", "MCA", "MBA"],
    "SMV": ["CSE", "CSE-IoT", "CSE-DS", "AI & ML", "ISE", "ECE", "EEE", "Mechanical", "Civil"]
}

DEPARTMENT_SEMESTERS = {
    "Basic Science": ["1st"],
    "MCA": ["3rd", "5th", "7th"],
    "MBA": ["3rd", "5th", "7th"],
    "CSE": ["3rd", "5th", "7th"],
    "CSE-IoT": ["3rd", "5th", "7th"],
    "CSE-DS": ["3rd", "5th", "7th"],
    "AI & ML": ["3rd", "5th", "7th"],
    "ISE": ["3rd", "5th", "7th"],
    "ECE": ["3rd", "5th", "7th"],
    "EEE": ["3rd", "5th", "7th"],
    "Mechanical": ["3rd", "5th", "7th"],
    "Civil": ["3rd", "5th", "7th"],
}


def _venue_specs():
    specs = []

    # DKM Block — Basic Science (first semester only)
    for floor, rooms in [
        ("2nd", range(201, 206)),
        ("3rd", range(301, 306)),
        ("4th", range(401, 406)),
    ]:
        specs.extend((f"Basic Science Classroom {room}", floor, 60) for room in rooms)

    # DKM Block — underground laboratories
    specs.extend([
        ("CHEM1 LAB", "Basement", 30), ("CHEM2 LAB", "Basement", 30),
        ("PHY1 LAB", "Basement", 30), ("PHY2 LAB", "Basement", 30),
        ("C1 LAB", "Basement", 30), ("C2 LAB", "Basement", 30),
    ])

    # DKM Block — MBA and MCA shared teaching spaces
    specs.extend((f"MBA/MCA Classroom {room}", "1st", 60) for room in (101, 102, 103))
    specs.append(("Chanakya Seminar Hall", "—", 120))

    # SMV Block — Ground floor
    specs.extend((f"Classroom {room:03d}", "Ground", 60) for room in range(1, 7))
    specs.extend([("Library", "Ground", 0), ("DBMS LAB", "Ground", 40), ("LAB1", "Ground", 30)])

    # SMV Block — First floor
    specs.extend((f"Classroom {room}", "1st", 60) for room in range(101, 107))
    specs.extend((f"LAB {room}", "1st", 30) for room in (116, 118, 119))

    # SMV Block — Second floor
    specs.extend((f"Classroom {room}", "2nd", 60) for room in range(201, 207))
    specs.extend([("DSP LAB", "2nd", 30), ("EC LAB 2", "2nd", 30)])

    # SMV Block — Third and fourth floors
    for floor_num in (3, 4):
        floor = f"{floor_num}rd" if floor_num == 3 else "4th"
        specs.extend((f"Classroom {floor_num}{room:02d}", floor, 60) for room in range(1, 7))
        specs.extend([(f"LAB1 – {floor} Floor", floor, 30), (f"LAB2 – {floor} Floor", floor, 30)])

    # SMV Block — Fifth floor
    specs.extend((f"Classroom 5{room:02d}", "5th", 60) for room in range(1, 5))
    specs.extend([("LAB1 – 5th Floor", "5th", 30), (f"LAB2 – 5th Floor", "5th", 30)])

    return specs


def seed_demo_data():
    default_users = [
        ("Campus Administrator", "admin@campusos.demo", "admin", None, None, None),
        ("Dr. Ananya Rao", "faculty@campusos.demo", "faculty", "ISE", None, None),
        ("Ms. Kavya V R", "kavya@campuscit.demo", "faculty", "ISE", None, None),
        ("Dr. Suresh Kumar (HOD)", "hod.ise@campuscit.demo", "hod", "ISE", None, None),
        ("Meghana R (HOD Assistant)", "hod.asst.ise@campuscit.demo", "hod_assistant", "ISE", None, None),
        ("Demo Student (Sec A)", "student@campusos.demo", "student", "ISE", "5th", "A"),
        ("Student Sem 5 Sec B", "student.5b@campuscit.demo", "student", "ISE", "5th", "B"),
    ]
    for name, email, role, dept, sem, sec in default_users:
        if not User.query.filter_by(email=email).first():
            u = User(name=name, email=email, role=role, department=dept, semester=sem, section=sec, approved=True)
            u.set_password("CampusOS@123")
            db.session.add(u)
    db.session.flush()

    existing = {(v.block, v.name) for v in Venue.query.all()}
    for name, floor, capacity in _venue_specs():
        key = ("DKM", name) if name.startswith(("Basic Science", "CHEM", "PHY", "C1", "C2", "MBA/MCA", "Chanakya")) else ("SMV", name)
        if key not in existing:
            venue = Venue(name=name, block=key[0], floor=floor, capacity=capacity)
            db.session.add(venue)
            existing.add(key)

    db.session.flush()
    if not TimetableEntry.query.first():
        today_wd = datetime.now().weekday()
        if today_wd > 4:
            today_wd = 0
        classroom_301 = Venue.query.filter_by(block="SMV", name="Classroom 301").first()
        classroom_302 = Venue.query.filter_by(block="SMV", name="Classroom 302").first()
        if classroom_301 and classroom_302:
            db.session.add_all([
                TimetableEntry(
                    department="ISE", semester="5th", section="A",
                    day_of_week=today_wd, start_time="09:25", end_time="10:20",
                    course_code="CS301", subject="Machine Learning",
                    faculty_name="Dr. Ananya Rao", venue_id=classroom_301.id,
                    effective_from="16-09-2026"
                ),
                TimetableEntry(
                    department="CSE", semester="5th", section="B",
                    day_of_week=today_wd, start_time="10:40", end_time="11:35",
                    course_code="CS304", subject="Database Management Systems",
                    faculty_name="Prof. Karthik Hegde", venue_id=classroom_302.id,
                    effective_from="16-09-2026"
                ),
            ])

    if not Announcement.query.first():
        db.session.add(Announcement(
            title="Academic Session Schedule Active",
            body="Department timetables and classroom allocations across DKM and SMV blocks are now live.",
            audience_type="Institute", audience_value="", priority="Normal", created_by="Campus Administrator"
        ))
    db.session.commit()
