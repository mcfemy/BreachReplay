"""
Daily Breach — the Wordle of cybersecurity.
One scenario per day, global leaderboard, streaks, share cards.

Two coexisting play paths, per STATE.md's Item 4 isolation rule:
the original decision-gate quiz (routes below down to `/history`) stays
intact and unmodified; action-console mode (`/action-run`,
`/action-leaderboard/{id}`) is the new path new daily challenges are
actually played through. Both read/write the same `DailyChallenge` row
and `UserStreak` (via `_get_or_create_streak`/`_update_streak`, already
idempotent per calendar day), but score on different scales and are
never ranked against each other — `DailyAttempt.score` vs
`ActionRun.total_score` stay in their own leaderboards.
"""
import hashlib
import uuid
from datetime import datetime, date, timedelta
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, update, desc
from pydantic import BaseModel

from app.db.session import get_db
from app.models.action_run import ActionRun
from app.models.daily_challenge import DailyChallenge, DailyAttempt, UserStreak
from app.models.scenario import Scenario
from app.models.user import User
from app.core.security import get_current_user
from app.core.logging import get_logger
from app.services import action_engine
from app.services.action_run_ghost import resolve_daily_ghost
from app.services.action_run_store import CAP_SECONDS_BY_MODE, action_run_store

router = APIRouter(prefix="/daily", tags=["daily"])
logger = get_logger(__name__)

DAILY_GATE_LIMIT = 6          # max gates shown in daily mode


# ── Pydantic schemas ───────────────────────────────────────────────────────────

class DecisionEntry(BaseModel):
    gate_id: str
    chosen_index: int
    correct_index: int
    is_correct: bool
    response_time_seconds: float


class DailyChallengeOut(BaseModel):
    id: str
    challenge_date: str
    challenge_number: int
    scenario_id: str
    scenario_title: str
    scenario_difficulty: str
    scenario_industry: Optional[str]
    initial_access_vector: Optional[str]
    gates_count: int
    total_attempts: int
    already_played: bool
    my_attempt: Optional[dict] = None
    # Set instead of (never alongside) my_attempt when today's challenge was
    # completed through the action console: a RunEndSummary-shaped,
    # read-only reconstruction from the persisted ActionRun row (see
    # _reconstruct_daily_action_attempt). Its own field because the two play
    # paths score on different scales and render through different panels.
    my_action_attempt: Optional[dict] = None


class LeaderboardEntry(BaseModel):
    rank: int
    user_id: str
    display_name: str
    score: int
    decisions_correct: int
    decisions_total: int
    time_taken_seconds: Optional[int]


class StreakOut(BaseModel):
    current_streak: int
    longest_streak: int
    total_dailies_played: int
    last_played_date: Optional[str]
    played_today: bool


class DailyActionRunOut(BaseModel):
    run_id: str
    daily_challenge_id: str
    challenge_number: int
    scenario_id: str
    seed: int
    mode: str
    cap_seconds: int
    resumed: bool = False


class ActionLeaderboardEntry(BaseModel):
    rank: int
    user_id: str
    display_name: str
    total_score: int
    outcome: str
    duration_seconds: int


# ── Helpers ────────────────────────────────────────────────────────────────────

def _build_share_card(
    challenge_number: int,
    scenario_title: str,
    decisions: list[DecisionEntry],
    score: int,
    streak: int,
) -> str:
    """Build Wordle-style shareable text."""
    emojis = "".join("✅" if d.is_correct else "❌" for d in decisions)
    correct = sum(1 for d in decisions if d.is_correct)
    streak_txt = f"🔥 {streak}-day streak" if streak > 1 else ""
    return (
        f"🔐 BreachReplay Daily #{challenge_number}\n"
        f"{scenario_title}\n"
        f"Score: {score:,} | {correct}/{len(decisions)} correct\n"
        f"{emojis}\n"
        f"{streak_txt}\n"
        f"breachreplay.com/daily"
    ).strip()


async def _get_or_create_streak(db: AsyncSession, user_id: str) -> UserStreak:
    result = await db.execute(select(UserStreak).where(UserStreak.user_id == user_id))
    streak = result.scalar_one_or_none()
    if not streak:
        streak = UserStreak(
            user_id=user_id,
            current_streak=0,
            longest_streak=0,
            total_dailies_played=0,
            updated_at=datetime.utcnow(),
        )
        db.add(streak)
        await db.flush()
    return streak


async def _update_streak(db: AsyncSession, streak: UserStreak) -> None:
    today = date.today()
    yesterday = today - timedelta(days=1)

    if streak.last_played_date == today:
        return  # already played today, no update needed

    if streak.last_played_date == yesterday:
        streak.current_streak += 1
    else:
        streak.current_streak = 1  # streak broken or first play

    if streak.current_streak > streak.longest_streak:
        streak.longest_streak = streak.current_streak

    streak.last_played_date = today
    streak.total_dailies_played += 1
    streak.updated_at = datetime.utcnow()


async def _recalculate_ranks(db: AsyncSession, challenge_id: str) -> None:
    """Recompute rank for all attempts on this challenge, ordered by score desc then time asc."""
    result = await db.execute(
        select(DailyAttempt)
        .where(DailyAttempt.daily_challenge_id == challenge_id)
        .order_by(desc(DailyAttempt.score), DailyAttempt.time_taken_seconds)
    )
    attempts = result.scalars().all()
    for rank, attempt in enumerate(attempts, start=1):
        attempt.rank = rank


async def _get_or_create_daily_challenge(db: AsyncSession) -> DailyChallenge:
    """Shared by both play paths (`/today`'s decision-gate view and
    `/action-run`'s action-mode creation) — one DailyChallenge row per
    calendar date regardless of which mode a player reaches it through.
    Extracted from `/today`'s original inline body, behavior unchanged."""
    today = date.today()

    result = await db.execute(
        select(DailyChallenge).where(DailyChallenge.challenge_date == today)
    )
    challenge = result.scalar_one_or_none()
    if challenge:
        return challenge

    sc_result = await db.execute(
        select(Scenario)
        # is_synthetic excludes test/fixture content structurally (a real
        # column, not a title match) — see Scenario.is_synthetic's
        # docstring and docs/BACKLOG.md's "Daily-challenge picker can
        # select synthetic/test-titled scenarios" entry. `status ==
        # "approved"` alone isn't sufficient: some test fixtures
        # legitimately need that exact status to exercise "approved"
        # behavior, so this must be a second, independent condition.
        .where(Scenario.status == "approved", Scenario.is_synthetic.is_(False))
        .order_by(func.random())
        .limit(1)
    )
    scenario = sc_result.scalar_one_or_none()
    if not scenario:
        raise HTTPException(status_code=404, detail="No approved scenarios available for today's challenge")

    num_result = await db.execute(select(func.count()).select_from(DailyChallenge))
    count = num_result.scalar() or 0

    challenge = DailyChallenge(
        id=str(uuid.uuid4()),
        scenario_id=scenario.id,
        challenge_date=today,
        challenge_number=count + 1,
        created_at=datetime.utcnow(),
    )
    db.add(challenge)
    await db.commit()
    await db.refresh(challenge)
    return challenge


def _deterministic_daily_seed(challenge_date: date, scenario_id: str) -> int:
    """Same (date, scenario) always compiles to the identical CompiledRun —
    every player gets the same map/IOC placement/stage timeline that day
    (same-day-leaderboard comparability, and load-bearing for Phase 4
    ghosts). Mirrors action_engine._derive_rng's SHA-256-based derivation;
    NOT secrets.randbelow, which is only for POST /action-runs' individual,
    non-shared scenario runs."""
    h = hashlib.sha256(f"{challenge_date.isoformat()}:{scenario_id}".encode()).digest()
    return int.from_bytes(h[:4], "big") % (2**31 - 1)


async def _reconstruct_daily_action_attempt(db: AsyncSession, challenge: DailyChallenge, run: ActionRun) -> dict:
    """Read-only RunEndSummary-shaped payload for a completed action-mode
    daily run, so `/daily/today` can show the result on a page reload.

    Deliberately NOT a call to `record_daily_action_run_result`: that
    mutates total_attempts/avg_score/the streak and must run exactly once,
    at the run's real completion. Rank and streak are plain reads here, so
    this is safe on every reload, and rank stays live as other players
    finish. xp_awarded/new_achievements are zeroed: that celebration was
    already shown at run.end and a reload is not a second completion.
    techniques_encountered comes from the run's frozen public_snapshot,
    which uses the same {technique_id, name, description} shape as run.end.
    """
    better_count = await db.scalar(
        select(func.count()).select_from(ActionRun).where(
            ActionRun.daily_challenge_id == challenge.id,
            ActionRun.total_score > run.total_score,
        )
    )
    streak_result = await db.execute(select(UserStreak).where(UserStreak.user_id == run.user_id))
    streak = streak_result.scalar_one_or_none()

    return {
        "action_run_id": run.id,
        "outcome": run.outcome,
        "score_breakdown": run.score_breakdown,
        "xp_awarded": 0,
        "new_achievements": [],
        "techniques_encountered": (run.public_snapshot or {}).get("techniques_encountered", []),
        "daily_challenge_id": challenge.id,
        "challenge_number": challenge.challenge_number,
        "rank": (better_count or 0) + 1,
        "current_streak": streak.current_streak if streak else 0,
        "longest_streak": streak.longest_streak if streak else 0,
        "total_dailies_played": streak.total_dailies_played if streak else 0,
        "total_attempts_today": challenge.total_attempts,
        "avg_score_today": round(challenge.avg_score or 0),
    }


async def record_daily_action_run_result(
    db: AsyncSession, daily_challenge_id: str, user_id: str, total_score: int,
) -> dict:
    """Daily Breach action-mode's `run.end` carry-over — called from
    `action_run_ws_handler` right after `action_run_store.finalize()`
    commits the ActionRun row for a mode="daily" run. Mirrors
    `submit_attempt`'s DailyChallenge aggregate update and its
    `_update_streak` call on the decision-gate path (same streak model,
    same idempotent-per-day guard), but ranks off `action_runs.total_score`
    instead of `DailyAttempt.score` — the two modes score on different
    scales and are never compared against each other. Field names
    (rank/current_streak/longest_streak/total_dailies_played) match what
    the existing streak/leaderboard chrome already expects, per
    STATE.md's Item 4 note, rather than inventing new ones."""
    result = await db.execute(select(DailyChallenge).where(DailyChallenge.id == daily_challenge_id))
    challenge = result.scalar_one_or_none()
    if challenge is None:
        return {}

    challenge.total_attempts += 1
    if challenge.avg_score is None:
        challenge.avg_score = float(total_score)
    else:
        challenge.avg_score = (
            (challenge.avg_score * (challenge.total_attempts - 1) + total_score)
            / challenge.total_attempts
        )

    streak = await _get_or_create_streak(db, user_id)
    await _update_streak(db, streak)

    await db.flush()

    # This run's own row is already committed by finalize() before this is
    # called, so it counts itself here — rank = 1 + how many other rows on
    # this challenge scored strictly higher.
    better_count = await db.scalar(
        select(func.count())
        .select_from(ActionRun)
        .where(
            ActionRun.daily_challenge_id == daily_challenge_id,
            ActionRun.total_score > total_score,
        )
    )
    rank = (better_count or 0) + 1

    await db.commit()

    return {
        "daily_challenge_id": daily_challenge_id,
        "challenge_number": challenge.challenge_number,
        "rank": rank,
        "current_streak": streak.current_streak,
        "longest_streak": streak.longest_streak,
        "total_dailies_played": streak.total_dailies_played,
        "total_attempts_today": challenge.total_attempts,
        "avg_score_today": round(challenge.avg_score or 0),
    }


# ── Routes ─────────────────────────────────────────────────────────────────────

@router.get("/today", response_model=DailyChallengeOut)
async def get_today_challenge(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return today's Daily Breach challenge with metadata."""
    today = date.today()
    challenge = await _get_or_create_daily_challenge(db)

    # Load scenario
    sc_result = await db.execute(select(Scenario).where(Scenario.id == challenge.scenario_id))
    scenario = sc_result.scalar_one()

    # Check if current user already played
    attempt_result = await db.execute(
        select(DailyAttempt).where(
            DailyAttempt.daily_challenge_id == challenge.id,
            DailyAttempt.user_id == current_user.id,
        )
    )
    my_attempt = attempt_result.scalar_one_or_none()

    my_attempt_data = None
    if my_attempt:
        share_card = _build_share_card(
            challenge_number=challenge.challenge_number,
            scenario_title=scenario.title,
            decisions=[DecisionEntry(**d) for d in (my_attempt.decision_log or [])],
            score=my_attempt.score,
            streak=0,
        )
        my_attempt_data = {
            "score": my_attempt.score,
            "rank": my_attempt.rank,
            "decisions_correct": my_attempt.decisions_correct,
            "decisions_total": my_attempt.decisions_total,
            "time_taken_seconds": my_attempt.time_taken_seconds,
            "share_card": share_card,
        }

    # Action-console completion leaves no DailyAttempt row (that table is
    # the legacy decision-gate path's), so without this check a reload after
    # finishing showed the lobby again, and pressing play then 409'd.
    my_action_attempt_data = None
    if my_attempt is None:
        action_run_result = await db.execute(
            select(ActionRun).where(
                ActionRun.daily_challenge_id == challenge.id,
                ActionRun.user_id == current_user.id,
                ActionRun.mode == "daily",
            )
        )
        action_run = action_run_result.scalar_one_or_none()
        if action_run is not None:
            my_action_attempt_data = await _reconstruct_daily_action_attempt(db, challenge, action_run)

    gates = scenario.decision_tree or []

    return DailyChallengeOut(
        id=challenge.id,
        challenge_date=today.isoformat(),
        challenge_number=challenge.challenge_number,
        scenario_id=scenario.id,
        scenario_title=scenario.title,
        scenario_difficulty=scenario.difficulty or "practitioner",
        scenario_industry=scenario.industry_vertical,
        initial_access_vector=scenario.initial_access_vector,
        gates_count=min(len(gates), DAILY_GATE_LIMIT),
        total_attempts=challenge.total_attempts,
        already_played=my_attempt is not None or my_action_attempt_data is not None,
        my_attempt=my_attempt_data,
        my_action_attempt=my_action_attempt_data,
    )


# ── Retired: decision-gate Daily ──────────────────────────────────────────────
#
# The Daily moved to the Action Console (POST /daily/action-run). These two
# routes served the old decision-gate flow and have had no caller in the app
# since. They stay registered only to answer 410 Gone: the old POST /attempt
# scored client-asserted `is_correct` flags and then awarded XP, achievements
# and a streak day, so any signed-in user could farm the global XP board and
# streaks with a crafted request. Phase 5 dead-flow cleanup (spec section 7).

_DECISION_GATE_DAILY_RETIRED = (
    "The decision-gate Daily has been retired. Today's Daily is played in "
    "the Action Console (POST /daily/action-run)."
)


@router.get("/scenario/{challenge_id}")
async def get_daily_scenario_content(
    challenge_id: str,
    current_user: User = Depends(get_current_user),
):
    """Retired; see the section comment above."""
    raise HTTPException(status_code=status.HTTP_410_GONE, detail=_DECISION_GATE_DAILY_RETIRED)


@router.post("/attempt")
async def submit_attempt(current_user: User = Depends(get_current_user)):
    """Retired; see the section comment above. Takes no body on purpose, so
    nothing a client sends is parsed, scored or persisted."""
    raise HTTPException(status_code=status.HTTP_410_GONE, detail=_DECISION_GATE_DAILY_RETIRED)


@router.get("/leaderboard/{challenge_id}", response_model=list[LeaderboardEntry])
async def get_leaderboard(
    challenge_id: str,
    limit: int = 50,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Top players for a given daily challenge, ordered by score then speed."""
    result = await db.execute(
        select(DailyAttempt, User.full_name, User.email)
        .join(User, DailyAttempt.user_id == User.id)
        .where(DailyAttempt.daily_challenge_id == challenge_id)
        .order_by(desc(DailyAttempt.score), DailyAttempt.time_taken_seconds)
        .limit(limit)
    )
    rows = result.all()
    return [
        LeaderboardEntry(
            rank=attempt.rank or (i + 1),
            user_id=attempt.user_id,
            display_name=full_name or email.split("@")[0],
            score=attempt.score,
            decisions_correct=attempt.decisions_correct,
            decisions_total=attempt.decisions_total,
            time_taken_seconds=attempt.time_taken_seconds,
        )
        for i, (attempt, full_name, email) in enumerate(rows)
    ]


@router.get("/streak", response_model=StreakOut)
async def get_my_streak(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    streak = await _get_or_create_streak(db, current_user.id)
    today = date.today()
    played_today = streak.last_played_date == today
    return StreakOut(
        current_streak=streak.current_streak,
        longest_streak=streak.longest_streak,
        total_dailies_played=streak.total_dailies_played,
        last_played_date=streak.last_played_date.isoformat() if streak.last_played_date else None,
        played_today=played_today,
    )


@router.get("/history")
async def get_challenge_history(
    limit: int = 7,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Last N daily challenges with user's result for each."""
    result = await db.execute(
        select(DailyChallenge)
        .order_by(desc(DailyChallenge.challenge_date))
        .limit(limit)
    )
    challenges = result.scalars().all()

    history = []
    for c in challenges:
        sc_result = await db.execute(select(Scenario.title).where(Scenario.id == c.scenario_id))
        title = sc_result.scalar_one_or_none() or "Unknown"

        attempt_result = await db.execute(
            select(DailyAttempt).where(
                DailyAttempt.daily_challenge_id == c.id,
                DailyAttempt.user_id == current_user.id,
            )
        )
        my = attempt_result.scalar_one_or_none()

        history.append({
            "challenge_number": c.challenge_number,
            "challenge_date": c.challenge_date.isoformat(),
            "scenario_title": title,
            "total_attempts": c.total_attempts,
            "avg_score": round(c.avg_score or 0),
            "my_score": my.score if my else None,
            "my_rank": my.rank if my else None,
            "played": my is not None,
        })

    return history


# ── Action-console mode (Item 4) ────────────────────────────────────────────────
# New daily challenge generation is wired through here, not through
# `/scenario/{challenge_id}` + `/attempt` above — the decision-gate path
# stays intact for any existing client still calling it, per
# STATE.md's isolation rule, but is no longer how new plays happen.

@router.post("/action-run", response_model=DailyActionRunOut, status_code=status.HTTP_201_CREATED)
async def create_daily_action_run(
    response: Response,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Start today's Daily Breach in action-console mode. One run per user
    per daily challenge, enforced at three layers: a live-run lookup below
    (for a run still in progress), a persisted-row pre-check (fast 409 for
    a request after that run has already ended), and the DB-level
    uq_action_run_daily_challenge_user (migration 0030) as the final
    backstop — the same belt-and-suspenders pattern `/attempt`'s pre-check
    + uq_daily_attempt_user already uses on the decision-gate path.

    The persisted-row pre-check alone is blind to a run still in progress:
    `ActionRun` is written exactly once, at run.end, so an in-progress run
    lives solely in `action_run_store` and has no row yet. Without the
    live-run lookup, a double-tap/refresh would sail past that pre-check,
    start a SECOND live run for the same (user, challenge), and that
    second run's own finalize() would later crash on the DB constraint —
    losing that player's run.end entirely. A live-run hit instead resumes
    the existing run_id with 200 + resumed=True (not 201/409) — the
    client's reconnect flow already resumes any live run_id transparently
    via `/ws/run/{run_id}` (see action_run_ws_handler), so this just works.
    """
    challenge = await _get_or_create_daily_challenge(db)

    live = await action_run_store.find_live_daily_run(current_user.id, challenge.id)
    if live is not None:
        response.status_code = status.HTTP_200_OK
        return DailyActionRunOut(
            run_id=live.run_id,
            daily_challenge_id=challenge.id,
            challenge_number=challenge.challenge_number,
            scenario_id=live.scenario_id,
            seed=live.run_state.compiled.seed,
            mode=live.mode,
            cap_seconds=live.cap_seconds,
            resumed=True,
        )

    existing = await db.execute(
        select(ActionRun).where(
            ActionRun.daily_challenge_id == challenge.id,
            ActionRun.user_id == current_user.id,
        )
    )
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="You've already played today's Daily Breach")

    sc_result = await db.execute(select(Scenario).where(Scenario.id == challenge.scenario_id))
    scenario = sc_result.scalar_one()

    seed = _deterministic_daily_seed(challenge.challenge_date, scenario.id)
    compiled = action_engine.compile_scenario(scenario, seed)

    run_id = str(uuid.uuid4())
    mode = "daily"
    await action_run_store.start_run(
        run_id, current_user.id, scenario.id, mode, compiled,
        daily_challenge_id=challenge.id,
    )

    return DailyActionRunOut(
        run_id=run_id,
        daily_challenge_id=challenge.id,
        challenge_number=challenge.challenge_number,
        scenario_id=scenario.id,
        seed=seed,
        mode=mode,
        cap_seconds=CAP_SECONDS_BY_MODE[mode],
        resumed=False,
    )


@router.get("/action-leaderboard/{daily_challenge_id}", response_model=list[ActionLeaderboardEntry])
async def get_daily_action_leaderboard(
    daily_challenge_id: str,
    limit: int = 50,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Top action-mode runs for a given daily challenge, ordered by
    `action_runs.total_score` — a real indexed integer column, not a
    JSONB path (see ActionRun.total_score's docstring)."""
    result = await db.execute(
        select(ActionRun, User.full_name, User.email)
        .join(User, ActionRun.user_id == User.id)
        .where(ActionRun.daily_challenge_id == daily_challenge_id)
        .order_by(desc(ActionRun.total_score), ActionRun.duration_seconds)
        .limit(limit)
    )
    rows = result.all()
    return [
        ActionLeaderboardEntry(
            rank=i + 1,
            user_id=run.user_id,
            display_name=full_name or email.split("@")[0],
            total_score=run.total_score,
            outcome=run.outcome,
            duration_seconds=run.duration_seconds,
        )
        for i, (run, full_name, email) in enumerate(rows)
    ]


@router.get("/ghost")
async def get_daily_ghost(
    daily_challenge_id: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Phase 4 — default Daily ghost: the completed run just above the
    caller on today's action leaderboard. Auth required (needs the caller's
    rank). Returns a map-state-only ghost DTO — never verb targets (shared
    seed spoiler bar). 404 when no challenge, empty board, or caller is #1.
    """
    dto = await resolve_daily_ghost(
        db,
        user_id=current_user.id,
        daily_challenge_id=daily_challenge_id,
    )
    if dto is None:
        raise HTTPException(status_code=404, detail="Ghost not found")
    return dto
