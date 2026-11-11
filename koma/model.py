"""入力シートを正規化した内部データ。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import Enum


class Role(str, Enum):
    EMPLOYEE = "社員"
    PRINCIPAL = "校長"
    PART_TIME = "非常勤"


class Mode(str, Enum):
    FACE = "face"
    ONLINE = "online"


class FaceStatus(str, Enum):
    FIXED = "fixed"
    AMBIGUOUS = "ambiguous"
    NO_OVERLAP = "no_overlap"
    CAMPUS_UNSET = "campus_unset"
    TEACHER_UNKNOWN = "teacher_unknown"
    TEACHER_AMBIGUOUS = "teacher_ambiguous"


@dataclass(frozen=True)
class Slot:
    day: date
    period: int

    def __str__(self) -> str:
        return f"{self.day.month}/{self.day.day}-{self.period}"


@dataclass(frozen=True)
class MustPlacement:
    """必ず／出来れば入れる日程。書いてある要素だけを条件にする。required なら必須。"""

    day: date
    period: int | None = None
    subject: str | None = None
    teacher: str | None = None
    mode: Mode | None = None
    campus: str | None = None
    required: bool = True

    def to_dict(self) -> dict:
        return {
            "day": self.day.isoformat(),
            "period": self.period,
            "subject": self.subject,
            "teacher": self.teacher,
            "mode": self.mode.value if self.mode else None,
            "campus": self.campus,
            "required": self.required,
        }

    @classmethod
    def from_dict(cls, data: dict) -> MustPlacement:
        raw_mode = data.get("mode")
        return cls(
            day=date.fromisoformat(data["day"]),
            period=data.get("period"),
            subject=data.get("subject"),
            teacher=data.get("teacher"),
            mode=Mode(raw_mode) if raw_mode else None,
            campus=data.get("campus"),
            required=bool(data.get("required", True)),
        )


@dataclass(frozen=True)
class WindowRequest:
    """期間内に何コマ入れるか。required なら必須、でなければ弱い希望。"""

    start: date
    end: date
    count: int
    required: bool = True
    subject: str | None = None
    teacher: str | None = None
    mode: Mode | None = None
    campus: str | None = None

    def to_dict(self) -> dict:
        return {
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "count": self.count,
            "required": self.required,
            "subject": self.subject,
            "teacher": self.teacher,
            "mode": self.mode.value if self.mode else None,
            "campus": self.campus,
        }

    @classmethod
    def from_dict(cls, data: dict) -> WindowRequest:
        raw_mode = data.get("mode")
        return cls(
            start=date.fromisoformat(data["start"]),
            end=date.fromisoformat(data["end"]),
            count=int(data["count"]),
            required=bool(data.get("required", True)),
            subject=data.get("subject"),
            teacher=data.get("teacher"),
            mode=Mode(raw_mode) if raw_mode else None,
            campus=data.get("campus"),
        )


@dataclass(frozen=True)
class CampusDuty:
    """校舎への出向。can_unlock が真なら鍵あけできる（シートの 1）。"""

    campus: str
    can_unlock: bool


@dataclass
class Course:
    name: str
    start: date
    end: date
    employee_holiday_count: int
    online_desk_limits: dict[str, int] = field(default_factory=dict)


@dataclass
class Teacher:
    name: str
    family_name: str
    role: Role
    duties: dict[str, CampusDuty]
    availability: dict[Slot, int] | None = None
    survey_campuses: tuple[str, ...] = ()
    source_id: int | None = None
    regular_holidays: frozenset[int] = frozenset()
    designated_holidays: frozenset[date] = frozenset()
    preferred_periods: frozenset[int] = frozenset()
    max_gap_between: int | None = None
    max_wait_total: int | None = None

    @property
    def work_campuses(self) -> tuple[str, ...]:
        return tuple(self.duties.keys())


@dataclass
class Contract:
    student_name: str
    subject: str
    teacher_name: str
    mode: Mode
    count: int
    teacher: Teacher | None
    face_status: FaceStatus
    campus: str | None
    campus_candidates: tuple[str, ...] = ()


@dataclass(frozen=True)
class StudentLimits:
    """講習を通して変わらない生徒側の条件。空欄はデフォルト行、それも空なら制限なし。"""

    max_consecutive: int | None = None
    max_per_day: int | None = None
    allow_campus_move: bool = False
    allow_mixed_mode_day: bool = False
    no_self_consecutive: frozenset[str] = frozenset()
    deadline: date | None = None
    deadline_required: bool = False
    consecutive_hard: bool = True
    daily_hard: bool = True
    max_gap: int = 1
    attendance: str = "auto"
    preferred_weekdays: frozenset[int] = frozenset()
    preferred_periods: frozenset[int] = frozenset()
    must_placements: tuple[MustPlacement, ...] = ()
    window_requests: tuple[WindowRequest, ...] = ()

    def to_dict(self) -> dict:
        return {
            "max_consecutive": self.max_consecutive,
            "max_per_day": self.max_per_day,
            "allow_campus_move": self.allow_campus_move,
            "allow_mixed_mode_day": self.allow_mixed_mode_day,
            "no_self_consecutive": sorted(self.no_self_consecutive),
            "deadline": self.deadline.isoformat() if self.deadline else None,
            "deadline_required": self.deadline_required,
            "consecutive_hard": self.consecutive_hard,
            "daily_hard": self.daily_hard,
            "max_gap": self.max_gap,
            "attendance": self.attendance,
            "preferred_weekdays": sorted(self.preferred_weekdays),
            "preferred_periods": sorted(self.preferred_periods),
            "must_placements": [item.to_dict() for item in self.must_placements],
            "window_requests": [item.to_dict() for item in self.window_requests],
        }

    @classmethod
    def from_dict(cls, data: dict) -> StudentLimits:
        raw_deadline = data.get("deadline")
        return cls(
            max_consecutive=data.get("max_consecutive"),
            max_per_day=data.get("max_per_day"),
            allow_campus_move=bool(data.get("allow_campus_move")),
            allow_mixed_mode_day=bool(data.get("allow_mixed_mode_day")),
            no_self_consecutive=frozenset(data.get("no_self_consecutive") or ()),
            deadline=date.fromisoformat(raw_deadline) if raw_deadline else None,
            deadline_required=bool(data.get("deadline_required")),
            consecutive_hard=bool(data.get("consecutive_hard", True)),
            daily_hard=bool(data.get("daily_hard", True)),
            max_gap=1 if data.get("max_gap") is None else int(data["max_gap"]),
            attendance=data.get("attendance") or "auto",
            preferred_weekdays=frozenset(data.get("preferred_weekdays") or ()),
            preferred_periods=frozenset(data.get("preferred_periods") or ()),
            must_placements=tuple(MustPlacement.from_dict(item) for item in data.get("must_placements") or ()),
            window_requests=tuple(WindowRequest.from_dict(item) for item in data.get("window_requests") or ()),
        )


@dataclass
class Student:
    name: str
    source_id: int | None
    campuses: tuple[str, ...]
    availability: dict[Slot, int]
    contracts: list[Contract] = field(default_factory=list)
    message: str = ""
    limits: StudentLimits = field(default_factory=StudentLimits)
    attrs_complete: bool = False
    deadline_strength: str = ""


@dataclass(frozen=True)
class GroupSession:
    """集団・少人数。オンラインで、この日時の講師には個別を置かない。"""

    teacher_name: str
    title: str
    kind: str
    slot: Slot
    teacher: Teacher | None = None
    subject: str = ""
    students: tuple[str, ...] = ()


@dataclass(frozen=True)
class LoginAccount:
    """カレンダーログイン。can_edit が真なら編集・移動・削除ができる。"""

    name: str
    username: str
    can_edit: bool
    password: str = ""


@dataclass
class Survey:
    course: Course
    students: list[Student]
    teachers: list[Teacher]
    warnings: list[str] = field(default_factory=list)
    group_sessions: list[GroupSession] = field(default_factory=list)
    logins: list[LoginAccount] = field(default_factory=list)
    ng: object | None = None


@dataclass(frozen=True)
class Lesson:
    id: str
    student: str
    teacher: str
    subject: str
    mode: Mode
    campus: str
    group: bool = False


@dataclass(frozen=True)
class Placement:
    lesson: Lesson
    slot: Slot


@dataclass
class SolveResult:
    placements: list[Placement]
    unplaced: list[Lesson]
    status_name: str
    placed_count: int
