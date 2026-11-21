"""希望コマと空枠の割合から、散らす生徒と日を寄せる生徒を分ける。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from koma.model import Student

SCATTER_MAX_RATE_NUMERATOR = 7
SCATTER_MAX_RATE_DENOMINATOR = 10
CLUSTER_PER_DAY = 2


@dataclass(frozen=True)
class SpreadProfile:
    scatter: bool
    demand: int
    open_slots: int
    open_days: int
    week_open: tuple[int, ...]
    course_start: date
    pack: bool = False
    pack_per_day: int = 0

    def to_dict(self) -> dict:
        return {
            "scatter": self.scatter,
            "demand": self.demand,
            "open_slots": self.open_slots,
            "open_days": self.open_days,
            "week_open": list(self.week_open),
            "course_start": self.course_start.isoformat(),
            "pack": self.pack,
            "pack_per_day": self.pack_per_day,
        }

    @classmethod
    def from_dict(cls, data: dict) -> SpreadProfile:
        return cls(
            scatter=bool(data["scatter"]),
            demand=int(data["demand"]),
            open_slots=int(data["open_slots"]),
            open_days=int(data["open_days"]),
            week_open=tuple(int(value) for value in data["week_open"]),
            course_start=date.fromisoformat(data["course_start"]),
            pack=bool(data.get("pack", False)),
            pack_per_day=int(data.get("pack_per_day") or 0),
        )


def apportion(total: int, weights: list[int]) -> list[int]:
    """重みの比で total を整数に分ける。合計は total になる。"""
    size = len(weights)
    if total <= 0 or size == 0 or sum(weights) <= 0:
        return [0] * size
    weight_sum = sum(weights)
    raw = [total * weight / weight_sum for weight in weights]
    counts = [int(value) for value in raw]
    left = total - sum(counts)
    order = sorted(range(size), key=lambda index: (raw[index] - counts[index], weights[index]), reverse=True)
    for index in order[:left]:
        counts[index] += 1
    return counts


def _pack_per_day(student: Student) -> int:
    cap = student.limits.max_per_day
    if cap is None or cap < 1:
        return 4
    return min(cap, 4)


def build_spread_profiles(students: list[Student], start: date, end: date) -> dict[str, SpreadProfile]:
    """空枠に余裕があり、希望が期間の半分以下なら1日1コマに散らす。"""
    profiles: dict[str, SpreadProfile] = {}
    week_count = ((end - start).days // 7) + 1
    half_course = ((end - start).days // 2) + 1
    for student in students:
        demand = sum(contract.count for contract in student.contracts)
        if demand <= 0:
            continue
        weeks = [0] * week_count
        open_slots = 0
        open_days: set[date] = set()
        for slot, code in student.availability.items():
            if code not in (1, 2) or not (start <= slot.day <= end):
                continue
            index = (slot.day - start).days // 7
            if index < 0 or index >= week_count:
                continue
            open_slots += 1
            open_days.add(slot.day)
            weeks[index] += 1
        scatter = (
            demand <= half_course
            and len(open_days) >= demand
            and open_slots > 0
            and demand * SCATTER_MAX_RATE_DENOMINATOR <= open_slots * SCATTER_MAX_RATE_NUMERATOR
        )
        attendance = student.limits.attendance
        pack = attendance == "pack"
        if attendance == "scatter":
            scatter = True
        elif pack:
            scatter = False
        profiles[student.name] = SpreadProfile(
            scatter=scatter,
            demand=demand,
            open_slots=open_slots,
            open_days=len(open_days),
            week_open=tuple(weeks),
            course_start=start,
            pack=pack,
            pack_per_day=_pack_per_day(student) if pack else 0,
        )
    return profiles
