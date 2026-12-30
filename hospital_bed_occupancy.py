import heapq
import json
from datetime import datetime
from pathlib import Path

DATA_FILE = Path(__file__).with_name("hospital_data.json")
CARE_TYPES = ("ICU", "General", "Isolation")
SEVERITY_LABELS = {1: "Critical", 2: "Moderate", 3: "Mild"}
SURGE_THRESHOLD = 0.80
CARE_TYPE_ALIASES = {"icu": "ICU", "general": "General", "isolation": "Isolation"}


def normalize_care_type(value):
    return CARE_TYPE_ALIASES.get(value.strip().lower())
# A waiting patient can improve by at most 0.8, so a long-waiting mild case
# rises toward moderate but does not pass a newly arrived critical patient.
MAX_AGING = 0.8


class HospitalBedOccupancySystem:
    def __init__(self, autoload=True):
        self.beds = []
        self.patients_waiting = []  # priority queue rebuilt whenever priority is used
        self.patients_assigned = {}
        self.activity_log = []
        self._arrival_counter = 0
        if autoload:
            self.load()

    def add_bed(self, bed_id, ward, care_type):
        bed_id = bed_id.strip()
        ward = ward.strip()
        care_type = normalize_care_type(care_type) or ""
        if not bed_id or not ward:
            print("Bed ID and ward are required.")
            return False
        if care_type not in CARE_TYPES:
            print(f"Care type must be one of: {', '.join(CARE_TYPES)}.")
            return False
        if self._find_bed(bed_id):
            print(f"Bed {bed_id} already exists.")
            return False

        bed = Bed(bed_id, ward, care_type)
        self.beds.append(bed)
        self._log(f"Bed {bed_id} added in {ward} ({care_type}).")
        print(f"✅ Bed {bed_id} added to ward {ward} as {care_type}.")
        return True

    def add_patient(self, patient_id, name, severity, care_type, estimated_hours, emergency=False):
        patient_id = patient_id.strip()
        name = name.strip()
        care_type = normalize_care_type(care_type) or ""
        if not patient_id or not name:
            print("Patient ID and name are required.")
            return False
        if severity not in SEVERITY_LABELS:
            print("Severity must be 1 (Critical), 2 (Moderate), or 3 (Mild).")
            return False
        if care_type not in CARE_TYPES:
            print(f"Care type must be one of: {', '.join(CARE_TYPES)}.")
            return False
        if estimated_hours <= 0:
            print("Estimated stay must be greater than 0 hours.")
            return False
        if self._find_patient(patient_id):
            print(f"Patient {patient_id} is already in the system.")
            return False

        self._arrival_counter += 1
        patient = Patient(
            patient_id,
            name,
            severity,
            care_type,
            estimated_hours,
            emergency,
            self._arrival_counter,
        )
        heapq.heappush(self.patients_waiting, patient)
        flag = " EMERGENCY" if emergency else ""
        self._log(
            f"Patient {patient_id} ({name}) admitted{flag}. "
            f"{SEVERITY_LABELS[severity]}, {care_type}, est. {estimated_hours:g}h."
        )
        print(
            f"✅ Patient {patient_id} ({name}) added. "
            f"{SEVERITY_LABELS[severity]} / {care_type}{flag}."
        )
        self._warn_if_unplaceable(patient)
        return True

    def assign_beds(self):
        """Match the most urgent compatible patient to each free bed."""
        if not self.beds:
            print("No beds in the system yet.")
            return
        if not self.patients_waiting:
            print("No patients are waiting.")
            return

        assigned_count = 0
        # Snapshot in current priority order, then place whoever has a real bed match.
        waiting = self._ordered_waiting()
        still_waiting = []

        for patient in waiting:
            bed = self._best_bed_for(patient)
            if bed is None:
                still_waiting.append(patient)
                continue
            overflow = bed.care_type != patient.care_type
            bed.assign_patient(patient)
            patient.assigned_bed = bed
            patient.assigned_at = datetime.now()
            self.patients_assigned[patient.patient_id] = patient
            assigned_count += 1
            note = " (overflow bed)" if overflow else ""
            message = (
                f"🛏️ Assigned Bed {bed.bed_id} ({bed.care_type}) to "
                f"Patient {patient.patient_id} ({patient.name}){note}."
            )
            print(message)
            self._log(message.replace("🛏️ ", ""))

        self.patients_waiting = still_waiting
        self._rebuild_heap()

        if assigned_count == 0:
            print("No compatible free bed for the patients who are waiting.")
        elif self.patients_waiting:
            print(f"⏳ {len(self.patients_waiting)} patient(s) still waiting for a compatible bed.")
        self._print_surge_alert()

    def discharge_patient(self, patient_id):
        patient = self.patients_assigned.get(patient_id.strip())
        if not patient or not patient.assigned_bed:
            print("Patient not found or not assigned to a bed.")
            return False

        bed = patient.assigned_bed
        stay = ""
        if patient.assigned_at:
            hours = (datetime.now() - patient.assigned_at).total_seconds() / 3600
            stay = f" Stay so far: {hours:.1f}h (estimated {patient.estimated_hours:g}h)."
            if hours > patient.estimated_hours:
                stay += " Over estimated stay."

        bed.discharge_patient()
        patient.assigned_bed = None
        patient.assigned_at = None
        del self.patients_assigned[patient_id.strip()]
        print(f"✅ Patient {patient.patient_id} discharged. Bed {bed.bed_id} is now available.{stay}")
        self._log(f"Discharged {patient.patient_id} from bed {bed.bed_id}.{stay}")
        return True

    def transfer_patient(self, patient_id, new_bed_id):
        patient = self.patients_assigned.get(patient_id.strip())
        if not patient or not patient.assigned_bed:
            print("Patient not found or not currently in a bed.")
            return False

        new_bed = self._find_bed(new_bed_id.strip())
        if new_bed is None:
            print("Target bed does not exist.")
            return False
        if new_bed.occupied:
            print(f"Bed {new_bed.bed_id} is already occupied.")
            return False
        if not self._bed_fits(patient, new_bed, allow_overflow=True):
            print(
                f"Bed {new_bed.bed_id} ({new_bed.care_type}) is not suitable "
                f"for {patient.care_type} care."
            )
            return False

        old_bed = patient.assigned_bed
        old_bed.discharge_patient()
        new_bed.assign_patient(patient)
        patient.assigned_bed = new_bed
        print(
            f"🔁 Transferred {patient.name} from Bed {old_bed.bed_id} "
            f"to Bed {new_bed.bed_id} ({new_bed.care_type})."
        )
        self._log(
            f"Transferred {patient.patient_id} from {old_bed.bed_id} to {new_bed.bed_id}."
        )
        return True

    def search(self, query):
        query = query.strip().lower()
        if not query:
            print("Enter a patient ID or part of a name.")
            return

        matches = [
            patient
            for patient in self._all_patients()
            if query in patient.patient_id.lower() or query in patient.name.lower()
        ]
        print(f"\n🔍 Search results for '{query}':")
        if not matches:
            print("No matching patient.")
            return
        for patient in matches:
            waited = self._wait_hours(patient)
            extra = f" | Waiting {waited:.1f}h" if patient.assigned_bed is None else ""
            print(f"{patient}{extra}")

    def view_beds(self):
        print("\n🛏️ Bed Status:")
        if not self.beds:
            print("No beds available.")
            return
        for bed in self.beds:
            print(bed)

    def view_patients_waiting(self):
        print("\n⏳ Patients Waiting (most urgent first):")
        if not self.patients_waiting:
            print("No patients waiting.")
            return
        for patient in self._ordered_waiting():
            key = self._priority_key(patient)
            print(
                f"{patient} | Waiting {self._wait_hours(patient):.1f}h | "
                f"Urgency score {key[0]:.2f}"
            )

    def view_assigned_patients(self):
        print("\n🛏️ Patients with Assigned Beds:")
        if not self.patients_assigned:
            print("No patients assigned to beds.")
            return
        for patient in self.patients_assigned.values():
            remaining = self._hours_until_expected_discharge(patient)
            outlook = "due now" if remaining <= 0 else f"~{remaining:.1f}h left"
            print(f"{patient} | Expected discharge: {outlook}")

    def view_dashboard(self):
        total = len(self.beds)
        occupied = sum(1 for bed in self.beds if bed.occupied)
        free = total - occupied
        rate = (occupied / total) if total else 0

        print("\n=== Occupancy Dashboard ===")
        print(f"Beds: {occupied} occupied, {free} free, {total} total ({rate:.0%}).")
        print(f"Waiting: {len(self.patients_waiting)} | Assigned: {len(self.patients_assigned)}")

        print("\nBy care type:")
        for care_type in CARE_TYPES:
            beds = [bed for bed in self.beds if bed.care_type == care_type]
            if not beds:
                print(f"  {care_type}: no beds")
                continue
            used = sum(1 for bed in beds if bed.occupied)
            print(f"  {care_type}: {used}/{len(beds)} occupied")

        wards = sorted({bed.ward for bed in self.beds})
        if wards:
            print("\nBy ward:")
            for ward in wards:
                beds = [bed for bed in self.beds if bed.ward == ward]
                used = sum(1 for bed in beds if bed.occupied)
                print(f"  {ward}: {used}/{len(beds)} occupied")

        if self.patients_waiting:
            longest = max(self.patients_waiting, key=self._wait_hours)
            print(
                f"\nLongest wait: {longest.name} ({longest.patient_id}), "
                f"{self._wait_hours(longest):.1f}h, {SEVERITY_LABELS[longest.severity]}."
            )

        forecasts = self._discharge_forecast()
        print("\nDischarge forecast (next 6 hours):")
        if not forecasts:
            print("  No occupied bed is expected to free up in the next 6 hours.")
        else:
            for patient, bed, remaining in forecasts:
                when = "overdue" if remaining <= 0 else f"in {remaining:.1f}h"
                print(f"  Bed {bed.bed_id}: {patient.name} {when}")

        print("\nRecommended actions:")
        tips = self.recommendations()
        if not tips:
            print("  No urgent action. Occupancy looks stable.")
        else:
            for tip in tips:
                print(f"  • {tip}")

    def view_log(self):
        print("\n📜 Activity log:")
        if not self.activity_log:
            print("No activity yet.")
            return
        for entry in self.activity_log[-15:]:
            print(f"  {entry}")

    def recommendations(self):
        tips = []
        critical_waiting = [
            patient for patient in self.patients_waiting if patient.severity == 1 or patient.emergency
        ]
        free_match = any(self._best_bed_for(patient) for patient in critical_waiting)
        if critical_waiting and free_match:
            tips.append("Critical or emergency patients are waiting and a compatible bed is free. Assign beds now.")
        elif critical_waiting:
            tips.append("Critical or emergency patients are waiting, and no compatible bed is free.")

        for patient, bed, remaining in self._discharge_forecast():
            if remaining <= 0:
                tips.append(
                    f"Review discharge for {patient.name} on bed {bed.bed_id}. "
                    f"Estimated stay of {patient.estimated_hours:g}h has passed."
                )

        if self.beds:
            rate = sum(1 for bed in self.beds if bed.occupied) / len(self.beds)
            if rate >= SURGE_THRESHOLD:
                tips.append(
                    f"Surge alert: occupancy is {rate:.0%}. Delay elective admissions or open overflow beds."
                )

        isolation_waiting = any(patient.care_type == "Isolation" for patient in self.patients_waiting)
        isolation_beds = any(bed.care_type == "Isolation" for bed in self.beds)
        if isolation_waiting and not isolation_beds:
            tips.append("An isolation patient is waiting, but the hospital has no isolation bed.")

        return tips

    def load_sample(self):
        """Small demo ward so the new matching rules are easy to try."""
        samples_beds = [
            ("ICU-1", "Ward A", "ICU"),
            ("ICU-2", "Ward A", "ICU"),
            ("GEN-1", "Ward B", "General"),
            ("GEN-2", "Ward B", "General"),
            ("ISO-1", "Ward C", "Isolation"),
        ]
        samples_patients = [
            ("P1", "Aarav", 1, "ICU", 24, True),
            ("P2", "Meera", 2, "General", 48, False),
            ("P3", "Kabir", 3, "General", 12, False),
            ("P4", "Diya", 1, "Isolation", 36, False),
        ]
        added = 0
        for args in samples_beds:
            if self.add_bed(*args):
                added += 1
        for args in samples_patients:
            if self.add_patient(*args):
                added += 1
        if added == 0:
            print("Sample beds and patients are already loaded.")
        else:
            print("Sample ward loaded. Use Assign Beds, then open the Dashboard.")

    def save(self):
        payload = {
            "arrival_counter": self._arrival_counter,
            "beds": [bed.to_dict() for bed in self.beds],
            "waiting": [patient.to_dict() for patient in self.patients_waiting],
            "assigned": [patient.to_dict() for patient in self.patients_assigned.values()],
            "log": self.activity_log[-100:],
        }
        DATA_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(f"💾 Saved to {DATA_FILE.name}.")

    def load(self):
        if not DATA_FILE.exists():
            return
        try:
            payload = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            print("Could not read saved data. Starting with an empty hospital.")
            return

        self.beds = [Bed.from_dict(item) for item in payload.get("beds", [])]
        self.patients_waiting = [Patient.from_dict(item) for item in payload.get("waiting", [])]
        self.patients_assigned = {}
        for item in payload.get("assigned", []):
            patient = Patient.from_dict(item)
            bed = self._find_bed(item.get("assigned_bed_id", ""))
            if bed is None:
                self.patients_waiting.append(patient)
                continue
            bed.assign_patient(patient)
            patient.assigned_bed = bed
            self.patients_assigned[patient.patient_id] = patient

        self._rebuild_heap()
        self.activity_log = list(payload.get("log", []))
        self._arrival_counter = int(payload.get("arrival_counter", 0))
        print(f"📂 Loaded {len(self.beds)} bed(s) and {len(self._all_patients())} patient(s).")

    def _best_bed_for(self, patient):
        free = [bed for bed in self.beds if not bed.occupied and self._bed_fits(patient, bed)]
        if not free:
            free = [
                bed for bed in self.beds
                if not bed.occupied and self._bed_fits(patient, bed, allow_overflow=True)
            ]
        if not free:
            return None
        # Prefer an exact care-type match, then the earliest bed id for stability.
        free.sort(key=lambda bed: (bed.care_type != patient.care_type, bed.bed_id))
        return free[0]

    def _bed_fits(self, patient, bed, allow_overflow=False):
        if patient.care_type == "Isolation":
            return bed.care_type == "Isolation"
        if bed.care_type == "Isolation":
            return False
        if bed.care_type == patient.care_type:
            return True
        if not allow_overflow:
            return False
        # ICU may overflow into General. General may use ICU only under surge pressure.
        if patient.care_type == "ICU" and bed.care_type == "General":
            return True
        if patient.care_type == "General" and bed.care_type == "ICU":
            return patient.severity == 1 or patient.emergency
        return False

    def _priority_key(self, patient):
        waited = self._wait_hours(patient)
        aging = min(waited * 0.1, MAX_AGING)
        emergency_boost = 0.5 if patient.emergency else 0
        # Lower score is more urgent.
        score = patient.severity - aging - emergency_boost
        return (score, patient.sequence)

    def _ordered_waiting(self):
        return sorted(self.patients_waiting, key=self._priority_key)

    def _rebuild_heap(self):
        heapq.heapify(self.patients_waiting)

    def _wait_hours(self, patient):
        return max((datetime.now() - patient.arrived_at).total_seconds() / 3600, 0)

    def _hours_until_expected_discharge(self, patient):
        if not patient.assigned_at:
            return patient.estimated_hours
        elapsed = (datetime.now() - patient.assigned_at).total_seconds() / 3600
        return patient.estimated_hours - elapsed

    def _discharge_forecast(self):
        upcoming = []
        horizon = 6
        for patient in self.patients_assigned.values():
            remaining = self._hours_until_expected_discharge(patient)
            if remaining <= horizon and patient.assigned_bed:
                upcoming.append((patient, patient.assigned_bed, remaining))
        upcoming.sort(key=lambda item: item[2])
        return upcoming

    def _warn_if_unplaceable(self, patient):
        if any(self._bed_fits(patient, bed, allow_overflow=True) for bed in self.beds):
            return
        if not self.beds:
            print("No beds exist yet. Add a compatible bed before assignment.")
            return
        print(f"⚠ No current or overflow bed can take {patient.care_type} care.")

    def _print_surge_alert(self):
        if not self.beds:
            return
        rate = sum(1 for bed in self.beds if bed.occupied) / len(self.beds)
        if rate >= SURGE_THRESHOLD:
            print(f"🚨 Surge alert: hospital is {rate:.0%} full.")

    def _find_bed(self, bed_id):
        for bed in self.beds:
            if bed.bed_id.lower() == bed_id.lower():
                return bed
        return None

    def _find_patient(self, patient_id):
        for patient in self._all_patients():
            if patient.patient_id.lower() == patient_id.lower():
                return patient
        return None

    def _all_patients(self):
        return list(self.patients_waiting) + list(self.patients_assigned.values())

    def _log(self, message):
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        self.activity_log.append(f"[{stamp}] {message}")


class Patient:
    def __init__(
        self,
        patient_id,
        name,
        severity,
        care_type,
        estimated_hours,
        emergency=False,
        sequence=0,
        arrived_at=None,
        assigned_at=None,
    ):
        self.patient_id = patient_id
        self.name = name
        self.severity = severity
        self.care_type = care_type
        self.estimated_hours = float(estimated_hours)
        self.emergency = emergency
        self.sequence = sequence
        self.arrived_at = arrived_at or datetime.now()
        self.assigned_at = assigned_at
        self.assigned_bed = None

    def __lt__(self, other):
        # Heap order at insertion time. Live urgency is recalculated on assign and display.
        if not isinstance(other, Patient):
            return NotImplemented
        emergency_rank = 0 if self.emergency else 1
        other_rank = 0 if other.emergency else 1
        return (emergency_rank, self.severity, self.sequence) < (
            other_rank,
            other.severity,
            other.sequence,
        )

    def __str__(self):
        if self.assigned_bed:
            status = f"Bed {self.assigned_bed.bed_id} ({self.assigned_bed.ward})"
        else:
            status = "Waiting for bed"
        emergency = " | EMERGENCY" if self.emergency else ""
        return (
            f"Patient {self.patient_id} - {self.name} | "
            f"{SEVERITY_LABELS.get(self.severity, self.severity)} | "
            f"{self.care_type} | {status}{emergency}"
        )

    def to_dict(self):
        return {
            "patient_id": self.patient_id,
            "name": self.name,
            "severity": self.severity,
            "care_type": self.care_type,
            "estimated_hours": self.estimated_hours,
            "emergency": self.emergency,
            "sequence": self.sequence,
            "arrived_at": self.arrived_at.isoformat(timespec="seconds"),
            "assigned_at": self.assigned_at.isoformat(timespec="seconds") if self.assigned_at else None,
            "assigned_bed_id": self.assigned_bed.bed_id if self.assigned_bed else None,
        }

    @classmethod
    def from_dict(cls, data):
        assigned_at = data.get("assigned_at")
        patient = cls(
            data["patient_id"],
            data["name"],
            int(data["severity"]),
            data["care_type"],
            float(data["estimated_hours"]),
            bool(data.get("emergency", False)),
            int(data.get("sequence", 0)),
            datetime.fromisoformat(data["arrived_at"]),
            datetime.fromisoformat(assigned_at) if assigned_at else None,
        )
        return patient


class Bed:
    def __init__(self, bed_id, ward, care_type):
        self.bed_id = bed_id
        self.ward = ward
        self.care_type = care_type
        self.occupied = False
        self.patient = None

    def assign_patient(self, patient):
        self.patient = patient
        self.occupied = True

    def discharge_patient(self):
        self.patient = None
        self.occupied = False

    def __str__(self):
        if self.occupied and self.patient:
            return (
                f"Bed {self.bed_id} | {self.ward} | {self.care_type} | "
                f"Occupied by {self.patient.patient_id} ({self.patient.name})"
            )
        return f"Bed {self.bed_id} | {self.ward} | {self.care_type} | Available"

    def to_dict(self):
        return {
            "bed_id": self.bed_id,
            "ward": self.ward,
            "care_type": self.care_type,
        }

    @classmethod
    def from_dict(cls, data):
        return cls(data["bed_id"], data["ward"], data["care_type"])


def _ask_care_type(prompt):
    while True:
        care_type = normalize_care_type(input(prompt))
        if care_type:
            return care_type
        print(f"Please enter one of: {', '.join(CARE_TYPES)}.")


def _ask_yes_no(prompt):
    while True:
        raw = input(prompt).strip().lower()
        if raw in ("y", "yes"):
            return True
        if raw in ("n", "no"):
            return False
        print("Please enter y or n.")


def menu():
    system = HospitalBedOccupancySystem()

    while True:
        print("\n=== Hospital Bed Occupancy Tracking System ===")
        print("1. Add Bed")
        print("2. Add Patient")
        print("3. Smart Assign Beds")
        print("4. Discharge Patient")
        print("5. Transfer Patient")
        print("6. View Bed Status")
        print("7. View Waiting Patients")
        print("8. View Assigned Patients")
        print("9. Occupancy Dashboard")
        print("10. Search Patient")
        print("11. Activity Log")
        print("12. Load Sample Ward")
        print("13. Save")
        print("14. Exit")

        choice = input("Choose an option (1-14): ").strip()

        if choice == "1":
            bed_id = input("Enter Bed ID: ")
            ward = input("Enter Ward: ")
            care_type = _ask_care_type("Enter care type (ICU, General, Isolation): ")
            system.add_bed(bed_id, ward, care_type)

        elif choice == "2":
            patient_id = input("Enter Patient ID: ")
            name = input("Enter Patient Name: ")
            while True:
                try:
                    severity = int(input("Enter Severity (1-Critical, 2-Moderate, 3-Mild): "))
                    if severity not in SEVERITY_LABELS:
                        print("Please enter 1, 2, or 3 only.")
                        continue
                    break
                except ValueError:
                    print("Please enter a valid integer.")
            care_type = _ask_care_type("Enter required care (ICU, General, Isolation): ")
            while True:
                try:
                    estimated_hours = float(input("Estimated stay in hours: "))
                    break
                except ValueError:
                    print("Please enter a number of hours.")
            emergency = _ask_yes_no("Emergency admission? (y/n): ")
            system.add_patient(patient_id, name, severity, care_type, estimated_hours, emergency)

        elif choice == "3":
            system.assign_beds()

        elif choice == "4":
            patient_id = input("Enter Patient ID to discharge: ")
            system.discharge_patient(patient_id)

        elif choice == "5":
            patient_id = input("Enter Patient ID to transfer: ")
            bed_id = input("Enter target Bed ID: ")
            system.transfer_patient(patient_id, bed_id)

        elif choice == "6":
            system.view_beds()

        elif choice == "7":
            system.view_patients_waiting()

        elif choice == "8":
            system.view_assigned_patients()

        elif choice == "9":
            system.view_dashboard()

        elif choice == "10":
            system.search(input("Search by patient ID or name: "))

        elif choice == "11":
            system.view_log()

        elif choice == "12":
            system.load_sample()

        elif choice == "13":
            system.save()

        elif choice == "14":
            system.save()
            print("Exiting system. Goodbye!")
            break

        else:
            print("Invalid choice, please try again.")


if __name__ == "__main__":
    menu()
