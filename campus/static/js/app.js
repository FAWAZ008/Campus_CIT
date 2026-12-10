document.addEventListener("DOMContentLoaded", () => {
  const departmentSelect = document.getElementById("department-select");
  const semesterSelect = document.getElementById("semester-select");
  if (departmentSelect && semesterSelect) {
    let semesterMap = {};
    try { semesterMap = JSON.parse(semesterSelect.dataset.semesters || "{}"); } catch (_) {}
    const syncSemesters = () => {
      const choices = semesterMap[departmentSelect.value] || ["3rd", "5th", "7th"];
      const previous = semesterSelect.value;
      semesterSelect.replaceChildren(...choices.map(value => {
        const option = document.createElement("option");
        option.value = value;
        option.textContent = value;
        return option;
      }));
      if (choices.includes(previous)) semesterSelect.value = previous;
    };
    departmentSelect.addEventListener("change", syncSemesters);
    syncSemesters();
  }

  const button = document.getElementById("locate-submit");
  if (!button) return;
  button.addEventListener("click", () => {
    const status = document.getElementById("location-status");
    if (!navigator.geolocation) {
      status.textContent = "Geolocation is not supported by this browser.";
      return;
    }
    button.disabled = true;
    button.textContent = "Checking your location…";
    status.textContent = "Waiting for location permission.";
    navigator.geolocation.getCurrentPosition(
      position => {
        document.getElementById("latitude").value = position.coords.latitude;
        document.getElementById("longitude").value = position.coords.longitude;
        status.textContent = `Location received (accuracy ±${Math.round(position.coords.accuracy)} m). Submitting securely…`;
        document.getElementById("location-form").submit();
      },
      error => {
        button.disabled = false;
        button.textContent = "Verify location & mark attendance →";
        status.textContent = error.code === 1 ? "Location permission was denied. Enable it to continue." : "Could not obtain your location. Try again in an open area.";
      },
      { enableHighAccuracy: true, timeout: 12000, maximumAge: 0 }
    );
  });
});
