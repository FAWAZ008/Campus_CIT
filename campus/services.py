"""Business operations live here; routes should not duplicate these workflows."""
import csv
import gc
import json
import os
import re
import zipfile
import xml.etree.ElementTree as ET
from abc import ABC, abstractmethod
from datetime import datetime, timedelta
from io import BytesIO, StringIO
from math import radians, sin, cos, asin, sqrt
from secrets import token_urlsafe

try:
    import openpyxl
except ImportError:
    openpyxl = None

from campus import db
from campus.models import Attendance, AttendanceSession, Announcement, TimetableEntry, Venue
from campus.seed import DEPARTMENT_SEMESTERS


class DistancePolicy(ABC):
    @abstractmethod
    def distance_m(self, lat1, lon1, lat2, lon2):
        raise NotImplementedError


class HaversineDistance(DistancePolicy):
    def distance_m(self, lat1, lon1, lat2, lon2):
        r = 6371000
        dlat, dlon = radians(lat2 - lat1), radians(lon2 - lon1)
        a = sin(dlat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlon / 2) ** 2
        return 2 * r * asin(sqrt(a))


distance_policy = HaversineDistance()


def _radius_for_venue(venue):
    if not venue or not venue.name:
        return 15
    name_upper = venue.name.upper()
    if "LIBRARY" in name_upper:
        return 50
    if "LAB" in name_upper:
        return 20
    return 15


def create_attendance_session(faculty, form):
    venue_id = int(form["venue_id"])
    venue = Venue.query.get(venue_id)
    token = token_urlsafe(24)
    session = AttendanceSession(
        token=token, faculty_id=faculty.id,
        department=form["department"], semester=form["semester"],
        section=form["section"], subject=form["subject"],
        venue_id=venue_id,
        expires_at=datetime.utcnow() + timedelta(minutes=5),
        radius_m=_radius_for_venue(venue)
    )
    db.session.add(session)
    db.session.commit()
    return session


def mark_attendance(student, token, latitude, longitude, accuracy=None):
    session = AttendanceSession.query.filter_by(token=token, active=True).first()
    if not session:
        return False, "This attendance link is invalid."
    if datetime.utcnow() > session.expires_at:
        return False, "This QR session has expired."
    if (student.department, student.semester, student.section) != (
        session.department, session.semester, session.section
    ):
        return False, "This session is not assigned to your class."
    venue = session.venue
    if venue.latitude is None or venue.longitude is None:
        return False, "This venue has no verified coordinates configured. Ask your HOD or Admin to set its GPS pin from the Venues page."
    if latitude is None or longitude is None or str(latitude).strip() == "" or str(longitude).strip() == "":
        return False, "Location permission is required for this venue."

    distance = distance_policy.distance_m(
        venue.latitude, venue.longitude, float(latitude), float(longitude)
    )

    # Indoor GPS drift buffer: credit up to 25m of device-reported GPS uncertainty
    try:
        gps_accuracy = float(accuracy) if accuracy not in (None, "") else 0.0
    except (TypeError, ValueError):
        gps_accuracy = 0.0
    indoor_buffer = min(max(gps_accuracy, 0.0), 25.0)
    effective_distance = max(0.0, distance - indoor_buffer)

    if effective_distance > session.radius_m:
        return (
            False,
            f"You are {distance:.1f} m away (GPS accuracy ±{gps_accuracy:.0f} m; outside the {session.radius_m} m classroom radius)."
        )

    if Attendance.query.filter_by(session_id=session.id, student_id=student.id).first():
        return False, "Attendance has already been recorded."

    record = Attendance(session_id=session.id, student_id=student.id, distance_m=round(effective_distance, 1))
    db.session.add(record)
    db.session.commit()
    return True, f"Attendance recorded successfully ({effective_distance:.1f} m from {venue.name})."


def create_announcement(author, form):
    item = Announcement(
        title=form["title"].strip(), body=form["body"].strip(),
        audience_type=form["audience_type"], audience_value=form.get("audience_value", "").strip(),
        priority=form["priority"], created_by=author.name
    )
    db.session.add(item)
    db.session.commit()
    return item


def announcement_matches(item, user):
    if item.audience_type == "Institute":
        return True
    if item.audience_type == "Department":
        return item.audience_value == user.department
    if item.audience_type == "Semester":
        return item.audience_value == user.semester
    if item.audience_type == "Section":
        return item.audience_value == user.section
    return False


def _has_weekly_conflict(day_of_week, start_time, end_time, venue_id, faculty_name, department, semester, section):
    """Checks recurring weekly overlaps for Venue, Faculty, and Student Section."""
    section_clash = TimetableEntry.query.filter(
        TimetableEntry.department == department,
        TimetableEntry.semester == semester,
        TimetableEntry.section == section,
        TimetableEntry.day_of_week == day_of_week,
        TimetableEntry.start_time < end_time,
        TimetableEntry.end_time > start_time,
    ).first()
    if section_clash:
        return f"Class clash: {department} {semester} Sec {section} already has {section_clash.subject} in that slot."

    venue_clash = TimetableEntry.query.filter(
        TimetableEntry.venue_id == venue_id,
        TimetableEntry.day_of_week == day_of_week,
        TimetableEntry.start_time < end_time,
        TimetableEntry.end_time > start_time,
    ).first()
    if venue_clash:
        return f"Venue clash: {venue_clash.venue.block} {venue_clash.venue.name} is booked for {venue_clash.subject} ({venue_clash.department} {venue_clash.semester} {venue_clash.section})."

    for name in [n.strip() for n in faculty_name.split(",") if n.strip()]:
        if name == "Department Faculty":
            continue
        faculty_clash = TimetableEntry.query.filter(
            TimetableEntry.day_of_week == day_of_week,
            TimetableEntry.faculty_name.contains(name),
            TimetableEntry.start_time < end_time,
            TimetableEntry.end_time > start_time,
        ).first()
        if faculty_clash:
            return f"Faculty clash: {name} is already teaching {faculty_clash.subject} ({faculty_clash.department} {faculty_clash.semester} {faculty_clash.section})."
    return None


def schedule_weekly_slot(department, semester, section, day_of_week, start_time, end_time, subject, faculty_name, venue_id, course_code="", effective_from="", commit=True):
    allowed_sems = DEPARTMENT_SEMESTERS.get(department, ["3rd", "5th", "7th"])
    if semester not in allowed_sems:
        return False, f"{department} only supports {', '.join(allowed_sems)} semester."
    if end_time <= start_time:
        return False, "End time must be after start time."

    section_clean = section.strip().upper()
    clash = _has_weekly_conflict(day_of_week, start_time, end_time, venue_id, faculty_name, department, semester, section_clean)
    if clash:
        return False, clash

    entry = TimetableEntry(
        department=department,
        semester=semester,
        section=section_clean,
        day_of_week=int(day_of_week),
        start_time=start_time,
        end_time=end_time,
        course_code=course_code.strip().upper(),
        subject=subject.strip(),
        faculty_name=faculty_name.strip(),
        venue_id=venue_id,
        effective_from=effective_from.strip(),
    )
    db.session.add(entry)
    if commit:
        db.session.commit()
    return True, "Weekly class slot saved and synced to faculty and student portals."


def _col_letters_to_idx(ref):
    letters = "".join(ch for ch in ref if ch.isalpha())
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch.upper()) - ord("A") + 1)
    return idx - 1


def _read_xlsx_stdlib(file_bytes):
    with zipfile.ZipFile(BytesIO(file_bytes)) as zf:
        shared = []
        if "xl/sharedStrings.xml" in zf.namelist():
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root.findall(".//{*}si"):
                shared.append("".join(t.text or "" for t in si.findall(".//{*}t")))

        sheet_files = sorted(n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
        if not sheet_files:
            return []
        sroot = ET.fromstring(zf.read(sheet_files[0]))

        grid = {}
        max_r, max_c = 0, 0
        for row_el in sroot.findall(".//{*}sheetData/{*}row"):
            r_idx = int(row_el.attrib.get("r", 1)) - 1
            for c_el in row_el.findall("{*}c"):
                ref = c_el.attrib.get("r", "A1")
                c_idx = _col_letters_to_idx(ref)
                ctype = c_el.attrib.get("t", "")
                val = ""
                if ctype == "inlineStr":
                    val = "".join(t.text or "" for t in c_el.findall(".//{*}t"))
                else:
                    v_el = c_el.find("{*}v")
                    if v_el is not None and v_el.text is not None:
                        val = shared[int(v_el.text)] if ctype == "s" else v_el.text
                grid[(r_idx, c_idx)] = val.strip()
                max_r = max(max_r, r_idx)
                max_c = max(max_c, c_idx)

        for mc in sroot.findall(".//{*}mergeCells/{*}mergeCell"):
            ref = mc.attrib.get("ref", "")
            if ":" in ref:
                start_ref, end_ref = ref.split(":", 1)
                c1 = _col_letters_to_idx(start_ref)
                r1 = int("".join(ch for ch in start_ref if ch.isdigit())) - 1
                c2 = _col_letters_to_idx(end_ref)
                r2 = int("".join(ch for ch in end_ref if ch.isdigit())) - 1
                top_val = grid.get((r1, c1), "")
                for r in range(r1, r2 + 1):
                    for c in range(c1, c2 + 1):
                        grid[(r, c)] = top_val

        return [[grid.get((r, c), "") for c in range(max_c + 1)] for r in range(max_r + 1)]


def _read_sheet_rows(filename, file_bytes):
    if filename.lower().endswith(".xlsx"):
        if openpyxl is None:
            return _read_xlsx_stdlib(file_bytes)
        wb = openpyxl.load_workbook(BytesIO(file_bytes), data_only=True)
        ws = wb.active
        rows = []
        merged_map = {}
        for rng in ws.merged_cells.ranges:
            top_val = ws.cell(rng.min_row, rng.min_col).value
            for r in range(rng.min_row, rng.max_row + 1):
                for c in range(rng.min_col, rng.max_col + 1):
                    merged_map[(r, c)] = top_val
        for r in range(1, ws.max_row + 1):
            row_vals = []
            for c in range(1, ws.max_column + 1):
                val = merged_map.get((r, c), ws.cell(r, c).value)
                row_vals.append(str(val).strip() if val is not None else "")
            rows.append(row_vals)
        return rows
    text = file_bytes.decode("utf-8-sig")
    return [[c.strip() for c in row] for row in csv.reader(StringIO(text))]


def _roman_to_sem(val):
    mapping = {"I": "1st", "1": "1st", "III": "3rd", "3": "3rd", "V": "5th", "5": "5th", "VII": "7th", "7": "7th"}
    cleaned = val.upper().replace("SEMESTER", "").replace(":", "").strip()
    return mapping.get(cleaned, "5th")


def _parse_slot_times(slot_label):
    clean = slot_label.replace(".", ":").upper()
    m = re.search(r"(\d{1,2}):(\d{2})\s*[-–]\s*(\d{1,2}):(\d{2})", clean)
    if not m:
        return None
    sh, sm, eh, em = map(int, m.groups())
    if 1 <= sh <= 5:
        sh += 12
    if 1 <= eh <= 5:
        eh += 12
    return f"{sh:02d}:{sm:02d}", f"{eh:02d}:{em:02d}"


def _parse_timetable_raw_text(full_text):
    """Shared offline parser for extracted text from CIT PDFs or OCR'd timetable images."""
    sem_match = re.search(r"Semester\s*:\s*([IVX0-9]+)", full_text, re.I)
    sec_match = re.search(r"Section\s*:\s*([A-Z0-9]+)", full_text, re.I)
    room_match = re.search(r"Room\s*No\s*:\s*([A-Z0-9]+)", full_text, re.I)
    wef_match = re.search(r"Wef\s*:\s*([0-9\-/]+)", full_text, re.I)

    semester = _roman_to_sem(sem_match.group(1)) if sem_match else "5th"
    section = sec_match.group(1).upper() if sec_match else "A"
    room_no = room_match.group(1) if room_match else ""
    wef = wef_match.group(1) if wef_match else ""

    slot_windows = [
        ("08:30", "09:25"),
        ("09:25", "10:20"),
        ("10:40", "11:35"),
        ("11:35", "12:30"),
        ("13:10", "14:05"),
        ("14:05", "15:00"),
        ("15:00", "15:55"),
    ]

    course_map = {}
    faculty_map = {}
    for code, cname, fac_blob in re.findall(
        r"\b([A-Z]{2,4}\d{2,3}[A-Z]?)\b\s+([A-Za-z0-9 &/\-()]+?)\s+((?:Mr\.|Ms\.|Dr\.|Prof\.)[^\n]+)",
        full_text,
    ):
        course_map[code.upper()] = cname.strip()
        for fname, ini in re.findall(r"([A-Za-z.\s]+?)\s*\(([A-Za-z]+)\)", fac_blob):
            clean = " ".join(fname.replace("(L)", "").replace("(P)", "").replace("(T)", "").split())
            if clean:
                faculty_map[ini.upper()] = clean

    day_map = {"monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4}
    slots = []
    for line in full_text.splitlines():
        low = line.strip().lower()
        day_key = next((d for d in day_map if d in low[:15]), None)
        if not day_key:
            continue
        pairs = re.findall(r"\b([A-Z]{2,4}\d{2,3}[A-Z]?)\s*(?:\([LT]\))?\s*[:\-]\s*([A-Za-z,&/ ]+)", line)
        for idx, (code, raw_fac) in enumerate(pairs[: len(slot_windows)]):
            st, et = slot_windows[idx]
            inis = [x.strip().upper() for x in re.split(r"[,&/]", raw_fac) if x.strip()]
            fac_names = ", ".join(faculty_map.get(i, i) for i in inis) or "Department Faculty"
            slots.append({
                "day_of_week": day_map[day_key],
                "start_time": st,
                "end_time": et,
                "course_code": code.upper(),
                "subject": course_map.get(code.upper(), code.upper()),
                "faculty_name": fac_names,
            })

    if not slots:
        return None, "Could not detect timetable rows in the file. Make sure the image/PDF is clear or upload the .xlsx/.csv template."

    return {
        "semester": semester,
        "section": section,
        "room_no": room_no,
        "effective_from": wef,
        "slots": slots,
    }, None


_OFFLINE_OCR_ENGINE = None


def _get_low_ram_ocr():
    global _OFFLINE_OCR_ENGINE
    if _OFFLINE_OCR_ENGINE is None:
        from rapidocr_onnxruntime import RapidOCR
        _OFFLINE_OCR_ENGINE = RapidOCR(use_cls=False)
    return _OFFLINE_OCR_ENGINE


def _shrink_image_for_ocr(image_bytes: bytes, max_width: int = 900) -> bytes:
    """Downscales large timetable images to grayscale JPEG so RapidOCR stays under Render's 512MB RAM."""
    try:
        from PIL import Image
        img = Image.open(BytesIO(image_bytes)).convert("L")
        if img.width > max_width:
            ratio = max_width / float(img.width)
            img = img.resize((max_width, int(img.height * ratio)), Image.Resampling.LANCZOS)
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=80)
        data = buf.getvalue()
        img.close()
        del img, buf
        gc.collect()
        return data
    except Exception:
        return image_bytes


def _extract_timetable_offline(ext, file_bytes):
    """Zero-API-key local extractor for both PDFs and Images (.png/.jpg/.webp)."""
    if ext == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError:
            return None, "Run 'pip install pypdf' to enable offline PDF timetable parsing."
        reader = PdfReader(BytesIO(file_bytes))
        full_text = "\n".join(page.extract_text() or "" for page in reader.pages)
        if not full_text.strip():
            return None, "This PDF is a scanned image without selectable text. Upload a PNG/JPG screenshot of it instead."
        return _parse_timetable_raw_text(full_text)

    # Image OCR path (.png, .jpg, .jpeg, .webp)
    try:
        import numpy as np
        from PIL import Image
    except ImportError:
        return None, "Run 'pip install rapidocr-onnxruntime pillow' to enable offline image timetable parsing."

    small_bytes = _shrink_image_for_ocr(file_bytes, max_width=900)
    img = Image.open(BytesIO(small_bytes)).convert("RGB")
    arr = np.array(img)
    img.close()
    del img, small_bytes
    gc.collect()

    ocr = _get_low_ram_ocr()
    result, _ = ocr(arr)
    del arr
    gc.collect()

    if not result:
        return None, "No readable text detected in the uploaded timetable image."

    # Group OCR boxes into horizontal lines by top-Y coordinate so each weekday stays on one row
    lines_by_y = []
    for box, text, _score in result:
        y_center = sum(pt[1] for pt in box) / 4.0
        x_left = min(pt[0] for pt in box)
        placed = False
        for row in lines_by_y:
            if abs(row["y"] - y_center) < 14:
                row["items"].append((x_left, text))
                placed = True
                break
        if not placed:
            lines_by_y.append({"y": y_center, "items": [(x_left, text)]})

    lines_by_y.sort(key=lambda r: r["y"])
    reconstructed = "\n".join(
        " ".join(t for _, t in sorted(r["items"], key=lambda it: it[0]))
        for r in lines_by_y
    )
    return _parse_timetable_raw_text(reconstructed)

def _extract_timetable_via_gemini(filename, file_bytes, department):
    """Uses Gemini when GEMINI_API_KEY is set; uses v1beta and auto-discovers available Flash models."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    ext = os.path.splitext(filename.lower())[1]

    if api_key and api_key != "PASTE_YOUR_KEY_HERE":
        try:
            from google import genai
            from google.genai import types
        except ImportError as exc:
            return None, f"google-genai package missing on server: {exc}"

        mime_map = {
            ".pdf": "application/pdf",
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp",
        }
        mime_type = mime_map.get(ext, "image/jpeg")

        prompt = (
            f"Extract the college weekly timetable for the {department} department from this document/image. "
            "Convert all times to 24-hour HH:MM format (e.g., 1.10-2.05 PM -> start_time '13:10', end_time '14:05'). "
            "For merged 2-hour lab slots, use the full combined start_time and end_time. "
            "Resolve course codes and faculty initials using the legend at the bottom of the timetable. "
            "Skip Tea Break, Lunch Break, LIBRARY, COUNSELLING, Training and Placement, and Saturday calendar notes. "
            "Return ONLY valid JSON matching this exact structure: "
            '{"semester": "5th", "section": "A", "room_no": "201", "effective_from": "16-09-2026", '
            '"slots": [{"day_of_week": 0, "start_time": "08:30", "end_time": "09:25", '
            '"course_code": "CS303", "subject": "Computer Networks", "faculty_name": "Dr. Loganathan D"}]} '
            "where day_of_week is 0=Monday, 1=Tuesday, 2=Wednesday, 3=Thursday, 4=Friday, 5=Saturday, "
            "and semester is one of '1st', '3rd', '5th', '7th'."
        )

        client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})

        # Build candidate list starting with standard Flash models + any generateContent models on this key
        candidates = ["gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-3.5-flash"]
        try:
            for m in client.models.list():
                name = getattr(m, "name", "").replace("models/", "")
                methods = getattr(m, "supported_generation_methods", []) or []
                if "flash" in name and ("generateContent" in methods or not methods) and name not in candidates:
                    candidates.append(name)
        except Exception:
            pass

        errors = []
        for model_name in candidates[:5]:
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=[
                        types.Part.from_bytes(data=file_bytes, mime_type=mime_type),
                        prompt,
                    ],
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        temperature=0.1,
                    ),
                )
                raw = (response.text or "").strip()
                if raw.startswith("```"):
                    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.I)
                data = json.loads(raw)
                if isinstance(data, list):
                    data = {"semester": "5th", "section": "A", "room_no": "", "effective_from": "", "slots": data}
                return data, None
            except Exception as exc:
                errors.append(f"{model_name}: {exc}")
                continue

        return None, f"Gemini extraction failed: {' | '.join(errors[:2])}"

    if os.environ.get("RENDER"):
        return None, "GEMINI_API_KEY is not active on Render yet. Save GEMINI_API_KEY in Render Environment or upload a .csv/.xlsx file."

    res = _extract_timetable_offline(ext, file_bytes)
    gc.collect()
    return res




def _publish_timetable_announcement(department, semester, section, wef, slot_count, author_name):
    """Automatically publishes a live circular when a class timetable is updated."""
    eff_text = f" (effective from {wef})" if wef else ""
    notice = Announcement(
        title=f"Updated Master Timetable Live: {department} {semester} Sem – Section {section}",
        body=(
            f"The weekly class and lab schedule for {department} {semester} Semester Section {section}"
            f"{eff_text} has been updated with {slot_count} weekly slots. "
            "Check your Dashboard for live timings, room allocations, and assigned faculty."
        ),
        audience_type="Department",
        audience_value=department,
        priority="Urgent",
        created_by=author_name or "Department Timetable Coordinator",
    )
    db.session.add(notice)


def import_cit_timetable(filename, file_bytes, department, author_name="Department Coordinator"):
    """
    Parses a CIT Weekly Timetable from PDF, Image (.png/.jpg/.webp), Excel (.xlsx), or CSV,
    updates the section's master weekly schedule, and publishes a live announcement.
    """
    ext = os.path.splitext(filename.lower())[1]
    is_media = ext in (".pdf", ".png", ".jpg", ".jpeg", ".webp")

    if is_media:
        parsed, err = _extract_timetable_via_gemini(filename, file_bytes, department)
        if err:
            return 0, [err]

        semester = parsed.get("semester") or ("1st" if department == "Basic Science" else "5th")
        section = (parsed.get("section") or "A").strip().upper()
        room_no = re.sub(r"[^0-9A-Za-z ]", "", str(parsed.get("room_no", ""))).strip()
        wef = str(parsed.get("effective_from", "")).strip()

        block = "DKM" if department in ("Basic Science", "MCA", "MBA") else "SMV"
        venue = None
        if room_no:
            venue = (
                Venue.query.filter_by(block=block, name=f"Classroom {room_no}").first()
                or Venue.query.filter_by(block=block, name=f"Basic Science Classroom {room_no}").first()
                or Venue.query.filter_by(block=block, name=f"MBA/MCA Classroom {room_no}").first()
                or Venue.query.filter(Venue.block == block, Venue.name.contains(room_no)).first()
            )
        if not venue:
            venue = Venue.query.filter_by(block=block, active=True).first()
        if not venue:
            return 0, [f"No active venues found for {block} Block."]

        TimetableEntry.query.filter_by(department=department, semester=semester, section=section).delete()
        db.session.flush()

        created = 0
        errors = []
        for slot in parsed.get("slots", []):
            ok, msg = schedule_weekly_slot(
                department=department,
                semester=semester,
                section=section,
                day_of_week=int(slot.get("day_of_week", 0)),
                start_time=slot.get("start_time", "08:30"),
                end_time=slot.get("end_time", "09:25"),
                subject=slot.get("subject", "Scheduled Class"),
                faculty_name=slot.get("faculty_name", "Department Faculty"),
                venue_id=venue.id,
                course_code=slot.get("course_code", ""),
                effective_from=wef,
                commit=False,
            )
            if ok:
                created += 1
            else:
                errors.append(msg)

        if created:
            _publish_timetable_announcement(department, semester, section, wef, created, author_name)
            db.session.commit()
        return created, errors

    # --- Spreadsheet (.xlsx / .csv) path ---
    rows = _read_sheet_rows(filename, file_bytes)
    semester = "1st" if department == "Basic Science" else "5th"
    section = "A"
    room_no = ""
    wef = ""

    for row in rows[:5]:
        for cell in row:
            low = cell.lower()
            if "wef" in low:
                wef = cell.split(":", 1)[-1].strip()
            elif "semester" in low:
                semester = _roman_to_sem(cell.split(":", 1)[-1])
            elif "section" in low:
                section = cell.split(":", 1)[-1].strip().upper()
            elif "room" in low:
                room_no = re.sub(r"[^0-9A-Za-z ]", "", cell.split(":", 1)[-1]).strip()

    block = "DKM" if department in ("Basic Science", "MCA", "MBA") else "SMV"
    venue = None
    if room_no:
        venue = (
            Venue.query.filter_by(block=block, name=f"Classroom {room_no}").first()
            or Venue.query.filter_by(block=block, name=f"Basic Science Classroom {room_no}").first()
            or Venue.query.filter_by(block=block, name=f"MBA/MCA Classroom {room_no}").first()
            or Venue.query.filter(Venue.block == block, Venue.name.contains(room_no)).first()
        )
    if not venue:
        venue = Venue.query.filter_by(block=block, active=True).first()
    if not venue:
        return 0, [f"No active venues found for {block} Block."]

    TimetableEntry.query.filter_by(department=department, semester=semester, section=section).delete()
    db.session.flush()

    course_map = {}
    faculty_map = {}
    in_legend = False
    for row in rows:
        joined = " ".join(row).lower()
        if "course code" in joined and "course name" in joined:
            in_legend = True
            continue
        if in_legend:
            pairs = [(row[0:3]), (row[3:6])] if len(row) >= 6 else [(row[0:3])]
            for chunk in pairs:
                if len(chunk) >= 3 and chunk[0] and chunk[1]:
                    code = chunk[0].strip().upper()
                    cname = " ".join(chunk[1].split())
                    course_map[code] = cname
                    for fname, initials in re.findall(r"([A-Za-z.\s]+?)\s*\(([A-Za-z]+)\)", chunk[2]):
                        clean_name = " ".join(fname.replace("(L)", "").replace("(P)", "").replace("(T)", "").split())
                        if clean_name:
                            faculty_map[initials.upper()] = clean_name

    day_map = {"monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5}
    time_slots = {}
    created = 0
    errors = []

    for row in rows:
        first_col = re.sub(r"\s+", "", row[0]).lower() if row else ""
        if "timings" in first_col or "day" in first_col:
            for col_idx, cell in enumerate(row):
                parsed = _parse_slot_times(cell)
                if parsed:
                    time_slots[col_idx] = parsed
            continue

        if first_col in day_map and time_slots:
            day_idx = day_map[first_col]
            sorted_cols = sorted(time_slots.keys())
            idx = 0
            while idx < len(sorted_cols):
                col = sorted_cols[idx]
                cell_val = row[col].strip() if col < len(row) else ""
                if not cell_val or any(skip in cell_val.lower() for skip in ("break", "library", "counselling", "training", "calendar")):
                    idx += 1
                    continue

                start_str, end_str = time_slots[col]
                while idx + 1 < len(sorted_cols):
                    next_col = sorted_cols[idx + 1]
                    if next_col < len(row) and row[next_col].strip() == cell_val:
                        _, end_str = time_slots[next_col]
                        idx += 1
                    else:
                        break

                if ":" in cell_val:
                    raw_code, raw_fac = cell_val.split(":", 1)
                else:
                    raw_code, raw_fac = cell_val, "Department Faculty"

                code_key = raw_code.split("(")[0].split("/")[0].strip().upper()
                subject_name = course_map.get(code_key, raw_code.strip())

                initials_list = [x.strip().upper() for x in re.split(r"[,&/]", raw_fac) if x.strip()]
                resolved_faculty = [faculty_map.get(ini, ini) for ini in initials_list]
                faculty_str = ", ".join(resolved_faculty) if resolved_faculty else "Department Faculty"

                ok, msg = schedule_weekly_slot(
                    department=department,
                    semester=semester,
                    section=section,
                    day_of_week=day_idx,
                    start_time=start_str,
                    end_time=end_str,
                    subject=subject_name,
                    faculty_name=faculty_str,
                    venue_id=venue.id,
                    course_code=code_key,
                    effective_from=wef,
                    commit=False,
                )
                if ok:
                    created += 1
                else:
                    errors.append(f"{first_col.title()} {start_str}: {msg}")
                idx += 1

    if created:
        _publish_timetable_announcement(department, semester, section, wef, created, author_name)
        db.session.commit()
    return created, errors
