"""按入学年份和日期推算年级、学期、学段。

约定：
- 入学年份 = 上小学一年级那年（9 月入学）
- 学年从 9 月开始；9 月至次年 1 月为上学期，2 月至 8 月为下学期
- 年级 1-6 小学，7-9 初中，10-12 高中；小于 1 为学前，大于 12 为已毕业
"""
from datetime import date

GRADE_NAMES = {
    1: "一年级", 2: "二年级", 3: "三年级", 4: "四年级", 5: "五年级", 6: "六年级",
    7: "七年级", 8: "八年级", 9: "九年级",
    10: "高一", 11: "高二", 12: "高三",
}


def stage_of(grade: int) -> str:
    if grade < 1:
        return "学前"
    if grade <= 6:
        return "小学"
    if grade <= 9:
        return "初中"
    if grade <= 12:
        return "高中"
    return "毕业"


def school_year_start(d: date) -> int:
    return d.year if d.month >= 9 else d.year - 1


def term_of(d: date) -> str:
    return "上" if (d.month >= 9 or d.month == 1) else "下"


def grade_at(enroll_year: int, d: date) -> dict:
    """返回 {grade, grade_name, term, stage, label}。enroll_year 为空时返回全空。"""
    if not enroll_year:
        return {"grade": None, "grade_name": "", "term": "", "stage": "", "label": ""}
    g = school_year_start(d) - int(enroll_year) + 1
    stage = stage_of(g)
    term = term_of(d)
    if stage in ("学前", "毕业"):
        return {"grade": g, "grade_name": "", "term": "", "stage": stage, "label": stage}
    name = GRADE_NAMES[g]
    return {"grade": g, "grade_name": name, "term": term, "stage": stage,
            "label": f"{name}{term}"}
