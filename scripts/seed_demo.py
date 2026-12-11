"""Seed a self-contained DEMO account with realistic but entirely fictional data.

Use it to take clean screenshots for the README/docs without exposing real
personal data. Idempotent: re-running wipes and recreates the demo user.

    uv run python scripts/seed_demo.py

Then run the app and log in with the credentials printed at the end.
The generated data lives in the (gitignored) data/ dir — never committed.
"""

import asyncio
import math
import os
import sys
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.central_db import (  # noqa: E402
    close_central_db,
    create_user,
    delete_user,
    get_user_by_email,
    init_central_db,
)
from app.services.habits import track, update_habit  # noqa: E402
from app.user_db import close_user_db, create_user_db, delete_user_db, open_user_db  # noqa: E402

DEMO_EMAIL = "demo@virgil.app"
DEMO_PASSWORD = "demo-password-123"  # pragma: allowlist secret - synthetic fixture
TODAY = date.today()


def d(offset: int) -> str:
    return (TODAY - timedelta(days=offset)).isoformat()


# Why: kettlebell movements carry a load and the rest is bodyweight, so Personal Bests show no "20 kg pull-up" in screenshots (#163).
DEMO_LOADS_KG = {"Double KB Swing": 24.0, "Double KB Front Squat": 20.0, "KB Press": 16.0, "Gorilla Row": 24.0}


async def _seed_garmin(db) -> None:
    """A second device beside Oura: 30 days, six months, fitness readings and workouts from both."""
    garmin = []
    for i in range(30):
        wave = math.sin(i / 4)
        garmin.append(
            (
                d(29 - i),
                round(74 + 9 * wave),
                round(62 + 14 * math.sin(i / 5 + 2)),
                round(9800 + 2500 * math.sin(i / 3)),
                round(6.8 + 0.8 * wave, 2),
                round(1.1 + 0.3 * wave, 2),
                round(1.4 + 0.3 * math.sin(i / 4), 2),
                round(52 - 3 * wave),
                round(48 + 12 * wave),
                "BALANCED" if wave > -0.5 else "UNBALANCED",
                round(70 + 20 * wave),
                round(88 + 10 * wave),
                round(14 + 10 * math.sin(i / 3)),
                round(31 + 8 * wave),
            )
        )
    await db.executemany(
        "INSERT INTO wearable_daily (date, source, sleep_score, readiness_score, steps, sleep_hours, "
        "deep_sleep_hours, rem_sleep_hours, resting_hr, hrv_avg, hrv_status, body_battery_morning, "
        "body_battery_high, body_battery_low, stress_avg) VALUES (?,'garmin',?,?,?,?,?,?,?,?,?,?,?,?,?)",
        garmin,
    )
    months = []
    for i in range(6):
        m = TODAY.month - i
        y = TODAY.year + (m - 1) // 12
        m = (m - 1) % 12 + 1
        w = math.cos(i / 2)
        months.append(
            (f"{y:04d}-{m:02d}", round(75 + 6 * w), round(64 + 8 * w), round(10200 + 1800 * w), round(51 - 2 * w))
        )
    await db.executemany(
        "INSERT INTO wearable_monthly (month, source, sleep_score, readiness_score, steps, resting_hr) "
        "VALUES (?,'garmin',?,?,?,?)",
        months,
    )
    await db.executemany(
        "INSERT INTO wearable_fitness (date, source, metric, value, label) VALUES (?,'garmin',?,?,?)",
        [
            (d(40), "vo2max", 49.0, None),
            (d(3), "vo2max", 50.0, None),
            (d(3), "fitness_age", 34.0, None),
            (d(1), "training_status", None, "Productive"),
            (d(1), "acute_load", 412.0, None),
            (d(1), "chronic_load", 380.0, None),
            (d(1), "load_balance", None, "Optimal"),
            (d(5), "endurance_score", 6120.0, None),
            (d(5), "lactate_threshold_hr", 168.0, None),
            (d(5), "lactate_threshold_pace", 272.0, None),
        ],
    )
    await db.executemany(
        "INSERT INTO wearable_workouts (source, source_id, date, activity, start_datetime, duration_minutes, "
        "distance_meters, calories, avg_hr, training_load) VALUES (?,?,?,?,?,?,?,?,?,?)",
        [
            ("garmin", "demo-g-1", d(1), "running", f"{d(1)}T07:10:00", 46, 8400.0, 520.0, 151.0, 96.0),
            ("garmin", "demo-g-2", d(4), "cycling", f"{d(4)}T17:30:00", 72, 31200.0, 690.0, 138.0, 121.0),
            ("oura", "demo-o-1", d(2), "walking", f"{d(2)}T12:15:00", 35, 3100.0, 160.0, None, None),
        ],
    )


async def _seed(db) -> None:
    await db.executemany(
        "INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, ?)",
        [("onboarding_completed", "1"), ("feature_freedom", "1")],
    )

    # Why: the default seed lists some exercises twice, which shows in demo screenshots.
    await db.execute(
        "DELETE FROM training_exercises WHERE id NOT IN (SELECT MIN(id) FROM training_exercises GROUP BY section, name)"
    )
    await db.execute(
        "DELETE FROM exercise_library WHERE id NOT IN (SELECT MIN(id) FROM exercise_library GROUP BY section, name)"
    )

    # Why: 45 days of smooth Oura waves, so the charts look alive.
    oura = []
    for i in range(45):
        day = d(44 - i)
        wave = math.sin(i / 5)
        oura.append(
            (
                day,
                round(78 + 8 * wave),
                round(76 + 7 * math.sin(i / 6 + 1)),
                round(80 + 6 * math.sin(i / 4)),
                round(8500 + 3000 * math.sin(i / 3)),
                round(7.0 + 0.9 * wave, 2),
                round(1.3 + 0.3 * wave, 2),
                round(1.5 + 0.4 * math.sin(i / 4), 2),
                round(54 - 3 * wave),
                round(50 - 2 * wave),
                round(45 + 15 * math.sin(i / 5)),
            )
        )
    await db.executemany(
        "INSERT INTO wearable_daily (date, source, sleep_score, readiness_score, activity_score, steps, "
        "sleep_hours, deep_sleep_hours, rem_sleep_hours, resting_hr, lowest_hr, hrv_avg) "
        "VALUES (?,'oura',?,?,?,?,?,?,?,?,?,?)",
        oura,
    )

    # Why: ten months of Oura monthly data feed the Monthly Trends chart.
    months = []
    for i in range(10):
        m = TODAY.month - i
        y = TODAY.year + (m - 1) // 12
        m = (m - 1) % 12 + 1
        w = math.sin(i / 3)
        months.append(
            (
                f"{y:04d}-{m:02d}",
                round(80 + 5 * w),
                round(78 + 5 * math.sin(i / 4)),
                round(79 + 4 * w),
                round(9000 + 1500 * w),
                round(7.1 + 0.5 * w, 2),
                round(1.3 + 0.2 * w, 2),
                round(1.5 + 0.3 * w, 2),
                round(53 - 2 * w),
                round(49 - 2 * w),
                round(46 + 10 * w),
            )
        )
    await db.executemany(
        "INSERT INTO wearable_monthly (month, source, sleep_score, readiness_score, activity_score, steps, "
        "sleep_hours, deep_sleep_hours, rem_sleep_hours, resting_hr, lowest_hr, hrv_avg) "
        "VALUES (?,'oura',?,?,?,?,?,?,?,?,?,?)",
        months,
    )

    await _seed_garmin(db)

    # Why: daily logs use generic, non-personal A.N.D.Y. tasks.
    body = ["30-min kettlebell session", "Zone-2 walk outside", "Full-body strength", "Mobility + stretch"]
    spirit = ["10-min meditation", "Journal 3 gratitudes", "Read 15 pages", "Breathwork before bed"]
    account = ["Ship one small feature", "Draft a blog post", "Study 30 min", "Inbox to zero"]
    relations = ["Call a friend", "Plan a weekend outing", "Message family", "Coffee with a colleague"]
    st = ["done", "done", "pending", "skipped"]
    logs = []
    for i in range(14):
        day = d(13 - i)
        logs.append(
            (
                day,
                5 + (i % 5),
                st[i % 4],
                st[(i + 1) % 4],
                st[(i + 2) % 4],
                "done",
                body[i % 4],
                "done",
                spirit[i % 4],
                "pending",
                account[i % 4],
                "skipped",
                relations[i % 4],
                "",
            )
        )
    await db.executemany(
        "INSERT INTO daily_logs (date, energy, morning_routine, evening_routine, water, "
        "andy_body_status, andy_body_desc, andy_spirit_status, andy_spirit_desc, "
        "andy_account_status, andy_account_desc, andy_relations_status, andy_relations_desc, notes) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        logs,
    )

    # Why: body measurements are fictional and trend, so the chart has a shape.
    await db.executemany(
        "INSERT INTO body_measurements (date, weight, arm, waist, hips, thighs) VALUES (?,?,?,?,?,?)",
        [
            (d(30), 84.0, 35.0, 88.0, 97.0, 58.0),
            (d(14), 83.0, 35.5, 87.0, 96.5, 58.5),
            (d(2), 82.0, 36.0, 86.0, 96.0, 59.0),
        ],
    )

    # Why: two neutral habits fill Today and the switcher, since the screenshots are public (#168); one slip 12 days ago, one clean.
    await db.commit()
    social = await track(db, "social-media")
    await update_habit(db, "social-media", {"start_date": d(60), "big_why": "Stay clear-headed and present."})
    sugar = await track(db, "sugar")
    await update_habit(db, "sugar", {"start_date": d(30), "big_why": "Steadier energy, better sleep."})
    await db.execute(
        "INSERT INTO pmo_events (habit_id, date, event_type, notes) VALUES (?, ?, 'relapse', ?)",
        (social["id"], d(12), "Tired and bored, noted the trigger."),
    )
    await db.executemany(
        "INSERT INTO feniks_daily (habit_id, date, slipped, amount, near_miss, note) VALUES (?, ?, ?, ?, ?, ?)",
        [(social["id"], d(12), 1, 25, 0, "Late night, scrolling in bed")]
        + [(social["id"], d(i), 0, None, 0, "") for i in range(1, 6)]
        + [(sugar["id"], d(i), 0, None, 0, "Friday dinner, fruit for dessert" if i == 1 else "") for i in range(1, 8)],
    )
    await db.executemany(
        "INSERT INTO feniks_bricks (habit_id, date, hook, craving, story) VALUES (?, ?, ?, ?, ?)",
        [
            (
                social["id"],
                d(3),
                "Phone out of the bedroom",
                6,
                "Charged it in the kitchen. Urge passed in ten minutes.",
            ),
            (social["id"], d(8), "Walked it off", 7, "Evening slump. Twenty minutes outside, gone."),
            (sugar["id"], d(2), "Skipped the office cake", 4, "Birthday in the team. Had tea instead."),
        ],
    )
    await db.executemany(
        "INSERT INTO feniks_journal (date, emotions, triggers, thoughts, desired_feelings, coping_strategies) "
        "VALUES (?,?,?,?,?,?)",
        [(d(1), "Calm, focused", "Evening downtime", "One day at a time", "Proud, rested", "Walk + early night")],
    )
    await db.executemany(
        "INSERT INTO feniks_pleasures (date, pleasure_1, pleasure_2) VALUES (?,?,?)",
        [(d(1), "Long walk in the sun", "Good coffee, no phone")],
    )

    # Why: Core exercise names differ per install, so sessions use the seeded ones, deduplicated.
    core_all = await db.execute_fetchall(
        "SELECT id, name, metric FROM training_exercises WHERE section = 'Core' ORDER BY display_order"
    )
    seen: set[str] = set()
    core_ex = []
    for r in core_all:
        if r["name"] in seen:
            continue
        seen.add(r["name"])
        core_ex.append(r)
    core_ex = core_ex[:6]
    for sess_offset, minutes in ((0, 24), (2, 26), (4, 22)):
        cur = await db.execute(
            "INSERT INTO training_sessions (date, duration_minutes, notes) VALUES (?, ?, '')",
            (d(sess_offset), minutes),
        )
        sid = cur.lastrowid
        for ex in core_ex:
            for s in range(1, 5):
                if ex["metric"] == "time":
                    await db.execute(
                        "INSERT INTO training_entries (session_id, exercise_id, set_number, reps, weight, duration) "
                        "VALUES (?,?,?,NULL,?,?)",
                        (sid, ex["id"], s, 16.0, 40.0),
                    )
                else:
                    await db.execute(
                        "INSERT INTO training_entries (session_id, exercise_id, set_number, reps, weight) "
                        "VALUES (?,?,?,?,?)",
                        (sid, ex["id"], s, 12, DEMO_LOADS_KG.get(ex["name"])),
                    )

    # Why: two life score assessments feed the radar comparison.
    await db.executemany(
        "INSERT INTO life_scores (date, planning, spirituality, health, work, social, growth, relaxation, family, "
        "power_level) VALUES (?,?,?,?,?,?,?,?,?,?)",
        [(d(140), 3, 2, 4, 6, 3, 3, 2, 4, 3.0), (d(2), 8, 5, 6, 5, 4, 6, 8, 7, 7.0)],
    )

    cur = await db.execute(
        "INSERT INTO experiments (title, description, start_date, num_weeks, status) VALUES (?,?,?,?,'active')",
        ("5/7 Consistency Sprint", "A 30-minute focus block on at least 5 of 7 days: 150 minutes a week.", d(4), 4),
    )
    exp_id = cur.lastrowid
    for week_number in range(1, 5):
        await db.execute(
            "INSERT INTO experiment_weeks (experiment_id, week_number, label, target_min, target_max) "
            "VALUES (?,?,'',?,?)",
            (exp_id, week_number, 150, 210),
        )
    cur = await db.execute(
        "INSERT INTO experiment_activity_types (experiment_id, name, color, kind, display_order) "
        "VALUES (?,?,?,'duration',0)",
        (exp_id, "Focus block", "#7c5cff"),
    )
    at_id = cur.lastrowid
    await db.executemany(
        "INSERT INTO experiment_entries (experiment_id, date, activity_type_id, value, notes, source) "
        "VALUES (?,?,?,?,?,'manual')",
        [(exp_id, d(1), at_id, 35, ""), (exp_id, d(0), at_id, 30, "")],
    )

    # Why: a general (non-sport) experiment shows the boolean and count metrics.
    cur = await db.execute(
        "INSERT INTO experiments (title, description, start_date, num_weeks, status) VALUES (?,?,?,?,'active')",
        (
            "Daily Reset Protocol",
            "Meditate daily; log each urge and whether the 10-min gate was executed. Success = 8 gates total.",
            d(9),
            2,
        ),
    )
    exp2_id = cur.lastrowid
    for wn in (1, 2):
        await db.execute(
            "INSERT INTO experiment_weeks (experiment_id, week_number, label, target_min, target_max) "
            "VALUES (?,?,'',0,0)",
            (exp2_id, wn),
        )
    cur = await db.execute(
        "INSERT INTO experiment_activity_types (experiment_id, name, color, kind, target_value, target_period, display_order) "
        "VALUES (?,?,?,'boolean',1,'day',1)",
        (exp2_id, "Meditation", "#22c55e"),
    )
    med_id = cur.lastrowid
    cur = await db.execute(
        "INSERT INTO experiment_activity_types (experiment_id, name, color, kind, target_value, target_period, display_order) "
        "VALUES (?,?,?,'count',0,'week',2)",
        (exp2_id, "Urge logged", "#ef4444"),
    )
    urge_id = cur.lastrowid
    cur = await db.execute(
        "INSERT INTO experiment_activity_types (experiment_id, name, color, kind, target_value, target_period, display_order) "
        "VALUES (?,?,?,'count',8,'total',3)",
        (exp2_id, "Gate executed", "#3b82f6"),
    )
    gate_id = cur.lastrowid
    await db.executemany(
        "INSERT INTO experiment_entries (experiment_id, date, activity_type_id, value, notes, source) "
        "VALUES (?,?,?,?,?,'manual')",
        [
            (exp2_id, d(8), med_id, 1, ""),
            (exp2_id, d(7), med_id, 1, ""),
            (exp2_id, d(6), med_id, 0, "skipped — travel"),
            (exp2_id, d(5), med_id, 1, ""),
            (exp2_id, d(4), med_id, 1, ""),
            (exp2_id, d(2), med_id, 1, ""),
            (exp2_id, d(1), med_id, 1, ""),
            (exp2_id, d(7), urge_id, 1, "TENSION, craving 7→3"),
            (exp2_id, d(7), gate_id, 1, "10-min walk"),
            (exp2_id, d(4), urge_id, 1, "AUTOPILOT, craving 5→2"),
            (exp2_id, d(4), gate_id, 1, "device out of room"),
            (exp2_id, d(1), urge_id, 1, "EMPTINESS, craving 6→4"),
        ],
    )

    # Why: one long goal shows how the Goals page wraps.
    goals = [
        (8, "1yr", "One weekend trip with family every quarter", 1),
        (4, "1yr", "Ship the v1 of the side project", 1),
        (3, "1yr", "Run a half marathon under 1:50", 1),
        (6, "3yr", "Read thirty books a year and keep short notes on each, so the ideas stay usable", 0),
    ]
    for area_order, horizon, content, focus in goals:
        area = await db.execute_fetchall("SELECT id FROM goal_areas WHERE display_order = ?", (area_order,))
        await db.execute(
            "INSERT INTO goals (area_id, horizon, content, active) VALUES (?, ?, ?, ?)",
            (area[0]["id"], horizon, content, focus),
        )

    # Why: two results per marker half a year apart, as a lab reports them: one improving, one worsening, one steady.
    markers = [
        ("Testosterone", "Hormones", "ng/dL", 300.0, 1000.0, 0, 420.0, 585.0),
        ("Vitamin D", "Vitamins", "ng/mL", 30.0, 100.0, 1, 22.0, 41.0),
        ("Ferritin", "Iron", "ng/mL", 30.0, 400.0, 2, 96.0, 88.0),
        ("HbA1c", "Metabolic", "%", 4.0, 5.6, 3, 5.4, 5.0),
        ("LDL", "Lipids", "mg/dL", 0.0, 100.0, 4, 121.0, 142.0),
    ]
    for name, cat, unit, lo, hi, order, before, after in markers:
        cur = await db.execute(
            "INSERT INTO blood_markers (name, category, unit, ref_low, ref_high, display_order) VALUES (?,?,?,?,?,?)",
            (name, cat, unit, lo, hi, order),
        )
        mid = cur.lastrowid
        for off, val in ((180, before), (10, after)):
            flag = "H" if val > hi else "L" if val < lo else ""
            await db.execute(
                "INSERT INTO blood_results (marker_id, date, value, flag) VALUES (?,?,?,?)",
                (mid, d(off), val, flag),
            )

    # Why: finance uses invented accounts and round numbers.
    await db.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('feature_finance', '1')")
    layers = {row[1]: row[0] for row in await db.execute_fetchall("SELECT id, name FROM finance_layers")}
    accounts = [
        ("Everyday account", "Demo Bank", "Cash cushion", "cash", "joint", 8_000, 300),
        ("Savings account", "Demo Bank", "Cash cushion", "cash", "own", 42_000, 1_500),
        ("Treasury bonds", "", "Cash cushion", "bonds", "own", 30_000, 200),
        ("Retirement account", "Example Broker", "Investments", "retirement", "own", 55_000, 900),
        ("Index funds", "Example Broker", "Investments", "brokerage", "own", 21_000, 700),
        ("Children's savings", "Demo Bank", "Investments", "bonds", "excluded", 12_000, 400),
    ]
    month_ends = []
    cursor_day = TODAY.replace(day=1) - timedelta(days=1)
    for _ in range(6):
        month_ends.insert(0, cursor_day)
        cursor_day = cursor_day.replace(day=1) - timedelta(days=1)
    for name, institution, layer, kind, ownership, start, step in accounts:
        cur = await db.execute(
            "INSERT INTO finance_accounts (name, institution, layer_id, kind, ownership) VALUES (?, ?, ?, ?, ?)",
            (name, institution, layers[layer], kind, ownership),
        )
        for index, month_end in enumerate(month_ends):
            # Why: the last snapshot skips the index funds, so the page shows a stale account.
            if name == "Index funds" and index == len(month_ends) - 1:
                continue
            await db.execute(
                "INSERT INTO finance_balances (account_id, date, amount_minor, source) VALUES (?, ?, ?, 'web')",
                (cur.lastrowid, month_end.isoformat(), (start + step * index) * 100),
            )
    await db.execute(
        "INSERT INTO finance_assumptions (effective_from, essential_monthly_cost_minor) VALUES (?, ?)",
        (month_ends[0].replace(day=1).isoformat(), 9_000 * 100),
    )
    await db.executemany(
        "INSERT INTO finance_income_sources (name, monthly_amount_minor, independent_of_work) VALUES (?, ?, ?)",
        [("Rental flat", 2_000 * 100, 1), ("Partner's salary", 7_000 * 100, 0)],
    )
    await db.executemany(
        "INSERT INTO finance_policies (type, status) VALUES (?, ?)",
        [
            ("life", "absent"),
            ("health", "present"),
            ("property", "present"),
            ("vehicle", "present"),
            ("income_loss", "not_applicable"),
        ],
    )

    await db.commit()


async def main() -> None:
    await init_central_db()
    try:
        existing = await get_user_by_email(DEMO_EMAIL)
        if existing:
            fname = await delete_user(existing["id"])
            if fname:
                delete_user_db(fname)
            print(f"Removed existing demo user ({DEMO_EMAIL})")

        user = await create_user(DEMO_EMAIL, DEMO_PASSWORD, "Demo User")
        await create_user_db(user["db_filename"])

        db = await open_user_db(user["db_filename"])
        try:
            await _seed(db)
        finally:
            await close_user_db(db)
    finally:
        # Why: aiosqlite keeps a non-daemon thread alive, so the process would not exit.
        await close_central_db()

    print("\nDemo account ready. Log in and take screenshots:")
    print(f"  email:    {DEMO_EMAIL}")
    print(f"  password: {DEMO_PASSWORD}")
    print("\nAll data is fictional. It lives in the gitignored data/ dir — do not commit it.")


if __name__ == "__main__":
    asyncio.run(main())
